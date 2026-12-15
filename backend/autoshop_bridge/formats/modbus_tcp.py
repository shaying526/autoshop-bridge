"""Observed AutoShop TcpModbusConfig.cfg archive and lossless row editing."""

import re
import struct
from dataclasses import dataclass, replace
from ipaddress import IPv4Address
from typing import Tuple

from autoshop_bridge.errors import FormatRejection


FILE_NAME = 'TcpModbusConfig.cfg'
VERSION = 0x5303
ROW_CLASS = b'\xff\xff\x03\x00\x11\x00CModbusConfigItem'
ROW_REFERENCE = b'\x01\x80'
# All selectors were saved through the V4.12.0.3 mapping dialog.
FUNCTION_CODES = {0: 3, 1: 16, 2: 1, 3: 15, 4: 4, 5: 2, 6: 5, 7: 6}
BIT_FUNCTIONS = {1, 2, 5, 15}
# Limits for each function from the H5U and Easy series programming manual.
FUNCTION_COUNTS = {1: 2000, 2: 2000, 3: 125, 4: 125, 5: 1, 6: 1, 15: 1968, 16: 123}
_DIRECT_ADDRESS = re.compile(r'([DM])([0-9]{1,9})(?:\.([0-9]|1[0-5]))?', re.IGNORECASE | re.ASCII)
_ARRAY_ELEMENT = re.compile(r'(.+)\[([0-9]{1,10})(?:,([0-9]{1,10}))?\]')


def device_operand(operand):
    match = _DIRECT_ADDRESS.fullmatch(operand)
    if match is None:
        return None
    area, address, bit_offset = match.groups()
    area = area.upper()
    if bit_offset is not None and area != 'D':
        return None
    return area, int(address), None if bit_offset is None else int(bit_offset)


def event_device(condition):
    device = device_operand(condition)
    if device is None:
        return None
    area, _, bit_offset = device
    if area == 'M' or bit_offset is not None:
        return condition.upper()
    return None


def structure_member_operand(condition):
    components = condition.split('.')
    return (len(components) > 1 and components[-1].isidentifier()
            and all(part.isidentifier() or _indexed_component(part) is not None for part in components[:-1]))


def _indexed_component(component):
    match = _ARRAY_ELEMENT.fullmatch(component)
    return match if match is not None and match[1].isidentifier() else None


def array_element_operand(condition):
    match = _ARRAY_ELEMENT.fullmatch(condition)
    if match is None:
        return None
    name, row, column = match.groups()
    if not (name.isidentifier() or structure_member_operand(name)):
        return None
    return name, int(row) if column is None else (int(row), int(column))


def named_control_operand(condition):
    return condition.isidentifier() or structure_member_operand(condition) or array_element_operand(condition) is not None


def event_condition_supported(condition):
    return named_control_operand(condition) or event_device(condition) is not None


class Reader:
    def __init__(self, raw):
        self.raw, self.offset = raw, 0
        self.connection = self.row = None

    def reject(self, field, detail, offset=None):
        offset = self.offset if offset is None else offset
        raise FormatRejection(
            'Unsupported Modbus TCP configuration at byte {} ({}): {}.'.format(offset, field, detail),
            code='modbus_tcp_format_unsupported',
            context=dict(file=FILE_NAME, offset=offset, field=field,
                         connection=self.connection, row=self.row),
        )

    def take(self, size, field):
        start = self.offset
        if start + size > len(self.raw):
            self.reject(field, 'truncated field')
        self.offset += size
        return self.raw[start:self.offset]

    def number(self, size, field, limit=None):
        start = self.offset
        value = int.from_bytes(self.take(size, field), 'little')
        if limit is not None and value > limit:
            self.reject(field, 'value {} exceeds {}'.format(value, limit), start)
        return value

    def text(self, field):
        start = self.offset
        size = self.number(1, field)
        if size == 255:
            self.reject(field, 'unobserved extended CString length', start)
        raw = self.take(size, field)
        try:
            value = raw.decode('utf-8')
        except UnicodeDecodeError:
            self.reject(field, 'unobserved string encoding', start)
        if any(ord(char) < 32 for char in value):
            self.reject(field, 'control character in CString', start)
        return value


@dataclass(frozen=True)
class Mapping:
    offset: int
    raw: bytes
    name: str
    station: int
    trigger_mode: int
    function_selector: int
    condition: str
    remote_start: int
    length: int
    local_start: str
    fields: Tuple[int, int, int, int]


def default_mapping():
    """Settings produced by the native V4.12.0.3 mapping Add button."""
    return Mapping(0, b'', 'slave', 255, 0, 0, '1000', 0, 1, 'D200', (1, 1, 255, 0))


@dataclass(frozen=True)
class Connection:
    offset: int
    raw: bytes
    mappings: Tuple[Mapping, ...]
    ip: str
    port: int
    timeout_ms: int
    enable_control: str
    name: str
    fields: Tuple[int, int]

    @property
    def endpoint(self):
        return self.name.casefold(), self.ip, self.port


def function_code(row):
    """Return the wire code only for selectors independently tied to the IDE."""
    return FUNCTION_CODES.get(row.function_selector)


def importable(row):
    condition = row.condition
    return (1 <= row.length <= FUNCTION_COUNTS.get(function_code(row), 0)
            and row.fields[0] <= 15 and row.fields[1:] == (1, 255, 0)
            and (bool(re.fullmatch(r'[0-9]{0,10}', condition)) if row.trigger_mode == 0
                 else event_condition_supported(condition)))


def parse(raw):
    reader = Reader(raw)
    version = reader.number(4, 'archive_version')
    if version != VERSION:
        reader.reject('archive_version', 'observed 0x{:08x}, expected 0x{:08x}'.format(version, VERSION), 0)
    # An unnamed port-zero record can coexist with configured connections.
    size = reader.number(4, 'connection_count', max(0, (len(raw) - 8) // 20))
    result = []
    marker = ROW_CLASS
    for index in range(1, size + 1):
        reader.connection, reader.row = index, None
        count = reader.number(2, 'mapping_count')
        if count >= 0xfffe:
            reader.reject('mapping_count', 'unobserved extended MFC array count', reader.offset - 2)
        mappings = []
        for row in range(1, count + 1):
            reader.row = row
            start = reader.offset
            if reader.take(len(marker), 'mapping_class') != marker:
                reader.reject('mapping_class', 'unexpected MFC class or reference', start)
            marker = ROW_REFERENCE
            start = reader.offset
            name = reader.text('mapping_name')
            station = reader.number(4, 'station', 255)
            trigger = reader.number(4, 'trigger_mode', 1)
            function = reader.number(4, 'function_selector', 7)
            condition = reader.text('polling_condition')
            remote_start = reader.number(4, 'remote_start', 65535)
            length = reader.number(4, 'length', 2000)
            if not length or remote_start + length > 65536:
                reader.reject('length', 'invalid remote address span', reader.offset - 4)
            local_start = reader.text('local_start')
            fields = tuple(reader.number(4, 'mapping_tail_{}'.format(i)) for i in range(1, 5))
            mappings.append(Mapping(start, raw[start:reader.offset], name, station, trigger, function,
                                    condition, remote_start, length, local_start, fields))
        reader.row = None
        start = reader.offset
        ip = str(IPv4Address(reader.number(4, 'connection_ip')))
        port = reader.number(2, 'connection_port')
        timeout = reader.number(2, 'connection_timeout')
        enable_control = reader.text('connection_enable_control')
        name = reader.text('connection_name')
        fields = tuple(reader.number(4, 'connection_tail_{}'.format(i)) for i in range(1, 3))
        result.append(Connection(start, raw[start:reader.offset], tuple(mappings), ip, port, timeout,
                                 enable_control, name, fields))
    reader.connection = None
    if reader.offset != len(raw):
        reader.reject('archive_end', '{} unexpected trailing bytes'.format(len(raw) - reader.offset))
    return tuple(result)


def _text(value, field='Mapping text'):
    try:
        raw = value.encode('utf-8')
    except UnicodeError as exc:
        raise FormatRejection('{} cannot be encoded as UTF-8.'.format(field)) from exc
    if len(raw) >= 255 or any(ord(char) < 32 for char in value):
        raise FormatRejection('{} requires a short native CString with no control characters.'.format(field))
    return bytes([len(raw)]) + raw


def encode_mapping(row):
    """Encode the observed mapping fields while preserving its native tail."""
    return (_text(row.name) + struct.pack('<III', row.station, row.trigger_mode, row.function_selector)
            + _text(row.condition) + struct.pack('<II', row.remote_start, row.length) + _text(row.local_start)
            + struct.pack('<IIII', *row.fields))


def encode_connection(connection):
    """Encode connection properties and preserve the native tail fields."""
    return (struct.pack('<IHH', int(IPv4Address(connection.ip)), connection.port, connection.timeout_ms)
            + _text(connection.enable_control, 'Connection enable control')
            + _text(connection.name, 'Connection name') + struct.pack('<II', *connection.fields))


def serialize(connections):
    """Rebuild framing. Existing row payloads and connection fields retain their native bytes."""
    result = bytearray(struct.pack('<II', VERSION, len(connections)))
    marker = ROW_CLASS
    for index, connection in enumerate(connections, 1):
        rows = connection.mappings
        if len(rows) >= 0xfffe:
            raise FormatRejection('Unsupported Modbus TCP target count after insertion.',
                                  code='modbus_tcp_format_unsupported',
                                  context=dict(file=FILE_NAME, connection=index, field='mapping_count'))
        result += struct.pack('<H', len(rows))
        for row in rows:
            result += marker
            result += row.raw
            marker = ROW_REFERENCE
        result += connection.raw
    return bytes(result)


def append_rows(connections, target, selected):
    return serialize(tuple(
        replace(connection, mappings=connection.mappings + tuple(selected)) if target == index else connection
        for index, connection in enumerate(connections, 1)
    ))
