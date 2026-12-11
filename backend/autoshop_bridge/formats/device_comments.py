"""AutoShop's observed VarList.gdt device comment archive."""

from dataclasses import dataclass
from struct import pack
import re

from autoshop_bridge.errors import FormatRejection
from autoshop_bridge.formats.empty_table import DECLARATION_TAIL
from autoshop_bridge.formats.st import MAX_NATIVE_SIZE


FILE_NAME = 'VarList.gdt'
PROFILE = 'varlist-gdt-utf8-cgvt-v1'
_PREFIX = b'AutoShop' + bytes(12) + b'2.0\0\x006.0\0\0\0clQobtqa' + bytes(86) + DECLARATION_TAIL[:-4]
_FIRST = b'\xff\xff\x01\x00\x08\x00CGVTItem'
_NEXT = b'\x06\x80'
_ADDRESS = re.compile(r'[A-Z][A-Z]*[0-9]+(?:\.[0-9]+)?', re.ASCII)


@dataclass(frozen=True)
class Row:
    address: str
    comment: str
    payload: bytes


def _reject(field, offset, row=None):
    context = dict(file=FILE_NAME, field=field, offset=offset)
    if row is not None:
        context['row'] = row
    raise FormatRejection(f'Unsupported {FILE_NAME} {field} at byte {offset}.',
                          code='device_comments_layout_unobserved', context=context)


def parse(raw):
    if len(raw) > MAX_NATIVE_SIZE or not raw.startswith(_PREFIX):
        mismatch = next((i for i, (found, expected) in enumerate(zip(raw, _PREFIX)) if found != expected),
                        min(len(raw), len(_PREFIX)))
        _reject('archive header', mismatch)
    position = len(_PREFIX)
    ordinal = None

    def take(size, field):
        nonlocal position
        start = position
        position += size
        if position > len(raw):
            _reject(field, start, ordinal)
        return raw[start:position]

    def literal(expected, field):
        start = position
        if take(len(expected), field) != expected:
            _reject(field, start, ordinal)

    def string(field):
        start = position
        size = take(1, field)[0]
        if size == 255:
            _reject(field + ' length encoding', start, ordinal)
        value = take(size, field)
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError as exc:
            _reject(field + ' UTF-8', start + 1 + exc.start, ordinal)

    count_offset = position
    count = int.from_bytes(take(2, 'comment count'), 'little')
    if count == 65535:
        _reject('extended comment count', count_offset)
    rows, addresses = [], set()
    for ordinal in range(1, count + 1):
        literal(_FIRST if ordinal == 1 else _NEXT, 'record class')
        start = position
        literal(b'\x00', 'record prefix')
        address_offset = position
        address = string('address')
        if not _ADDRESS.fullmatch(address) or address in addresses:
            _reject('address or duplicate address', address_offset, ordinal)
        text_offset = position
        comment = string('comment')
        if not comment or '\x00' in comment:
            _reject('comment value', text_offset, ordinal)
        literal(bytes(4), 'record suffix')
        rows.append(Row(address, comment, raw[start:position]))
        addresses.add(address)
    if position != len(raw):
        _reject('trailing data', position)
    return tuple(rows)


def make_row(address, comment):
    name, value = address.encode('ascii'), comment.encode('utf-8')
    return Row(address, comment, b'\x00' + bytes([len(name)]) + name + bytes([len(value)]) + value + bytes(4))


def rebuild(raw, rows):
    if len(rows) >= 65535:
        _reject('comment count', len(_PREFIX))
    output = raw[:len(_PREFIX)] + pack('<H', len(rows))
    output += b''.join((_FIRST if i == 0 else _NEXT) + row.payload for i, row in enumerate(rows))
    if parse(output) != tuple(rows):
        _reject('full readback', len(_PREFIX))
    return output
