"""Observed AutoShop global-variable monitor companion blocks."""

from codecs import BOM_UTF16_LE
from collections import Counter
from itertools import zip_longest

from autoshop_bridge.errors import BridgeError, FormatRejection


_HEADER = 'vertion\t1\ncheckposition\t1\nFullName\tVaule1\tvalue2\tvalue3\tvalue4\n'
_BLOCK = '_var_begin\n'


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


def blocks(raw):
    if raw is None:
        return []
    if not raw.startswith(BOM_UTF16_LE):
        raise BridgeError('Unknown GVT monitor CSV encoding.')
    try:
        header, *records = raw[len(BOM_UTF16_LE):].decode('utf-16-le').split(_BLOCK)
    except UnicodeError as exc:
        raise BridgeError('Cannot decode the GVT monitor CSV.') from exc
    if (header != _HEADER
            or any(not block.endswith('\n') or not block.partition('\t')[0]
                   or any(line.count('\t') != 4 for line in block[:-1].split('\n')) for block in records)):
        raise BridgeError('Unknown GVT monitor CSV records.')
    return records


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
