"""Pure, evidence-bounded GVT candidates; addresses are allocated by the IDE.

The caller verifies registered type identity, dependency hashes, cross-table
names and backup/conflict protection. No file or desktop access occurs here.
"""

import re
import struct
from collections import Counter
from ipaddress import IPv4Address
from math import prod

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import gvt_structure_initials, tables
from autoshop_bridge.formats.scalar_types import descriptor
from autoshop_bridge.formats.array_types import descriptor as array_descriptor, from_gvt_row
from autoshop_bridge.formats.compile_allocations import (
    EASY522_DEVICE_AREAS, EASY522_DEVICE_ADDRESS, EASY522_D_BIT_ADDRESS, EASY522_RETAINED_START,
    structure_layout,
)
from autoshop_bridge.formats.st import MAX_NATIVE_SIZE
from autoshop_bridge.projects.identifiers import precheck_addition_names

PROFILE = "gvt-registered-structure-root-unallocated-v1"
RETYPE_SCALARS = {"BOOL": (1, "OFF"), "INT": (16, "0"), "DINT": (32, "0"), "REAL": (32, "0.000000")}
RETYPE_ARRAY_BITS = {name: bits for name, (bits, _) in RETYPE_SCALARS.items()}
RETYPE_ARRAY_BITS.update(BYTE=8, IP=32)
_EMPTY_ARRAY_RUN = re.compile(r"([1-9][0-9]{0,9})\(\)")
_REAL_ARRAY_LITERAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_ARRAY_SCALAR = re.compile(r"ON|OFF|" + _REAL_ARRAY_LITERAL + r"|(?:[0-9]+\.){3}[0-9]+")
_INTEGER_ARRAY_LITERAL = re.compile(r"[+-]?[0-9]+")
_ARRAY_LITERALS = {"BOOL": re.compile(r"ON|OFF"), "INT": _INTEGER_ARRAY_LITERAL, "DINT": _INTEGER_ARRAY_LITERAL,
                   "REAL": re.compile(_REAL_ARRAY_LITERAL), "BYTE": re.compile(r"[0-9]{1,3}"),
                   "IP": re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}")}
_D_WORD = re.compile(r"D(0|[1-9][0-9]{0,3})", re.ASCII)
_D_BASE = 0x00400000
_D_LIMIT = 8000
_D_NUMERIC = frozenset(("INT", "DINT", "REAL"))


def require_bound_retype_allocator(registration):
    keys = ("ProjVersion", "GCMModal", "VarAllocVersion")
    if tuple(registration.findtext(key) for key in keys) != ("AutoShop V4.12.0.3", "H6UA16", "1"):
        raise BridgeError("Bound GVT retype requires the observed AutoShop V4.12.0.3 Easy522 allocator.")


def flat_int_words(row, definitions):
    """Resolve the number of D words in an exact registered flat INT structure."""
    structure = tables.registered_structure_definition(row.type_text, definitions)
    if not all(member.type_code == tables.ADD_TYPES["INT"] and member.type_text in ("", "INT")
               for member in structure.rows):
        raise BridgeError("D-bound GVT structure requires a flat INT layout: " + row.type_text)
    return len(structure.rows)


def _d_structure_words(name, definitions, dependencies=None):
    def resolve(kind):
        definition = tables.registered_structure_definition(kind, definitions)
        if dependencies is not None:
            dependencies.add(kind.casefold())
        return definition

    _, bits = structure_layout(resolve(name), (name.casefold(),), {}, resolve=resolve)
    return bits // 16


def check_bound_structure_retype_dependencies(changes, definitions, edited):
    if not edited:
        return
    roots = {change[stage]['data_type'] for change in changes for stage in ('before', 'after')
             if change[stage]['type_code'] == 64}
    roots.update(array_descriptor(row['data_type']).element_type
                 for change in changes for row in (change['before'], change['after'])
                 if row['type_code'] == 128 and row['uninterpreted_metadata']['array_descriptor_raw'][1] == 64)
    dependencies = set()
    for name in roots:
        _d_structure_words(name, definitions, dependencies)
    overlap = sorted(dependencies & edited)
    if overlap:
        raise BridgeError("Edit a D-bound structure's definition and its root type in separate batches: "
                          + ', '.join(overlap))


def _d_retype_range(row, definitions):
    """Recognize observed D-bound, whole-word declaration layouts."""
    kind = row.document()["data_type"]
    dtype = from_gvt_row(row) if row.type_code == 128 else None
    if kind in _D_NUMERIC:
        words = RETYPE_ARRAY_BITS[kind] // 16
    elif dtype and dtype.element_type in _D_NUMERIC:
        words = prod(dtype.dimensions) * RETYPE_ARRAY_BITS[dtype.element_type] // 16
    elif dtype and row.metadata['array_descriptor_raw'][1] == 64:
        words = prod(dtype.dimensions) * _d_structure_words(dtype.element_type, definitions)
    elif row.type_code == 64:
        words = _d_structure_words(row.type_text, definitions)
    else:
        raise BridgeError("Unsupported D-bound retype layout: " + row.name)
    address = row.metadata["device_address_text"]
    match = _D_WORD.fullmatch(address)
    if match is None or int(match[1]) + words > _D_LIMIT:
        raise BridgeError("D-bound retype requires a canonical range within D0–D7999: " + row.name)
    first = int(match[1])
    if dtype and row.metadata['array_descriptor_raw'][1] == 64:
        if (row.metadata['related_type_code'] != 128 or row.metadata['trailing_fields_raw'] != [0, 0]
                or row.gvt_retention() is not (first >= EASY522_RETAINED_START)):
            raise BridgeError('D-bound structure ARRAY retention or native layout disagrees with the binding: ' + row.name)
    if first < EASY522_RETAINED_START < first + words:
        raise BridgeError('D-bound retype crosses the D999/D1000 retention boundary: ' + row.name)
    if row.metadata["address_raw"] not in (tables.UNALLOCATED_ADDRESS, _D_BASE + first * 16):
        raise BridgeError("D-bound retype allocation disagrees with the saved device address: " + row.name)
    return first, first + words


def _m_retype_range(row, *, independent=False):
    metadata = row.metadata
    array = from_gvt_row(row) if row.type_code == 128 else None
    if array and array.element_type == 'BOOL':
        width = prod(array.dimensions)
    elif independent and row.type_code == 1 and row.type_text in ('', 'BOOL'):
        width = 1
    else:
        raise BridgeError('M-bound resize requires a one- or two-dimensional BOOL array: ' + row.name)
    base, capacity, _ = EASY522_DEVICE_AREAS['M']
    match = EASY522_DEVICE_ADDRESS.fullmatch(metadata['device_address_text'])
    if match is None or match[1] != 'M' or int(match[2]) + width > capacity:
        raise BridgeError('M-bound resize requires a canonical range within M0–M7999: ' + row.name)
    first, end = int(match[2]), int(match[2]) + width
    if first < EASY522_RETAINED_START < end:
        raise BridgeError('M-bound resize crosses the M999/M1000 retention boundary: ' + row.name)
    if (metadata['trailing_fields_raw'] != [0, 0]
            or row.gvt_retention() is not (first >= EASY522_RETAINED_START)):
        raise BridgeError('M-bound declaration retention or trailer disagrees with its device address: ' + row.name)
    if metadata['address_raw'] not in (tables.UNALLOCATED_ADDRESS, base + first):
        raise BridgeError('M-bound resize allocation disagrees with the saved device address: ' + row.name)
    return first, end


def _bound_retype_range(row, definitions):
    if row.metadata['device_address_text'].upper().startswith('M'):
        return _m_retype_range(row)
    return _d_retype_range(row, definitions)


def _existing_d_end(row, first, definitions):
    kind = row.document()["data_type"]
    if kind in RETYPE_SCALARS:
        return first + (RETYPE_ARRAY_BITS[kind] + 15) // 16
    if row.type_code == 128:
        dtype = from_gvt_row(row)
        if dtype.element_type in RETYPE_ARRAY_BITS:
            return first + (prod(dtype.dimensions) * RETYPE_ARRAY_BITS[dtype.element_type] + 15) // 16
        if row.metadata['array_descriptor_raw'][1] == 64:
            return _d_retype_range(row, definitions)[1]
    if row.type_code == 64 and isinstance(definitions.get(kind), bytes):
        return _d_retype_range(row, definitions)[1]
    raise BridgeError("Cannot verify D occupancy of {} ({}, {}).".format(row.name, kind, row.metadata["device_address_text"]))


def verify_bound_retype_expansions(changes, candidate_tables, definitions):
    """Check newly occupied devices against independent registered globals."""
    expansions = [(change, change["device_range"]) for change in changes if "device_range" in change
                  and change["device_range"]["after_last"] > change["device_range"]["before_last"]]
    if not expansions:
        return
    parsed = [(file, tables.parse(raw, "gvt").rows) for file, raw in candidate_tables.items()]
    for change, device in expansions:
        area = device.get('area', 'D')
        base, capacity, unit = EASY522_DEVICE_AREAS[area]
        first, last = device["before_last"] + 1, device["after_last"]
        for file, rows in parsed:
            for row in rows:
                if (file, row.name) == (change["file"], change["name"]):
                    continue
                address = row.metadata["device_address_text"]
                allocated = row.metadata["address_raw"]
                device_allocation = base <= allocated < base + capacity * unit
                match = re.match(area + r"([0-9]+)", address, re.ASCII | re.IGNORECASE)
                if match and int(match[1]) > last and (not device_allocation or (allocated - base) // unit > last):
                    continue
                if not (address.upper().startswith(area) or device_allocation):
                    continue
                if area == 'M':
                    try:
                        _, end = _m_retype_range(row, independent=True)
                    except BridgeError as exc:
                        raise BridgeError(f'Cannot verify independent M occupancy of {row.name} in {file}: {exc}') from exc
                else:
                    word = _D_WORD.fullmatch(address)
                    bit = EASY522_D_BIT_ADDRESS.fullmatch(address)
                    if word and allocated in (tables.UNALLOCATED_ADDRESS, base + int(word[1]) * unit):
                        end = _existing_d_end(row, int(word[1]), definitions)
                    elif (bit and int(bit[1]) < capacity and row.type_code == 1 and row.type_text == ''
                          and row.metadata['related_type_code'] == 1 and row.metadata['trailing_fields_raw'] == [0, 0]
                          and row.gvt_retention() is (int(bit[1]) >= EASY522_RETAINED_START)
                          and allocated in (tables.UNALLOCATED_ADDRESS, base + int(bit[1]) * unit + int(bit[2]))):
                        # A newly acquired D word overlaps any independently bound bit in it.
                        end = int(bit[1]) + 1
                    else:
                        raise BridgeError(f'Cannot verify independent D occupancy of {row.name} in {file}.')
                if first < end:
                    raise BridgeError(f'{area}-bound retype of {change["name"]} claims {area}{first}–{area}{last}, '
                                      f'overlapping {row.name} in {file}.')


def _validate_structure(raw, name):
    # Normal saves of ARRAY/nested-containing roots still serialize only the
    # exact root name and an empty initializer. No child defaults or business
    # dependency graph are constructed; all definition bytes stay frozen by
    # the workflow. Shared flat/default and rename helpers remain strict.
    tables.registered_structure_definition(name, {name: raw})


def _text(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise BridgeError("Expected bounded text without control characters.")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise BridgeError("Invalid Unicode in GVT declaration.") from exc
    if length > 4096:
        raise BridgeError("GVT declaration text exceeds size limit.")


def _set_retention(table, op):
    name = op["name"]
    if type(op["expected"]) is not bool or type(op["value"]) is not bool:
        raise BridgeError("GVT retention set requires Boolean expected and value.")
    row = next((record for record in table.rows if record.name == name), None)
    if row is None:
        raise BridgeError("No exact GVT declaration named {}.".format(name))
    flags = row.metadata["flags_raw"]
    if (flags not in tables.GVT_RETENTION_FLAGS or row.metadata["device_address_text"]
            or row.metadata["trailing_fields_raw"] != [0, 0]):
        raise BridgeError("Unsupported GVT retention layout for {} (flags 0x{:X}, device mapping {}, trailer {}).".format(
            name, flags, bool(row.metadata["device_address_text"]), row.metadata["trailing_fields_raw"]))
    if row.gvt_retention() is not op["expected"]:
        raise BridgeError("GVT retention baseline differs for {}.".format(name))
    offset = row.spans["initial_value"][1]
    desired = next(word for word, enabled in tables.GVT_RETENTION_FLAGS.items() if enabled is op["value"])
    candidate = table.raw[:offset] + struct.pack("<I", desired) + table.raw[offset + 4:]
    after = tables.parse(candidate, "gvt")
    verified = next((record for record in after.rows if record.name == name), None)
    if (verified is None or verified.gvt_retention() is not op["value"]
            or verified.start != row.start or verified.end != row.end
            or dict(row.metadata, flags_raw=desired) != verified.metadata):
        raise BridgeError("GVT retention write failed full native readback for {}.".format(name))
    return candidate


def name_edits(operations):
    return [op for op in operations if isinstance(op, dict) and op.get('op') == 'set' and op.get('field') == 'name']


def _set_name(table, op):
    row = next((record for record in table.rows if record.name == op['name']), None)
    if row is None or row.name != op['expected']:
        raise BridgeError('GVT name baseline differs for {!r}.'.format(op['name']))
    name = op['value']
    if name == row.name:
        return table.raw
    if not tables.identifier(name) or any(record is not row and record.name.casefold() == name.casefold()
                                          for record in table.rows):
        raise BridgeError('Invalid or duplicate GVT variable name: {!r}.'.format(name))
    start, end = row.spans['name']
    if table.raw[start:end] != tables.string(row.name):
        raise BridgeError('Unobserved GVT name encoding for {}.'.format(row.name))
    candidate = table.raw[:start] + tables.string(name) + table.raw[end:]
    current = tables.parse(candidate, 'gvt')
    expected = [dict(record.document(), name=name) if record is row else record.document() for record in table.rows]
    if [record.document() for record in current.rows] != expected:
        raise BridgeError('GVT name edit failed full native readback.')
    return candidate


def _array_line_body(initial):
    if not initial.startswith("[") or not initial.endswith("]"):
        raise BridgeError("Unsupported GVT ARRAY initializer framing for positional trim.")
    return initial[1:-1]


def _array_line_fields(body, count, *, allow_empty_slots=False):
    position = 0
    for field in body.split(", ") if body else ():
        run = _EMPTY_ARRAY_RUN.fullmatch(field)
        default = run is not None or (allow_empty_slots and field == "")
        if not default and not _ARRAY_SCALAR.fullmatch(field):
            raise BridgeError("Unsupported GVT ARRAY initializer field at index {}.".format(position))
        width = int(run.group(1)) if run else 1
        if position + width > count:
            raise BridgeError("GVT ARRAY initializer extends beyond the saved declaration.")
        yield position, width, field, default
        position += width


def _trim_array_line(initial, old_count, new_count):
    body = _array_line_body(initial)
    if not body or new_count >= old_count:
        return initial
    retained = [field for start, width, field, _ in _array_line_fields(body, old_count)
                if start + width <= new_count]
    while retained and _EMPTY_ARRAY_RUN.fullmatch(retained[-1]):
        retained.pop()  # Native output omits trailing default values.
    return "[" + ", ".join(retained) + "]"


def _array_matrix_bodies(initial, row_count):
    if not initial.startswith("[[") or not initial.endswith("]]"):
        raise BridgeError("Unsupported GVT two-dimensional ARRAY initializer framing.")
    rows = initial[2:-2].split("], [")
    if len(rows) > row_count or any("[" in row or "]" in row for row in rows):
        raise BridgeError("Unsupported GVT two-dimensional ARRAY initializer row layout.")
    return rows


def scalar_array_explicit_initials(initial, shape):
    """Decode typed scalar tokens at native coordinates without expanding default runs."""
    literal = _ARRAY_LITERALS.get(shape.element_type)
    if literal is None:
        raise BridgeError("Unobserved GVT ARRAY initializer element type: " + shape.element_type)
    if not initial:
        return {}
    dimensions = shape.dimensions
    if len(dimensions) == 1:
        lines = [((), _array_line_body(initial))]
    else:
        lines = [((row,), body) for row, body in enumerate(_array_matrix_bodies(initial, dimensions[0]))]
    values = {}
    for prefix, body in lines:
        for start, _, field, default in _array_line_fields(body, dimensions[-1], allow_empty_slots=True):
            if default:
                continue
            index = (*prefix, start)
            if literal.fullmatch(field) is None or (shape.element_type == "BYTE" and int(field) > 255):
                raise BridgeError("Unsupported explicit GVT {} ARRAY value at {}.".format(shape.element_type, index))
            if shape.element_type == "IP":
                try:
                    IPv4Address(field)
                except ValueError as exc:
                    raise BridgeError("Unsupported explicit GVT IP ARRAY value at {}.".format(index)) from exc
            values[index] = field
    return values


def array_initializer_after_retype(initial, current, wanted):
    """Mirror AutoShop's reset or positional trim of a saved primitive ARRAY."""
    if not initial or current == wanted:
        return initial
    if current.element_type != wanted.element_type or len(current.dimensions) != len(wanted.dimensions):
        return ""
    if all(new >= old for old, new in zip(current.dimensions, wanted.dimensions)):
        return initial
    if len(current.dimensions) == 1:
        trimmed = _trim_array_line(initial, current.dimensions[0], wanted.dimensions[0])
        return "" if trimmed == "[]" else trimmed
    old_rows, old_columns = current.dimensions
    new_rows, new_columns = wanted.dimensions
    rows = _array_matrix_bodies(initial, old_rows)
    retained = [_trim_array_line("[" + row + "]", old_columns, new_columns) for row in rows[:new_rows]]
    while retained and retained[-1] == "[]":
        retained.pop()
    return "[" + ", ".join(retained) + "]" if retained else ""


def _array_retype_patches(row, new, expected, definitions, initial_migration=None):
    current, wanted = from_gvt_row(row), array_descriptor(new)
    if wanted is None or wanted.canonical != new:
        raise BridgeError('GVT ARRAY retype requires an exact element type and one or two dimensions.')
    if row.metadata['array_descriptor_raw'][1] == 64:
        if not _D_WORD.fullmatch(row.metadata['device_address_text']):
            raise BridgeError('GVT structure ARRAY retype requires the observed D-bound layout: ' + row.name)
        if descriptor(wanted.element_type) is not None:
            raise BridgeError('GVT structure ARRAY retype requires a registered structure element: ' + row.name)
        tables.registered_structure_definition(wanted.element_type, definitions)
        expected['type_text_raw'] = wanted.element_type
        initial = row.initial_raw
        if initial_migration is not None:
            migrate = gvt_structure_initials.INITIAL_MIGRATIONS[initial_migration]
            initial, _ = migrate(initial, current, wanted, definitions, row.name)
        elif initial and current != wanted:
            initial = gvt_structure_initials.resize(initial, current, wanted, definitions, row.name)
    else:
        if current.element_type not in RETYPE_ARRAY_BITS or wanted.element_type not in RETYPE_ARRAY_BITS:
            raise BridgeError('GVT ARRAY retype requires an exact supported builtin element.')
        initial = array_initializer_after_retype(row.initial_raw, current, wanted)
    prefix, trailer, encoded = tables.gvt_array_definition(wanted)
    expected["uninterpreted_metadata"].update(array_descriptor_raw=prefix, array_trailer_raw=trailer)
    patches = [(row.spans["array_definition"], encoded)]
    if initial != row.initial_raw:
        patches.append((row.spans["initial_value"], tables.string(initial)))
        expected["initial_value_raw"] = initial
    return patches


def _set_type(table, op, definitions):
    old, new = op["expected"], op["value"]
    if not isinstance(old, str) or not isinstance(new, str):
        raise BridgeError("GVT type edit requires exact string type names.")
    scalar_retype = old in RETYPE_SCALARS and new in RETYPE_SCALARS
    row = next((record for record in table.rows if record.name == op["name"]), None)
    if (row is None or row.document()["data_type"] != old
            or (scalar_retype and (row.type_code != tables.ADD_TYPES[old] or row.type_text))):
        raise BridgeError("GVT type baseline differs for {}.".format(op["name"]))
    metadata = row.metadata
    if 'initial_migration' in op and (row.type_code != 128 or metadata['array_descriptor_raw'][1] != 64):
        raise BridgeError('Initial migration requires a D-bound named structure ARRAY: ' + row.name)
    bound = bool(metadata["device_address_text"])
    layout = "scalar retype" if scalar_retype else "structure retype" if row.type_code == 64 else "resize"
    if (metadata["flags_raw"] not in tables.GVT_RETENTION_FLAGS
            or metadata["trailing_fields_raw"] != [0, 0]):
        raise BridgeError("Unsupported GVT {} layout for {}: device binding or unknown flags/trailer.".format(
            layout, row.name))
    if bound:
        _bound_retype_range(row, definitions)
    expected = row.document()
    expected.update(data_type=new, uninterpreted_metadata=dict(metadata, address_raw=tables.UNALLOCATED_ADDRESS))
    patches = [(row.spans["address_raw"], struct.pack("<I", tables.UNALLOCATED_ADDRESS))]
    if scalar_retype:
        code = tables.ADD_TYPES[new]
        _, initial = RETYPE_SCALARS[new]
        patches.extend([((row.start, row.start + 8), struct.pack("<II", code, code)),
                        (row.spans["initial_value"], tables.string(initial))])
        expected.update(type_code=code, initial_value_raw=initial)
        expected["uninterpreted_metadata"]["related_type_code"] = code
    elif row.type_code == 64:
        for name in (old, new):
            if name not in definitions or descriptor(name) is not None:
                raise BridgeError("GVT structure retype requires an exact registered STRU: " + name)
            tables.registered_structure_definition(name, definitions)
        # A normal structure selection clears the explicit member initializer,
        # including for a replacement with identical members and width.
        patches.extend([(row.spans["type_text"], tables.string(new)),
                        (row.spans["initial_value"], tables.string(""))])
        expected.update(type_text_raw=new, initial_value_raw="")
    elif row.type_code == 128:
        patches.extend(_array_retype_patches(row, new, expected, definitions, op.get('initial_migration')))
    else:
        scalar = descriptor(new)
        if row.type_code != 2048 or scalar is None or scalar.code != 2048 or scalar.canonical != new:
            raise BridgeError("GVT retype requires supported scalars, registered structures, STRING, or ARRAY types.")
        expected["type_text_raw"] = new
        patches.append((row.spans["type_text"], tables.string(new)))
    if old == new:
        return table.raw
    candidate = table.raw
    for (start, end), replacement in sorted(patches, reverse=True):
        candidate = candidate[:start] + replacement + candidate[end:]
    verified = tables.parse(candidate, "gvt")
    actual = next((record for record in verified.rows if record.name == row.name), None)
    if (actual is None or actual.document() != expected or len(verified.rows) != len(table.rows)
            or any(table.raw[a.start:a.end] != candidate[b.start:b.end]
                   for a, b in zip(table.rows, verified.rows) if a is not row)):
        raise BridgeError("GVT type edit failed native readback for {}.".format(row.name))
    if bound:
        _bound_retype_range(actual, definitions)
    return candidate


def retype_changes(before, after, operations, definitions=None):
    """Report old and proposed values for explicitly retyped rows."""
    names = {op["name"] for op in operations if op["op"] == "set" and op["field"] == "data_type"
             and op["expected"] != op["value"]}
    if not names:
        return []
    migrations = {op['name']: (position, op['initial_migration']) for position, op in enumerate(operations)
                  if 'initial_migration' in op}
    definitions = {} if definitions is None else definitions
    old = {row.name: row for row in tables.parse(before, "gvt").rows}
    result = []
    for new in tables.parse(after, "gvt").rows:
        if new.name in names and new.name in old:
            prior = old[new.name]
            change = dict(name=new.name, before=prior.document(), after=new.document())
            if new.name in migrations:
                position, strategy = migrations[new.name]
                migrate = gvt_structure_initials.INITIAL_MIGRATIONS[strategy]
                original_shape, new_shape = from_gvt_row(prior), from_gvt_row(new)
                initial = prior.initial_raw
                for edit in structure_initial_edits(operations[:position]):
                    if edit['name'] == new.name:
                        initial = _edit_structure_member(initial, original_shape, definitions, edit)
                expected, change['initial_migration'] = migrate(
                    initial, original_shape, new_shape, definitions, new.name)
                for edit in structure_initial_edits(operations[position + 1:]):
                    if edit['name'] == new.name:
                        expected = _edit_structure_member(expected, new_shape, definitions, edit)
                if expected != new.initial_raw:
                    raise BridgeError('GVT migrated initializer differs from the candidate: ' + new.name)
            if prior.metadata["device_address_text"]:
                first, before_end = _bound_retype_range(prior, definitions)
                _, after_end = _bound_retype_range(new, definitions)
                device = dict(first=first, before_last=before_end - 1, after_last=after_end - 1)
                if prior.metadata['device_address_text'].startswith('M'):
                    device['area'] = 'M'
                change['device_range'] = device
            result.append(change)
    return result


def structure_initial_edits(operations):
    return [op for op in operations if op.get('op') == 'set' and op.get('field') == 'initial_value'
            and any(key in op for key in ('member', 'index', 'inner_index'))]


def structure_initial_review(op):
    review = dict(name=op['name'], index=op['index'], member=op['member'], before=op['expected'], after=op['value'])
    if 'inner_index' in op:
        review['inner_index'] = op['inner_index']
    return review


def _edit_structure_member(initial, shape, definitions, op):
    return gvt_structure_initials.edit_member(initial, shape, definitions, op['name'], op['index'], op['member'],
                                              op['expected'], op['value'], inner_index=op.get('inner_index'))


def _set_structure_member(table, op, definitions):
    rows = [row for row in table.rows if row.name == op['name']]
    if (len(rows) != 1 or rows[0].type_code != 128 or rows[0].metadata['array_descriptor_raw'][1] != 64):
        raise BridgeError('Member initialization requires one exact GVT named structure ARRAY declaration.')
    row = rows[0]
    _d_retype_range(row, definitions)
    if op['value'] is not None:
        _text(op['value'])
    shape = from_gvt_row(row)
    initial = _edit_structure_member(row.initial_raw, shape, definitions, op)
    first, last = row.spans['initial_value']
    candidate = table.raw[:first] + tables.string(initial) + table.raw[last:]
    after, = [item for item in tables.parse(candidate, 'gvt').rows if item.name == row.name]
    if after.document() != dict(row.document(), initial_value_raw=initial):
        raise BridgeError('Structure ARRAY member edit changed protected declaration fields.')
    return candidate


def move_gvt_names(names, name, position):
    if len(position) != 1 or not isinstance(name, str):
        raise BridgeError("GVT placement requires an exact name and one before/after anchor.")
    side, anchor = next(iter(position.items()))
    if len({entry.casefold() for entry in names}) != len(names):
        raise BridgeError("GVT placement requires unambiguous declaration names.")
    if (side not in ("before", "after") or not isinstance(anchor, str)
            or anchor not in names or name not in names or anchor == name):
        raise BridgeError("GVT placement requires two distinct, exact declaration names in the current table.")
    reordered = [entry for entry in names if entry != name]
    reordered.insert(reordered.index(anchor) + (side == "after"), name)
    return reordered


def _move_record(table, name, position):
    names = move_gvt_names([row.name for row in table.rows], name, position)
    by_name = {row.name: row for row in table.rows}
    records = [table.raw[by_name[value].start:by_name[value].end] for value in names]
    boundary = table.count_offset + 4
    candidate = table.raw[:boundary] + b"".join(records)
    verified = tables.parse(candidate, "gvt")
    if ([row.name for row in verified.rows] != names
            or [candidate[row.start:row.end] for row in verified.rows] != records):
        raise BridgeError("GVT placement failed complete native record readback.")
    return candidate


def rebuild(raw, operations, structure_definitions=None):
    """Build exact GVT set, add and record placement candidates.

    Structure additions require initial_value=null, producing the observed empty
    native initializer. They use flags 257, address FFFFFFFF, no device mapping,
    zero trailing fields and exact type name. Allocation is never copied.
    """
    if not isinstance(operations, list) or not 1 <= len(operations) <= 32:
        raise BridgeError("Expected 1..32 explicit GVT operations.")
    try:
        precheck_addition_names(dict(schema=1, operations=operations))
    except UnicodeError as exc:
        raise BridgeError("Invalid Unicode in GVT declaration.") from exc
    definitions = {} if structure_definitions is None else structure_definitions
    if not isinstance(definitions, dict):
        raise BridgeError("Expected exact structure name/bytes mapping.")
    renamed = {name for op in name_edits(operations) for name in (op.get('name'), op.get('value')) if isinstance(name, str)}
    if any(isinstance(op, dict) and op.get('op') == 'set' and op.get('field') == 'data_type'
           and isinstance(op.get('name'), str) and op['name'] in renamed for op in operations):
        raise BridgeError('Use separate plans for GVT renaming and retyping the same declaration to verify the address change.')
    type_edits = Counter(op['name'] for op in operations if isinstance(op, dict) and op.get('op') == 'set'
                         and op.get('field') == 'data_type' and isinstance(op.get('name'), str))
    result = raw
    for op in operations:
        table = tables.parse(result, "gvt")
        if not isinstance(op, dict):
            raise BridgeError("GVT operation must be an object.")
        position = {key: op[key] for key in ("before", "after") if key in op}
        if op.get("op") == "add":
            if set(op) - position.keys() != {"op", "name", "data_type", "comment", "initial_value"}:
                raise BridgeError("GVT add requires exact declaration fields and optional before/after anchor.")
            for key in ("name", "data_type", "comment"):
                _text(op[key])
            if not tables.identifier(op["name"]) or any(
                    row.name.casefold() == op["name"].casefold() for row in table.rows):
                raise BridgeError("Invalid/duplicate GVT variable name.")
            scalar = descriptor(op["data_type"])
            array = array_descriptor(op["data_type"]) if scalar is None else None
            if scalar is None and array is None:
                name = op["data_type"]
                if name not in definitions or op["initial_value"] is not None:
                    raise BridgeError("Structure add requires a known definition and null initializer.")
                _validate_structure(definitions[name], name)
                if len(table.rows) >= 4096:
                    raise BridgeError("GVT row limit exceeded.")
                record = (struct.pack("<II", 64, 64) + tables.string(op["name"])
                          + tables.string("") + struct.pack("<II", 257, 0xFFFFFFFF)
                          + tables.string(op["comment"]) + b"\xff\xfe\xff\0"
                          + struct.pack("<II", 0, 0) + tables.string(name))
                pos = table.count_offset
                result = (result[:pos] + struct.pack("<I", len(table.rows) + 1)
                          + result[pos + 4:] + record)
            else:
                if array is None:
                    _text(op["initial_value"])
                declaration = {key: value for key, value in op.items() if key not in position}
                result = table.rebuild([declaration], structure_definitions=definitions)
        elif op.get("op") == "move":
            if set(op) - position.keys() != {"op", "name"}:
                raise BridgeError("GVT move requires op/name and one before/after anchor.")
            result = _move_record(table, op["name"], position)
        elif op.get("op") == "set":
            fields = {"op", "name", "field", "expected", "value"}
            member_edit = bool(structure_initial_edits([op]))
            if member_edit:
                fields.update(('index', 'member'))
                if 'inner_index' in op:
                    if not isinstance(op['inner_index'], list):
                        raise BridgeError('GVT inner_index must be a list of zero-based coordinates.')
                    fields.add('inner_index')
            if 'initial_migration' in op:
                strategy = op['initial_migration']
                if not isinstance(strategy, str) or strategy not in gvt_structure_initials.INITIAL_MIGRATIONS:
                    options = ', '.join(gvt_structure_initials.INITIAL_MIGRATIONS)
                    raise BridgeError('initial_migration must be one of: ' + options + '.')
                if op.get('field') != 'data_type' or not isinstance(op.get('name'), str) or type_edits[op['name']] != 1:
                    raise BridgeError('initial_migration requires one data_type edit for the named declaration.')
                fields.add('initial_migration')
            if set(op) != fields:
                raise BridgeError("GVT set requires exact field/baseline/value.")
            if op["field"] == "retention":
                result = _set_retention(table, op)
            elif op["field"] == "data_type":
                result = _set_type(table, op, definitions)
            elif member_edit:
                result = _set_structure_member(table, op, definitions)
            elif op['field'] == 'name':
                _text(op['value'])
                result = _set_name(table, op)
            else:
                _text(op["value"])
                result = table.rebuild([op])
        else:
            raise BridgeError("Unsupported GVT operation.")
        if len(result) > MAX_NATIVE_SIZE:
            raise BridgeError("GVT result exceeds size limit.")
        after = tables.parse(result, "gvt")
        if result[:table.count_offset] != table.raw[:table.count_offset]:
            raise BridgeError("GVT opaque envelope changed.")
        if op["op"] == "add":
            if len(after.rows) != len(table.rows) + 1 or any(
                    table.raw[a.start:a.end] != result[b.start:b.end]
                    for a, b in zip(table.rows, after.rows)):
                raise BridgeError("GVT addition changed existing records.")
            if position:
                result = _move_record(after, op["name"], position)
    return result
