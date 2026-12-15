"""Observed AutoShop global-variable monitor companion blocks."""

from codecs import BOM_UTF16_LE
from collections import Counter
from itertools import zip_longest
import re

from autoshop_bridge.errors import BridgeError, FormatRejection


_HEADER = 'vertion\t1\ncheckposition\t1\nFullName\tVaule1\tvalue2\tvalue3\tvalue4\n'
_BLOCK = '_var_begin\n'
_WATCH_PATH_COMPONENT = r'[^\W\d]\w*(?:\[[0-9]+(?:\t[0-9]+)?\])?'
_QUOTED_MATRIX_NAME = re.compile(rf'"({_WATCH_PATH_COMPONENT}(?:\.{_WATCH_PATH_COMPONENT})*)"')


def default_groups(raw, *, allow_empty=False):
    """Recognize native default watch rows, including optional empty blocks."""
    if not raw.startswith(BOM_UTF16_LE):
        return None
    try:
        header, *groups = raw[len(BOM_UTF16_LE):].decode('utf-16-le').split(_BLOCK)
    except UnicodeError:
        return None
    if header != _HEADER:
        return None
    names = []
    for group in groups:
        if not group and allow_empty:
            names.append([])
            continue
        if not group.endswith('\n'):
            return None
        rows = group[:-1].split('\n')
        if any(not row.endswith('\t' * 4) or not row[:-4].isidentifier() for row in rows):
            return None
        names.append([row[:-4] for row in rows])
    flat = [name for group in names for name in group]
    return names if len(flat) == len(set(flat)) else None


def renamed_groups(groups, original_names, new_names):
    if len(groups) > len(original_names) or len(original_names) != len(new_names):
        raise BridgeError('Watch group count differs from the GVT rename baseline.')
    result = [list(dict.fromkeys([new, old, *(groups[index] if index < len(groups) else [])]))
              for index, (old, new) in enumerate(zip(original_names, new_names))]
    flat = [name for group in result for name in group]
    if len(set(flat)) != len(flat):
        raise BridgeError('New GVT name conflicts with a watched declaration name.')
    return result


def renamed(raw, original_names, new_names):
    groups = default_groups(raw, allow_empty=True)
    if groups is None:
        return None
    body = ''.join(_BLOCK + ''.join(name + '\t' * 4 + '\n' for name in group)
                   for group in renamed_groups(groups, original_names, new_names))
    return BOM_UTF16_LE + (_HEADER + body).encode('utf-16-le')


def _member_fields(line):
    name, *values = line.rsplit('\t', 4)
    if len(values) != 4:
        raise BridgeError('Unknown GVT monitor CSV field count.')
    if '"' not in name and '\t' not in name:
        return name, values
    matrix = _QUOTED_MATRIX_NAME.fullmatch(name)
    if matrix is None or '\t' not in name:
        raise BridgeError('Unknown GVT monitor CSV quoted member coordinate.')
    # The IDE separates each matrix coordinate with a tab inside one quoted name.
    return matrix[1].replace('\t', ','), values


def blocks(raw, *, allow_empty=False, member_coordinates=False):
    if raw is None:
        return []
    if not raw.startswith(BOM_UTF16_LE):
        raise BridgeError('Unknown GVT monitor CSV encoding.')
    try:
        header, *records = raw[len(BOM_UTF16_LE):].decode('utf-16-le').split(_BLOCK)
    except UnicodeError as exc:
        raise BridgeError('Cannot decode the GVT monitor CSV.') from exc
    populated = [block for block in records if block or not allow_empty]
    if header != _HEADER or any(not block.endswith('\n') or not block.partition('\t')[0] for block in populated):
        raise BridgeError('Unknown GVT monitor CSV records.')
    for block in populated:
        for line in block[:-1].split('\n'):
            if member_coordinates:
                _member_fields(line)
            elif line.count('\t') != 4:
                raise BridgeError('Unknown GVT monitor CSV records.')
    return records


def member_refresh(before, after, declarations, observed_paths):
    """Prove the IDE only added known member rows and empty declaration slots."""
    previous = blocks(before, allow_empty=True, member_coordinates=True)
    current = [record[:-1].split('\n') for record in blocks(after, member_coordinates=True)]
    if [group[0].partition('\t')[0] for group in current] != declarations:
        raise BridgeError('GVT member watch refresh differs from the declared root order.')
    old = {}
    for i, record in enumerate(previous):
        if not record:
            if len(previous) != len(declarations):
                raise BridgeError('Cannot associate an old empty GVT watch slot.')
            continue
        name = record.partition('\t')[0]
        if name in old or name not in declarations or (len(previous) == len(declarations) and name != declarations[i]):
            raise BridgeError('Cannot associate the old GVT watch group: ' + name)
        old[name] = record[:-1].split('\n')
    if list(old) != [name for name in declarations if name in old]:
        raise BridgeError('Existing GVT watch group order changed.')
    additions, seen = {}, set()
    for root, group in zip(declarations, current):
        retained = old.get(root, ())
        if not retained:
            if group[0] != root + '\t' * 4:
                raise BridgeError('New GVT watch root has unexpected values: ' + root)
            if root.casefold() in seen:
                raise BridgeError('New GVT watch root is already present: ' + root)
            seen.add(root.casefold())
            group = group[1:]
        index = 0
        for line in group:
            name, values = _member_fields(line)
            key = name.replace(', ', ',').casefold()
            if key in seen:
                raise BridgeError('Duplicate GVT watch member: ' + name)
            seen.add(key)
            if index < len(retained) and line == retained[index]:
                index += 1
            elif any(values) or not key.startswith(root.casefold()+'[') or key not in observed_paths.get(root, ()):
                raise BridgeError('Unverified GVT watch row change: ' + name)
            else:
                additions.setdefault(root, []).append(name)
        if index != len(retained):
            raise BridgeError('GVT member watch refresh lost existing rows or values: ' + root)
    return additions


def reconciled_blocks(raw, original_names):
    """Remove observed empty legacy headers above an unambiguous current root."""
    records = blocks(raw)
    roots = [record.partition('\t')[0] for record in records]
    row_counts = Counter(line.partition('\t')[0]
                         for record in records for line in record[:-1].split('\n'))
    declared = set(original_names)
    by_name, recovered = {}, []
    for ordinal, (expected, actual) in enumerate(zip_longest(original_names, roots), 1):
        record = records[ordinal - 1] if actual is not None else ''
        if expected != actual:
            first, _, current = record.partition('\n')
            if (expected is None or actual is None or actual in declared or not actual.isidentifier()
                    or row_counts[actual] != 1 or row_counts[expected] != 1
                    or first != actual + '\t' * 4 or current.count('\n') != 1
                    or current.partition('\t')[0] != expected):
                raise FormatRejection(
                    'GVT monitor CSV requires one matching root block per original declaration in order.',
                    code='offline_gvt_monitor_layout', context=dict(ordinal=ordinal, expected=expected, actual=actual),
                )
            recovered.append(dict(ordinal=ordinal, legacy_root=actual, retained_root=expected))
            record = current
        by_name[expected] = record
    return by_name, recovered


def positioned(raw, original_names, planned_names):
    """Retain current monitor values and add observed empty roots."""
    by_name, _ = reconciled_blocks(raw, original_names)
    if not by_name.keys() <= set(planned_names):
        raise BridgeError('Apply GVT renames or deletions separately from positional monitor changes.')
    body = ''.join(_BLOCK + by_name.get(name, name + '\t\t\t\t\n') for name in planned_names)
    return BOM_UTF16_LE + (_HEADER + body).encode('utf-16-le')


def _watch_type(structure, suffix, definitions):
    from autoshop_bridge.formats import tables
    from autoshop_bridge.formats.compile_allocations import easy522_structure_primitive
    parts = suffix.lstrip('.').split('.') if suffix else []
    for index, component in enumerate(parts):
        field, _, subscript = component.partition('[')
        rows = tables.registered_structure_definition(structure, definitions).rows
        matches = [row for row in rows if row.name == field]
        if len(matches) != 1:
            raise BridgeError('Missing or ambiguous watched member: ' + component)
        row = matches[0]
        if subscript:
            layout = easy522_structure_primitive(row) if row.type_code == 128 else None
            if not layout or len(subscript) > 22:
                raise BridgeError('Invalid watched array member: ' + component)
            coord = tuple(map(int, subscript[:-1].split(',')))
            if len(coord) != len(layout[1]) or any(i >= n for i, n in zip(coord, layout[1])):
                raise BridgeError('Invalid watched array subscript: ' + component)
        if index == len(parts) - 1:
            return row.type_code, row.type_text
        if row.type_code != 64:
            raise BridgeError('Expected a watched structure: ' + component)
        structure = row.type_text
    return 64, structure


def migrate_coordinates(raw, shapes, *, types=None, definitions=None):
    """Rekey existing watch rows only where the original value keeps its type."""
    records = blocks(raw, allow_empty=True, member_coordinates=True)
    seen, moves, owners = set(), [], set()
    roots = {key.casefold() for key in shapes}
    for index, record in enumerate(records):
        if not record:
            continue
        lines = record[:-1].split('\n')
        owner, _ = _member_fields(lines[0])
        if owner in shapes:
            if owner in owners:
                raise BridgeError('Duplicate GVT watch group: ' + owner)
            owners.add(owner)
        for slot, line in enumerate(lines):
            name, values = _member_fields(line)
            root = re.split(r'[\[.]', name, 1)[0]
            if root.casefold() not in roots:
                continue
            if root != owner or root not in shapes:
                raise BridgeError('Cannot associate GVT watch member: ' + name)
            if name == root:
                if types and root in types and any(values):
                    raise BridgeError('Cannot migrate a valued root to a different structure: ' + root)
                if slot:
                    raise BridgeError('Duplicate GVT watch root: ' + root)
                continue
            match = re.fullmatch(re.escape(root) + r'\[([0-9]+(?:,[0-9]+)?)\]((?:\.' +
                                 _WATCH_PATH_COMPONENT.replace(r'\t', ',') + r')*)', name)
            if not match:
                raise BridgeError('Unrecognized GVT watch path: ' + name)
            old, new = shapes[root]
            if len(match[1]) > 21:
                raise BridgeError('Excessive GVT watch coordinate length.')
            coord = tuple(map(int, match[1].split(',')))
            if len(coord) != len(old) or any(x >= n for x, n in zip(coord, old)):
                raise BridgeError('GVT watch coordinate outside original bounds: ' + name)
            offset = coord[0] if len(old) == 1 else coord[0] * old[1] + coord[1]
            dest = coord if len(old) == len(new) else ((offset,) if len(new) == 1 else divmod(offset, new[1]))
            if any(i >= n for i, n in zip(dest, new)):
                raise BridgeError('GVT watch coordinate would be lost: ' + name)
            if types and root in types:
                source, wanted = types[root]
                if match[2] or any(values):
                    if _watch_type(source, match[2], definitions) != _watch_type(wanted, match[2], definitions):
                        raise BridgeError('Watched member type changed: ' + name)
            target = root + '[' + ','.join(map(str, dest)) + ']' + match[2]
            if target.casefold() in seen:
                raise BridgeError('Duplicate GVT watch target: ' + target)
            seen.add(target.casefold())
            native = '"' + target.replace(',', '\t') + '"' if ',' in target else target
            lines[slot] = '\t'.join([native, *values])
            if _member_fields(lines[slot]) != (target, values):
                raise BridgeError('GVT watch value readback failed: ' + name)
            moves.append(dict(before=name, after=target))
        records[index] = '\n'.join(lines) + '\n'
    result = BOM_UTF16_LE + (_HEADER + ''.join(_BLOCK + record for record in records)).encode('utf-16-le')
    return result, moves
