"""Bind existing Easy522 GVT declarations to observed soft-element addresses."""

import re
import struct
from contextlib import ExitStack
from dataclasses import dataclass
from math import prod
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats import array_types, compile_allocations, gvt_monitor, modbus_tcp as native_modbus, tables
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.offline_guard import exclusive_hcp
from autoshop_bridge.workflows import modbus_tcp
from autoshop_bridge.workflows.offline import _member, _outside, _registered, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


_IO_AREAS = compile_allocations.EASY522_IO_BIT_AREAS
_AREAS = {**compile_allocations.EASY522_DEVICE_AREAS, **_IO_AREAS}
_RETAINED_START = compile_allocations.EASY522_RETAINED_START
_D_BIT_ADDRESS = compile_allocations.EASY522_D_BIT_ADDRESS
_PLAN = 'easy522_gvt_structure_d_binding_v1'
_STRUCTURE_ARRAY_PLAN = 'easy522_gvt_structure_array_d_binding_v1'
_SCALAR_ARRAY_PLAN = 'easy522_gvt_d_m_binding_v1'
_D_BIT_PLAN = 'easy522_gvt_d_bit_binding_v1'
_IO_BIT_PLAN = 'easy522_gvt_xy_bit_binding_v1'


def _address(address, *, area=None, width=1, d_bit=False):
    if d_bit:
        match = _D_BIT_ADDRESS.fullmatch(address)
        if match is None or int(match[1]) >= _AREAS['D'][1]:
            raise BridgeError('Expected a canonical D word.bit address within D0.0–D7999.15.')
        return int(match[1]) * _AREAS['D'][2] + int(match[2])
    if address.startswith(('X', 'Y')):
        io_bit = compile_allocations.easy522_io_bit_position(address)
        if io_bit is None or (area is not None and area != io_bit[0]) or width != 1:
            if area is not None and area not in _IO_AREAS:
                raise BridgeError('X/Y binding requires a native scalar BOOL declaration.')
            raise BridgeError('Expected one canonical octal bit within X0–X1777 or Y0–Y1777.')
        return io_bit[1]
    match = compile_allocations.EASY522_DEVICE_ADDRESS.fullmatch(address)
    if match is None or (area is not None and match[1] != area) or int(match[2]) + width > _AREAS[match[1]][1]:
        allowed = area or 'D or M'
        limits = '{}0–{}7999'.format(area, area) if area else 'D0–D7999 or M0–M7999'
        raise BridgeError(f'Expected a canonical {allowed} address whose complete range lies in {limits}.')
    return int(match[2])


def _bit_start(address):
    if address.startswith('D') and '.' in address:
        return _address(address, d_bit=True)
    return _address(address) * _AREAS[address[0]][2]


def _format_address(area, bit, exact=False):
    index, offset = divmod(bit, _AREAS[area][2])
    if area in _IO_AREAS:
        return f'{area}{index:o}'
    return f'D{index}.{offset}' if area == 'D' and exact else f'{area}{index}'


def _settings(raw, hcp, table):
    root = inventory.registration(raw)
    if (root.findtext('ProjVersion'), root.findtext('GCMModal'), root.findtext('VarAllocVersion')) != (
        'AutoShop V4.12.0.3', 'H6UA16', '1'
    ):
        raise BridgeError('GVT device binding requires the observed AutoShop V4.12.0.3 Easy522 registration and allocator.')
    registered = _registered(hcp.parent, raw)
    globals_ = {key: entry for key, entry in registered.items() if Path(key).suffix.lower() == '.gvt'}
    if table not in globals_ or (globals_[table]['file_type_raw'], globals_[table]['program_type_raw']) != ('30', '3'):
        raise BridgeError('Specify the exact registered GVT filename, including its extension.')
    definitions = {}
    for key, entry in registered.items():
        if Path(key).suffix.lower() != '.stru':
            continue
        if (entry['file_type_raw'], entry['program_type_raw']) != ('31', '3'):
            raise BridgeError('Unrecognized registered structure type for {}.'.format(key))
        name = Path(key).stem
        if name.casefold() in definitions:
            raise BridgeError('Ambiguous registered definition for {}.'.format(name))
        definitions[name.casefold()] = (name, _member(hcp.parent, key))
    parsed = {key: tables.parse(inventory.bounded_read(_member(hcp.parent, key)), 'gvt') for key in globals_}
    return registered, definitions, parsed


def _structure(name, definitions):
    entry = definitions.get(name.casefold())
    if entry is None or entry[0] != name:
        raise BridgeError('{} is not an exact registered structure name.'.format(name))
    return tables.registered_structure_definition(name, {name: inventory.bounded_read(entry[1])})


@dataclass(frozen=True)
class BindingShape:
    area: str
    element_code: int
    count: int
    structure_members: tuple = ()
    d_bit: bool = False
    dimensions: tuple = ()
    structure_bits: int = 0

    @property
    def element_bits(self):
        return self.structure_bits or compile_allocations.EASY522_GVT_SCALAR_BITS[self.element_code]

    @property
    def bits(self):
        return self.count * self.element_bits

    @property
    def width(self):
        return self.bits if self.d_bit else self.bits // _AREAS[self.area][2]


def _shape(row, definitions, address):
    code = row.type_code
    if code == 1 and row.type_text == '' and address[:1] in _IO_AREAS:
        if row.metadata['related_type_code'] != 1:
            raise BridgeError('Unsupported native X/Y declaration type for {}.'.format(row.name))
        return BindingShape(address[0], code, 1)
    if code == 1 and row.type_text == '' and address.startswith('D') and '.' in address:
        return BindingShape('D', code, 1, d_bit=True)
    array = array_types.from_gvt_row(row) if code == 128 else None
    element, count = row.metadata['array_descriptor_raw'][1:] if array is not None else (code, 1)
    dimensions = array.dimensions if array is not None else ()
    if element == 64:
        name = row.type_text
        definition = _structure(name, definitions)
        try:
            members, bits = compile_allocations.structure_layout(
                definition, (name.casefold(),), {}, resolve=lambda child: _structure(child, definitions))
        except FormatRejection as exc:
            raise FormatRejection(str(exc), code='gvt_device_structure_layout',
                                  context=dict(exc.context, variable=row.name, type=name,
                                               member=exc.context['unsupported_member'])) from exc
        return BindingShape('D', element, count, tuple(members.values()), dimensions=dimensions, structure_bits=bits)
    if element in compile_allocations.EASY522_GVT_SCALAR_BITS:
        return BindingShape('M' if element == 1 else 'D', element, count, dimensions=dimensions)
    raise FormatRejection('Expected a supported structure, scalar, or one- or two-dimensional '
                          'structure or BOOL/INT/DINT/REAL array.',
                          code='gvt_device_declaration_layout',
                          context=dict(variable=row.name, type=row.document()['data_type']))


def _root(row, definitions):
    meta = row.metadata
    address = meta['device_address_text']
    shape = _shape(row, definitions, address)
    base, capacity, unit = _AREAS[shape.area]
    if shape.width > capacity:
        raise BridgeError(f'{row.name} exceeds the full Easy522 {shape.area} area.')
    allocation = meta['address_raw']
    if meta['trailing_fields_raw'] != [0, 0]:
        raise BridgeError('Unobserved native GVT root fields for {}.'.format(row.name))
    if address:
        start = _address(address, area=shape.area, width=shape.width, d_bit=shape.d_bit)
        if allocation not in (tables.UNALLOCATED_ADDRESS, base + start * (1 if shape.d_bit else unit)):
            raise BridgeError('Stored device address and allocation disagree for {}.'.format(row.name))
        if shape.d_bit and row.gvt_retention() is not (start // unit >= _RETAINED_START):
            raise BridgeError('Stored D bit address and retention disagree for {}.'.format(row.name))
        if shape.area in _IO_AREAS and row.gvt_retention() is not False:
            raise BridgeError('Unsupported native X/Y binding fields for {}.'.format(row.name))
    elif allocation != tables.UNALLOCATED_ADDRESS:
        areas = compile_allocations._UNBOUND_AREAS
        allowed = (areas[0x101], areas.get(meta['flags_raw'], areas[0x101]))
        if allocation % unit or not any(
            start <= allocation <= end - shape.bits for start, end in allowed
        ):
            raise BridgeError('Unrecognized unbound GVT allocation for {}.'.format(row.name))
    return shape


def _index_name(index, dimensions):
    if len(dimensions) == 2:
        row, column = divmod(index, dimensions[1])
        return f'[{row},{column}]'
    return f'[{index}]'


def _structure_layout(members, prefix, parent_offset, start):
    base, _, unit = _AREAS['D']
    result = []
    for member in members:
        offset = parent_offset + member.offset
        full_name = f'{prefix}.{member.name}'
        bit_address = None if start is None else unit * start + offset
        is_bit = member.type_code == 1 or (member.type_code == 128 and member.data_type.startswith('BOOL['))
        item = dict(name=member.name, full_name=full_name, data_type=member.data_type,
                    bit_offset=offset, word_offset=offset // unit, bit_length=member.width,
                    device_address=None if bit_address is None else _format_address('D', bit_address, is_bit),
                    expected_allocated_bit_address=None if bit_address is None else base + bit_address)
        if member.array_dimensions:
            item['array_dimensions'] = list(member.array_dimensions)
        if member.children is not None and member.array_dimensions:
            count = prod(member.array_dimensions)
            stride = member.width // count
            element_type = member.data_type.split('[', 1)[0]
            elements = []
            for index in range(count):
                suffix = _index_name(index, member.array_dimensions)
                element_name = full_name + suffix
                element_offset = offset + index * stride
                address = None if start is None else unit * start + element_offset
                elements.append(dict(name=suffix, full_name=element_name, data_type=element_type,
                                     bit_offset=element_offset, word_offset=element_offset // unit, bit_length=stride,
                                     device_address=None if address is None else _format_address('D', address),
                                     expected_allocated_bit_address=None if address is None else base + address,
                                     members=_structure_layout(member.children.values(), element_name, element_offset, start)))
            item['members'] = elements
        elif member.children is not None:
            item['members'] = _structure_layout(member.children.values(), full_name, offset, start)
        result.append(item)
    return result


def _layout(row, shape, address):
    area = shape.area
    base, _, unit = _AREAS[area]
    start = _address(address, area=area, width=shape.width, d_bit=shape.d_bit) if address else None
    members = []
    if shape.structure_members and row.type_code == 64:
        members = _structure_layout(shape.structure_members, row.name, 0, start)
    count = shape.count if row.type_code == 128 else 0
    for index in range(count):
        name = _index_name(index, shape.dimensions)
        bit_offset = index * shape.element_bits
        offset = bit_offset // unit
        full_name = row.name + name
        kind = row.type_text if shape.structure_members else tables.TYPES[shape.element_code]
        item = dict(name=name, full_name=full_name, data_type=kind, bit_offset=bit_offset,
                    device_address=f'{area}{start + offset}' if address else None,
                    expected_allocated_bit_address=base + unit * start + bit_offset if address else None)
        if area == 'D':
            item['word_offset'] = offset
        if shape.structure_members:
            item.update(bit_length=shape.element_bits, members=_structure_layout(shape.structure_members, full_name,
                                                                                  bit_offset, start))
        members.append(item)
    last = (address if shape.d_bit else _format_address(area, (start + shape.width - 1) * unit)) if address else None
    return dict(name=row.name, data_type=row.document()['data_type'], device_address=address, bit_length=shape.bits,
                first=address or None, last=last, members=members)


def _named(table, name):
    row = next((row for row in table.rows if row.name == name), None)
    if row is None:
        raise BridgeError('Expected one exact existing GVT root named {!r}.'.format(name))
    return row


def _span(row, definitions, area, last_bit):
    text = row.metadata['device_address_text']
    word = re.fullmatch(fr'{area}([0-9]{{1,9}})(?:\..+)?', text, re.IGNORECASE | re.ASCII)
    allocation = row.metadata['address_raw']
    base, capacity, unit = _AREAS[area]
    allocated = base <= allocation < base + capacity * unit
    diagnostic = f'Cannot prove the independent {area} occupation of {row.name} ({text!r}).'
    if word is None:
        if text.upper().startswith(area) or allocated:
            raise BridgeError(diagnostic)
        return None
    first = _address(text, area=area) if area in _IO_AREAS else int(word[1]) * unit
    if first > last_bit and (not allocated or allocation - base > last_bit):
        return None
    try:
        shape = _root(row, definitions)
    except BridgeError as exc:
        raise BridgeError(diagnostic) from exc
    if shape.d_bit:
        first = _bit_start(text)
    return first, first + shape.bits - 1


def _modbus(hcp, registered):
    candidates = [key for key in registered if Path(key).name.casefold() == native_modbus.FILE_NAME.casefold()]
    path = hcp.parent / native_modbus.FILE_NAME
    if not path.exists() and candidates in ([], [native_modbus.FILE_NAME]):
        return (), None, 'registered_missing' if candidates else 'not_configured'
    if candidates != [native_modbus.FILE_NAME]:
        raise BridgeError('Cannot identify the registered Modbus TCP configuration.')
    raw = inventory.bounded_read(_member(hcp.parent, candidates[0]))
    return native_modbus.parse(raw), storage.sha256(raw), 'present'


def _intersects(first, last, span):
    return span is not None and first <= span[1] and span[0] <= last


def _retention_preview(row, layout, edit):
    if not layout['first'] or edit['expected'] == edit['value']:
        return None, None
    area = layout['first'][0]
    unit = _AREAS[area][2]
    first, last = _bit_start(layout['first']) // unit, _bit_start(layout['last']) // unit
    details = dict(name=row.name, first=layout['first'], last=layout['last'])
    before = row.gvt_retention()
    if before is None:
        raise BridgeError('Cannot verify the current GVT retention of {}.'.format(row.name))
    after = area not in _IO_AREAS and first >= _RETAINED_START
    if area not in _IO_AREAS and first < _RETAINED_START <= last:
        return None, dict(details, reason=f'mixed_{area.lower()}_retention_area')
    if before == after:
        return None, None
    transition = dict(before=before, after=after)
    conflict = None if edit.get('allow_retention_change') else dict(details, reason='retention_change_not_allowed', **transition)
    return transition, conflict


def _modbus_ranges(hcp, raw, connections):
    spans, unresolved = [], []
    with ExitStack() as handles:
        symbols = modbus_tcp._Symbols(handles, hcp, raw)
        for connection_number, connection in enumerate(connections, 1):
            for number, mapping in enumerate(connection.mappings, 1):
                local, diagnostic = modbus_tcp._local_operand(mapping, symbols)
                details = dict(connection=connection.name, connection_number=connection_number, row=number,
                               name=mapping.name, function_code=native_modbus.function_code(mapping),
                               remote_start=mapping.remote_start, local_start=mapping.local_start, length=mapping.length)
                if local is None:
                    unresolved.append(dict(details, diagnostic=diagnostic))
                elif local['area'] in _AREAS:
                    spans.append((local['area'], modbus_tcp._bit_bounds(local), details))
    return spans, unresolved


def _review(hcp, raw, table, request):
    registered, definitions, grids = _settings(raw, hcp, table)
    target = grids[table]
    connections, modbus_hash, modbus_state = _modbus(hcp, registered)
    modbus_spans, unclassified = _modbus_ranges(hcp, raw, connections)
    reviews, replacements, conflicts, retention_conflicts, bounded = [], [], [], [], []
    requested_names = {edit['name'] for edit in request}
    for edit in request:
        row = _named(target, edit['name'])
        old_shape = _root(row, definitions)
        old = row.metadata['device_address_text']
        address = edit['value']
        if old != edit['expected']:
            raise ConflictError('Old address differs for {}: observed {!r}.'.format(row.name, old))
        shape = old_shape if old == address else _shape(row, definitions, address)
        new_layout = _layout(row, shape, address)
        shared = []
        if address:
            area = shape.area
            first = _bit_start(address)
            last = first + new_layout['bit_length'] - 1
            bounded.append((area, first, last, row.name, shape.d_bit))
            for key, grid in grids.items():
                for other in grid.rows:
                    if key == table and other.name in requested_names:
                        continue
                    span = _span(other, definitions, area, last)
                    if _intersects(first, last, span):
                        other_address = other.metadata['device_address_text']
                        exact = shape.d_bit or _D_BIT_ADDRESS.fullmatch(other_address) is not None
                        conflicts.append(dict(name=row.name, other=other.name, table=key,
                                              device_address=other_address,
                                              overlap_first=_format_address(area, max(first, span[0]), exact),
                                              overlap_last=_format_address(area, min(last, span[1]), exact)))
            shared = [dict(details, overlap_first=_format_address(area, max(first, bits[0]), shape.d_bit),
                           overlap_last=_format_address(area, min(last, bits[1]), shape.d_bit))
                      for mapped_area, bits, details in modbus_spans if mapped_area == area and _intersects(first, last, bits)]
        review = dict(old=_layout(row, old_shape, old), new=new_layout, shared_modbus=shared, changed=old != address)
        transition, conflict = _retention_preview(row, new_layout, edit)
        if transition is not None:
            review['retention_change'] = transition
            flags = 0x102 if transition['after'] else 0x101
            end = row.spans['address_raw'][0]
            replacements.append(((end - 4, end), struct.pack('<I', flags)))
        if conflict is not None:
            retention_conflicts.append(conflict)
        reviews.append(review)
        if old != address:
            # AutoShop clears the compiler-owned bit allocation when a root cell changes.
            encoded = b'\xff\xfe\xff' + bytes([len(address)]) + address.encode('utf-16-le')
            replacements.extend(((row.spans['address_raw'], struct.pack('<I', tables.UNALLOCATED_ADDRESS)),
                                 (row.spans['device_address'], encoded)))
    for index, (area, left_start, left_end, left_name, left_bit) in enumerate(bounded):
        for right_area, right_start, right_end, right_name, right_bit in bounded[index + 1:]:
            start, end = max(left_start, right_start), min(left_end, right_end)
            if area == right_area and start <= end:
                conflicts.append(dict(name=left_name, other=right_name, table=table,
                                      overlap_first=_format_address(area, start, left_bit or right_bit),
                                      overlap_last=_format_address(area, end, left_bit or right_bit)))
    candidate = target.raw
    for (start, end), payload in sorted(replacements, reverse=True):
        candidate = candidate[:start] + payload + candidate[end:]
    _readback(target, candidate, reviews)
    result = dict(bindings=reviews, conflicts=conflicts, modbus_sha256=modbus_hash, modbus_state=modbus_state,
                  unclassified_modbus_rows=unclassified)
    if retention_conflicts:
        result['retention_conflicts'] = retention_conflicts
    return target, candidate, result


def _readback(original, raw, bindings):
    current = tables.parse(raw, 'gvt')
    planned = {edit['new']['name']: edit for edit in bindings if edit['changed']}
    expected = []
    for row in original.rows:
        document = row.document()
        if row.name in planned:
            document['uninterpreted_metadata'] = dict(row.metadata, address_raw=tables.UNALLOCATED_ADDRESS,
                                                     device_address_text=planned[row.name]['new']['device_address'])
            transition = planned[row.name].get('retention_change')
            if transition is not None:
                document['uninterpreted_metadata']['flags_raw'] = 0x102 if transition['after'] else 0x101
        expected.append(document)
    if [row.document() for row in current.rows] != expected:
        raise BridgeError('Complete native GVT readback disagrees with the planned declarations.')
    return current


def _request(changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
        raise BridgeError('Provide 1–32 GVT device address change objects.')
    names = set()
    for edit in changes:
        if (not isinstance(edit, dict) or set(edit) - {'allow_retention_change'} != {'name', 'expected', 'value'}
                or not all(isinstance(edit[key], str) for key in ('name', 'expected', 'value'))
                or type(edit.get('allow_retention_change', False)) is not bool
                or edit['name'].casefold() in names):
            raise BridgeError('Each change requires a unique exact name, expected old address, and value.')
        names.add(edit['name'].casefold())
        if edit['value']:
            _bit_start(edit['value'])
    return changes


def read(*, project, table, names):
    hcp = _project(project)
    with exclusive_hcp(hcp) as raw:
        _, definitions, grids = _settings(raw, hcp, table)
        target = grids[table]
        result = []
        for name in names:
            row = _named(target, name)
            result.append(dict(_layout(row, _root(row, definitions), row.metadata['device_address_text']),
                               native=row.document()))
        return dict(status='gvt_device_read', project=str(hcp), table=table, native_sha256=storage.sha256(target.raw),
                    bindings=result, read_only=True)


def _build(hcp, raw, table, mode, request, ignored=()):
    locked = {hcp.name: raw}
    before = _snapshot(hcp, locked, ignored=ignored)
    old, candidate, review = _review(hcp, raw, table, request)
    if before.get(table) != storage.sha256(old.raw) or before != _snapshot(hcp, locked, ignored=ignored):
        raise ConflictError('Project files changed during GVT device binding preflight.')
    blocked = review['conflicts'] or review.get('retention_conflicts')
    names = {edit['name'] for edit in request}
    if any(compile_allocations.easy522_io_bit_position(edit[key]) for edit in request for key in ('expected', 'value')):
        profile = _IO_BIT_PLAN
    elif any(_D_BIT_ADDRESS.fullmatch(edit[key]) for edit in request for key in ('expected', 'value')):
        profile = _D_BIT_PLAN
    elif any(row.type_code == 128 and row.metadata['array_descriptor_raw'][1] == 64
             for row in old.rows if row.name in names):
        profile = _STRUCTURE_ARRAY_PLAN
    else:
        profile = _SCALAR_ARRAY_PLAN if any(row.type_code != 64 for row in old.rows if row.name in names) else _PLAN
    result = dict(schema=1, profile=profile, status='blocked' if blocked else 'gvt_device_plan_ready',
                  project=str(hcp), table=table, mode=mode, changes=request, project_hashes=before,
                  candidate_sha256=storage.sha256(candidate), **review)
    return result, old, candidate


def plan(*, project, table, mode, changes_file, output, pid=None, registration=None):
    hcp = _project(project)
    output = _outside(output, hcp.parent)
    document = storage.read_json(changes_file)
    if document.keys() != {'changes'}:
        raise BridgeError('Expected a JSON object containing only changes.')
    request = _request(document['changes'])
    if mode == 'file':
        if pid is not None or registration is not None:
            raise BridgeError('File mode requires the whole project closed and does not take editor options.')
        with exclusive_hcp(hcp) as raw:
            result, _, _ = _build(hcp, raw, table, mode, request)
    elif mode == 'editor' and registration is not None and pid is not None:
        scope, adapter = _editor(hcp, table, registration, pid)
        with scope.entered():
            result, original, _ = _build(hcp, scope.raw, table, mode, request)
            grid = adapter.prepare_edit_rows()
            _verify_grid(grid, result['bindings'], 'old')
            result['editor'] = dict(registration=str(Path(registration).resolve()), pid=pid,
                                    registration_sha256=storage.sha256(Path(registration).read_bytes()),
                                    identity=scope.receipt['closed_identity'], grid=grid)
            if result['profile'] == _IO_BIT_PLAN:
                previews = _verify_editor_native(original, grid, io_previews=True)
                if previews:
                    result['editor']['allocation_previews'] = previews
    else:
        raise BridgeError('Editor mode requires the closed registration baseline and its exact --pid.')
    storage.write_json_new(output, _seal(result))
    return dict({k: v for k, v in result.items() if k != 'project_hashes'},
                output=str(output), plan_sha256=storage.sha256(output.read_bytes()))


def _editor(hcp, table, registration, pid):
    from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
    from autoshop_bridge.windows.table_session import WindowsTableSession

    target = _member(hcp.parent, table)
    if target.suffix.lower() != '.gvt':
        raise BridgeError('Expected the exact registered GVT tab.')
    adapter = WindowsTableSession(hcp.parent, target.stem, 'gvt', pid)
    scope = ProjectRegistrationScope(registration, hcp, pid, adapter=adapter, allowed_targets=(table,))
    adapter.ensure_open(False)
    if adapter.dirty():
        raise BridgeError('The GVT tab must start clean.')
    return scope, adapter


def _verify_grid(grid, bindings, key):
    from autoshop_bridge.windows.table_session import GVT_RETENTION_DISPLAY

    for edit in bindings:
        wanted = edit[key]
        matches = [row for row in grid if row['name'] == wanted['name'] and row['full_name'] == wanted['name']]
        if len(matches) != 1 or any(matches[0][field] != wanted[field] for field in ('data_type', 'device_address')):
            raise ConflictError('Editor GVT root differs for {} at {} readback.'.format(wanted['name'], key))
        if matches[0]['bit_length'] != 'nBitLen:{}'.format(wanted['bit_length']):
            raise BridgeError('Editor GVT root does not report {} bits for {}.'.format(wanted['bit_length'], wanted['name']))
        transition = edit.get('retention_change')
        if transition is not None and matches[0]['retention'] != GVT_RETENTION_DISPLAY[transition['before' if key == 'old' else 'after']]:
            raise BridgeError('Editor GVT retention differs from the reviewed change for {}.'.format(wanted['name']))


def _verify_editor_native(original, grid, *, io_previews=False):
    from autoshop_bridge.windows.table_session import assert_native_table

    normalized = list(grid)
    previews = []
    if io_previews and len(original.rows) == len(grid):
        for index, (row, visible) in enumerate(zip(original.rows, grid)):
            device = row.metadata['device_address_text']
            display = visible['allocated_address']
            if (row.type_code != 1 or row.metadata['address_raw'] != tables.UNALLOCATED_ADDRESS or not device
                    or not re.fullmatch(r'0[xX][0-9a-fA-F]{1,8}', display)):
                continue
            shape = _root(row, {})
            expected = _AREAS[shape.area][0] + _bit_start(device)
            if int(display, 16) != expected or visible['bit_length'] != 'nBitLen:1':
                continue
            normalized[index] = dict(visible, allocated_address='')
            previews.append(dict(name=row.name, device_address=device, displayed_address=expected,
                                 native_address=tables.UNALLOCATED_ADDRESS))
    assert_native_table(original, normalized, strict_retention_names=[item['name'] for item in previews])
    return previews


def _verify_grid_changes(before, current, bindings):
    expected = {row['name']: row for row in before}
    if [row['name'] for row in before] != [row['name'] for row in current]:
        raise BridgeError('Editor changed the GVT declaration count or order.')
    changed = {edit['new']['name'] for edit in bindings if edit['changed']}
    retention_changed = {edit['new']['name'] for edit in bindings if 'retention_change' in edit}
    for row in current:
        ignored = {'device_address', 'allocated_address'} if row['name'] in changed else set()
        if row['name'] in retention_changed:
            ignored.add('retention')
        if {k: v for k, v in row.items() if k not in ignored} != {
            k: v for k, v in expected[row['name']].items() if k not in ignored
        }:
            raise BridgeError('Unrelated editor GVT fields changed for {}.'.format(row['name']))
    _verify_grid(current, bindings, 'new')


def _guard(hcp, raw, hashes, table, target_hash, ignored=()):
    expected = dict(hashes)
    expected[table] = target_hash
    actual = _snapshot(hcp, {hcp.name: raw}, ignored=ignored)
    if actual != expected:
        paths = sorted(name for name in actual.keys() | expected.keys() if actual.get(name) != expected.get(name))
        raise ConflictError('Project file set or hash changed at: {}.'.format(', '.join(paths)))


def _saved_watch_csv(hcp, table, hashes, rows, before):
    """Verify creation or an additive refresh that preserves prior watch entries."""
    name = Path(table).with_suffix('.csv').as_posix()
    path = hcp.parent / name
    if not path.exists():
        return None, hashes
    raw = inventory.bounded_read(_member(hcp.parent, name))
    digest = storage.sha256(raw)
    if digest == hashes.get(name):
        return None, hashes
    expected = [row.name for row in rows]
    groups = gvt_monitor.default_groups(raw)
    if before is None:
        if groups != [[root] for root in expected]:
            raise BridgeError('AutoShop created an unrecognized GVT watch CSV: {}.'.format(name))
        status = 'created_default_watch_csv'
    else:
        prior_groups = gvt_monitor.default_groups(before, allow_empty=True)
        if prior_groups is None or groups is None:
            raise BridgeError('AutoShop changed a GVT watch CSV outside the default refresh profile: {}.'.format(name))
        if any(not group for group in prior_groups):
            declared = set(expected)
            if (len(prior_groups) != len(expected)
                    or any(group and declared.intersection(group) != {root}
                           for root, group in zip(expected, prior_groups))
                    or groups != [group or [root] for root, group in zip(expected, prior_groups)]):
                raise BridgeError('AutoShop did not preserve the prior watch groups when filling empty slots: {}.'.format(name))
            status = 'refreshed_empty_watch_slots'
        elif all(len(group) == 1 for group in prior_groups):
            prior = [group[0] for group in prior_groups]
            old_names = set(prior)
            current = [root for group in groups for root in group]
            if ([group[0] for group in groups] != expected or set(current) != old_names | set(expected)
                    or [root for root in current if root in old_names] != prior):
                raise BridgeError('AutoShop did not preserve the existing default watch rows: {}.'.format(name))
            status = 'refreshed_default_watch_csv'
        else:
            declared = set(expected)
            prior = {}
            for group in prior_groups:
                matches = declared.intersection(group)
                if len(matches) != 1:
                    raise BridgeError('Cannot associate the prior GVT watch group with one declaration: {}.'.format(name))
                root, = matches
                prior[root] = group
            if (list(prior) != [root for root in expected if root in prior]
                    or groups != [prior.get(root, [root]) for root in expected]):
                raise BridgeError('AutoShop did not preserve the existing GVT watch groups: {}.'.format(name))
            status = 'refreshed_preserved_watch_groups'
    return dict(file=name, sha256=digest, status=status), dict(hashes, **{name: digest})


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False, save=False):
    if not experimental:
        raise BridgeError('GVT device address apply requires --experimental.')
    storage.assert_hash(plan_file, expect_plan_sha256)
    reviewed = storage.read_json(plan_file)
    _verify(reviewed)
    known_profiles = (_PLAN, _STRUCTURE_ARRAY_PLAN, _SCALAR_ARRAY_PLAN, _D_BIT_PLAN, _IO_BIT_PLAN)
    if reviewed.get('profile') not in known_profiles or reviewed.get('status') != 'gvt_device_plan_ready':
        raise BridgeError('Apply requires an unblocked GVT device address plan.')
    hcp = _project(reviewed['project'])
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    table = reviewed['table']
    target = _member(hcp.parent, table)
    request = _request(reviewed['changes'])
    hashes = reviewed['project_hashes']
    old_hash = hashes[table]
    mode = reviewed['mode']
    outcome = dict(status='partial', project=str(hcp), table=table, mode=mode, phase='revalidation',
                   backup=None, buffer_dispatch_attempted=False, save_dispatch_attempted=False)

    def validate_review(raw, ignored=()):
        built, original, candidate = _build(hcp, raw, table, mode, request, ignored)
        if built != {k: v for k, v in reviewed.items() if k not in ('integrity_sha256', 'editor')}:
            raise ConflictError('GVT device address preflight is stale. Generate a fresh plan.')
        storage.assert_hash(plan_file, expect_plan_sha256)
        return original, candidate

    def verification(raw, original, candidate, ignored=(), watch_before=None):
        actual = inventory.bounded_read(target)
        digest = storage.sha256(candidate)
        if actual != candidate:
            raise BridgeError('Persisted GVT bytes differ from the observed save profile.')
        _readback(original, actual, reviewed['bindings'])
        generated, expected = _saved_watch_csv(hcp, table, hashes, original.rows, watch_before) if outcome['save_dispatch_attempted'] else (None, hashes)
        _guard(hcp, raw, expected, table, digest, ignored)
        outcome.update(native_sha256=digest, non_target_files_verified=len(hashes) - 1,
                       bindings=reviewed['bindings'], phase='verified', disk_state='planned_bytes',
                       editor_generated_files=[generated] if generated else [])

    try:
        if mode == 'file' and not save:
            with exclusive_hcp(hcp) as raw:
                original, candidate = validate_review(raw)
                if candidate != original.raw:
                    outcome['phase'] = 'file_write'
                    lock = target.with_name(target.name + '.autoshop_bridge.lock')
                    def check_staged(staged, backup):
                        outcome['backup'] = str(backup)
                        _guard(hcp, raw, hashes, table, old_hash, (lock, staged))
                    result = storage.replace_verified(target, old_hash, candidate, backup_root, reviewed['profile'],
                                                      validate_staged=check_staged)
                    outcome['backup'] = result['backup']
                verification(raw, original, candidate)
        elif mode == 'editor' and save:
            _apply_editor(hcp, target, reviewed, backup_root, validate_review, verification, outcome)
        else:
            raise BridgeError('Use --save explicitly for editor apply. File apply does not take --save.')
    except (OSError, BridgeError) as exc:
        if outcome['phase'] == 'revalidation':
            raise
        try:
            actual = storage.sha256(inventory.bounded_read(target))
            state = ('baseline_bytes' if actual == old_hash else
                     'planned_bytes' if actual == reviewed['candidate_sha256'] else 'different_bytes')
        except (OSError, BridgeError):
            actual, state = None, 'unavailable'
        return dict(outcome, error=str(exc), disk_state=state, native_sha256=actual)
    return dict(outcome, status='gvt_device_applied' if outcome['backup'] else 'unchanged')


def _apply_editor(hcp, target, reviewed, backup_root, validate, verify, outcome):
    editor = reviewed['editor']
    storage.assert_hash(Path(editor['registration']), editor['registration_sha256'])
    scope, adapter = _editor(hcp, reviewed['table'], editor['registration'], editor['pid'])
    if scope.receipt['closed_identity'] != editor['identity']:
        raise ConflictError('AutoShop editor process identity changed.')
    lock = target.with_name(target.name + '.autoshop_bridge.lock')
    with storage.target_lock(target), scope.entered():
        original, candidate = validate(scope.raw, (lock,))
        watch = target.with_suffix('.csv')
        watch_name = watch.relative_to(hcp.parent).as_posix()
        watch_before = None
        before = adapter.prepare_edit_rows()
        if before != editor['grid']:
            raise ConflictError('AutoShop GVT tab differs from the planned editor grid.')
        previews = _verify_editor_native(original, before, io_previews=reviewed['profile'] == _IO_BIT_PLAN)
        if previews != editor.get('allocation_previews', []):
            raise ConflictError('AutoShop GVT allocation previews changed after preflight.')
        if previews:
            outcome['editor_allocation_previews'] = previews
        if candidate != original.raw:
            record = storage.create_backup(target, original.raw, backup_root, reviewed['profile'], storage.sha256(candidate))
            outcome.update(backup=str(record), phase='editor_buffer')
            if watch_name in reviewed['project_hashes']:
                watch_before = inventory.bounded_read(_member(hcp.parent, watch_name))
                if storage.sha256(watch_before) != reviewed['project_hashes'][watch_name]:
                    raise ConflictError('GVT watch CSV changed before editing.')
                outcome['watch_backup'] = str(storage.create_backup(watch, watch_before, backup_root, 'gvt_binding_watch_csv'))
            adapter.restore_for_cell_edit()
            adapter.activate()
            for edit in reviewed['bindings']:
                if not edit['changed']:
                    continue
                scope._session()
                storage.assert_hash(target, storage.sha256(original.raw))
                outcome['buffer_dispatch_attempted'] = True
                adapter.write_cell(edit['new']['name'], 'device_address', edit['old']['device_address'],
                                   edit['new']['device_address'])
            _verify_grid_changes(before, adapter.grid(), reviewed['bindings'])
            outcome['buffer_verified'] = True
            outcome['phase'] = 'editor_save'
            adapter.save(before_dispatch=lambda: _guard(hcp, scope.raw, reviewed['project_hashes'],
                                                         reviewed['table'], storage.sha256(original.raw), (lock,)),
                         after_dispatch=lambda: outcome.update(save_dispatch_attempted=True))
        verify(scope.raw, original, candidate, (lock,), watch_before)
