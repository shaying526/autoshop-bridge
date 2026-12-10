"""Qualify LiteST FB and FC declaration drafts against their native codecs."""

from dataclasses import dataclass

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import declaration_delete, fb, offline_fc, offline_variables, st, tables
from autoshop_bridge.formats.native import parse
from autoshop_bridge.storage import assert_hash
from autoshop_bridge.windows.session import assert_native_variables, verify_saved
from autoshop_bridge.workflows.table_diff import _projected_editor, compare_table


@dataclass(frozen=True)
class InterfaceCandidate:
    native: bytes


def _interface_changes(raw, original, kind, rows, delta):
    rebuild = offline_variables.rebuild_fb if kind == 'fb' else offline_fc.rebuild
    deletions = {entry['name'] for entry in delta if entry['kind'] == 'removed'}
    if deletions:
        records = declaration_delete.record_baselines(raw, kind)
        raw = declaration_delete.rebuild(raw, kind, [dict(op='delete', name=record['name'],
                                         expected_record_sha256=record['record_sha256'])
                                         for record in records if record['name'] in deletions])

    before = {record.name: record for record in original.variables}
    sets, additions, direct = [], [], {}
    for change in delta:
        name = change['name']
        if change['kind'] == 'added':
            row = change['editor']
            initial = row.get('initial_raw')
            if kind == 'fb' and row['category'] == 'INOUT':
                initial = None
            if kind == 'fb' and row['data_type'].endswith(']') and initial == '':
                initial = None
            additions.append(dict(op='add', name=name, data_type=row['data_type'], category=row['category'],
                                  initial_value=initial, comment=row['comment']))
        elif change['kind'] == 'modified':
            for field, values in change['fields'].items():
                value = values['editor']
                if (kind, field) in (('fc', 'comment'), ('fb', 'category')):
                    direct[name] = value
                    continue
                record = before[name]
                old = record.comment if field == 'comment' else values['saved']
                sets.append(dict(op='set', name=name, field='initial_value' if field == 'initial_raw' else field,
                                 expected=old, value=value))
    if sets:
        raw = rebuild(raw, sets)
    if additions:
        raw = rebuild(raw, additions)

    candidate = parse(raw, kind)
    by_name = {record.name: record for record in candidate.variables}
    start = candidate.variables[0].offset if candidate.variables else candidate.inner_offset - 4
    records = [_record_bytes(raw, by_name[row['name']], kind, direct.get(row['name'])) for row in rows]
    return raw[:start] + b''.join(records) + raw[candidate.inner_offset - 4:]


def _record_bytes(raw, record, kind, value):
    if value is None:
        return raw[record.offset:record.end]
    if kind == 'fb':
        categories = {name: code for code, name in fb.CATEGORIES.items()}
        if value not in categories or record.fields[0] not in fb.CATEGORIES:
            raise BridgeError('FB draft category differs from the observed declaration fields.')
        return raw[record.offset:record.end - 16] + categories[value].to_bytes(4, 'little') + raw[record.end - 12:record.end]
    reader = fb.Reader(raw, record.offset, record.end)
    reader.string()
    reader.u32()
    reader.string()
    start = reader.pos
    reader.string()
    if len(value.encode('utf-8')) > 4096 or any(ord(char) < 32 for char in value):
        raise BridgeError('Unsupported FC draft declaration comment.')
    return raw[record.offset:start] + tables.string(value) + raw[reader.pos:record.end]


def validate(raw, kind, expected):
    st.validate_program_edit(expected['source'].encode('utf-8'))
    original = parse(raw, kind)
    rows = _projected_editor(expected['variables'], kind)
    changes, _, _ = compare_table(original, rows, kind)
    if not changes:
        assert_native_variables(original, expected['variables'])
        return original
    if not expected['modified']:
        raise BridgeError('Clean tab declarations differ from the saved native interface.')
    candidate = _interface_changes(raw, original, kind, rows, changes)
    assert_native_variables(parse(candidate, kind), expected['variables'])
    return InterfaceCandidate(candidate)


def verify(adapter, target, expected, candidate):
    digest = verify_saved(adapter, target, expected)
    saved = assert_hash(target, digest)
    source = expected['source'].encode('utf-8')
    if target.suffix.lower() == '.fb':
        from autoshop_bridge.windows.variables import verify_native_preserved
    else:
        from autoshop_bridge.windows.function_variables import verify_native_preserved
    verify_native_preserved(candidate.native, saved, [], expected_source=source)
    return digest
