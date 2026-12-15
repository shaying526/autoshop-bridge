"""Verify compiler-owned allocation changes against the native address list."""

import re
from dataclasses import dataclass
from math import prod
from typing import Optional

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import array_types, empty_table, instances, tables
from autoshop_bridge.formats.fb import Reader
from autoshop_bridge.formats.scalar_types import descriptor as scalar_descriptor


ADDRESS_LIST = 'VarNameAndAddr.csv'
VARIABLE_INFO = 'varsinfo.foid'
VARIABLE_ID = 'varid.vid'
EASY522_RETAINED_GVT_RANGE = (0x02000000, 0x02010000)
_UNBOUND_AREAS = {0x101: (0x02100000, 0x02110000), 0x102: EASY522_RETAINED_GVT_RANGE}
EASY522_DEVICE_AREAS = {'D': (0x00400000, 8000, 16), 'M': (0x00100000, 8000, 1)}
EASY522_DEVICE_ADDRESS = re.compile(r'([DM])(0|[1-9][0-9]{0,3})', re.ASCII)
EASY522_D_BIT_ADDRESS = re.compile(r'D(0|[1-9][0-9]{0,3})\.([0-9]|1[0-5])', re.ASCII)
EASY522_IO_BIT_AREAS = {'X': (0x00000000, 1024, 1), 'Y': (0x00080000, 1024, 1)}
_EASY522_IO_BIT_ADDRESS = re.compile(r'([XY])(0|[1-7][0-7]{0,3})', re.ASCII)
_D_ARRAY_ELEMENT_BITS = {4: 16, 16: 32, 32: 32}
EASY522_GVT_SCALAR_BITS = {1: 1, **_D_ARRAY_ELEMENT_BITS}
EASY522_RETAINED_START = 1000
_GUID = re.compile(rb'\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}', re.I)
_MAX_STRUCTURE_DEPTH = 12


def easy522_io_bit_position(device):
    match = _EASY522_IO_BIT_ADDRESS.fullmatch(device)
    if match is None:
        return None
    area, digits = match.groups()
    bit = int(digits, 8)
    return (area, bit) if bit < EASY522_IO_BIT_AREAS[area][1] else None


def generation_id(file, raw):
    if file == 'userprog.prg' and raw[-46:-38] == b'\x80\x02\0\0\x26\0\0\0':
        value = raw[-38:]
    elif file == VARIABLE_INFO and raw[:8] == b'\0\x80\x02\0\x26\0\0\0':
        value = raw[8:46]
    else:
        return None
    return value.decode('ascii') if _GUID.fullmatch(value) else None


def compare_variable_id(before, after, generated):
    if (len(before) != len(after) or before[:-38] != after[:-38]
            or not before.startswith(b'AutoShop')
            or not before[:-38].endswith(empty_table.DECLARATION_TAIL[:-4] + b'\x26')
            or not all(_GUID.fullmatch(raw[-38:]) for raw in (before, after))):
        return None
    old, new = (raw[-38:].decode('ascii') for raw in (before, after))
    return dict(before_id=old, after_id=new) if old != new and new == generated else None


def address_rows(raw):
    if not raw.startswith(b'\xff\xfe'):
        raise BridgeError('Unobserved compiled address list encoding.')
    try:
        text = raw.decode('utf-16')
    except UnicodeError as exc:
        raise BridgeError('Invalid compiled address list text.') from exc
    rows = {}
    for line in text.splitlines():
        fields = line.split('\t', 2)
        name = fields[0]
        if not name.isidentifier():
            continue
        value = None
        if len(fields) == 3:
            address = fields[1]
            _, delimiter, width = fields[2].rpartition('\t')
            if (delimiter and re.fullmatch(r'0[xX][0-9a-fA-F]{1,8}', address)
                    and re.fullmatch(r'[0-9]{1,10}', width)):
                value = (name, int(address, 16), int(width))
        rows.setdefault(name.casefold(), []).append(value)
    return rows


def _fci_records(raw, registered_functions):
    prefix = tables.new_empty_gvt()[:-4]
    if not raw.startswith(prefix):
        return None
    reader = Reader(raw, len(prefix), len(raw))
    count = reader.u32()
    if not 1 <= count <= 4096:
        return None
    records = []
    names = set()
    for _ in range(count):
        start = reader.pos
        if (reader.u32(), reader.u32()) != (512, 512):
            return None
        name = reader.string()
        if reader.string() or reader.u32() != 1:
            return None
        offset = reader.pos
        address = reader.u32()
        if reader.take(13) != b'\x00\xff\xfe\xff\x00' + bytes(8):
            return None
        function = reader.string()
        if (reader.u32() != 0xFFFFFFFF or function not in registered_functions
                or name != '_FC_' + function.upper() or name in names):
            return None
        names.add(name)
        records.append((name, function, address, offset, slice(start, reader.pos)))
    return records if reader.pos == len(raw) else None


def _compiled_fci_records(records, allocations):
    if records is None:
        return None
    compiled = []
    for name, function, address, offset, _ in records:
        matching = allocations.get(name.casefold(), [])
        if len(matching) != 1 or matching[0] is None:
            return None
        symbol, allocated, width = matching[0]
        if symbol != name or address != allocated or width <= 0:
            return None
        compiled.append((offset, dict(name=name, function=function, address_raw=address, bit_length=width)))
    return compiled


def compare_new_fci(before, after, allocations, registered_functions):
    """Prove new compiler allocations while retaining each prior record byte for byte."""
    original = [] if before == tables.new_empty_gvt() else _fci_records(before, registered_functions)
    current = _fci_records(after, registered_functions)
    compiled = _compiled_fci_records(current, allocations)
    if original is None or compiled is None or len(original) >= len(compiled):
        return None
    names = {name for name, _, _, _, _ in original}
    prior_records = [(name, before[span]) for name, _, _, _, span in original]
    retained = [(name, after[span]) for name, _, _, _, span in current if name in names]
    if retained != prior_records:
        return None
    return [record for _, record in compiled if record['name'] not in names]


def compare_fci_allocations(before, after, allocations, registered_functions):
    """Prove that only the address DWORDs of already registered FC instances moved."""
    if len(before) != len(after) or before == after:
        return None
    original = _fci_records(before, registered_functions)
    compiled = _compiled_fci_records(_fci_records(after, registered_functions), allocations)
    if original is None or compiled is None or len(original) != len(compiled):
        return None
    projected = bytearray(before)
    changes = []
    for (name, function, old, offset, _), (new_offset, record) in zip(original, compiled):
        if (offset, name, function) != (new_offset, record['name'], record['function']):
            return None
        if old != record['address_raw']:
            projected[offset:offset + 4] = after[offset:offset + 4]
            changes.append(dict(record, before_address_raw=old))
    return changes if projected == after else None


def _bound_gvt_allocation_matches(row, device, previous, address, width, definitions):
    if previous != tables.UNALLOCATED_ADDRESS:
        return False
    io_bit = easy522_io_bit_position(device)
    if io_bit is not None:
        area, bit = io_bit
        return (row.type_code == 1 and row.type_text == '' and width == 1
                and row.metadata['related_type_code'] == 1 and row.metadata['trailing_fields_raw'] == [0, 0]
                and row.gvt_retention() is False and address == EASY522_IO_BIT_AREAS[area][0] + bit)
    bit_address = EASY522_D_BIT_ADDRESS.fullmatch(device)
    if bit_address is not None:
        word, bit = map(int,bit_address.groups())
        base, capacity, unit = EASY522_DEVICE_AREAS['D']
        return (word < capacity and row.type_code == 1 and row.type_text == '' and width == 1
                and row.metadata['trailing_fields_raw'] == [0, 0]
                and row.gvt_retention() is (word >= EASY522_RETAINED_START)
                and address == base + word * unit + bit)
    match = EASY522_DEVICE_ADDRESS.fullmatch(device)
    if match is None:
        return False
    area, start = match.groups()
    base, capacity, unit = EASY522_DEVICE_AREAS[area]
    if address != base + unit * int(start) or address + width > base + unit * capacity:
        return False
    metadata = row.metadata
    if area == 'M':
        bit = int(start)
        if (metadata['trailing_fields_raw'] != [0, 0]
                or row.gvt_retention() is not (bit >= EASY522_RETAINED_START)
                or bit < EASY522_RETAINED_START < bit + width):
            return False
        if row.type_code == 1:
            return width == 1
        if row.type_code != 128 or metadata['array_descriptor_raw'] != [128, 1, width]:
            return False
        try:
            return array_types.from_gvt_row(row) is not None
        except BridgeError:
            return False
    if row.type_code == 128 and metadata['array_descriptor_raw'][1] in _D_ARRAY_ELEMENT_BITS:
        try:
            array = array_types.from_gvt_row(row)
        except BridgeError:
            return False
        return width == _primitive_array_bits(array)
    if row.type_code == 128 and metadata['array_descriptor_raw'][1] == 64:
        try:
            array = array_types.from_gvt_row(row)
            _, stride = registered_structure_layout(array.element_type, definitions)
        except BridgeError:
            return False
        word = int(start)
        return (width == stride * prod(array.dimensions) and metadata['related_type_code'] == 128
                and metadata['trailing_fields_raw'] == [0, 0]
                and row.gvt_retention() is (word >= EASY522_RETAINED_START)
                and not word < EASY522_RETAINED_START < word + width // unit)
    return True


def _primitive_array_bits(array):
    element = scalar_descriptor(array.element_type) if array is not None else None
    bits = EASY522_GVT_SCALAR_BITS.get(element.code) if element is not None else None
    return bits * prod(array.dimensions) if bits is not None else None


def easy522_structure_primitive(row):
    """Return the native type, dimensions and occupied bits of a primitive STRU member."""
    if row.type_code == 128:
        array = array_types.descriptor(row.type_text)
        bits = _primitive_array_bits(array)
        if bits is None or array.canonical != row.type_text:
            return None
        if array.element_type == 'BOOL':
            bits = (bits + 15) // 16 * 16
        return array.canonical, array.dimensions, bits
    bits = EASY522_GVT_SCALAR_BITS.get(row.type_code)
    if bits is None or (row.type_text and (row.type_code, row.type_text) != (4, 'INT')):
        return None
    return tables.TYPES[row.type_code], (), bits


@dataclass(frozen=True)
class StructureMemberAllocation:
    name: str
    type_code: int
    data_type: str
    offset: int
    width: int
    children: Optional[dict]
    array_dimensions: tuple


def structure_layout(structure, ancestors, layouts, *, resolve=None):
    """Read ordered member geometry. A resolver selects the Easy522 recursive profile."""
    key = (ancestors, resolve is not None)
    if key in layouts:
        return layouts[key]
    offset, members = 0, {}
    for row in structure.rows:
        name = row.name.casefold()
        kind = tables.TYPES.get(row.type_code)
        width = EASY522_GVT_SCALAR_BITS.get(row.type_code) if not row.type_text else None
        children, dimensions = None, ()
        context = dict(unsupported_member=row.name)
        if name in members:
            raise FormatRejection('Duplicate structure member.', code='unobserved_structure_members', context=context)
        if width is None and resolve is not None:
            child_type = None
            if row.type_code == 64 and row.type_text.isidentifier():
                kind = child_type = row.type_text
            else:
                try:
                    primitive = easy522_structure_primitive(row)
                    array = array_types.descriptor(row.type_text) if row.type_code == 128 and primitive is None else None
                except FormatRejection:
                    primitive = array = None
                if primitive is not None:
                    kind, dimensions, width = primitive
                elif array is not None and array.canonical == row.type_text and scalar_descriptor(array.element_type) is None:
                    kind, dimensions = array.canonical, array.dimensions
                    child_type = array.element_type
            if child_type is not None:
                child = child_type.casefold()
                if child in ancestors or len(ancestors) >= _MAX_STRUCTURE_DEPTH:
                    raise FormatRejection('Cyclic or excessively deep structure layout.',
                                          code='unobserved_structure_members',
                                          context=dict(context, nested_structure_type=child_type))
                try:
                    definition = resolve(child_type)
                except (BridgeError, OSError) as exc:
                    raise FormatRejection(str(exc), code='structure_definition_unavailable',
                                          context=dict(context, missing_structure_type=child_type)) from exc
                children, element_width = structure_layout(definition, (*ancestors, child), layouts, resolve=resolve)
                width = element_width * prod(dimensions)
        if width is None:
            raise FormatRejection('Unobserved native structure member layout.', code='unobserved_structure_members',
                                  context=dict(context, member_type_code=row.type_code, member_type_text=row.type_text))
        if width != 1:
            offset = (offset + 15) // 16 * 16
        members[name] = StructureMemberAllocation(row.name, row.type_code, kind, offset, width, children, dimensions)
        offset += width
    layout = members, (offset + 15) // 16 * 16
    layouts[key] = layout
    return layout


def registered_structure_layout(name, definitions):
    def resolve(kind):
        return tables.registered_structure_definition(kind, definitions)

    return structure_layout(resolve(name), (name.casefold(),), {}, resolve=resolve)


def _structure_bits(name, definitions):
    if name not in definitions:
        return None
    definition = tables.registered_structure_definition(name, definitions)
    offset = 0
    for member in definition.rows:
        if member.type_code == 128:
            array = array_types.descriptor(member.type_text)
            if array is None or len(array.dimensions) != 1 or array.element_type == 'BOOL':
                return None
            bits = _primitive_array_bits(array)
        else:
            bits = EASY522_GVT_SCALAR_BITS.get(member.type_code) if not member.type_text else None
        if bits is None:
            return None
        if bits != 1:
            offset = (offset + 15) // 16 * 16
        offset += bits
    return (offset + 15) // 16 * 16


def _gvt_retention_area_move(row, previous, address, width, definitions):
    """Verify a saved allocation in the other Easy522 retention area."""
    flags = row.metadata['flags_raw']
    if (flags not in _UNBOUND_AREAS or row.metadata['related_type_code'] != row.type_code
            or row.metadata['trailing_fields_raw'] != [0, 0]):
        return False
    prior_area = _UNBOUND_AREAS.get(0x102 if flags == 0x101 else 0x101)
    if not prior_area[0] <= previous <= prior_area[1] - width:
        return False
    try:
        if row.type_code == 128:
            expected = _primitive_array_bits(array_types.from_gvt_row(row))
        elif row.type_code == 64:
            expected = _structure_bits(row.type_text, definitions)
        else:
            expected = EASY522_GVT_SCALAR_BITS.get(row.type_code) if not row.type_text else None
    except BridgeError:
        return False
    alignment = 1 if row.type_code == 1 else 16
    return expected == width and previous % alignment == address % alignment == 0


def compare_gvt(before, after, allocations, *, structure_definitions=None):
    """Only accept verified DWORD changes at independently parsed row offsets."""
    if len(before) != len(after):
        return None
    original = tables.parse(before, 'gvt')
    current = tables.parse(after, 'gvt')
    if len(original.rows) != len(current.rows):
        return None
    projected = bytearray(before)
    changes = []
    for old, new in zip(original.rows, current.rows):
        if old.name != new.name or old.spans['address_raw'] != new.spans['address_raw']:
            return None
        first, last = old.spans['address_raw']
        if before[first:last] == after[first:last]:
            continue
        previous = old.metadata['address_raw']
        address = new.metadata['address_raw']
        matches = allocations.get(old.name.casefold(), [])
        if len(matches) != 1 or matches[0] is None:
            return None
        name, compiled_address, width = matches[0]
        if name != old.name or compiled_address != address or width <= 0:
            return None
        device = old.metadata['device_address_text']
        retention_area_move = False
        if device:
            if not _bound_gvt_allocation_matches(old, device, previous, address, width, structure_definitions or {}):
                return None
        else:
            area = _UNBOUND_AREAS.get(old.metadata['flags_raw'])
            if area is None or not area[0] <= address <= area[1] - width:
                return None
            if previous != tables.UNALLOCATED_ADDRESS and not area[0] <= previous < area[1]:
                retention_area_move = _gvt_retention_area_move(old, previous, address, width, structure_definitions or {})
                if not retention_area_move:
                    return None
        projected[first:last] = after[first:last]
        change = dict(name=name, before_address_raw=previous, after_address_raw=address,
                      bit_length=width, device_address=device)
        if retention_area_move:
            change['retention_area_reallocation'] = True
        changes.append(change)
    return changes if changes and projected == after else None


def compare_fbi(before, after, allocations):
    """Prove first allocations and address-only moves in the observed FB area."""
    if len(before) != len(after):
        return None
    original = instances.parse(before)['instances']
    current = instances.parse(after)['instances']
    if len(original) != len(current):
        return None
    projected = bytearray(before)
    changes = []
    for old, new in zip(original, current):
        if old == new:
            continue
        name = old['name']
        if old['record_offset'] != new['record_offset'] or name != new['name']:
            return None
        previous, persisted = old['uninterpreted_metadata'], new['uninterpreted_metadata']
        start, end = _UNBOUND_AREAS[0x101]
        old_address = previous['address_raw']
        first_allocation = old_address == tables.UNALLOCATED_ADDRESS and previous['flags_raw'] in (0, 256)
        existing_allocation = previous['flags_raw'] == 256 and old_address % 16 == 0 and start <= old_address < end
        if (previous['device_address_text'] or previous['trailing_fields_raw'] != [0, 0]
                or not (first_allocation or existing_allocation) or persisted['flags_raw'] != 256):
            return None
        matches = allocations.get(name.casefold(), ())
        if len(matches) != 1 or matches[0] is None:
            return None
        symbol, address, width = matches[0]
        if (symbol != name or address != persisted['address_raw'] or width <= 0
                or address % 16 or not start <= address <= end - width):
            return None
        reader = Reader(before, old['record_offset'] + 8, old['record_offset'] + old['record_bytes'])
        reader.string()  # Name
        reader.string()  # Initializer
        position = reader.pos
        projected[position:position + 8] = after[position:position + 8]
        changes.append(dict(name=name, type_name=old['data_type'], before_address_raw=old_address,
                            after_address_raw=address, bit_length=width,
                            before_flags_raw=previous['flags_raw'], after_flags_raw=persisted['flags_raw']))
    return changes if changes and projected == after else None
