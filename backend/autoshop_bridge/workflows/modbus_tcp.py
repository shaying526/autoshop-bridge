"""Closed-project Modbus TCP inspection, editing and recovery."""

import csv
import io
import re
import uuid
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from ipaddress import IPv4Address
from pathlib import Path
from typing import Optional

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats import modbus_tcp as native
from autoshop_bridge.formats import compile_allocations, tables
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.offline_guard import exclusive_hcp, exclusive_project_file, read_locked
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


_SYMBOL_BIT_WIDTHS = {'BOOL': 1, 'INT': 16, 'DINT': 32, 'REAL': 32}
_COMPILED_ADDRESSES = compile_allocations.ADDRESS_LIST
_GVT_START = 0x02100000
_GVT_END = 0x02110000
_EASY522_EXTENDED_GVT_END = 0x02120000
_EASY522_PROFILE = ('AutoShop V4.12.0.3', 'H6UA16', '1')
_EASY522_D_BASE, _EASY522_D_WORDS, _ = compile_allocations.EASY522_DEVICE_AREAS['D']
_GVT_ARRAY = re.compile(r'(?:BOOL|INT|DINT|REAL)\[([1-9][0-9]{0,9})\]')
_REAL_ARRAY = re.compile(r'REAL\[([1-9][0-9]{0,9})\]')
_COMPILED_ARRAY_TYPES = {'BOOL', 'INT', 'DINT'}
_MAX_STRUCTURE_DEPTH = 12


@dataclass(frozen=True)
class _StructureMember:
    name: str
    type_code: int
    data_type: str
    offset: int
    children: Optional[dict] = None
    array_length: Optional[int] = None


@contextmanager
def _projects(*projects):
    hcps = tuple(_project(project) for project in projects)
    if len(hcps) == 2:
        source, target = [path.parent for path in hcps]
        if source == target or source in target.parents or target in source.parents:
            raise BridgeError('Use two distinct Modbus TCP project directories.')
    with ExitStack() as stack:
        locked = {hcp: stack.enter_context(exclusive_hcp(hcp)) for hcp in sorted(hcps)}
        for hcp in hcps:
            inventory.registration(locked[hcp])
        yield hcps, locked


def _load(hcp, locked, raw=None):
    try:
        path = _member(hcp.parent, native.FILE_NAME)
    except FileNotFoundError as exc:
        raise FormatRejection('The Modbus TCP configuration file is missing.', code='modbus_tcp_config_missing',
                              context=dict(project=str(hcp), file=native.FILE_NAME)) from exc
    data = inventory.bounded_read(path) if raw is None else raw
    try:
        connections = native.parse(data)
    except FormatRejection as exc:
        exc.context['project'] = str(hcp)
        raise
    baseline = dict(project=str(hcp), config=str(path), hcp_sha256=storage.sha256(locked[hcp]),
                    config_sha256=storage.sha256(data))
    return baseline, connections


def _select(connections, number, label):
    if type(number) is not int or not 1 <= number <= len(connections):
        raise BridgeError('No {} connection at ordinal {} ({} available).'.format(label, number, len(connections)))
    return connections[number - 1]


class _Symbols:
    """Resolve named operands and hold their native declaration and allocation evidence."""

    def __init__(self, handles, hcp, registration):
        self.handles = handles
        self.hcp = hcp
        self.registration = registration
        self.files = {}
        self.unavailable = {}
        self.definitions = None
        self.structures = {}
        self.layouts = {}
        self.allocations = None

    def _read_evidence(self, name):
        path = _member(self.hcp.parent, name)
        key = path.relative_to(self.hcp.parent).as_posix()
        if key not in self.files:
            self.files[key] = read_locked(self.handles.enter_context(exclusive_project_file(path)))
        return key, self.files[key]

    def _load(self):
        definitions = {}
        seen = set()
        for node in inventory.registration(self.registration).findall('file'):
            name = node.findtext('FileName') or ''
            if Path(name).suffix.lower() != '.gvt':
                continue
            try:
                path = _member(self.hcp.parent, name)
                key = path.relative_to(self.hcp.parent).as_posix()
                if key.casefold() in seen:
                    raise BridgeError('Duplicate Modbus TCP GVT registration.')
                seen.add(key.casefold())
                _, raw = self._read_evidence(name)
                table = tables.parse(raw, 'gvt')
            except (BridgeError, OSError) as exc:
                self.unavailable[name] = str(exc)
                continue
            for row in table.rows:
                document = row.document()
                item = dict(name=row.name, file=key, data_type=document['data_type'], type_code=row.type_code,
                            address_raw=row.metadata['address_raw'],
                            device_address=row.metadata['device_address_text'])
                if row.type_code == 128:
                    match = _GVT_ARRAY.fullmatch(item['data_type'] or '')
                    if match is not None:
                        item.update(array_type=item['data_type'], array_length=int(match[1]))
                    elif 'array_type_diagnostic' in document:
                        item['array_type_diagnostic'] = document['array_type_diagnostic']
                definitions.setdefault(row.name.casefold(), []).append(item)
        self.definitions = definitions

    def lookup(self, name):
        if self.definitions is None:
            self._load()
        if self.unavailable:
            return dict(name=name, status='gvt_unavailable', tables=self.unavailable)
        root, dot, member = name.partition('.')
        matches = self.definitions.get(root.casefold(), ())
        if len(matches) != 1:
            return dict(name=name, status='ambiguous' if matches else 'undeclared')
        item = matches[0]
        if dot:
            return self._structure_member(name, item, member)
        kind = item['data_type']
        matches_scalar = kind in _SYMBOL_BIT_WIDTHS and tables.TYPES.get(item['type_code']) == kind
        return dict(item, status='resolved' if matches_scalar or 'array_length' in item else 'type_mismatch')

    def _structure(self, kind):
        if kind not in self.structures:
            matches = [node.findtext('FileName') or '' for node in inventory.registration(self.registration).findall('file')]
            matches = [name for name in matches if Path(name).suffix.casefold() == '.stru'
                       and Path(name).stem.casefold() == kind.casefold()]
            if len(matches) != 1:
                raise BridgeError('Expected one registered native structure definition.')
            key, raw = self._read_evidence(matches[0])
            self.structures[kind] = key, tables.registered_structure_definition(kind, {kind: raw})
        return self.structures[kind]

    def _compiled_roots(self):
        if self.allocations is None:
            _, raw = self._read_evidence(_COMPILED_ADDRESSES)
            self.allocations = compile_allocations.address_rows(raw)
        return self.allocations

    def _easy522(self):
        project = inventory.registration(self.registration)
        keys = ('ProjVersion', 'GCMModal', 'VarAllocVersion')
        return tuple(project.findtext(key) for key in keys) == _EASY522_PROFILE

    def _compiled_allocation_issue(self, name, address, width, *, structure=False):
        field = 'compiled_structure_allocation' if structure else 'compiled_gvt_allocation'
        try:
            observed = self._compiled_roots().get(name.casefold(), [])
        except (BridgeError, OSError) as exc:
            return dict(status=field + '_unavailable', detail=str(exc))
        if observed != [(name, address, width)]:
            return dict(status=field + '_mismatch', expected_bit_width=width)
        return None

    def _structure_layout(self, structure, ancestors):
        cache_key = (ancestors[-1], len(ancestors))
        if cache_key in self.layouts:
            return self.layouts[cache_key]
        offset, members = 0, {}
        for row in structure.rows:
            key = row.name.casefold()
            kind = tables.TYPES.get(row.type_code)
            width = _SYMBOL_BIT_WIDTHS.get(kind) if not row.type_text else None
            children = length = None
            if key in members:
                raise FormatRejection('Duplicate structure member.', code='unobserved_structure_members',
                                      context=dict(unsupported_member=row.name))
            if width is None and row.type_code in (64, 128) and self._easy522():
                kind = row.type_text
                if row.type_code == 64 and kind.isidentifier():
                    child = kind.casefold()
                    if child in ancestors or len(ancestors) >= _MAX_STRUCTURE_DEPTH:
                        raise FormatRejection('Cyclic or excessively deep structure layout.',
                                              code='unobserved_structure_members',
                                              context=dict(unsupported_member=row.name, nested_structure_type=kind))
                    try:
                        _, definition = self._structure(kind)
                    except (BridgeError, OSError) as exc:
                        raise FormatRejection(str(exc), code='structure_definition_unavailable',
                                              context=dict(unsupported_member=row.name, missing_structure_type=kind)) from exc
                    children, width = self._structure_layout(definition, (*ancestors, child))
                elif row.type_code == 128:
                    match = _REAL_ARRAY.fullmatch(kind)
                    if match is not None:
                        length = int(match[1])
                        width = length * _SYMBOL_BIT_WIDTHS['REAL']
            if width is None:
                raise FormatRejection('Unobserved native structure member layout.', code='unobserved_structure_members',
                                      context=dict(unsupported_member=row.name, member_type_code=row.type_code,
                                                   member_type_text=row.type_text))
            # AutoShop packs BOOL bits, with word values and complete structures aligned to 16 bits.
            if width != 1:
                offset = (offset + 15) // 16 * 16
            members[key] = _StructureMember(row.name, row.type_code, kind, offset, children, length)
            offset += width
        layout = members, (offset + 15) // 16 * 16
        self.layouts[cache_key] = layout
        return layout

    def _structure_member(self, name, root, member):
        kind = root['data_type']
        result = dict(root, name=name, structure_type=kind, root_name=root['name'])
        if root['type_code'] != 64 or not kind or not kind.isidentifier():
            return dict(result, status='not_a_structure')
        try:
            structure_file, structure = self._structure(kind)
        except (BridgeError, OSError) as exc:
            return dict(result, status='structure_definition_unavailable', detail=str(exc))
        result['structure_file'] = structure_file
        try:
            members, total = self._structure_layout(structure, (kind.casefold(),))
        except FormatRejection as exc:
            return dict(result, status=exc.code, detail=str(exc), **exc.context)
        fields, path, offset = members, [], 0
        for component in member.split('.'):
            found = fields.get(component.casefold()) if fields is not None else None
            if found is None:
                return dict(result, status='structure_member_undeclared', missing_member=component)
            offset += found.offset
            path.append(found.name)
            fields = found.children
        if fields is not None:
            return dict(result, status='structure_member_is_structure')
        base = root['address_raw']
        device = root['device_address']
        bound = None
        if device:
            bound = re.fullmatch(r'D(0|[1-9][0-9]{0,3})', device, re.ASCII)
            if bound is None or not self._easy522() or any(field.data_type != 'INT' for field in members.values()):
                return dict(result, status='unobserved_structure_device_address')
            word = int(bound[1])
            relative = word * 16
            if relative + total > _EASY522_D_WORDS * 16:
                return dict(result, status='unsupported_structure_device_range')
            if base not in (tables.UNALLOCATED_ADDRESS, _EASY522_D_BASE + relative):
                return dict(result, status='structure_device_allocation_mismatch')
        if base == tables.UNALLOCATED_ADDRESS:
            return dict(result, status='unallocated')
        if bound is None:
            limit = _EASY522_EXTENDED_GVT_END if base + total > _GVT_END and self._easy522() else _GVT_END
            if not _GVT_START <= base <= limit - total or base % 16:
                return dict(result, status='unobserved_allocated_address')
        issue = self._compiled_allocation_issue(root['name'], base, total, structure=True)
        if issue is not None:
            return dict(result, **issue)
        if bound is not None:
            result.update(root_device_address=device, device_address='D{}'.format(word + offset // 16))
        if any(field.type_code in (64, 128) for field in members.values()):
            result.update(complex_structure=True, member_path='.'.join(path))
        if found.array_length is not None:
            result.update(array_type=found.data_type, array_length=found.array_length)
        return dict(result, status='resolved', member_name=found.name, type_code=found.type_code,
                    data_type=found.data_type, address_raw=base + offset, member_bit_offset=offset,
                    root_address_raw=base, root_width_bits=total, allocation_file=_COMPILED_ADDRESSES)

    def hashes(self):
        return {name: storage.sha256(raw) for name, raw in self.files.items()}


def _symbol_operand(operand):
    match = re.fullmatch(r'([^\[\]]+)\[([0-9]{1,10})\]', operand)
    name = operand if match is None else match[1]
    if not all(part.isidentifier() for part in name.split('.')):
        return None
    return name, None if match is None else int(match[2])


def _array_symbol(declaration, index):
    if index is not None:
        declaration = dict(declaration, array_index=index)
    if declaration['status'] != 'resolved':
        return declaration
    length = declaration.get('array_length')
    if length is None:
        return dict(declaration, status='index_on_scalar') if index is not None else declaration
    element_type = declaration['data_type'].split('[', 1)[0]
    if index is not None and index >= length:
        return dict(declaration, status='array_index_out_of_range')
    return dict(declaration, data_type=element_type)


def _global_array_allocation(symbols, declaration, index, bits):
    base = declaration['address_raw']
    element_width = _SYMBOL_BIT_WIDTHS[declaration['data_type']]
    width = declaration['array_length'] * element_width
    if declaration['device_address']:
        return _bound_array_allocation(symbols, declaration, index, bits, element_width, width)
    if base == tables.UNALLOCATED_ADDRESS:
        return dict(declaration, status='unallocated')
    if not _GVT_START <= base <= _EASY522_EXTENDED_GVT_END - width or (element_width > 1 and base % 16):
        return dict(declaration, status='unobserved_allocated_address')
    if not symbols._easy522():
        status = 'unobserved_bool_array_profile' if element_width == 1 else 'unobserved_register_array_profile'
        return dict(declaration, status=status)
    issue = symbols._compiled_allocation_issue(declaration['name'], base, width)
    if issue is not None:
        return dict(declaration, **issue)
    return dict(declaration, array_base_address_raw=base, address_raw=base + index * element_width,
                width_bits=bits, allocation_file=_COMPILED_ADDRESSES)


def _bound_array_allocation(symbols, declaration, index, bits, element_width, width):
    device = declaration['device_address']
    match = compile_allocations.EASY522_DEVICE_ADDRESS.fullmatch(device)
    expected_area = 'M' if element_width == 1 else 'D'
    if match is None or match[1] != expected_area or not symbols._easy522():
        return dict(declaration, status='unobserved_array_device_address')
    area_base, limit, unit_width = compile_allocations.EASY522_DEVICE_AREAS[expected_area]
    position = int(match[2])
    if position + width // unit_width > limit:
        return dict(declaration, status='unsupported_array_device_range')
    base = declaration['address_raw']
    if base == tables.UNALLOCATED_ADDRESS:
        return dict(declaration, status='unallocated')
    if base != area_base + position * unit_width:
        return dict(declaration, status='array_device_allocation_mismatch')
    issue = symbols._compiled_allocation_issue(declaration['name'], base, width)
    if issue is not None:
        return dict(declaration, **issue)
    offset = index * element_width
    return dict(declaration, root_device_address=device, device_address=expected_area + str(position + offset // unit_width),
                array_base_address_raw=base, address_raw=base + offset, width_bits=bits,
                allocation_file=_COMPILED_ADDRESSES)


def _local_array_range(row, code, symbols, declaration, index):
    width = _SYMBOL_BIT_WIDTHS[declaration['data_type']]
    bit = width == 1
    unit_width = 1 if bit else 16
    element_units = width // unit_width
    if index is not None and row.length != element_units:
        if bit:
            return None, dict(declaration, status='requires_single_bit_function')
        return None, dict(declaration, status='register_width_mismatch',
                          register_count=element_units, width_bits=width)
    if not 1 <= row.length <= native.FUNCTION_COUNTS[code]:
        status = 'bit_function_length_out_of_range' if bit else 'register_function_length_out_of_range'
        return None, dict(declaration, status=status)
    available = declaration['array_length'] * element_units
    if row.length > available:
        field = 'available_bits' if bit else 'available_registers'
        return None, dict(declaration, status='array_range_out_of_bounds', **{field: available})
    bits = row.length * unit_width
    if 'member_bit_offset' in declaration:
        # Structure lookup has already verified the compiled root and member layout.
        base = declaration['address_raw']
        declaration = dict(declaration, array_base_address_raw=base, address_raw=base + (index or 0) * width,
                           width_bits=bits)
    else:
        declaration = _global_array_allocation(symbols, declaration, index or 0, bits)
    if declaration['status'] != 'resolved':
        return None, declaration
    if not bit:
        declaration['register_count'] = row.length
    if declaration['device_address']:
        area, start, _ = native.device_operand(declaration['device_address'])
        return dict(area=area, start=start, end=start + row.length - 1,
                    unit='bit' if bit else 'register'), declaration
    start = declaration['address_raw']
    return dict(area='GVT', start=start, end=start + declaration['width_bits'] - 1, unit='bit'), declaration


def _local_operand(row, symbols=None):
    code = native.function_code(row)
    if code not in native.FUNCTION_COUNTS:
        return None, None
    bit = code in native.BIT_FUNCTIONS
    area = 'M' if bit else 'D'
    address = native.device_operand(row.local_start)
    if address is not None and (bit or (address[0] == 'D' and address[2] is None)):
        device, start, bit_offset = address
        if bit and device == 'D':
            if not 1 <= row.length <= native.FUNCTION_COUNTS[code]:
                return None, None
            start = 16 * start + (bit_offset or 0)
        return dict(area=device, start=start, end=start + row.length - 1, unit='bit' if bit else 'register'), None
    operand = _symbol_operand(row.local_start) if symbols is not None else None
    if operand is None:
        return None, None
    name, index = operand
    declaration = _array_symbol(symbols.lookup(name), index)
    if declaration['status'] != 'resolved':
        return None, declaration
    array_length = declaration.get('array_length')
    width = _SYMBOL_BIT_WIDTHS[declaration['data_type']]
    if bit != (width == 1):
        return None, dict(declaration, status='type_mismatch')
    # Indexed REAL retains its existing allocation checks for older projects.
    if array_length is not None and (index is None or declaration['device_address']
                                         or declaration['data_type'] in _COMPILED_ARRAY_TYPES):
        return _local_array_range(row, code, symbols, declaration, index)
    count = 1 if bit else width // 16
    if not bit:
        declaration = dict(declaration, width_bits=width, register_count=count)
    if row.length != count:
        status = 'requires_single_bit_function' if bit else 'register_width_mismatch'
        return None, dict(declaration, status=status)
    unit = 'bit' if bit else 'register'
    if declaration['device_address']:
        if array_length is not None:
            return None, dict(declaration, status='unobserved_array_device_address')
        match = re.fullmatch(area + r'([0-9]{1,9})', declaration['device_address'], re.IGNORECASE | re.ASCII)
        if match is None:
            return None, dict(declaration, status='unsupported_device_address')
        start = int(match[1])
    else:
        start = declaration['address_raw']
        if start == tables.UNALLOCATED_ADDRESS:
            return None, dict(declaration, status='unallocated')
        # The observed GVT allocator reports bit offsets even for word-sized symbols.
        allocation_width = width if array_length is None else array_length * width
        if not _GVT_START <= start <= _EASY522_EXTENDED_GVT_END - allocation_width or (not bit and start % 16):
            return None, dict(declaration, status='unobserved_allocated_address')
        if start + allocation_width > _GVT_END and 'allocation_file' not in declaration:
            if not symbols._easy522():
                return None, dict(declaration, status='unobserved_allocated_address')
            issue = symbols._compiled_allocation_issue(declaration['name'], start, allocation_width)
            if issue is not None:
                return None, dict(declaration, **issue)
            declaration = dict(declaration, allocation_file=_COMPILED_ADDRESSES)
        if index is not None:
            start += index * width
            if 'member_bit_offset' in declaration:
                offset = declaration['member_bit_offset']
                declaration.update(address_raw=start, array_base_bit_offset=offset,
                                   member_bit_offset=offset + index * width)
        area = 'GVT'
        unit = 'bit'
        count = width
    return dict(area=area, start=start, end=start + count - 1, unit=unit), declaration


def _range(row, symbols=None):
    return _local_operand(row, symbols)[0]


def _trigger_binding(condition, symbols):
    device = native.event_device(condition)
    if device is not None:
        return dict(name=condition, kind='device', status='resolved', device_address=device)
    if not native.event_condition_supported(condition):
        return dict(name=condition, status='unsupported_operand')
    if symbols is None:
        declaration = dict(name=condition, status='not_checked')
        if native.array_element_operand(condition) is not None:
            return dict(declaration, kind='array_element')
    else:
        declaration = _control_symbol(condition, symbols)
        if 'kind' in declaration:
            return declaration
    kind = 'structure_member' if native.structure_member_operand(condition) else 'global_symbol'
    return dict(declaration, kind=kind)


def _mapping(row, ordinal, symbols=None):
    condition = row.condition
    polling = dict(mode='cyclic' if row.trigger_mode == 0 else 'triggered', condition=condition)
    if row.trigger_mode == 0 and re.fullmatch(r'[0-9]{0,10}', condition):
        polling['cycle_ms'] = int(condition or '0')
    elif row.trigger_mode == 1:
        polling['trigger_binding'] = _trigger_binding(condition, symbols)
    span, declaration = _local_operand(row, symbols)
    result = dict(row=ordinal, name=row.name, station=row.station, function_code=native.function_code(row),
                  function_selector=row.function_selector, remote_start=row.remote_start, local_start=row.local_start,
                  local_range=span, length=row.length, polling=polling, retries=row.fields[0],
                  native_tail=list(row.fields[1:]), record_offset=row.offset, record_sha256=storage.sha256(row.raw))
    if declaration is not None:
        result['local_symbol'] = declaration
    return result


def _summary(connection, ordinal):
    return dict(connection=ordinal, name=connection.name, ip=connection.ip, port=connection.port,
                timeout_ms=connection.timeout_ms, native_option=len(connection.enable_control.encode('utf-8')),
                native_tail=list(connection.fields), mapping_count=len(connection.mappings))


def _named_enable_control(control):
    return bool(control) and not re.fullmatch(r'M[0-9]{1,9}', control, re.ASCII)


def _control_symbol(control, symbols):
    operand = native.array_element_operand(control)
    if operand is not None:
        root, index = operand
        declaration = _array_symbol(symbols.lookup(root), index)
        if declaration['status'] == 'resolved':
            if declaration['data_type'] == 'BOOL':
                declaration = _global_array_allocation(symbols, declaration, index, 1)
            else:
                declaration['status'] = 'type_mismatch'
        return dict(declaration, kind='array_element', root_name=declaration['name'], name=control)
    declaration = symbols.lookup(control)
    if declaration.get('complex_structure'):
        return dict(declaration, status='unobserved_structure_control')
    if declaration['status'] == 'resolved' and declaration['data_type'] != 'BOOL':
        return dict(declaration, status='type_mismatch')
    return declaration


def _connection_evidence(connection, ordinal, symbols=None):
    result = dict(_summary(connection, ordinal), enable_control=connection.enable_control,
                  connection_sha256=storage.sha256(connection.raw))
    if symbols is not None and _named_enable_control(connection.enable_control):
        result['enable_symbol'] = _control_symbol(connection.enable_control, symbols)
    return result


def _matches(row, local):
    return not local or row.local_start.casefold() in local


def _configuration(connection, ordinal, local=(), symbols=None):
    rows = [_mapping(row, i, symbols) for i, row in enumerate(connection.mappings, 1) if _matches(row, local)]
    return dict(_connection_evidence(connection, ordinal, symbols), mappings=rows)


def read(*, project, connection=None, local=()):
    with _projects(project) as ((hcp,), locked), ExitStack() as handles:
        baseline, connections = _load(hcp, locked)
        symbols = _Symbols(handles, hcp, locked[hcp])
        ids = range(1, len(connections) + 1) if connection is None else (connection,)
        keys = {item.casefold() for item in local}
        views = [_configuration(_select(connections, i, 'requested'), i, keys, symbols) for i in ids]
        if symbols.files:
            baseline['symbol_tables'] = symbols.hashes()
        return dict(status='modbus_tcp_read', read_only=True, **baseline, connections=views)


_REVIEW_COLUMNS = (
    'record_kind', 'config_sha256', 'connection', 'connection_name', 'ip', 'port', 'timeout_ms',
    'enable_control', 'enable_status', 'connection_sha256', 'mapping_count', 'row', 'mapping_name',
    'record_sha256', 'station', 'function_code', 'direction', 'length', 'remote_start', 'remote_end', 'remote_unit',
    'local_start', 'local_area', 'local_first', 'local_last', 'local_unit', 'local_status',
    'local_symbol', 'local_type', 'local_symbol_file', 'local_address_raw', 'array_index',
    'polling_mode', 'polling_condition', 'cycle_ms', 'trigger_status', 'trigger_symbol_file', 'retries',
)
_WRITE_FUNCTIONS = {5, 6, 15, 16}


def _review_mapping(row):
    span = row['local_range'] or {}
    symbol = row.get('local_symbol', {})
    polling = row['polling']
    trigger = polling.get('trigger_binding', {})
    code = row['function_code']
    status = symbol.get('status', 'device' if span else 'unsupported_range')
    return dict(row=row['row'], mapping_name=row['name'], record_sha256=row['record_sha256'], station=row['station'],
                function_code=f'{code:02}', direction='write' if code in _WRITE_FUNCTIONS else 'read', length=row['length'],
                remote_start=row['remote_start'], remote_end=row['remote_start'] + row['length'] - 1,
                remote_unit='bit' if code in native.BIT_FUNCTIONS else 'register', local_start=row['local_start'],
                local_area=span.get('area'), local_first=span.get('start'), local_last=span.get('end'),
                local_unit=span.get('unit'), local_status=status, local_symbol=symbol.get('name'),
                local_type=symbol.get('data_type'), local_symbol_file=symbol.get('file'),
                local_address_raw=symbol.get('address_raw'), array_index=symbol.get('array_index'),
                polling_mode=polling['mode'], polling_condition=polling['condition'], cycle_ms=polling.get('cycle_ms'),
                trigger_status=trigger.get('status'), trigger_symbol_file=trigger.get('file'), retries=row['retries'])


def _review_overlap_groups(entries):
    # Report connected overlap groups instead of emitting a quadratic list of pairs.
    members, last = [], -1
    for first, end, reference in sorted(entries, key=lambda entry: entry[:2]):
        if first > last:
            if len(members) > 1:
                yield members
            members = []
        members.append(dict(reference, first=first, last=end))
        last = max(last, end)
    if len(members) > 1:
        yield members


def _collect_remote_write(writes, endpoint, reference, code, first, length):
    if endpoint[1] and code in _WRITE_FUNCTIONS:
        unit = 'coil' if code in native.BIT_FUNCTIONS else 'holding_register'
        writes[(*endpoint, reference['station'], unit)].append((first, first + length - 1, reference))


def _remote_write_findings(writes):
    for (ip, port, station, unit), entries in writes.items():
        for members in _review_overlap_groups(entries):
            yield dict(code='remote_write_overlap', ip=ip, port=port, station=station, unit=unit, members=members)


def _review_findings(views, min_cycle_ms):
    endpoints, local_ranges, remote_writes = defaultdict(list), defaultdict(list), defaultdict(list)
    findings = []
    for view in views:
        ordinal = view['connection']
        endpoint = (view['ip'], view['port'])
        if view['port']:
            endpoints[endpoint].append(ordinal)
        enable = view.get('enable_symbol')
        if enable is not None and enable['status'] != 'resolved':
            findings.append(dict(code='unresolved_enable', connection=ordinal,
                                 operand=view['enable_control'], status=enable['status']))
        for row in view['mappings']:
            reference = dict(connection=ordinal, row=row['row'], station=row['station'], operand=row['local_start'])
            span = row['local_range']
            if span is None:
                status = row.get('local_symbol', {}).get('status', 'unsupported_range')
                findings.append(dict(reference, code='unresolved_local_range', status=status))
            else:
                first, last = _bit_bounds(span)
                local_ranges[span['area']].append((first, last, reference))
            polling = row['polling']
            trigger = polling.get('trigger_binding')
            if trigger is not None and trigger['status'] != 'resolved':
                findings.append(dict(reference, code='unresolved_trigger',
                                     trigger=polling['condition'], status=trigger['status']))
            if polling['mode'] == 'cyclic' and 'cycle_ms' not in polling:
                findings.append(dict(reference, code='unresolved_polling_period', condition=polling['condition']))
            if view['port'] and min_cycle_ms is not None and 'cycle_ms' in polling and polling['cycle_ms'] < min_cycle_ms:
                findings.append(dict(reference, code='cycle_below_review_limit', cycle_ms=polling['cycle_ms'],
                                     min_cycle_ms=min_cycle_ms))
            _collect_remote_write(remote_writes, endpoint, reference, row['function_code'], row['remote_start'], row['length'])
    for (ip, port), connections in endpoints.items():
        if len(connections) > 1:
            findings.append(dict(code='duplicate_endpoint', ip=ip, port=port, connections=connections))
    for area, entries in local_ranges.items():
        for members in _review_overlap_groups(entries):
            findings.append(dict(code='local_range_overlap', area=area, unit='bit', members=members))
    findings.extend(_remote_write_findings(remote_writes))
    return findings


def _review_csv(views, ordinals, keys, digest):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=_REVIEW_COLUMNS)
    writer.writeheader()
    emitted = 0
    for ordinal in ordinals:
        view = views[ordinal - 1]
        fields = {key: view[key] for key in ('connection', 'ip', 'port', 'timeout_ms', 'enable_control',
                                            'connection_sha256', 'mapping_count')}
        default_enable = 'not_configured' if not view['port'] else 'device' if view['enable_control'] else 'unconditional'
        fields.update(config_sha256=digest, connection_name=view['name'],
                      enable_status=view.get('enable_symbol', {}).get('status', default_enable))
        writer.writerow(_spreadsheet_text(dict(fields, record_kind='connection')))
        for row in view['mappings']:
            if not keys or row['local_start'].casefold() in keys:
                writer.writerow(_spreadsheet_text(dict(fields, record_kind='mapping', **_review_mapping(row))))
                emitted += 1
    return stream.getvalue().encode('utf-8-sig'), emitted


def _spreadsheet_text(fields):
    return {key: "'" + value if isinstance(value, str) and (
            value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(('=', '+', '-', '@'))
        ) else value for key, value in fields.items()}


def review(*, project, output, connection=None, local=(), min_cycle_ms=None):
    if min_cycle_ms is not None and (type(min_cycle_ms) is not int or min_cycle_ms < 1):
        raise BridgeError('min_cycle_ms must be a positive integer.')
    with _projects(project) as ((hcp,), locked), ExitStack() as handles:
        destination = _outside(output, hcp.parent)
        if destination.suffix.lower() != '.csv':
            raise BridgeError('Modbus TCP review output must be an external CSV file.')
        baseline, groups = _load(hcp, locked)
        symbols = _Symbols(handles, hcp, locked[hcp])
        if connection is not None:
            _select(groups, connection, 'requested')
        ordinals = tuple(range(1, len(groups) + 1)) if connection is None else (connection,)
        views = [_configuration(group, i, symbols=symbols) for i, group in enumerate(groups, 1)]
        findings = _review_findings(views, min_cycle_ms)
        artifact, count = _review_csv(views, ordinals, {name.casefold() for name in local}, baseline['config_sha256'])
        if symbols.files:
            baseline['symbol_tables'] = symbols.hashes()
        storage.assert_hash(Path(baseline['config']), baseline['config_sha256'])
        storage.write_new(destination, artifact)
        return dict(status='modbus_tcp_review_exported', read_only=True, **baseline, output=str(destination),
                    output_sha256=storage.sha256(artifact), output_connections=len(ordinals), output_mappings=count,
                    reviewed_connections=len(views), reviewed_mappings=sum(view['mapping_count'] for view in views),
                    min_cycle_ms=min_cycle_ms,
                    finding_counts=dict(Counter(item['code'] for item in findings)), findings=findings)


def _field_changes(before, after, fields):
    return {field: dict(left=before.get(field), right=after.get(field))
            for field in fields if before.get(field) != after.get(field)}


def _mapping_changes(left, right, removed, added):
    left_ordinals, right_ordinals = {}, {}
    for entries, ordinals in ((left, left_ordinals), (right, right_ordinals)):
        for index, row in entries:
            ordinals.setdefault(row.local_start.casefold(), []).append(index)
    additions = {row['local_start'].casefold(): row for row in added}
    changed, ambiguous = [], []
    ambiguous_keys = set()
    for before in removed:
        key = before['local_start'].casefold()
        after = additions.get(key)
        if after is None:
            continue
        if left_ordinals[key] == [before['row']] and right_ordinals[key] == [after['row']]:
            fields = _field_changes(before, after, ('name', 'station', 'function_code', 'remote_start',
                                                    'local_start', 'local_range', 'length', 'retries', 'native_tail'))
            polling = _field_changes(before['polling'], after['polling'], ('mode', 'condition', 'cycle_ms'))
            fields.update({f'polling.{field}': values for field, values in polling.items()})
            if fields:
                changed.append(dict(local=before['local_start'], left_row=before['row'],
                                    right_row=after['row'], fields=fields))
        elif key not in ambiguous_keys:
            ambiguous_keys.add(key)
            ambiguous.append(dict(local=before['local_start'], left_rows=left_ordinals[key],
                                  right_rows=right_ordinals[key]))
    return changed, ambiguous


def _difference(old, old_index, new, new_index, local, left_symbols=None, right_symbols=None):
    left = [(i, row) for i, row in enumerate(old.mappings, 1) if _matches(row, local)]
    right = [(i, row) for i, row in enumerate(new.mappings, 1) if _matches(row, local)]
    subtract_left = Counter(row.raw for _, row in right)
    subtract_right = Counter(row.raw for _, row in left)
    removed, added, left_order, right_order = [], [], [], []
    left_bindings, right_bindings = {}, {}
    for records, counts, result, common_order, symbols, bindings in (
            (left, subtract_left, removed, left_order, left_symbols, left_bindings),
            (right, subtract_right, added, right_order, right_symbols, right_bindings)):
        for index, row in records:
            if counts[row.raw]:
                counts[row.raw] -= 1
                common_order.append(row.raw)
                if symbols is not None:
                    mapping = _mapping(row, index, symbols)
                    if 'local_symbol' in mapping or 'trigger_binding' in mapping['polling']:
                        bindings.setdefault(row.raw, []).append(mapping)
            else:
                result.append(_mapping(row, index, symbols))
    changes, trigger_changes = [], []
    for raw in left_bindings.keys() & right_bindings.keys():
        for before, after in zip(left_bindings[raw], right_bindings[raw]):
            left_symbol, right_symbol = before.get('local_symbol', {}), after.get('local_symbol', {})
            if (left_symbol and right_symbol and (before['local_range'] != after['local_range']
                    or left_symbol['status'] != right_symbol['status']
                    or left_symbol.get('data_type') != right_symbol.get('data_type')
                    or left_symbol.get('array_type') != right_symbol.get('array_type'))):
                changes.append(dict(left=before, right=after))
            if before['polling'].get('trigger_binding') != after['polling'].get('trigger_binding'):
                trigger_changes.append(dict(left=before, right=after))
    left_connection = _connection_evidence(old, old_index, left_symbols)
    right_connection = _connection_evidence(new, new_index, right_symbols)
    parameter_changes = _field_changes(left_connection, right_connection,
                                       ('name', 'ip', 'port', 'timeout_ms', 'enable_control', 'native_tail'))
    mapping_changes, ambiguous = _mapping_changes(left, right, removed, added)
    result = dict(left=left_connection, right=right_connection,
                  parameters_changed=old.raw != new.raw, parameter_changes=parameter_changes,
                  removed=removed, added=added, mapping_changes=mapping_changes,
                  ambiguous_local_operands=ambiguous,
                  row_order_changed=left_order != right_order)
    if changes:
        result['symbol_bindings_changed'] = sorted(changes, key=lambda item: item['left']['row'])
    if trigger_changes:
        result['trigger_bindings_changed'] = sorted(trigger_changes, key=lambda item: item['left']['row'])
    return result


def diff(*, left, right, left_connection=None, right_connection=None, local=()):
    if (left_connection is None) != (right_connection is None):
        raise BridgeError('Supply both connection ordinals to compare an explicitly mapped pair.')
    with _projects(left, right) as ((source, target), locked), ExitStack() as handles:
        left_baseline, left_rows = _load(source, locked)
        right_baseline, right_rows = _load(target, locked)
        left_symbols = _Symbols(handles, source, locked[source])
        right_symbols = _Symbols(handles, target, locked[target])
        keys = {item.casefold() for item in local}
        left_ids, right_ids = range(1, len(left_rows) + 1), range(1, len(right_rows) + 1)
        if left_connection is not None:
            _select(left_rows, left_connection, 'left')
            _select(right_rows, right_connection, 'right')
            left_ids, right_ids = (left_connection,), (right_connection,)
            paired = [(left_connection, right_connection)]
        else:
            left_counts = Counter(row.endpoint for row in left_rows)
            right_counts = Counter(row.endpoint for row in right_rows)
            matched = {row.endpoint: i for i, row in enumerate(right_rows, 1)
                       if left_counts[row.endpoint] == right_counts[row.endpoint] == 1}
            paired = [(i, matched[row.endpoint]) for i, row in enumerate(left_rows, 1) if row.endpoint in matched]
        result = dict(
            status='modbus_tcp_diff', read_only=True, left=left_baseline, right=right_baseline,
            matched=[_difference(left_rows[i - 1], i, right_rows[j - 1], j, keys, left_symbols, right_symbols)
                     for i, j in paired],
            unmatched_left=[_configuration(left_rows[i - 1], i, keys, left_symbols) for i in left_ids
                            if not any(i == a for a, _ in paired)],
            unmatched_right=[_configuration(right_rows[j - 1], j, keys, right_symbols) for j in right_ids
                             if not any(j == b for _, b in paired)],
        )
        for baseline, symbols in ((left_baseline, left_symbols), (right_baseline, right_symbols)):
            if symbols.files:
                baseline['symbol_tables'] = symbols.hashes()
        return result


def _bit_bounds(span):
    start, end = span['start'], span['end']
    return (start * 16, end * 16 + 15) if span['unit'] == 'register' else (start, end)


def _collision(requested, existing, symbols=None):
    span, other = _range(requested, symbols), _range(existing, symbols)
    if other is not None and span['area'] == other['area']:
        start, end = _bit_bounds(span)
        other_start, other_end = _bit_bounds(other)
        if max(start, other_start) <= min(end, other_end):
            return 'same_start_different_mapping' if start == other_start else 'local_range_overlap'
    if existing.local_start.casefold() == requested.local_start.casefold():
        return 'same_start_different_mapping'
    if other is None:
        return 'unqualified_existing_local_range'
    return None


def _source_rows(connection, local):
    keys = [operand.casefold() for operand in local]
    if '' in keys or len(keys) != len(set(keys)):
        raise BridgeError('Select distinct, nonempty source local operands.')
    matches = {key: [] for key in keys}
    for ordinal, row in enumerate(connection.mappings, 1):
        key = row.local_start.casefold()
        if key in matches:
            matches[key].append(ordinal)
    unresolved = [dict(local=operand, rows=matches[key],
                       reason='ambiguous' if matches[key] else 'not_found')
                  for operand, key in zip(local, keys) if len(matches[key]) != 1]
    if unresolved:
        raise FormatRejection('Each --local requires one matching source row. Use --row for ambiguous operands.',
                              code='modbus_tcp_source_selection', context={'operands': unresolved})
    return [matches[key][0] for key in keys]


def _target_overrides(values, rows, option):
    overrides = {}
    for value in values:
        match = re.fullmatch(r'([1-9][0-9]{0,4})=(.+)', value)
        if match is None:
            raise BridgeError('Use {} SOURCE_ROW=OPERAND.'.format(option))
        ordinal, operand = int(match[1]), match[2]
        if ordinal not in rows or ordinal in overrides:
            raise BridgeError('{} requires a distinct selected source row: {}.'.format(option, ordinal))
        device = native.device_operand(operand)
        if option == '--target-trigger':
            if not native.event_condition_supported(operand):
                raise BridgeError('--target-trigger requires a supported device bit, global BOOL, or BOOL structure member.')
        elif device is None and _symbol_operand(operand) is None:
            raise BridgeError('--target-local requires a supported device address or symbol operand.')
        if device is not None:
            operand = operand.upper()
        overrides[ordinal] = operand
    return overrides


def _transform_intent(value):
    fields = {'station', 'station_map', 'remote_offset', 'local_offsets'}
    if not isinstance(value, dict) or not value or value.keys() - fields or {'station', 'station_map'} <= value.keys():
        raise BridgeError('Provide a transform with station or station_map, remote_offset, or local_offsets.')
    if 'station' in value:
        _integer(value['station'], 'station', 0, 255)
    if 'station_map' in value:
        mapping = value['station_map']
        if not isinstance(mapping, dict) or not mapping or any(
                not isinstance(key, str) or not re.fullmatch(r'0|[1-9][0-9]{0,2}', key) or int(key) > 255 for key in mapping):
            raise BridgeError('station_map requires canonical source station keys 0..255.')
        for station in mapping.values():
            _integer(station, 'station_map target', 0, 255)
    if 'remote_offset' in value:
        _integer(value['remote_offset'], 'remote_offset', -65535, 65535)
    if 'local_offsets' in value:
        offsets = value['local_offsets']
        if not isinstance(offsets, dict) or not offsets or offsets.keys() - {'D', 'M'}:
            raise BridgeError('local_offsets requires an object keyed by D or M.')
        for area, offset in offsets.items():
            _integer(offset, area + ' local offset', -999999999, 999999999)
    return value


def _transformed_row(row, transform, local_override):
    station = transform.get('station', transform.get('station_map', {}).get(str(row.station), row.station))
    remote = row.remote_start + transform.get('remote_offset', 0)
    local = row.local_start
    local_invalid = False
    address = native.device_operand(local)
    if address is not None and not local_override:
        area, start, bit_offset = address
        offset = transform.get('local_offsets', {}).get(area)
        if offset:
            start += offset
            d_bits = area == 'D' and native.function_code(row) in native.BIT_FUNCTIONS
            last = start + (((bit_offset or 0) + row.length - 1) // 16 if d_bits else row.length - 1)
            local_invalid = not 0 <= start <= last <= 999999999
            local = area + str(start)
            if bit_offset is not None:
                local += '.' + str(bit_offset)
    requested = replace(row, station=station, remote_start=remote, local_start=local_override or local)
    if not 0 <= remote <= 65536 - row.length:
        return requested, 'transformed_remote_range_out_of_bounds'
    return requested, 'transformed_local_range_out_of_bounds' if local_invalid else None


def _preflight(source, target, source_connection, rows, target_connection, source_symbols=None, target_symbols=None,
               local=(), target_locals=(), target_triggers=(), transform=None, include_direction=False):
    selected = _select(source, source_connection, 'source')
    if bool(rows) == bool(local):
        raise BridgeError('Select source mappings with either row ordinals or exact local operands.')
    if local:
        rows = _source_rows(selected, local)
    if not rows or len(rows) != len(set(rows)) or any(
            type(row) is not int or not 1 <= row <= len(selected.mappings) for row in rows):
        raise BridgeError('Select unique, existing source mapping row ordinals.')
    addresses = _target_overrides(target_locals, rows, '--target-local')
    triggers = _target_overrides(target_triggers, rows, '--target-trigger')
    if transform is not None:
        _transform_intent(transform)
    candidates = [i for i, node in enumerate(target, 1) if node.endpoint == selected.endpoint]
    if target_connection is None and len(candidates) == 1:
        target_connection = candidates[0]
    reason = None
    if target_connection is None:
        reason = 'ambiguous_target_connection' if candidates else 'no_matching_target_connection'
    elif type(target_connection) is not int or not 1 <= target_connection <= len(target):
        reason = 'target_connection_missing'
    elif target[target_connection - 1].port == 0:
        reason = 'target_connection_not_configured'

    occupied = [(i, j, row) for i, group in enumerate(target, 1)
                for j, row in enumerate(group.mappings, 1)]
    additions, report, transformed_records = [], [], set()
    for ordinal in rows:
        original = selected.mappings[ordinal - 1]
        address, trigger = addresses.get(ordinal), triggers.get(ordinal)
        requested = replace(original, local_start=address or original.local_start, condition=trigger or original.condition)
        transform_error = None
        if transform is not None:
            requested, transform_error = _transformed_row(original, transform, address)
            if trigger:
                requested = replace(requested, condition=trigger)
        result = _mapping(original, ordinal, source_symbols)
        source_span = result['local_range']
        target_span, declaration = _local_operand(requested, target_symbols)
        source_declaration = result.get('local_symbol')
        source_trigger = result['polling'].get('trigger_binding')
        target_trigger = None
        if source_trigger is not None or trigger:
            target_trigger = _trigger_binding(requested.condition, target_symbols)
            result['target_trigger_binding'] = target_trigger
        if trigger:
            result['target_trigger'] = requested.condition
        if include_direction or transform is not None:
            result['direction'] = 'write' if result['function_code'] in _WRITE_FUNCTIONS else 'read'
        if transform is not None:
            result.update(target_station=requested.station, target_remote_start=requested.remote_start,
                          target_remote_end=requested.remote_start + requested.length - 1)
        if address or transform is not None:
            result.update(target_local_start=requested.local_start, target_local_range=target_span)
        if declaration is not None:
            result.update(target_local_symbol=declaration, target_local_range=target_span)
        symbolic_pair = source_declaration is not None and declaration is not None
        device_operands = all(binding is None or ('root_device_address' in binding and 'array_type' in binding)
                              for binding in (source_declaration, declaration))
        same_device_area = (device_operands and source_span is not None and target_span is not None
                            and source_span['area'] == target_span['area'])
        if transform_error:
            result.update(disposition='conflict', reason=transform_error)
        elif (address or requested.local_start != original.local_start) and not (symbolic_pair or same_device_area):
            result.update(disposition='conflict', reason='unsupported_target_local_remap')
        elif trigger and source_trigger is None:
            result.update(disposition='conflict', reason='requires_event_trigger')
        elif reason or source_span is None or target_span is None or not native.importable(requested):
            result.update(disposition='conflict', reason=reason or 'unsupported_mapping_profile')
        elif symbolic_pair and source_declaration['data_type'] != declaration['data_type']:
            result.update(disposition='conflict', reason='target_symbol_type_mismatch')
        elif source_trigger is not None and source_trigger['status'] != 'resolved':
            result.update(disposition='conflict', reason='source_trigger_unresolved')
        elif target_trigger is not None and target_trigger['status'] != 'resolved':
            result.update(disposition='conflict', reason='target_trigger_unresolved')
        else:
            if address or trigger or requested != original:
                requested = replace(requested, raw=native.encode_mapping(requested))
            if address or trigger or transform is not None:
                result['target_record_sha256'] = storage.sha256(requested.raw)
            if transform is not None:
                if requested.raw in transformed_records:
                    report.append(dict(result, disposition='conflict', reason='transformed_rows_collide'))
                    continue
                transformed_records.add(requested.raw)
            exact, collisions = [], []
            for connection, row_number, existing in occupied:
                record = dict(connection=connection, row=row_number, local_start=existing.local_start)
                if connection == target_connection and existing.raw == requested.raw:
                    exact.append(record)
                    continue
                why = _collision(requested, existing, target_symbols)
                if why:
                    collisions.append(dict(record, reason=why))
            if collisions:
                result.update(disposition='conflict', conflicts=collisions)
            elif exact:
                result.update(disposition='already_present', matches=exact)
            else:
                additions.append(requested)
                row_number = len(target[target_connection - 1].mappings) + len(additions)
                result.update(disposition='add', target_row=row_number)
                occupied.append((target_connection, row_number, requested))
        report.append(result)
    details = dict(target_connection=target_connection, connection_candidates=candidates,
                   available_target_connections=[_summary(node, i) for i, node in enumerate(target, 1)],
                   records=report, counts=dict(Counter(row['disposition'] for row in report)))
    return details, additions


def _stage_rows(connections, number, rows):
    if rows:
        connection = connections[number - 1]
        connections[number - 1] = replace(connection, mappings=connection.mappings + tuple(rows))


def _batch_selections(selections):
    if not isinstance(selections, list) or not selections:
        raise BridgeError('Provide a nonempty list of Modbus TCP import selections.')
    pairs = set()
    connections = {'source_connection', 'target_connection'}
    hashes = {'expect_source_connection_sha256', 'expect_target_connection_sha256'}
    lists = {'rows': int, 'local': str, 'target_locals': str, 'target_triggers': str}
    allowed = connections | hashes | lists.keys() | {'transform'}
    for ordinal, value in enumerate(selections, 1):
        if not isinstance(value, dict) or not connections <= value.keys() or value.keys() - allowed:
            raise BridgeError('Selection {} requires explicit source/target connections and supported selection fields.'.format(ordinal))
        pair = value['source_connection'], value['target_connection']
        if any(type(number) is not int or number < 1 for number in pair) or pair in pairs:
            raise BridgeError('Selection {} requires a distinct pair of positive connection ordinals.'.format(ordinal))
        pairs.add(pair)
        for field, kind in lists.items():
            if field in value and (not isinstance(value[field], list) or any(type(item) is not kind for item in value[field])):
                raise BridgeError('Selection {} requires a list of {} values for {}.'.format(ordinal, kind.__name__, field))
        if bool(value.get('rows')) == bool(value.get('local')):
            raise BridgeError('Selection {} requires either rows or local operands.'.format(ordinal))
        for field in value.keys() & hashes:
            if not isinstance(value[field], str) or not re.fullmatch(r'[0-9a-f]{64}', value[field]):
                raise BridgeError('Selection {} requires a lowercase SHA-256 for {}.'.format(ordinal, field))
        if 'transform' in value:
            _transform_intent(value['transform'])
    return selections


def _batch_connection(connection, number, expected, side, ordinal):
    if connection is None:
        return None
    identity = _connection_evidence(connection, number)
    if expected is not None and identity['connection_sha256'] != expected:
        raise FormatRejection('Selection {} {} connection properties changed.'.format(ordinal, side),
                              code='modbus_tcp_batch_connection_changed',
                              context=dict(selection=ordinal, side=side, connection=number,
                                           expected_sha256=expected, connection_sha256=identity['connection_sha256']))
    return identity


def _batch_preflight(source, target, selections, source_symbols=None, target_symbols=None, *, include_direction=False):
    staged = list(target)
    counts, groups = Counter(), []
    for ordinal, selection in enumerate(_batch_selections(selections), 1):
        first, last = selection['source_connection'], selection['target_connection']
        source_node = _select(source, first, 'source for selection {}'.format(ordinal))
        target_node = target[last - 1] if last <= len(target) else None
        source_identity = _batch_connection(source_node, first, selection.get('expect_source_connection_sha256'),
                                            'source', ordinal)
        target_identity = _batch_connection(target_node, last, selection.get('expect_target_connection_sha256'),
                                            'target', ordinal)
        details, added = _preflight(source, staged, first, selection.get('rows', ()), last,
                                    source_symbols=source_symbols, target_symbols=target_symbols,
                                    local=selection.get('local', ()), target_locals=selection.get('target_locals', ()),
                                    target_triggers=selection.get('target_triggers', ()), transform=selection.get('transform'),
                                    include_direction=include_direction)
        counts.update(details['counts'])
        report = dict(selection=ordinal, source_connection=source_identity, target_connection=target_identity,
                      requested_target_connection=last, records=details['records'], counts=details['counts'])
        if 'transform' in selection:
            report['transform'] = selection['transform']
        groups.append(report)
        _stage_rows(staged, last, added)
    return dict(selections=groups, counts=dict(counts),
                available_target_connections=[_summary(node, i) for i, node in enumerate(target, 1)]), staged


def _new_connection_import(source, target, request, source_symbols, target_symbols):
    fields = request['new_connection']
    if not isinstance(fields, dict) or not {'name', 'ip'} <= fields.keys():
        raise BridgeError('New import connection requires an explicit name and IP.')
    arguments = {key: value for key, value in request.items() if key not in ('new_connection', 'target_connection')}
    prepared, records, _ = _changed_connections(target, [{'add': fields}], target_symbols)
    change, = records
    number = change['after']['connection']
    staged = list(prepared)
    if change['disposition'] == 'conflict':
        conflicts = change['conflicts']
        existing_numbers = {item['connection'] for item in conflicts}
        if len(existing_numbers) == 1 and {item['reason'] for item in conflicts} == {
            'connection_name_exists', 'connection_endpoint_exists'
        }:
            existing_number = next(iter(existing_numbers))
            existing = target[existing_number - 1]
            intended = replace(staged[number - 1], fields=(existing_number - 1, 0))
            if existing.raw == native.encode_connection(intended):
                number, staged = existing_number, list(target)
    details, additions = _preflight(source, staged, target_connection=number,
                                    source_symbols=source_symbols, target_symbols=target_symbols, **arguments)
    if change['disposition'] == 'add':
        _stage_rows(staged, number, additions)
    elif len(staged) == len(target):
        # Only the identical complete target qualifies as a repeat. A partial
        # match does not authorize adding rows to a pre-existing connection.
        existing = staged[number - 1]
        if (len(existing.mappings) == len(details['records'])
                and all(row['disposition'] == 'already_present' and len(row['matches']) == 1
                        for row in details['records'])
                and len({row['matches'][0]['row'] for row in details['records']}) == len(existing.mappings)):
            identity = _connection_evidence(existing, number, target_symbols)
            change = dict(before=identity, after=identity, disposition='already_present')
        else:
            change['reason'] = 'existing_target_mappings_differ'
    if change['disposition'] == 'add':
        change['after']['mapping_count'] = len(staged[number - 1].mappings)
    details.update(connection_change=change,
                   available_target_connections=[_summary(node, i) for i, node in enumerate(target, 1)])
    return details, staged


def _connection_contents(connections):
    return [(group.raw, tuple(row.raw for row in group.mappings)) for group in connections]


def _transformed_write_findings(staged, selections):
    selected = set()
    for connection, records in selections:
        for row in records:
            if row['disposition'] == 'add':
                selected.add((connection, row['target_row']))
            elif row['disposition'] == 'already_present':
                selected.update((match['connection'], match['row']) for match in row['matches'])
    writes = defaultdict(list)
    for ordinal, connection in enumerate(staged, 1):
        for index, row in enumerate(connection.mappings, 1):
            reference = dict(connection=ordinal, row=index, station=row.station, operand=row.local_start)
            _collect_remote_write(writes, (connection.ip, connection.port), reference,
                                  native.function_code(row), row.remote_start, row.length)
    return [issue for issue in _remote_write_findings(writes)
            if any((row['connection'], row['row']) in selected for row in issue['members'])]


def _build(source_hcp, source, target_hcp, target, locked, request, source_symbols=None, target_symbols=None):
    source_base, source_rows = _load(source_hcp, locked, source)
    target_base, target_rows = _load(target_hcp, locked, target)
    if 'selections' in request:
        details, staged = _batch_preflight(source_rows, target_rows, request['selections'], source_symbols, target_symbols,
                                           include_direction=request.get('include_direction', False))
    elif 'new_connection' in request:
        details, staged = _new_connection_import(source_rows, target_rows, request, source_symbols, target_symbols)
    else:
        details, additions = _preflight(source_rows, target_rows, source_symbols=source_symbols,
                                        target_symbols=target_symbols, **request)
        staged = list(target_rows)
        _stage_rows(staged, details['target_connection'], additions)
    connection_change = details.get('connection_change', {})
    blocked = bool(details['counts'].get('conflict')) or connection_change.get('disposition') == 'conflict'
    candidate = None if blocked else native.serialize(staged)
    transformed = [(item['requested_target_connection'], item['records'])
                   for item in details.get('selections', ()) if 'transform' in item]
    if 'transform' in request:
        transformed.append((details['target_connection'], details['records']))
    if transformed and candidate is not None:
        details['remote_write_overlaps'] = _transformed_write_findings(staged, transformed)
    if candidate is not None:
        observed = native.parse(candidate)
        if _connection_contents(staged) != _connection_contents(observed):
            raise BridgeError('Rebuilt Modbus TCP configuration differs from the complete planned output.')
        if connection_change.get('disposition') == 'add':
            index = details['target_connection'] - 1
            if _connection_contents((*observed[:index], *observed[index + 1:])) != _connection_contents(target_rows):
                raise BridgeError('Rebuilt Modbus TCP configuration changed an existing connection or mapping.')
        elif [node.raw for node in observed] != [node.raw for node in target_rows]:
            raise BridgeError('Rebuilt Modbus TCP connection records differ from the original.')
    for baseline, symbols in ((source_base, source_symbols), (target_base, target_symbols)):
        if symbols is not None and symbols.files:
            baseline['symbol_tables'] = symbols.hashes()
    result = _seal(dict(schema=1, kind='modbus_tcp_import', status='blocked' if blocked else 'modbus_tcp_import_ready',
                        source=source_base, target=target_base, request=request,
                        candidate_sha256=None if candidate is None else storage.sha256(candidate), **details))
    return result, candidate


def plan(*, source, target, source_connection, rows=None, target_connection=None, local=None, target_locals=None,
         target_triggers=None, new_connection=None, transform=None, output=None):
    request = dict(source_connection=source_connection, target_connection=target_connection, rows=list(rows or ()))
    if local is not None:
        request['local'] = list(local)
    if target_locals:
        request['target_locals'] = list(target_locals)
    if target_triggers:
        request['target_triggers'] = list(target_triggers)
    if transform is not None:
        _no_links(transform)
        request['transform'] = _transform_intent(storage.read_json(transform))
    if new_connection is not None:
        if target_connection is not None:
            raise BridgeError('Choose either an existing target connection or a new connection.')
        _no_links(new_connection)
        request['new_connection'] = storage.read_json(new_connection)
    return _import_plan(source, target, request, output)


def batch_plan(*, source, target, selections, output=None):
    _no_links(selections)
    document = storage.read_json(selections)
    if (not isinstance(document, dict) or document.keys() != {'schema', 'selections'}
            or type(document['schema']) is not int or document['schema'] != 1):
        raise BridgeError('Expected a schema 1 Modbus TCP batch selections file.')
    return _import_plan(source, target, dict(selections=document['selections']), output)


def _import_plan(source, target, request, output):
    request = dict(request, include_direction=True)
    with _projects(source, target) as ((source_hcp, target_hcp), locked), ExitStack() as handles:
        result, _ = _build(source_hcp, None, target_hcp, None, locked, request,
                           _Symbols(handles, source_hcp, locked[source_hcp]),
                           _Symbols(handles, target_hcp, locked[target_hcp]))
        if output is not None:
            destination = _outside(_outside(output, source_hcp.parent), target_hcp.parent)
            storage.write_json_new(destination, result)
            result = dict(result, plan=str(destination), plan_sha256=storage.sha256(destination.read_bytes()))
        return result


def _read_plan(plan_file, expect_plan_sha256, kind, status):
    _no_links(plan_file)
    document = storage.read_json(plan_file)
    storage.assert_hash(plan_file, expect_plan_sha256)
    _verify(document)
    if (document.get('schema'), document.get('kind'), document.get('status')) != (1, kind, status):
        raise BridgeError('Expected an approved, conflict-free Modbus TCP plan.')
    return document


def _commit(hcp, locked, target_path, old, candidate, backup_root, reason, status, *,
            guard=None, symbols=None, **evidence):
    if storage.sha256(candidate) == old:
        storage.assert_hash(target_path, old)
        return dict(status='unchanged', target=str(target_path), sha256=old, backup=None,
                    non_target_unchanged=True, **evidence)
    hcp_data = {hcp.name: locked[hcp]}
    if symbols is not None:
        hcp_data.update(symbols.files)
    before = _snapshot(hcp, hcp_data)
    if before.get(native.FILE_NAME) != old:
        raise ConflictError('Target configuration changed during project snapshot.')
    replacement = storage.replace_verified(target_path, old, candidate, backup_root, reason,
                                           validate_context=guard, allow_modbus_tcp=True)
    result = dict(replacement, status=status, phase='disk_readback', **evidence)
    try:
        after_digest = storage.sha256(candidate)
        connections = native.parse(storage.assert_hash(target_path, after_digest))
        after = _snapshot(hcp, hcp_data)
        before[native.FILE_NAME] = after_digest
        if before != after:
            result['changed_files'] = sorted(name for name in before.keys() | after.keys()
                                             if before.get(name) != after.get(name))
            raise ConflictError('Target project differs outside the planned configuration replacement.')
    except (BridgeError, OSError) as exc:
        return dict(result, status='partial', error=str(exc))
    active = symbols if symbols is not None and symbols.definitions is not None else None
    return dict(result, disk_readback_verified=True, non_target_unchanged=True,
                connections=[_configuration(node, index, symbols=active) for index, node in enumerate(connections, 1)])


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Modbus TCP import requires --experimental and both projects closed.')
    document = _read_plan(plan_file, expect_plan_sha256, 'modbus_tcp_import', 'modbus_tcp_import_ready')
    with _projects(Path(document['source']['project']), Path(document['target']['project'])) as (
            (source_hcp, target_hcp), locked), ExitStack() as handles:
        backup_root = _outside(_outside(backup_root, source_hcp.parent), target_hcp.parent)
        source_path = _member(source_hcp.parent, native.FILE_NAME)
        target_path = _member(target_hcp.parent, native.FILE_NAME)
        with exclusive_project_file(source_path) as source_handle:
            source_raw = read_locked(source_handle)
            target_raw = inventory.bounded_read(target_path)
            if (storage.sha256(source_raw) != document['source']['config_sha256']
                    or storage.sha256(target_raw) != document['target']['config_sha256']):
                raise ConflictError('Source or target Modbus TCP configuration changed. Run preflight again.')
            source_symbols = _Symbols(handles, source_hcp, locked[source_hcp])
            target_symbols = _Symbols(handles, target_hcp, locked[target_hcp])
            rebuilt, candidate = _build(source_hcp, source_raw, target_hcp, target_raw, locked, document['request'],
                                        source_symbols, target_symbols)
            if rebuilt != document:
                raise ConflictError('Source or target Modbus TCP baseline or import decision changed. Run preflight again.')

            def guard():
                if read_locked(source_handle) != source_raw:
                    raise ConflictError('Source configuration changed during Modbus TCP import.')
                storage.assert_hash(plan_file, expect_plan_sha256)

            if 'selections' in document:
                evidence = dict(selections=document['selections'], counts=document['counts'])
            else:
                evidence = dict(records=document['records'], target_connection=document['target_connection'])
                if 'connection_change' in document:
                    evidence['connection_change'] = document['connection_change']
            if 'remote_write_overlaps' in document:
                evidence['remote_write_overlaps'] = document['remote_write_overlaps']
            return _commit(target_hcp, locked, target_path, document['target']['config_sha256'],
                           candidate, backup_root, 'modbus_tcp_import', 'modbus_tcp_import_applied',
                           guard=guard, symbols=target_symbols, **evidence)


def _integer(value, field, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise BridgeError('{} requires an integer in {}..{}.'.format(field, minimum, maximum))
    return value


def _edit_row(row, fields, symbols=None):
    integers = {'station': (0, 255), 'remote_start': (0, 65535), 'length': (1, max(native.FUNCTION_COUNTS.values()))}
    allowed = integers.keys() | {'name', 'local_start', 'retries', 'function_code', 'cycle_ms', 'trigger'}
    if not isinstance(fields, dict) or not fields or fields.keys() - allowed:
        raise BridgeError('Select one or more supported Modbus TCP mapping fields.')
    if 'cycle_ms' in fields and 'trigger' in fields:
        raise BridgeError('Choose either cycle_ms or trigger for the mapping.')
    values = {}
    for key in fields.keys() & integers.keys():
        values[key] = _integer(fields[key], key, *integers[key])
    for key in fields.keys() & {'name', 'local_start'}:
        if not isinstance(fields[key], str):
            raise BridgeError('{} requires text.'.format(key))
        if key == 'name' and len(fields[key]) > 6:
            raise BridgeError('Modbus TCP mapping name exceeds six characters.')
        values[key] = fields[key]
    if 'function_code' in fields:
        code = _integer(fields['function_code'], 'function_code', 1, 16)
        if code not in native.FUNCTION_COUNTS:
            raise BridgeError('Choose a supported Modbus function code (1, 2, 3, 4, 5, 6, 15 or 16).')
        values['function_selector'] = next(selector for selector, wire in native.FUNCTION_CODES.items() if wire == code)
    if 'retries' in fields:
        values['fields'] = (_integer(fields['retries'], 'retries', 0, 15), *row.fields[1:])
    if 'cycle_ms' in fields:
        values.update(trigger_mode=0, condition=str(_integer(fields['cycle_ms'], 'cycle_ms', 0, 9999999999)))
    if 'trigger' in fields:
        if not isinstance(fields['trigger'], str):
            raise BridgeError('trigger requires a supported device bit or registered BOOL operand.')
        binding = _trigger_binding(fields['trigger'], symbols)
        if binding['status'] != 'resolved':
            raise FormatRejection('Modbus TCP trigger requires a supported device bit or registered BOOL operand.',
                                  code='modbus_tcp_trigger_unresolved', context={'trigger_binding': binding})
        values.update(trigger_mode=1, condition=fields['trigger'])
    after = replace(row, **values)
    span, declaration = _local_operand(after, symbols)
    if span is None and declaration is not None:
        raise BridgeError('Modbus TCP local symbol {}: {}.'.format(after.local_start, declaration['status']))
    if span is None or not native.importable(after) or after.remote_start + after.length > 65536:
        raise BridgeError('Mapping requires a supported local range and a length valid for its function.')
    return replace(after, raw=native.encode_mapping(after))


def _edited_connections(connections, connection, changes, symbols=None):
    selected = _select(connections, connection, 'target')
    if selected.port == 0:
        raise BridgeError('Select a configured Modbus TCP connection.')
    if not isinstance(changes, list) or not changes:
        raise BridgeError('Provide mapping changes for the selected connection.')
    rows = list(selected.mappings)
    selections, omit, positions = set(), set(), {}
    insertions = [[] for _ in range(len(rows) + 1)]
    records, ensure_additions = [], set()

    def destination(ordinal, field):
        if ordinal is None:
            return len(rows)
        return _integer(ordinal, field, 1, len(rows)) - 1

    for change in changes:
        if not isinstance(change, dict):
            raise BridgeError('Each mapping change requires an object.')
        if 'add' in change:
            if (change.keys() - {'add', 'before_row', 'if_exists'} or not isinstance(change['add'], dict)
                    or not {'local_start', 'remote_start'} <= change['add'].keys()):
                raise BridgeError('An add requires local_start and remote_start, with optional before_row.')
            # Defaults read from AutoShop's newly added, unedited mapping.
            typical = native.Mapping(0, b'', 'slave', 255, 0, 0, '1000', 0, 1, 'D200', (1, 1, 255, 0))
            row = _edit_row(typical, change['add'], symbols)
            record = dict(before=None, after=None, disposition='add')
            if 'if_exists' in change:
                if change['if_exists'] != 'skip' or 'before_row' in change:
                    raise BridgeError('if_exists: skip is supported on append additions without before_row.')
                ensure_additions.add(id(record))
            insertions[destination(change.get('before_row'), 'before_row')].append((row, record))
            records.append(record)
            continue
        identity = {'row', 'expect_record_sha256'}
        operations = change.keys() - identity
        if not identity <= change.keys() or operations not in (
                {'set'}, {'delete'}, {'move_before'}, {'set', 'move_before'}):
            raise BridgeError('Select a row and its digest, then set, delete or move_before.')
        ordinal = _integer(change['row'], 'row', 1, len(rows))
        previous = selected.mappings[ordinal - 1]
        if ordinal in selections:
            raise BridgeError('A mapping row may be selected only once.')
        selections.add(ordinal)
        if change['expect_record_sha256'] != storage.sha256(previous.raw):
            raise ConflictError('Original digest differs for Modbus TCP row {}.'.format(ordinal))
        record = dict(before=_mapping(previous, ordinal, symbols), after=None)
        records.append(record)
        if 'delete' in change:
            if change['delete'] is not True:
                raise BridgeError('A mapping deletion requires delete: true.')
            omit.add(ordinal)
            record['disposition'] = 'delete'
            continue
        row = previous
        if 'set' in change:
            if _range(previous, symbols) is None or not native.importable(previous):
                raise BridgeError('Unsupported original mapping profile at row {}.'.format(ordinal))
            row = _edit_row(previous, change['set'], symbols)
        changed = previous.raw != row.raw
        if 'move_before' in change:
            omit.add(ordinal)
            record['disposition'] = 'set_and_move' if changed else 'move'
            insertions[destination(change['move_before'], 'move_before')].append((row, record))
        else:
            record['disposition'] = 'set' if changed else 'unchanged'
            rows[ordinal - 1] = row
            positions[ordinal] = record

    sequence = []
    for index, row in enumerate(rows, 1):
        sequence.extend(insertions[index - 1])
        if index not in omit:
            sequence.append((row, positions.get(index)))
    sequence.extend(insertions[-1])
    if ensure_additions:
        retained = Counter(row.raw for row, evidence in sequence if evidence is None or evidence['disposition'] != 'add')
        kept, skipped = [], []
        for row, evidence in sequence:
            if id(evidence) in ensure_additions and retained[row.raw] == 1:
                skipped.append((row, evidence))
            else:
                kept.append((row, evidence))
        ordinals = {row.raw: i for i, (row, evidence) in enumerate(kept, 1)
                    if evidence is None or evidence['disposition'] != 'add'}
        for row, evidence in skipped:
            evidence.update(disposition='already_present', after=_mapping(row, ordinals[row.raw], symbols))
        sequence = kept
    workload = list(connections)
    workload[connection - 1] = replace(selected, mappings=tuple(row for row, _ in sequence))
    for ordinal, (requested, evidence) in enumerate(sequence, 1):
        if evidence is None:
            continue
        evidence['after'] = dict(_mapping(requested, ordinal, symbols), record_offset=None)
        if evidence['disposition'] not in {'add', 'set', 'set_and_move'}:
            continue
        conflicts = []
        for i, group in enumerate(workload, 1):
            for j, existing in enumerate(group.mappings, 1):
                if (i, j) == (connection, ordinal):
                    continue
                reason = _collision(requested, existing, symbols)
                if reason:
                    conflicts.append(dict(connection=i, row=j, local_start=existing.local_start, reason=reason))
        if conflicts:
            evidence.update(disposition='conflict', conflicts=conflicts)
    return tuple(workload), records


def _edit_plan(hcp, locked, request, symbols=None):
    baseline, connections = _load(hcp, locked)
    after, records = _edited_connections(connections, request['connection'], request['changes'], symbols)
    counts = dict(Counter(item['disposition'] for item in records))
    candidate = None if counts.get('conflict') else native.serialize(after)
    if candidate is not None:
        roundtrip = native.parse(candidate)
        if ([(group.raw, tuple(row.raw for row in group.mappings)) for group in after]
                != [(group.raw, tuple(row.raw for row in group.mappings)) for group in roundtrip]):
            raise BridgeError('Modbus TCP edited configuration failed complete record readback.')
        for record in records:
            if record['after'] is not None:
                ordinal = record['after']['row']
                record['after'] = _mapping(roundtrip[request['connection'] - 1].mappings[ordinal - 1], ordinal, symbols)
    if symbols is not None and symbols.files:
        baseline['symbol_tables'] = symbols.hashes()
    if request.get('include_direction'):
        for record in records:
            for field in ('before', 'after'):
                mapping = record[field]
                if mapping is not None:
                    mapping['direction'] = 'write' if mapping['function_code'] in _WRITE_FUNCTIONS else 'read'
    document = _seal(dict(schema=1, kind='modbus_tcp_edit',
                          status='blocked' if candidate is None else 'modbus_tcp_edit_ready',
                          target=baseline, request=request, records=records, counts=counts,
                          candidate_sha256=None if candidate is None else storage.sha256(candidate)))
    return document, candidate


def _changes(changes):
    _no_links(changes)
    document = storage.read_json(changes)
    if document.keys() != {'schema', 'changes'} or document['schema'] != 1:
        raise BridgeError('Expected a schema 1 Modbus TCP changes file.')
    return document['changes']


def _write_plan(result, output, hcp):
    if output is not None:
        destination = _outside(output, hcp.parent)
        storage.write_json_new(destination, result)
        result = dict(result, plan=str(destination), plan_sha256=storage.sha256(destination.read_bytes()))
    return result


def edit_plan(*, project, connection, changes, output=None):
    changes = _changes(changes)
    with _projects(project) as ((hcp,), locked), ExitStack() as handles:
        symbols = _Symbols(handles, hcp, locked[hcp])
        result, _ = _edit_plan(hcp, locked, dict(connection=connection, changes=changes, include_direction=True), symbols)
        return _write_plan(result, output, hcp)


def edit_apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Modbus TCP editing requires --experimental and a closed project.')
    document = _read_plan(plan_file, expect_plan_sha256, 'modbus_tcp_edit', 'modbus_tcp_edit_ready')
    with _projects(Path(document['target']['project'])) as ((hcp,), locked), ExitStack() as handles:
        backup_root = _outside(backup_root, hcp.parent)
        symbols = _Symbols(handles, hcp, locked[hcp])
        rebuilt, candidate = _edit_plan(hcp, locked, document['request'], symbols)
        if rebuilt != document:
            raise ConflictError('Modbus TCP edit baseline changed. Run preflight again.')
        path = _member(hcp.parent, native.FILE_NAME)
        return _commit(hcp, locked, path, document['target']['config_sha256'], candidate, backup_root,
                       'modbus_tcp_edit', 'modbus_tcp_edit_applied', records=document['records'],
                       target_connection=document['request']['connection'], symbols=symbols,
                       guard=lambda: storage.assert_hash(plan_file, expect_plan_sha256))


def _connection_properties(connection, fields, symbols=None):
    allowed = {'name', 'ip', 'port', 'timeout_ms', 'enable_control'}
    if not isinstance(fields, dict) or not fields or fields.keys() - allowed:
        raise BridgeError('Provide name, ip, port, timeout_ms or enable_control.')
    after = replace(connection, **fields)
    if 'name' in fields and (not isinstance(after.name, str) or not after.name.strip()
                             or after.name != after.name.strip()):
        raise BridgeError('Connection name must be non-empty text without surrounding spaces.')
    if 'ip' in fields:
        try:
            if not isinstance(after.ip, str) or int(IPv4Address(after.ip)) == 0:
                raise ValueError('Invalid host address')
        except ValueError as exc:
            raise BridgeError('Connection ip must be a nonzero IPv4 address.') from exc
    if 'port' in fields:
        _integer(after.port, 'port', 1, 65535)
    if 'timeout_ms' in fields:
        _integer(after.timeout_ms, 'timeout_ms', 100, 10000)
    if 'enable_control' in fields:
        signal = after.enable_control
        if not isinstance(signal, str) or signal and not native.named_control_operand(signal):
            raise BridgeError('Enable control requires an M-bit address, registered BOOL operand, or empty string.')
        if _named_enable_control(signal):
            status = 'undeclared' if symbols is None else _control_symbol(signal, symbols)['status']
            if status != 'resolved':
                raise BridgeError('Modbus TCP enable symbol {}: {}.'.format(signal, status))
    return replace(after, raw=native.encode_connection(after))


def _connection_insert_position(connections):
    # AutoShop stores configured links in ID order, before its optional hidden
    # port-zero record. Allocate only in the observed contiguous-ID profile.
    slots = [ordinal for ordinal, connection in enumerate(connections) if not connection.port]
    size = len(connections)
    if slots and (slots != [size - 1] or connections[-1].fields != (0xffffffff, 0)
                  or connections[-1].name or connections[-1].enable_control or connections[-1].ip != '0.0.0.0'):
        raise BridgeError('Unsupported Modbus TCP placeholder position or fields for connection add or delete.')
    count = size - len(slots)
    if [connection.fields[0] for connection in connections[:count]] != list(range(count)):
        raise BridgeError('Unsupported existing Modbus TCP connection ID sequence for add or delete.')
    return count


def _changed_connections(connections, changes, symbols=None):
    if not isinstance(changes, list) or not changes:
        raise BridgeError('Provide changes for one or more Modbus TCP connections.')
    edited = list(connections)
    selected, removed, additions, records = {}, set(), [], []
    changed_controls = set()
    for change in changes:
        if not isinstance(change, dict):
            raise BridgeError('Each Modbus TCP connection change requires an object.')
        if set(change) == {'add'}:
            values = change['add']
            if not isinstance(values, dict) or 'ip' not in values:
                raise BridgeError('A new Modbus TCP connection requires ip.')
            record = dict(before=None, after=None, disposition='add')
            additions.append((values, record))
            records.append(record)
            continue
        required = {'connection', 'expect_connection_sha256'}
        if set(change) not in (required | {'set'}, required | {'delete'}):
            raise BridgeError('A connection change requires its original ordinal, digest and set or delete.')
        ordinal = change['connection']
        prior = _select(connections, ordinal, 'original')
        if not prior.port:
            raise BridgeError('Select a configured Modbus TCP connection.')
        if ordinal in selected:
            raise BridgeError('A Modbus TCP connection may be selected only once.')
        if change['expect_connection_sha256'] != storage.sha256(prior.raw):
            raise ConflictError('Original digest differs for Modbus TCP connection {}.'.format(ordinal))
        record = dict(before=_connection_evidence(prior, ordinal), after=None)
        selected[ordinal] = record
        records.append(record)
        if 'delete' in change:
            if change['delete'] is not True:
                raise BridgeError('Connection deletion requires delete: true.')
            removed.add(ordinal)
            record.update(disposition='delete', deleted_mappings=_configuration(prior, ordinal)['mappings'])
        else:
            after = _connection_properties(prior, change['set'], symbols)
            edited[ordinal - 1] = after
            if 'enable_control' in change['set']:
                changed_controls.add(ordinal)
            record['disposition'] = 'unchanged' if after.raw == prior.raw else 'set'

    insert = len(connections)
    if additions or removed:
        insert = _connection_insert_position(connections) - len(removed)
    final, reindexed = [], []
    for ordinal, group in enumerate(edited, 1):
        if ordinal in removed:
            continue
        new_ordinal = len(final) + 1
        if group.port and new_ordinal != ordinal:
            reindexed.append(dict(name=group.name, from_connection=ordinal, to_connection=new_ordinal,
                                  from_id=group.fields[0], to_id=new_ordinal - 1))
            group = replace(group, fields=(new_ordinal - 1, group.fields[1]))
            group = replace(group, raw=native.encode_connection(group))
        final.append(group)
        if ordinal in selected:
            selected[ordinal]['after'] = _connection_evidence(
                group, new_ordinal, symbols if ordinal in changed_controls else None
            )

    used_names = {group.name.casefold() for group in final if group.port}
    used_names.update(values['name'].casefold() for values, _ in additions if isinstance(values.get('name'), str))
    defaults = ('ModbusTcp_{}'.format(suffix) for suffix in range(len(used_names) + len(additions)))
    for index, (values, record) in enumerate(additions, insert):
        name = values['name'] if 'name' in values else next(
            available for available in defaults if available.casefold() not in used_names
        )
        draft = native.Connection(0, b'', (), '0.0.0.0', 502, 500, '', name, (index, 0))
        after = _connection_properties(draft, values, symbols)
        final.insert(index, after)
        include_symbols = symbols if 'enable_control' in values else None
        record['after'] = _connection_evidence(after, index + 1, include_symbols)

    for record in records:
        if record['disposition'] in ('delete', 'unchanged'):
            continue
        after = record['after']
        conflicts = []
        for index, other in enumerate(final, 1):
            if not other.port or index == after['connection']:
                continue
            if other.name.casefold() == after['name'].casefold():
                conflicts.append(dict(connection=index, reason='connection_name_exists'))
            if (other.ip, other.port) == (after['ip'], after['port']):
                conflicts.append(dict(connection=index, reason='connection_endpoint_exists'))
        if conflicts:
            record.update(disposition='conflict', conflicts=conflicts)
    return tuple(final), records, reindexed


def _missing_connection_baseline(hcp, locked):
    path = hcp.parent / native.FILE_NAME
    _no_links(path)
    if any(member.name.casefold() == native.FILE_NAME.casefold() for member in hcp.parent.iterdir()):
        raise ConflictError('Modbus TCP initialization requires the configuration file to be absent.')
    root = inventory.registration(locked[hcp])
    profile = dict(ProjVersion='AutoShop V4.12.0.3', HCPFileVer='1', GCMModal='H6UA16',
                   HardwareFile='H6UA16.dll')
    matches = [row for row in root.findall('file') if any(
        (node.text or '').casefold() == native.FILE_NAME.casefold()
        for node in row if node.tag in ('FileName', 'Caption', 'Alias'))]
    fields = dict(FileName=native.FILE_NAME, FileType='34', ProgType='3', POUID='-1', Encrypted='0')
    if (any([node.text for node in root.findall(key)] != [value] for key, value in profile.items())
            or len(matches) != 1
            or any([node.text for node in matches[0].findall(key)] != [value] for key, value in fields.items())):
        raise FormatRejection('No observed V4.12.0.3 Easy522 registration for the missing Modbus TCP configuration.',
                              code='modbus_tcp_initialization_unsupported',
                              context=dict(project=str(hcp), file=native.FILE_NAME, field='HCP registration'))
    snapshot = _snapshot(hcp, {hcp.name: locked[hcp]})
    if native.FILE_NAME.casefold() in {name.casefold() for name in snapshot}:
        raise ConflictError('Modbus TCP configuration appeared during the project snapshot.')
    return dict(project=str(hcp), config=str(path), hcp_sha256=snapshot[hcp.name], config_sha256=None,
                config_state='absent', project_files=snapshot)


def _connection_plan(hcp, locked, changes, symbols=None, *, initialize_missing=False):
    if initialize_missing:
        baseline, previous = _missing_connection_baseline(hcp, locked), ()
    else:
        baseline, previous = _load(hcp, locked)
    after, records, reindexed = _changed_connections(previous, changes, symbols)
    counts = dict(Counter(item['disposition'] for item in records))
    candidate = None if counts.get('conflict') else native.serialize(after)
    if candidate is not None:
        if _connection_contents(after) != _connection_contents(native.parse(candidate)):
            raise BridgeError('Modbus TCP candidate failed complete connection readback.')
    if symbols is not None and symbols.files:
        baseline['symbol_tables'] = symbols.hashes()
    result = dict(schema=1, kind='modbus_tcp_connection_edit',
                  status='blocked' if candidate is None else 'modbus_tcp_connection_ready',
                  target=baseline, request=changes, records=records, counts=counts,
                  candidate_sha256=None if candidate is None else storage.sha256(candidate))
    if counts.get('delete'):
        result['reindexed_connections'] = reindexed
    return _seal(result), candidate


def connection_plan(*, project, changes, output=None, initialize_missing=False):
    changes = _changes(changes)
    with _projects(project) as ((hcp,), locked), ExitStack() as handles:
        symbols = _Symbols(handles, hcp, locked[hcp])
        result, _ = _connection_plan(hcp, locked, changes, symbols, initialize_missing=initialize_missing)
        return _write_plan(result, output, hcp)


def _create_configuration(hcp, locked, plan_file, plan_hash, plan, candidate, backup_root, symbols):
    _outside(plan_file, hcp.parent)
    raw_plan = storage.assert_hash(plan_file, plan_hash)
    baseline = plan['target']
    path = hcp.parent / native.FILE_NAME
    run = backup_root / ('modbus-tcp-initialize-' + uuid.uuid4().hex)
    run.mkdir(parents=True)
    backup = storage.create_backup(hcp, locked[hcp], run, 'modbus_tcp_initialize_registration')
    storage.write_new(run / 'plan.json', raw_plan)
    storage.write_json_new(run / 'intent.json', dict(project=str(hcp), target=str(path), before='absent',
                          backup=str(backup), candidate_sha256=plan['candidate_sha256']))
    hcp_data = {hcp.name: locked[hcp], **symbols.files}
    if _snapshot(hcp, hcp_data) != baseline['project_files']:
        raise ConflictError('Project changed while preparing Modbus TCP initialization. Run preflight again.')
    storage.assert_hash(plan_file, plan_hash)
    result = dict(status='modbus_tcp_configuration_created', previous_state='absent', target=str(path),
                  backup=str(run), records=plan['records'], phase='disk_readback', disk_readback_verified=False,
                  non_target_unchanged=False)
    try:
        storage.write_new(path, candidate)
    except FileExistsError:
        return dict(result, status='stopped', phase='exclusive_create', landed='target_appeared',
                    error='The target appeared after preflight. Existing contents were preserved.')
    except (OSError, BridgeError) as exc:
        try:
            path.lstat()
        except FileNotFoundError:
            return dict(result, status='stopped', phase='exclusive_create', landed='absent', error=str(exc))
        except OSError:
            pass
        return dict(result, status='partial', phase='exclusive_create', landed='uncertain', error=str(exc))
    try:
        with exclusive_project_file(path) as handle:
            raw = read_locked(handle)
            connections = native.parse(raw)
            if raw != candidate:
                raise ConflictError('Created Modbus TCP configuration changed before disk readback.')
            expected = {**baseline['project_files'], native.FILE_NAME: storage.sha256(candidate)}
            if _snapshot(hcp, {**hcp_data, native.FILE_NAME: raw}) != expected:
                raise ConflictError('Project differs outside the new Modbus TCP configuration.')
    except (OSError, BridgeError) as exc:
        return dict(result, status='partial', landed='created', error=str(exc))
    active = symbols if symbols.definitions is not None else None
    return dict(result, landed='verified', sha256=storage.sha256(candidate), disk_readback_verified=True,
                non_target_unchanged=True,
                connections=[_configuration(node, index, symbols=active) for index, node in enumerate(connections, 1)])


def connection_apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Modbus TCP connection editing requires --experimental and a closed project.')
    document = _read_plan(plan_file, expect_plan_sha256, 'modbus_tcp_connection_edit', 'modbus_tcp_connection_ready')
    with _projects(Path(document['target']['project'])) as ((hcp,), locked), ExitStack() as handles:
        backup_root = _outside(backup_root, hcp.parent)
        symbols = _Symbols(handles, hcp, locked[hcp])
        initialize = document['target'].get('config_state') == 'absent'
        rebuilt, candidate = _connection_plan(hcp, locked, document['request'], symbols, initialize_missing=initialize)
        if rebuilt != document:
            raise ConflictError('Modbus TCP connection baseline changed. Run preflight again.')
        if initialize:
            return _create_configuration(hcp, locked, plan_file, expect_plan_sha256, document, candidate,
                                         backup_root, symbols)
        path = _member(hcp.parent, native.FILE_NAME)
        evidence = {'records': document['records']}
        if 'reindexed_connections' in document:
            evidence['reindexed_connections'] = document['reindexed_connections']
        return _commit(hcp, locked, path, document['target']['config_sha256'], candidate, backup_root,
                       'modbus_tcp_connection_edit', 'modbus_tcp_connection_applied', symbols=symbols, **evidence,
                       guard=lambda: storage.assert_hash(plan_file, expect_plan_sha256))


def restore(*, project, backup, expect_current_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Modbus TCP restore requires --experimental and a closed project.')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', expect_current_sha256):
        raise BridgeError('Expected current SHA-256 must contain 64 hexadecimal characters.')
    with _projects(project) as ((hcp,), locked):
        backup, backup_root = _outside(backup, hcp.parent), _outside(backup_root, hcp.parent)
        path = _member(hcp.parent, native.FILE_NAME)
        meta_path, raw_path = backup / 'backup.json', backup / 'original.native'
        _no_links(meta_path)
        _no_links(raw_path)
        meta_bytes = inventory.bounded_read(meta_path)
        meta = storage.read_json(meta_path)
        original = inventory.bounded_read(raw_path)
        if (meta.get('schema') != 1 or meta.get('target_path') != str(path)
                or meta.get('reason') not in ('modbus_tcp_import', 'modbus_tcp_edit', 'modbus_tcp_connection_edit',
                                             'modbus_tcp_restore')
                or meta.get('size') != len(original) or meta.get('sha256') != storage.sha256(original)):
            raise BridgeError('Backup does not match this Modbus TCP configuration or its recorded integrity.')
        old = expect_current_sha256.lower()
        current = storage.assert_hash(path, old)
        if old not in (meta.get('sha256'), meta.get('planned_after_sha256')):
            raise ConflictError('Current configuration is outside this backup’s before/after state.')
        native.parse(original)
        native.parse(current)

        def guard():
            storage.assert_hash(meta_path, storage.sha256(meta_bytes))
            storage.assert_hash(raw_path, meta['sha256'])

        guard()
        return _commit(hcp, locked, path, old, original, backup_root, 'modbus_tcp_restore',
                       'modbus_tcp_restored', guard=guard, restored_from=str(backup))
