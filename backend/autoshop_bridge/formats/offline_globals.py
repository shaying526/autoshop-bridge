"""Pure, evidence-bounded GVT candidates; addresses are allocated by the IDE.

The caller verifies registered type identity, dependency hashes, cross-table
names and backup/conflict protection. No file or desktop access occurs here.
"""

import re
import struct
from math import prod

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import tables
from autoshop_bridge.formats.scalar_types import descriptor
from autoshop_bridge.formats.array_types import descriptor as array_descriptor, from_gvt_row
from autoshop_bridge.formats.st import MAX_NATIVE_SIZE
from autoshop_bridge.projects.identifiers import precheck_addition_names

PROFILE = "gvt-registered-structure-root-unallocated-v1"
RETYPE_SCALARS = {"BOOL": (1, "OFF"), "INT": (16, "0"), "DINT": (32, "0"), "REAL": (32, "0.000000")}
RETYPE_ARRAY_BITS = {name: bits for name, (bits, _) in RETYPE_SCALARS.items()}
RETYPE_ARRAY_BITS.update(BYTE=8, IP=32)
_EMPTY_ARRAY_RUN = re.compile(r"([1-9][0-9]{0,9})\(\)")
_ARRAY_SCALAR = re.compile(r"ON|OFF|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|(?:[0-9]+\.){3}[0-9]+")
_D_WORD = re.compile(r"D(0|[1-9][0-9]{0,3})", re.ASCII)
_D_BASE = 0x00400000
_D_LIMIT = 8000
_D_NUMERIC = frozenset(("INT", "DINT", "REAL"))


def require_d_retype_allocator(registration):
    keys = ("ProjVersion", "GCMModal", "VarAllocVersion")
    if tuple(registration.findtext(key) for key in keys) != ("AutoShop V4.12.0.3", "H6UA16", "1"):
        raise BridgeError("D-bound GVT retype requires the observed AutoShop V4.12.0.3 Easy522 allocator.")


def flat_int_words(row, definitions):
    """Resolve the number of D words in an exact registered flat INT structure."""
    structure = tables.registered_structure_definition(row.type_text, definitions)
    if not all(member.type_code == tables.ADD_TYPES["INT"] and member.type_text in ("", "INT")
               for member in structure.rows):
        raise BridgeError("D-bound GVT structure requires a flat INT layout: " + row.type_text)
    return len(structure.rows)


def _d_retype_range(row, definitions):
    """Recognize observed D-bound, whole-word declaration layouts."""
    kind = row.document()["data_type"]
    dtype = from_gvt_row(row) if row.type_code == 128 else None
    if kind in _D_NUMERIC:
        words = RETYPE_ARRAY_BITS[kind] // 16
    elif dtype and len(dtype.dimensions) == 1 and dtype.element_type in _D_NUMERIC:
        words = dtype.dimensions[0] * RETYPE_ARRAY_BITS[dtype.element_type] // 16
    elif row.type_code == 64:
        words = flat_int_words(row, definitions)
    else:
        raise BridgeError("Unsupported D-bound retype layout: " + row.name)
    address = row.metadata["device_address_text"]
    match = _D_WORD.fullmatch(address)
    if match is None or int(match[1]) + words > _D_LIMIT:
        raise BridgeError("D-bound retype requires a canonical range within D0–D7999: " + row.name)
    first = int(match[1])
    if row.metadata["address_raw"] not in (tables.UNALLOCATED_ADDRESS, _D_BASE + first * 16):
        raise BridgeError("D-bound retype allocation disagrees with the saved device address: " + row.name)
    return first, first + words


def _existing_d_end(row, first, definitions):
    kind = row.document()["data_type"]
    if kind in RETYPE_SCALARS:
        return first + (RETYPE_ARRAY_BITS[kind] + 15) // 16
    if row.type_code == 128:
        dtype = from_gvt_row(row)
        if dtype.element_type in RETYPE_ARRAY_BITS:
            return first + (prod(dtype.dimensions) * RETYPE_ARRAY_BITS[dtype.element_type] + 15) // 16
    if row.type_code == 64 and isinstance(definitions.get(kind), bytes):
        return first + flat_int_words(row, definitions)
    raise BridgeError("Cannot verify D occupancy of {} ({}, {}).".format(row.name, kind, row.metadata["device_address_text"]))


def verify_d_retype_expansions(changes, candidate_tables, definitions):
    """Check new D words against independent registered global declarations."""
    expansions = [(change, change["device_range"]) for change in changes if "device_range" in change
                  and change["device_range"]["after_last"] > change["device_range"]["before_last"]]
    if not expansions:
        return
    parsed = [(file, tables.parse(raw, "gvt").rows) for file, raw in candidate_tables.items()]
    for change, device in expansions:
        first, last = device["before_last"] + 1, device["after_last"]
        for file, rows in parsed:
            for row in rows:
                if (file, row.name) == (change["file"], change["name"]):
                    continue
                address = row.metadata["device_address_text"]
                allocated = row.metadata["address_raw"]
                d_allocation = _D_BASE <= allocated < _D_BASE + _D_LIMIT * 16
                match = re.match(r"D([0-9]+)", address, re.ASCII | re.IGNORECASE)
                if match and int(match[1]) > last and (not d_allocation or (allocated - _D_BASE) // 16 > last):
                    continue
                if not (address.upper().startswith("D") or d_allocation):
                    continue
                if _D_WORD.fullmatch(address) is None or allocated not in (
                    tables.UNALLOCATED_ADDRESS, _D_BASE + int(address[1:]) * 16
                ):
                    raise BridgeError("Cannot verify independent D occupancy of {} in {}.".format(row.name, file))
                start = int(address[1:])
                if first < _existing_d_end(row, start, definitions):
                    raise BridgeError("D-bound retype of {} claims D{}–D{}, overlapping {} in {}.".format(
                        change["name"], first, last, row.name, file))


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


def int_array_explicit_initials(initial, dimensions):
    """Decode explicit INT tokens and omit sparse positions without expanding runs."""
    if not initial:
        return {}
    if len(dimensions) == 1:
        lines = [((), _array_line_body(initial))]
    else:
        lines = [((row,), body) for row, body in enumerate(_array_matrix_bodies(initial, dimensions[0]))]
    values = {}
    for prefix, body in lines:
        for start, _, field, default in _array_line_fields(body, dimensions[-1], allow_empty_slots=True):
            if not default:
                if re.fullmatch(r"[+-]?[0-9]+", field) is None:
                    raise BridgeError("Unsupported explicit GVT INT ARRAY value at {}.".format((*prefix, start)))
                values[(*prefix, start)] = field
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


def _array_retype_patches(row, new, expected):
    current, wanted = from_gvt_row(row), array_descriptor(new)
    if (wanted is None or wanted.canonical != new or current.element_type not in RETYPE_ARRAY_BITS
            or wanted.element_type not in RETYPE_ARRAY_BITS):
        raise BridgeError("GVT ARRAY retype requires an exact supported builtin element and one or two dimensions.")
    prefix, trailer, encoded = tables.gvt_array_definition(wanted)
    expected["uninterpreted_metadata"].update(array_descriptor_raw=prefix, array_trailer_raw=trailer)
    patches = [(row.spans["array_definition"], encoded)]
    initial = array_initializer_after_retype(row.initial_raw, current, wanted)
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
    bound = bool(metadata["device_address_text"])
    layout = "scalar retype" if scalar_retype else "structure retype" if row.type_code == 64 else "resize"
    if (metadata["flags_raw"] not in tables.GVT_RETENTION_FLAGS
            or metadata["trailing_fields_raw"] != [0, 0]):
        raise BridgeError("Unsupported GVT {} layout for {}: device binding or unknown flags/trailer.".format(
            layout, row.name))
    if bound:
        _d_retype_range(row, definitions)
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
        patches.extend(_array_retype_patches(row, new, expected))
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
        _d_retype_range(actual, definitions)
    return candidate


def retype_changes(before, after, operations, definitions=None):
    """Report old and proposed values for explicitly retyped rows."""
    names = {op["name"] for op in operations if op["op"] == "set" and op["field"] == "data_type"
             and op["expected"] != op["value"]}
    if not names:
        return []
    definitions = {} if definitions is None else definitions
    old = {row.name: row for row in tables.parse(before, "gvt").rows}
    result = []
    for new in tables.parse(after, "gvt").rows:
        if new.name in names and new.name in old:
            prior = old[new.name]
            change = dict(name=new.name, before=prior.document(), after=new.document())
            if prior.metadata["device_address_text"]:
                first, before_end = _d_retype_range(prior, definitions)
                _, after_end = _d_retype_range(new, definitions)
                change["device_range"] = dict(first=first, before_last=before_end - 1, after_last=after_end - 1)
            result.append(change)
    return result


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
            if set(op) != {"op", "name", "field", "expected", "value"}:
                raise BridgeError("GVT set requires exact field/baseline/value.")
            if op["field"] == "retention":
                result = _set_retention(table, op)
            elif op["field"] == "data_type":
                result = _set_type(table, op, definitions)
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
