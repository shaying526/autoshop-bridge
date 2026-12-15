"""Verify named table drafts before and after AutoShop saves their active tab."""

from codecs import BOM_UTF16_LE

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import instances, tables
from autoshop_bridge.projects.inventory import bounded_read
from autoshop_bridge.storage import assert_hash, sha256, write_new
from autoshop_bridge.windows.declaration_edit import _read_gvt_companion
from autoshop_bridge.windows.instance_session import WindowsInstanceSession
from autoshop_bridge.windows.table_session import WindowsTableSession, normalize_rows
from autoshop_bridge.workflows import instance_draft_save
from autoshop_bridge.workflows.table_diff import _gvt_scalar_array_types, _projected_editor, compare_table


TABLE_SUFFIXES = frozenset(('.gvt', '.stru', '.fbi'))
COMPANION_BACKUP = 'original.gvt-companion.csv'


def companion_hash(target):
    raw = _read_gvt_companion(target.with_suffix('.csv'))
    return None if raw is None else sha256(raw)


def backup_companion(target, expected, backup):
    path = target.with_suffix('.csv')
    raw = _read_gvt_companion(path)
    digest = None if raw is None else sha256(raw)
    if digest != expected:
        raise BridgeError('The GVT companion CSV changed before backup.')
    copy = None if raw is None else backup / COMPANION_BACKUP
    if copy is not None:
        write_new(copy, raw)
        assert_hash(copy, digest)
    return dict(path=str(path), before_sha256=digest, backup=str(copy) if copy is not None else None)


def verify_companion_backup(target, backup, expected, evidence):
    wanted = dict(path=str(target.with_suffix('.csv')), before_sha256=expected,
                  backup=None if expected is None else str(backup / COMPANION_BACKUP))
    if not isinstance(evidence, dict) or any(evidence.get(key) != value for key, value in wanted.items()):
        raise BridgeError('The GVT companion CSV backup differs from the approved draft.')
    raw = _read_gvt_companion(backup / COMPANION_BACKUP)
    if (None if raw is None else sha256(raw)) != expected:
        raise BridgeError('The GVT companion CSV backup bytes changed.')
    return wanted


def verify_deleted_companion(target, backup, original, rows, actual_digest):
    """Return the removed monitor names when only their complete blocks changed."""
    before = _read_gvt_companion(backup / COMPANION_BACKUP)
    after = _read_gvt_companion(target.with_suffix('.csv'))
    if (before is None or after is None or sha256(after) != actual_digest
            or not before.startswith(BOM_UTF16_LE) or not after.startswith(BOM_UTF16_LE)):
        return ()
    try:
        text = before[len(BOM_UTF16_LE):].decode('utf-16-le')
        actual = after[len(BOM_UTF16_LE):].decode('utf-16-le')
    except UnicodeError:
        return ()
    marker = '_var_begin\n'
    header, *blocks = text.split(marker)
    if (header != 'vertion\t1\ncheckposition\t1\nFullName\tVaule1\tvalue2\tvalue3\tvalue4\n'
            or not blocks or any(not block.endswith('\n') or any(line.count('\t') != 4
                                 for line in block[:-1].split('\n')) for block in blocks)):
        return ()
    names = [row['name'] for row in rows]
    survivors = set(names)
    original_names = [row.name for row in original.rows]
    removed = tuple(name for name in original_names if name not in survivors)
    if not removed or names != [name for name in original_names if name in survivors]:
        return ()
    header_after, *blocks_after = actual.split(marker)
    if header_after != header or len(blocks) - len(blocks_after) != len(removed):
        return ()
    declaration_names = {name.casefold() for name in original_names}
    if len(declaration_names) != len(original_names):
        return ()
    approved_names = set(removed)
    retained = set(blocks_after)
    remaining = iter(blocks_after)
    current = next(remaining, None)
    discarded = set()
    for block in blocks:
        if block == current:
            current = next(remaining, None)
            continue
        root = block.partition('\t')[0]
        children = {line.partition('\t')[0].casefold() for line in block.splitlines()[1:]}
        if root not in approved_names or root in discarded or block in retained or children.intersection(declaration_names):
            return ()
        discarded.add(root)
    if current is not None or discarded != approved_names:
        return ()
    return removed


def attach(scope, relative, name, pid):
    path = scope.hcp.parent / relative
    kind = path.suffix.lower()[1:]
    if kind == 'fbi':
        adapter = WindowsInstanceSession(scope.hcp.parent, name, pid)
        adapter.initial_native_target = path
    else:
        adapter = WindowsTableSession(scope.hcp.parent, name, kind, pid)
    adapter.ensure_open(False)
    return adapter, path


def _identity(scope, adapter, target):
    return dict(scope.draft_identity(adapter, target), grid=adapter.variable_grid())


def _require_active(adapter):
    mdi = adapter.user.GetParent(adapter.program_window)
    if adapter.window_message(mdi, 0x0229) != adapter.program_window:
        raise BridgeError('The named table draft must be the active AutoShop tab.')


def _rows(adapter, native):
    _require_active(adapter)
    return _projected_editor(normalize_rows(
        adapter.draft_grid(int_array_names=_gvt_scalar_array_types(native)), native.kind), native.kind)


def capture(scope, adapter, target, initial_instances=()):
    identity = _identity(scope, adapter, target)
    relative = target.relative_to(scope.hcp.parent).as_posix()
    digest = scope.receipt['native_hashes'].get(relative)
    if digest is None:
        raise BridgeError('The named table is absent from the closed native baseline.')
    kind = target.suffix.lower()[1:]
    raw = assert_hash(target, digest)
    companion = {'gvt_companion_sha256': companion_hash(target)} if kind == 'gvt' else {}
    modified = adapter.dirty()
    if kind == 'fbi':
        _require_active(adapter)
        grid = instance_draft_save.capture(scope, adapter, instances.parse(raw), initial_instances)
    else:
        grid = dict(rows=_rows(adapter, tables.parse(raw, kind)))
    if _identity(scope, adapter, target) != identity or adapter.dirty() != modified:
        raise BridgeError('Table identity or unsaved state changed during capture.')
    assert_hash(target, digest)
    if companion and companion_hash(target) != companion['gvt_companion_sha256']:
        raise BridgeError('The GVT companion CSV changed during draft capture.')
    return dict(schema=1, draft_kind=kind, program=adapter.program, target=str(target),
                modified=modified, native_sha256=digest, draft_identity=identity, **grid, **companion)


def validate(target, raw, expected):
    kind = target.suffix.lower()[1:]
    if expected['draft_kind'] != kind:
        raise BridgeError('Table draft kind differs from the native target.')
    if kind == 'fbi':
        return instance_draft_save.candidate(raw, expected)
    native = tables.parse(raw, kind)
    changes, _, _ = compare_table(native, expected['rows'])
    for change in changes:
        if change['kind'] in ('removed', 'reordered'):
            continue
        if change['kind'] == 'modified' and set(change['fields']) <= {'comment'}:
            continue
        raise BridgeError(f'Unsupported named table save change for {change["name"]}: {change["kind"]}.')
    if expected['modified'] != bool(changes):
        raise BridgeError('Table dirty state differs from its supported declaration changes.')
    if native.kind == 'stru' and not expected['rows']:
        raise BridgeError('Saving an empty structure draft is unsupported.')
    return native


def _verify_records(original, saved, rows):
    if (original.name != saved.name or original.count_offset != saved.count_offset
            or original.raw[:original.count_offset] != saved.raw[:saved.count_offset]):
        raise BridgeError('Saved table changed the protected native header.')
    if [row.name for row in saved.rows] != [row['name'] for row in rows]:
        raise BridgeError('Saved table names or declaration order differ from the approved grid.')

    before = {row.name: row for row in original.rows}
    display = tables.structure_comment_display if saved.kind == 'stru' else tables.comment_display
    for actual, approved in zip(saved.rows, rows):
        old = before[actual.name]
        if display(actual.comment) != approved['comment']:
            raise BridgeError(f'Saved table comment differs from the approved grid: {actual.name}.')
        if display(old.comment) == approved['comment']:
            protected_before = original.raw[old.start:old.end]
            protected_after = saved.raw[actual.start:actual.end]
        else:
            old_start, old_end = old.spans['comment']
            new_start, new_end = actual.spans['comment']
            protected_before = (original.raw[old.start:old_start], original.raw[old_end:old.end])
            protected_after = (saved.raw[actual.start:new_start], saved.raw[new_end:actual.end])
        if protected_before != protected_after:
            raise BridgeError(f'Saved table changed protected native record bytes: {actual.name}.')


def verify(scope, adapter, target, expected, original, *, accept_native=None):
    if _identity(scope, adapter, target) != expected['draft_identity'] or adapter.dirty():
        raise BridgeError('The saved table did not become clean in the expected editor.')
    raw = bounded_read(target)
    if expected['draft_kind'] == 'fbi':
        allow_refresh = (original != raw and adapter.text(adapter.main).startswith('AutoShop V4.12.0.3  '))
        instance_draft_save.verify(original, raw, expected, scope, allow_flag_refresh=allow_refresh,
                                   allow_strings=getattr(adapter, 'nested_string_initials_supported', False) is True)
    else:
        saved = tables.parse(raw, original.kind)
        _verify_records(original, saved, expected['rows'])
    digest = sha256(raw)
    assert_hash(target, digest)
    # The grid path may consult the project registration again while the
    # already verified native file differs from the pre-dispatch baseline.
    if accept_native is not None:
        accept_native(target, digest)
    if expected['draft_kind'] == 'fbi':
        _require_active(adapter)
        live = adapter.grid()
    else:
        live = _rows(adapter, saved)
    if live != expected['rows']:
        raise BridgeError('The saved table editor differs from the approved declaration grid.')
    if expected.get('fbi_initializers') and instance_draft_save.read_initializers(
            scope, adapter, live, expected['fbi_initializers']) != expected['fbi_initializers']:
        raise BridgeError('The saved FBI member table differs from the approved initializer.')
    if _identity(scope, adapter, target) != expected['draft_identity'] or adapter.dirty():
        raise BridgeError('The table editor changed during saved readback.')
    assert_hash(target, digest)
    return digest
