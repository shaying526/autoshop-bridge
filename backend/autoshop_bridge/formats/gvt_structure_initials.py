"""Read and edit observed D-bound GVT structure ARRAY initializers."""

from decimal import Decimal, InvalidOperation
from itertools import zip_longest
import re
from math import prod

from autoshop_bridge.errors import FormatRejection
from autoshop_bridge.formats import array_types, tables
from autoshop_bridge.formats.compile_allocations import easy522_structure_primitive, registered_structure_layout


_FIELD = re.compile(r'([^\W\d]\w*):=')
_REPEAT = re.compile(r'([1-9][0-9]{0,9})\(')
_INTEGER = re.compile(r'[+-]?[0-9]+')
_LITERAL = {
    1: re.compile(r'ON|OFF'),
    4: _INTEGER,
    16: _INTEGER,
    32: re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?'),
}


class _InitialReader:
    def __init__(self, text, definitions, variable):
        self.text, self.pos = text, 0
        self.definitions, self.variable = definitions, variable
        self.fields = {}

    def reject(self, reason):
        raise FormatRejection('Unobserved GVT structure ARRAY initializer for {} at character {}: {}.'.format(
            self.variable, self.pos, reason), code='gvt_structure_array_initial_unobserved',
            context=dict(name=self.variable, offset=self.pos, field='initial_value_raw', reason=reason))

    def take(self, token):
        if not self.text.startswith(token, self.pos):
            self.reject('expected ' + repr(token[:40]))
        self.pos += len(token)

    def starts(self, token):
        return self.text.startswith(token, self.pos)

    def match(self, pattern):
        match = pattern.match(self.text, self.pos)
        if match is not None:
            self.pos = match.end()
        return match

    def members(self, structure):
        if structure not in self.fields:
            definition = tables.registered_structure_definition(structure, self.definitions)
            self.fields[structure] = {row.name.casefold(): row for row in definition.rows}
        return self.fields[structure]

    def primitive_array(self, member):
        profile = easy522_structure_primitive(member)
        if profile is None:
            self.reject('unsupported ARRAY member descriptor for ' + member.name)
        native_type, dimensions, _ = profile
        pattern = _LITERAL[tables.ADD_TYPES[native_type.split('[', 1)[0]]]

        def read_value():
            literal = self.match(pattern)
            return literal[0] if literal else ''

        start = self.pos
        self.array_rows(dimensions, read_value)
        return self.text[start:self.pos]

    def element(self, structure, leaves=None, prefix=()):
        start = self.pos
        self.take('(')
        members, seen = self.members(structure), set()
        while not self.starts(')'):
            match = self.match(_FIELD)
            name = match[1].casefold() if match else ''
            if name not in members or name in seen:
                self.reject('unknown or duplicate member in ' + structure)
            seen.add(name)
            member = members[name]
            path = (*prefix, member.name)
            if member.type_code == 64:
                self.element(member.type_text, leaves, path)
            elif member.type_code == 128:
                if self.starts('['):
                    value = self.primitive_array(member)
                    if leaves is not None:
                        leaves[path] = (member.type_text, value)
                elif not self.starts('\x07'):
                    self.reject('unsupported initializer for ARRAY member ' + member.name)
            else:
                value = self.match(_LITERAL[member.type_code]) if member.type_code in _LITERAL else None
                # AutoShop keeps the DINT field and its comment after clearing the cell.
                cleared_dint = member.type_code == tables.ADD_TYPES['DINT'] and self.starts('\x07')
                if value is None and not cleared_dint:
                    self.reject('unsupported member value for ' + member.name)
                if leaves is not None and value is not None:
                    leaves[path] = (member.type_code, value[0])
            # Fresh nested structures and inner arrays can omit the parent
            # annotation. An annotation present on either must still match.
            if member.type_code not in (64, 128) or self.starts('\x07'):
                self.take('\x07' + member.comment)
            if self.starts(')'):
                break
            self.take(', ')
        self.take(')')
        return self.text[start:self.pos]

    def row(self, width, read_value):
        self.take('[')
        slots = []
        total = 0
        while not self.starts(']'):
            start = self.pos
            repeat = self.match(_REPEAT)
            count = int(repeat[1]) if repeat else 1
            element = read_value()
            if repeat:
                self.take(')')
            elif not element and not self.starts(', '):
                self.reject('expected an element or empty slot')
            total += count
            if total > width:
                self.reject('initializer extends beyond the registered row length')
            slots.append((count, element, self.text[start:self.pos]))
            if self.starts(']'):
                break
            self.take(', ')
        self.take(']')
        return slots

    def array_rows(self, dimensions, read_value):
        if len(dimensions) == 1:
            return [self.row(dimensions[0], read_value)]
        rows = []
        self.take('[')
        while not self.starts(']'):
            if len(rows) >= dimensions[0]:
                self.reject('initializer extends beyond the registered matrix rows')
            rows.append(self.row(dimensions[1], read_value))
            if self.starts(']'):
                break
            self.take(', ')
        self.take(']')
        return rows


def _trim_row(slots, width):
    kept = []
    for count, element, raw in slots:
        if width <= 0:
            break
        if count > width:
            raw = element if width == 1 else '{}({})'.format(width, element)
        kept.append((element, raw))
        width -= count
    while kept and kept[-1][0] == '':
        kept.pop()
    return '[' + ', '.join(raw for _, raw in kept) + ']'


def _read_rows(reader, current):
    def read_value():
        return reader.element(current.element_type) if reader.starts('(') else ''

    rows = reader.array_rows(current.dimensions, read_value)
    if reader.pos != len(reader.text):
        reader.reject('trailing data after the outer ARRAY initializer')
    return rows


def _primitive_array_key(text, native_type):
    shape = array_types.descriptor(native_type)
    reader = _InitialReader(text, {}, native_type)
    pattern = _LITERAL[tables.ADD_TYPES[shape.element_type]]

    def read_value():
        match = reader.match(pattern)
        return match[0] if match else ''

    runs = []
    for row, slots in enumerate(reader.array_rows(shape.dimensions, read_value)):
        column = 0
        for count, value, _ in slots:
            if value:
                if runs and runs[-1][0] == row and runs[-1][2:] == (column, value):
                    runs[-1] = (row, runs[-1][1], column + count, value)
                else:
                    runs.append((row, column, column + count, value))
            column += count
    if reader.pos != len(reader.text):
        reader.reject('trailing data after the primitive ARRAY initializer')
    return runs


def _member_boundaries(text, shape, definitions, variable):
    if not text:
        return []
    reader = _InitialReader(text, definitions, variable)
    cache, rows = {}, []
    for slots in _read_rows(reader, shape):
        boundaries = {}
        column = 0
        for count, element, _ in slots:
            if element:
                if element not in cache:
                    leaves = {}
                    _InitialReader(element, definitions, variable).element(shape.element_type, leaves)
                    cache[element] = {'.'.join(path): (value, _primitive_array_key(value, kind)
                                     if isinstance(kind, str) else value) for path, (kind, value) in leaves.items()}
                boundaries[column] = cache[element]
                boundaries[column + count] = {}
            column += count
        rows.append(boundaries)
    return rows


def compare_members(saved, editor, saved_shape, editor_shape, definitions, variable):
    """Report explicit member changes by coordinate without expanding repeated elements."""
    if (saved_shape.element_type != editor_shape.element_type
            or len(saved_shape.dimensions) != len(editor_shape.dimensions)):
        raise ValueError('Structure ARRAY member comparison requires the same element type and rank.')
    tables.registered_structure_definition(saved_shape.element_type, definitions)
    before = _member_boundaries(saved, saved_shape, definitions, variable)
    after = _member_boundaries(editor, editor_shape, definitions, variable)
    runs = []
    for row, (old, new) in enumerate(zip_longest(before, after, fillvalue={})):
        boundaries = sorted(old.keys() | new.keys())
        previous, current = {}, {}
        for start, end in zip(boundaries, boundaries[1:]):
            previous, current = old.get(start, previous), new.get(start, current)
            members = []
            for path in sorted(previous.keys() | current.keys()):
                saved_raw, saved_key = previous.get(path, (None, None))
                editor_raw, editor_key = current.get(path, (None, None))
                if saved_key != editor_key:
                    members.append(dict(path=path, saved=saved_raw, editor=editor_raw))
            if members:
                index = [start] if len(saved_shape.dimensions) == 1 else [row, start]
                runs.append(dict(index=index, count=end - start, members=members))
    return runs


def member_type(layout, path):
    parts = path.casefold().split('.')
    for parent in parts[:-1]:
        layout = layout[parent].children
    return layout[parts[-1]].data_type


def _editor_scalar_value(dtype, value):
    if dtype == 'BOOL':
        return value or 'OFF'
    try:
        return Decimal(value or '0')
    except InvalidOperation:
        return value


def primitive_array_editor_runs(text, native_type):
    """Keep only explicitly nondefault values at bounded inner-array coordinates."""
    if not text:
        return []
    dtype = array_types.descriptor(native_type).element_type
    default = _editor_scalar_value(dtype, None)
    return [run for run in _primitive_array_key(text, native_type) if _editor_scalar_value(dtype, run[3]) != default]


def _editor_array_value(text, native_type):
    dtype = array_types.descriptor(native_type).element_type
    runs = []
    for row, start, end, value in primitive_array_editor_runs(text, native_type):
        value = _editor_scalar_value(dtype, value)
        if runs and runs[-1][0] == row and runs[-1][2:] == (start, value):
            runs[-1] = (row, runs[-1][1], end, value)
        else:
            runs.append((row, start, end, value))
    return runs


def editor_migration_differences(planned, observed, shape, definitions, variable):
    """Compare typed initializer values when the editor materializes default slots."""
    layout, _ = registered_structure_layout(shape.element_type, definitions)

    def equivalent(path, left, right):
        dtype = member_type(layout, path)
        if dtype in ('BOOL', 'INT', 'DINT', 'REAL'):
            return _editor_scalar_value(dtype, left) == _editor_scalar_value(dtype, right)
        if array_types.descriptor(dtype) is not None:
            return _editor_array_value(left, dtype) == _editor_array_value(right, dtype)
        return False

    changes = []
    for run in compare_members(planned, observed, shape, shape, definitions, variable):
        members = [change for change in run['members']
                   if not equivalent(change['path'], change['saved'], change['editor'])]
        if members:
            changes.append(dict(run, members=members))
    return changes


def resize(text, current, wanted, definitions, variable):
    """Preserve recorded member data at every coordinate inside the new shape."""
    reader = _InitialReader(text, definitions, variable)
    if current.element_type != wanted.element_type:
        reader.reject('changing element type with a saved initializer requires explicit migration')
    if len(current.dimensions) != len(wanted.dimensions):
        reader.reject('changing rank with a saved initializer requires explicit migration')
    rows = _read_rows(reader, current)
    if all(new >= old for old, new in zip(current.dimensions, wanted.dimensions)):
        return text
    new_rows, new_columns = (1, wanted.dimensions[0]) if len(wanted.dimensions) == 1 else wanted.dimensions
    retained = [_trim_row(row, new_columns) for row in rows[:new_rows]]
    while retained and retained[-1] == '[]':
        retained.pop()
    if not retained:
        return ''
    return retained[0] if len(current.dimensions) == 1 else '[' + ', '.join(retained) + ']'


def _coordinate(offset, dimensions):
    return [offset] if len(dimensions) == 1 else list(divmod(offset, dimensions[-1]))


def _render_migrated_rows(runs, dimensions):
    columns = dimensions[-1]
    rows = []
    for offset, count, element in runs:
        while count:
            row_index, column = divmod(offset, columns)
            while len(rows) <= row_index:
                rows.append(([], 0))
            slots, occupied = rows[row_index]
            if column > occupied:
                slots.append('{}()'.format(column - occupied))
            written = min(count, columns - column)
            slots.append(element if written == 1 else '{}({})'.format(written, element))
            rows[row_index] = slots, column + written
            offset += written
            count -= written
    rendered = ['[' + ', '.join(slots) + ']' for slots, _ in rows]
    if not rendered:
        return ''
    return rendered[0] if len(dimensions) == 1 else '[' + ', '.join(rendered) + ']'


def migrate_row_major(text, current, wanted, definitions, variable):
    """Move serialized element values to the same linear offsets after a rank change."""
    reader = _InitialReader(text, definitions, variable)
    if current.element_type != wanted.element_type or len(current.dimensions) == len(wanted.dimensions):
        reader.reject('row_major requires a rank change with the same element type')
    if not text:
        reader.reject('row_major requires a saved initializer')
    runs, retained, removed = [], [], []
    destination_count = prod(wanted.dimensions)
    for row_index, slots in enumerate(_read_rows(reader, current)):
        offset = row_index * current.dimensions[-1]
        for count, element, _ in slots:
            kept = min(count, max(0, destination_count - offset))
            if element and kept:
                runs.append((offset, kept, element))
                retained.append(dict(linear_start=offset, source_start=_coordinate(offset, current.dimensions),
                                     target_start=_coordinate(offset, wanted.dimensions), count=kept))
            if element and kept < count:
                first_removed = offset + kept
                removed.append(dict(linear_start=first_removed, source_start=_coordinate(first_removed, current.dimensions),
                                    count=count - kept))
            offset += count
    result = _render_migrated_rows(runs, wanted.dimensions)
    if result:
        _read_rows(_InitialReader(result, definitions, variable), wanted)
    review = dict(strategy='row_major', source_dimensions=list(current.dimensions),
                  target_dimensions=list(wanted.dimensions), retained_runs=retained, removed_runs=removed)
    return result, review


def _member_key(path):
    return tuple(part.casefold() for part in path)


def _matching_element(element, source, target, definitions, variable):
    reader = _InitialReader(element, definitions, variable)
    leaves = {}
    reader.element(source, leaves)
    by_key = {_member_key(path): value for path, value in leaves.items()}
    rendered, target_members, kept, defaulted = _render_members(reader, target, by_key)
    removed = [dict(path='.'.join(path), reason='type_changed' if _member_key(path) in target_members else 'missing_member')
               for path in leaves if _member_key(path) not in kept]
    return rendered, dict(retained_members=list(kept.values()), removed_members=removed, defaulted_members=defaulted)


def _render_members(reader, target, by_key):
    target_members, kept, defaulted = {}, {}, []

    def render(structure, prefix):
        fields = []
        for member in sorted(reader.members(structure).values(), key=lambda row: row.name.upper()):
            path = (*prefix, member.name)
            key = _member_key(path)
            label = '.'.join(path)
            if member.type_code == 64:
                value = render(member.type_text, path)
            else:
                native_type = member.type_text if member.type_code == 128 else member.type_code
                target_members[key] = native_type
                source_value = by_key.get(key)
                if source_value is None or source_value[0] != native_type:
                    defaulted.append(label)
                    continue
                value = source_value[1]
                kept[key] = label
            if value:
                fields.append(member.name.upper() + ':=' + value + '\x07' + member.comment)
        return '(' + ', '.join(fields) + ')' if fields else ''

    return render(target, ()), target_members, kept, defaulted


def primitive_initial_matches(dtype, observed, expected):
    """Match an observed primitive cell, treating an empty slot as its typed default."""
    pattern = _LITERAL[tables.ADD_TYPES[dtype]]
    if observed not in (None, '') and (not isinstance(observed, str) or not pattern.fullmatch(observed)):
        return False
    return _editor_scalar_value(dtype, observed) == _editor_scalar_value(dtype, expected)


def _initializer_offset(reader, index, dimensions, label):
    if (not isinstance(index, list) or len(index) != len(dimensions)
            or any(type(part) is not int or not 0 <= part < limit for part, limit in zip(index, dimensions))):
        reader.reject('expected a zero-based {} within the declared dimensions'.format(label))
    return index[0] if len(index) == 1 else index[0] * dimensions[-1] + index[1]


def _without_initializer(runs, offset):
    selected, retained = None, []
    for start, count, element in runs:
        end = start + count
        if start <= offset < end:
            selected = element
            if start < offset:
                retained.append((start, offset - start, element))
            if offset + 1 < end:
                retained.append((offset + 1, end - offset - 1, element))
        else:
            retained.append((start, count, element))
    return selected, retained


def _edit_inner_initializer(reader, text, native_type, shape, offset, member, expected, value):
    width = shape.dimensions[-1]

    def runs(initial):
        return [(row * width + start, end - start, literal)
                for row, start, end, literal in _primitive_array_key(initial, native_type)] if initial else []

    present, retained = _without_initializer(runs(text), offset)
    if not primitive_initial_matches(shape.element_type, present, expected):
        reader.reject('inner ARRAY element initializer baseline differs for ' + member)
    if present == value:
        return text
    modified = [*retained, (offset, 1, value)] if value is not None else retained
    encoded = _render_migrated_rows(sorted(modified), shape.dimensions)
    after, untouched = _without_initializer(runs(encoded), offset)
    if after != value or untouched != retained:
        reader.reject('inner ARRAY edit failed complete element readback for ' + member)
    return encoded or None


def edit_member(text, shape, definitions, variable, index, member, expected, value, *, inner_index=None):
    """Change one scalar member or primitive ARRAY cell and preserve all other values."""
    reader = _InitialReader(text, definitions, variable)
    offset = _initializer_offset(reader, index, shape.dimensions, 'index')
    label = 'scalar member' if inner_index is None else 'primitive ARRAY member'
    if not isinstance(member, str) or not all(part.isidentifier() for part in member.split('.')):
        reader.reject('expected a dot-separated ' + label + ' path')
    path = _member_key(member.split('.'))
    structure = shape.element_type
    for position, part in enumerate(path):
        field = reader.members(structure).get(part)
        if field is None or (position + 1 < len(path) and field.type_code != 64):
            reader.reject('unknown ' + label + ' path ' + member)
        structure = field.type_text
    inner_shape = None
    field_type = field.type_code
    if inner_index is not None:
        profile = easy522_structure_primitive(field) if field.type_code == 128 else None
        if profile is None:
            reader.reject('expected a supported primitive ARRAY member for ' + member)
        field_type, _, _ = profile
        inner_shape = array_types.descriptor(field_type)
        inner_offset = _initializer_offset(reader, inner_index, inner_shape.dimensions, 'inner_index')
    pattern = _LITERAL.get(tables.ADD_TYPES[inner_shape.element_type] if inner_shape else field_type)
    if pattern is None or any(item is not None and (not isinstance(item, str) or not pattern.fullmatch(item))
                              for item in (expected, value)):
        reader.reject('unsupported ' + label + ' type or literal for ' + member)

    width = shape.dimensions[-1]
    runs = []
    for row, slots in enumerate(_read_rows(reader, shape) if text else ()):
        start = row * width
        for count, element, _ in slots:
            if element:
                runs.append((start, count, element))
            start += count
    selected, runs = _without_initializer(runs, offset)

    leaves = {}
    if selected:
        _InitialReader(selected, definitions, variable).element(shape.element_type, leaves)
    explicit = {_member_key(key): item for key, item in leaves.items()}
    before = explicit.get(path, (None, None))[1]
    if inner_shape is not None:
        value = _edit_inner_initializer(reader, before, field_type, inner_shape, inner_offset, member, expected, value)
    elif before != expected:
        reader.reject('member initializer baseline differs for {}'.format(member))
    if before == value:
        return text
    if value is None:
        del explicit[path]
    else:
        explicit[path] = (field_type, value)
    changed, _, _, _ = _render_members(reader, shape.element_type, explicit)
    if changed:
        runs.append((offset, 1, changed))
    result = _render_migrated_rows(sorted(runs), shape.dimensions)
    changes = compare_members(text, result, shape, shape, definitions, variable)
    if (len(changes) != 1 or changes[0]['index'] != index or changes[0]['count'] != 1
            or len(changes[0]['members']) != 1 or changes[0]['members'][0]['path'].casefold() != member.casefold()
            or changes[0]['members'][0]['saved'] != before or changes[0]['members'][0]['editor'] != value):
        reader.reject('member change failed complete initializer readback')
    return result


def _migrate_matching_members(text, current, wanted, definitions, variable, *, row_major):
    strategy = 'row_major_matching_members' if row_major else 'matching_members'
    reader = _InitialReader(text, definitions, variable)
    rank_changed = len(current.dimensions) != len(wanted.dimensions)
    if current.element_type == wanted.element_type or rank_changed != row_major:
        rank = 'a rank change' if row_major else 'the same rank'
        reader.reject(strategy + ' requires a different element type with ' + rank)
    if not text:
        reader.reject(strategy + ' requires a saved initializer')
    registered_structure_layout(wanted.element_type, definitions)
    target_rows, target_columns = (1, wanted.dimensions[0]) if len(wanted.dimensions) == 1 else wanted.dimensions
    rendered, member_runs, removed_runs, cache = [], [], [], {}
    for row_index, slots in enumerate(_read_rows(reader, current)):
        column = 0
        for count, element, _ in slots:
            source_offset = row_index * current.dimensions[-1] + column
            if row_major:
                target_offset = source_offset
                available = target_rows * target_columns - target_offset
            else:
                target_offset = row_index * target_columns + column
                available = target_columns - column if row_index < target_rows else 0
            kept = min(count, max(0, available))
            if element and kept:
                if element not in cache:
                    cache[element] = _matching_element(element, current.element_type, wanted.element_type,
                                                       definitions, variable)
                value, review = cache[element]
                if value:
                    rendered.append((target_offset, kept, value))
                planned = dict(target_start=_coordinate(target_offset, wanted.dimensions), count=kept, **review)
                if row_major:
                    planned.update(linear_start=source_offset, source_start=_coordinate(source_offset, current.dimensions))
                member_runs.append(planned)
            if element and count > kept:
                first_removed = source_offset + kept
                removed = dict(source_start=_coordinate(first_removed, current.dimensions), count=count - kept)
                if row_major:
                    removed['linear_start'] = first_removed
                removed_runs.append(removed)
            column += count
    result = _render_migrated_rows(rendered, wanted.dimensions)
    if result:
        _read_rows(_InitialReader(result, definitions, variable), wanted)
    review = dict(strategy=strategy, source_dimensions=list(current.dimensions),
                  target_dimensions=list(wanted.dimensions), member_runs=member_runs, removed_runs=removed_runs)
    return result, review


def migrate_matching_members(text, current, wanted, definitions, variable):
    """Keep same-type values at matching member paths and element coordinates."""
    return _migrate_matching_members(text, current, wanted, definitions, variable, row_major=False)


def migrate_row_major_matching_members(text, current, wanted, definitions, variable):
    """Keep same-type values at matching member paths and linear offsets."""
    return _migrate_matching_members(text, current, wanted, definitions, variable, row_major=True)


INITIAL_MIGRATIONS = {'row_major': migrate_row_major, 'matching_members': migrate_matching_members,
                      'row_major_matching_members': migrate_row_major_matching_members}
