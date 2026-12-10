"""Compare an active table buffer to its saved native declarations."""

import json
from pathlib import Path
import re

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import array_types, fb, instances, native as program_native, offline_globals, scalar_types, tables
from autoshop_bridge.projects import inventory, registration_baseline
from autoshop_bridge.projects.types import array_ui_type_matches
from autoshop_bridge.storage import assert_hash, sha256, write_json_new
from autoshop_bridge.workflows.offline import _member, _outside
from autoshop_bridge.workflows.source import bounded_int


_GVT_ATTRIBUTES = ('initial_raw', 'retention', 'device_address', 'allocated_address', 'network')
_FBI_ATTRIBUTES = ('initial_raw', 'allocated_address')
_SCALAR_INITIALS = frozenset(tables.TYPES) | {2048}
_FB_SCALAR_INITIALS = frozenset((1, 4, 16, 32, 2048, 4096, 8192))
_FB_KINDS = ('fb', 'ld_fb')
_PROGRAM_KINDS = (*_FB_KINDS, 'fc')
_FB_DISPLAY_FIELDS = ['initial_value', 'retention', 'id']
_DISPLAY_ONLY = {'gvt': ['network'], 'fb': _FB_DISPLAY_FIELDS, 'ld_fb': _FB_DISPLAY_FIELDS, 'fc': ['id'],
                 'fbi': ['initial_value', 'retain_address', 'pointer_address', 'bit_length', 'id']}
_RETENTION = {'保持': True, '不保持': False}


def _table_member(receipt, requested):
    members = []
    for item in receipt['registration_rows']:
        file = item['file']
        if not file:
            continue
        suffix = Path(file).suffix.lower()
        if suffix not in ('.gvt', '.stru', '.fb', '.fc', '.fbi'):
            continue
        name = '/'.join(inventory.member_path(file))
        if requested in (name, item['caption'], Path(name).stem):
            language, _ = inventory.program_language(suffix, item['file_type'], item['program_type'])
            kind = 'ld_fb' if language == 'LD' else suffix[1:]
            members.append((name, item['caption'] or Path(name).stem, kind))
    if len(members) != 1:
        raise BridgeError('Expected one exact registered GVT, structure, FB, FC or global FBI table.')
    return members[0]


def _projected_editor(rows, kind):
    keys = ('name', 'data_type', 'comment')
    if kind == 'gvt':
        keys += _GVT_ATTRIBUTES
    elif kind == 'fbi':
        keys += _FBI_ATTRIBUTES
    elif kind in _PROGRAM_KINDS:
        keys += ('category',)
        if kind in _FB_KINDS:
            keys += ('initial_raw',)
    if kind == 'gvt' and any(row.get('name') != row.get('full_name') for row in rows):
        raise BridgeError('GVT snapshot contains a non-declaration display row.')
    if any(not row.get('name') or not row.get('data_type') for row in rows):
        raise BridgeError('The table has an incomplete live declaration.')
    return [{key: row[key] for key in keys} for row in rows]


def _allocated_address(value):
    return None if value == tables.UNALLOCATED_ADDRESS else value


def _native_fields(row, kind):
    if kind == 'fbi':
        return dict(name=row['name'], data_type=row['data_type'], comment=tables.comment_display(row['comment']),
                    initial_raw=row['initial_value_raw'],
                    allocated_address=_allocated_address(row['uninterpreted_metadata']['address_raw']))
    if kind in _PROGRAM_KINDS:
        document = row.as_dict(0)
        result = {key: document[key] for key in ('name', 'data_type', 'comment', 'category')}
        if kind in _FB_KINDS:
            if kind == 'fb' and row.type_code == 128:
                result['comment'] = fb.array_comment_display(row.comment)
            result['initial_raw'] = row.initial_raw
        return result
    display = tables.comment_display if kind == 'gvt' else tables.structure_comment_display
    document = row.document()
    result = dict(name=row.name, data_type=document['data_type'], comment=display(row.comment))
    if kind == 'gvt':
        address = row.metadata['address_raw']
        result.update(initial_raw=row.initial_raw, retention=row.gvt_retention(),
                      device_address=row.metadata['device_address_text'],
                      allocated_address=_allocated_address(address))
    return result


def _matching_type(saved, editor_type, type_code, kind):
    if saved['data_type'] == editor_type:
        return True
    if kind in _PROGRAM_KINDS and type_code == 256 and saved['data_type'].upper() == editor_type:
        return True
    try:
        array = array_types.descriptor(saved['data_type'])
    except FormatRejection as exc:
        if exc.code != 'array_type_profile_unobserved':
            raise
        array = None
    if array is not None and array_ui_type_matches(array, editor_type):
        return True
    return saved['data_type'] == f'STRING<{scalar_types.STRING_DEFAULT_LENGTH}>' and editor_type == 'STRING'


def _gvt_int_array_initial_diff(record, saved, editor):
    # A blank hidden editor cell may be an unmaterialized value even when the
    # saved ARRAY has an initializer. It supplies no evidence of a clear.
    if record.type_code != 128 or not editor:
        return None
    try:
        descriptor = array_types.from_gvt_row(record)
        if descriptor.element_type != 'INT':
            return None
        before = offline_globals.int_array_explicit_initials(saved, descriptor.dimensions)
        after = offline_globals.int_array_explicit_initials(editor, descriptor.dimensions)
    except BridgeError:
        return None
    return [dict(index=list(index), saved=before.get(index), editor=after.get(index))
            for index in sorted(before.keys() | after.keys()) if before.get(index) != after.get(index)]


def _row_differences(record, saved, current, kind):
    fields, unknown = {}, []

    def compare(name, old, new):
        if old != new:
            fields[name] = dict(saved=old, editor=new)

    compare('comment', saved['comment'], current['comment'])
    type_code = record['type_code'] if kind == 'fbi' else record.type_code
    same_type = saved['data_type'] is not None and _matching_type(saved, current['data_type'], type_code, kind)
    if saved['data_type'] is None:
        unknown.append('data_type')
    elif not same_type:
        compare('data_type', saved['data_type'], current['data_type'])
    if kind in _PROGRAM_KINDS:
        if saved['category'] is None:
            unknown.append('category')
        else:
            compare('category', saved['category'], current['category'])
        if kind in _FB_KINDS:
            if type_code in _FB_SCALAR_INITIALS and same_type:
                compare('initial_raw', saved['initial_raw'], current['initial_raw'])
            else:
                unknown.append('initial_raw')
    allocation = None
    if kind == 'gvt':
        if type_code in _SCALAR_INITIALS:
            compare('initial_raw', saved['initial_raw'], current['initial_raw'])
        else:
            array_changes = (_gvt_int_array_initial_diff(record, saved['initial_raw'], current['initial_raw'])
                             if same_type else None)
            if array_changes is None:
                unknown.append('initial_raw')
            elif array_changes:
                fields['initial_raw'] = dict(saved=saved['initial_raw'], editor=current['initial_raw'],
                                             elements=array_changes)
        retention = _RETENTION.get(current['retention'])
        if saved['retention'] is None or retention is None:
            unknown.append('retention')
        else:
            compare('retention', saved['retention'], retention)
        compare('device_address', saved['device_address'], current['device_address'])
    elif kind == 'fbi':
        # AutoShop's hidden cell can contain materialized defaults. The
        # instance's native initializer and its toolbox leaves are distinct.
        unknown.append('initial_raw')
    if kind in ('gvt', 'fbi'):
        actual = current['allocated_address']
        prefix = r'(?:0[xX])?' if kind == 'fbi' else r'0[xX]'
        if actual and re.fullmatch(prefix + r'[a-fA-F0-9]{1,8}', actual) is None:
            unknown.append('allocated_address')
        else:
            address = int(actual, 16) if actual else None
            if address != saved['allocated_address']:
                allocation = dict(saved=saved['allocated_address'], editor=address)
    return fields, unknown, allocation


def compare_table(native, editor, kind=None):
    """Compare stable declarations by exact name, using observed display aliases."""
    kind = kind or native.kind
    if kind in _PROGRAM_KINDS:
        records = native.variables
    elif kind == 'fbi':
        records = native['instances']
    else:
        records = native.rows
    normalized = [_native_fields(row, kind) for row in records]
    saved = {fields['name']: (ordinal, row, fields)
             for ordinal, (row, fields) in enumerate(zip(records, normalized), 1)}
    if len({fields['name'].casefold() for fields in normalized}) != len(records):
        raise BridgeError('The saved table contains duplicate declaration names.')
    live = {row['name']: (ordinal, row) for ordinal, row in enumerate(editor, 1)}
    if len(live) != len(editor):
        raise BridgeError('The live table contains duplicate declaration names.')
    common_order_saved = {name: i for i, name in enumerate(name for name in saved if name in live)}
    common_order_live = {name: i for i, name in enumerate(name for name in live if name in saved)}
    changes, uncompared = [], []
    counts = dict(added=0, removed=0, modified=0, reordered=0, allocation_observed=0)
    for name, (ordinal, record, document) in saved.items():
        if name not in live:
            counts['removed'] += 1
            changes.append(dict(kind='removed', name=name, saved_ordinal=ordinal, saved=document))
            continue
        editor_ordinal, current = live[name]
        location = dict(name=name, saved_ordinal=ordinal, editor_ordinal=editor_ordinal)
        fields, unknown, allocation = _row_differences(record, document, current, kind)
        if unknown:
            uncompared.append(dict(location, fields=unknown))
        if fields:
            counts['modified'] += 1
            changes.append(dict(location, kind='modified', fields=fields))
        if common_order_saved[name] != common_order_live[name]:
            counts['reordered'] += 1
            changes.append(dict(location, kind='reordered'))
        if allocation is not None:
            counts['allocation_observed'] += 1
            changes.append(dict(location, kind='allocation_observed', **allocation))
    for name, (ordinal, row) in live.items():
        if name not in saved:
            counts['added'] += 1
            changes.append(dict(kind='added', name=name, editor_ordinal=ordinal, editor=row))
    return changes, uncompared, counts


def _int_array_names(native):
    if native.kind != 'gvt':
        return set()
    return {row.name for row in native.rows if row.type_code == 128
            and re.fullmatch(r'INT\[[1-9][0-9]*(?:,[1-9][0-9]*)?\]', row.document()['data_type'] or '')}


def capture_active(scope, name, caption, kind, *, include_source=False, disk_sha256=None):
    from autoshop_bridge.windows.instance_session import WindowsInstanceSession
    from autoshop_bridge.windows.session import FC_COLUMNS, LadderDeclarationSession, WindowsSession
    from autoshop_bridge.windows.table_session import WindowsTableSession, normalize_rows

    hcp = scope.hcp
    pid = scope.receipt['closed_identity']['pid']
    target = _member(hcp.parent, name)
    if name not in scope.receipt['native_hashes']:
        raise BridgeError('The table is missing from the closed project native baseline.')
    digest = disk_sha256 if disk_sha256 is not None else scope.receipt['native_hashes'][name]
    raw = assert_hash(target, digest)
    if kind == 'ld_fb':
        native = fb.parse_ladder_declarations(raw)
        saved_count = len(native.variables)
        adapter = LadderDeclarationSession(hcp.parent, caption, pid)
        read_grid = adapter.grid
    elif kind in _PROGRAM_KINDS:
        native = program_native.parse(raw, kind)
        saved_count = len(native.variables)
        adapter = WindowsSession(hcp.parent, caption, pid)
        if kind == 'fc':
            adapter.columns = FC_COLUMNS
        read_grid = adapter.grid
    elif kind == 'fbi':
        native = instances.parse(raw)
        saved_count = native['instance_count']
        adapter = WindowsInstanceSession(hcp.parent, caption, pid)
        read_grid = adapter.grid
    else:
        native = tables.parse(raw, kind)
        saved_count = len(native.rows)
        adapter = WindowsTableSession(hcp.parent, caption, kind, pid)
        int_arrays = _int_array_names(native)

        def read_grid():
            return normalize_rows(adapter.draft_grid(int_array_names=int_arrays), kind)

    adapter.ensure_open(False)

    def observe_identity():
        identity = scope.draft_identity(adapter, target)
        mdi = adapter.user.GetParent(adapter.program_window)
        if adapter.window_message(mdi, 0x0229) != adapter.program_window:
            raise BridgeError('Table draft comparison requires the exact active table tab.')
        identity['grid'] = adapter.variable_grid()
        return identity, bool(adapter.dirty())

    identity, dirty = observe_identity()
    live = _projected_editor(read_grid(), kind)
    source = adapter.read().source if include_source and kind in ('fb', 'fc') else None
    if observe_identity() != (identity, dirty):
        raise BridgeError('Table window or unsaved state changed during draft comparison.')
    assert_hash(target, digest)
    changes, uncompared, counts = compare_table(native, live, kind)
    result = dict(status='table_editor_diff_observed', schema=1, project=str(hcp), target=str(target), table=caption,
                  kind=kind, read_only=True, dirty=dirty, identity=scope.receipt['closed_identity'],
                  document=identity['document'], grid=identity['grid'], native_sha256=digest,
                  editor_declarations_sha256=sha256(json.dumps(live, ensure_ascii=False, sort_keys=True).encode('utf-8')),
                  saved_row_count=saved_count, editor_row_count=len(live), change_count=len(changes),
                  change_counts=counts, uncompared_row_count=len(uncompared), display_only_fields=_DISPLAY_ONLY.get(kind, []),
                  changes=changes, uncompared=uncompared)
    if source is not None:
        from autoshop_bridge.workflows.project_diff import _source_delta
        result.update(source=_source_delta(native.source, source), editor_source_sha256=sha256(source))
    return result


def editor_diff(project, table, pid, registration, offset=0, limit=50, output=None):
    from autoshop_bridge.windows.project_registration import ProjectRegistrationScope

    bounded_int(offset, 0, 100000, 'offset')
    bounded_int(limit, 1, 200, 'limit')
    hcp = inventory.select_project(project)
    baseline = registration_baseline.load(_outside(registration, hcp.parent))
    name, caption, kind = _table_member(baseline, table)
    if output is not None:
        output = _outside(output, hcp.parent)
        if output.exists() or not output.parent.is_dir():
            raise BridgeError('Expected a new report path outside the project.')
    scope = ProjectRegistrationScope(baseline, hcp, pid, allowed_targets=(name,))
    with scope.entered(allow_draft=True):
        first = capture_active(scope, name, caption, kind)
        result = capture_active(scope, name, caption, kind)
        if first != result:
            raise BridgeError('Table declarations changed between the two readbacks.')
    assert_hash(Path(result['target']), result['native_sha256'])
    result['capture'] = 'two_stable_declaration_grid_reads'
    if output is not None:
        write_json_new(output, result)
        result['output'] = str(output)
    end = offset + limit
    return dict(result, offset=offset, limit=limit, changes=result['changes'][offset:end],
                next_offset=end if end < result['change_count'] else None, uncompared=result['uncompared'][:limit])
