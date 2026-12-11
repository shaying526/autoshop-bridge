"""Guarded read, preview and save of native AutoShop device comments."""

from contextlib import contextmanager

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import device_comments as native
from autoshop_bridge.projects import inventory
from autoshop_bridge.windows.device_comment_table import DeviceCommentTable, DeviceProjectDriver
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.workflows import device_comments
from autoshop_bridge.workflows.offline import _member, _outside
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


_MEMORY_FILE = 'ElemMemoryMgr.gdtx'
_EMPTY_MEMORY_SHA256 = '811ca41dfa407e82d545169d21906c31c54e602b6d2c133d25417bfe588b34ed'


@contextmanager
def _opened(hcp, pid, registration_file, *, open_if_missing, expected_sha256=None):
    path = _member(hcp.parent, native.FILE_NAME)
    digest = storage.sha256(inventory.bounded_read(path))
    if expected_sha256 is not None and digest != expected_sha256:
        raise ConflictError('Saved device comment table changed. Read its current baseline first.')
    driver = DeviceProjectDriver(hcp, pid)
    if not driver.a.text(driver.a.main).startswith('AutoShop V4.12.0.3  '):
        raise BridgeError('The device table editor requires AutoShop V4.12.0.3.')
    baseline = _outside(registration_file, hcp.parent)
    scope = ProjectRegistrationScope(baseline, hcp, pid, driver=driver,
                                     registered_target_hashes={path.name: digest})
    with scope.entered():
        registered, raw, rows = device_comments._load(hcp, scope.raw, writing=True)
        if registered != path or storage.sha256(raw) != digest:
            raise ConflictError('The device comment table changed during registration verification.')
        hcp_data = {hcp.name: scope.raw}
        before = _snapshot(hcp, hcp_data)
        if before.get(path.name) != digest:
            raise ConflictError('Device comment table changed during project snapshot.')
        table = DeviceCommentTable(hcp.parent, pid)
        opened = table.ensure_open(open_if_missing)
        table.activate()
        scope._session()
        yield scope, table, path, raw, rows, before, opened


def _live(table, addresses, comments):
    result = []
    for address in addresses:
        actual = table.move_to(address) or None
        if actual != comments.get(address):
            raise ConflictError(f'Opened device comment differs from the expected value for {address}.')
        result.append(dict(address=address, comment=actual))
    return result


def _verify_files(scope, before, target, digest, *, saved=False):
    current = _snapshot(scope.hcp, {scope.hcp.name: scope.raw})
    expected = dict(before, **{target.name: digest})
    generated = []
    if saved and _MEMORY_FILE not in before and current.get(_MEMORY_FILE) == _EMPTY_MEMORY_SHA256:
        expected[_MEMORY_FILE] = _EMPTY_MEMORY_SHA256
        generated.append(dict(file=_MEMORY_FILE, sha256=_EMPTY_MEMORY_SHA256))
    if current != expected:
        differences = sorted(name for name in current.keys() | expected.keys() if current.get(name) != expected.get(name))
        raise ConflictError('Device comment operation encountered unexpected file changes: ' + ', '.join(differences))
    return generated


def read(*, project, pid, registration_file, addresses, open_if_missing=False):
    hcp = _project(project)
    selected = list(dict.fromkeys(address.upper() for address in addresses))
    if not selected or not all(device_comments._writable_address(address) for address in selected):
        raise BridgeError('Specify canonical X, Y, D or M addresses for live device comment reading.')
    with _opened(hcp, pid, registration_file, open_if_missing=open_if_missing) as (
            scope, table, path, raw, rows, before, opened):
        items = _live(table, selected, {row.address: row.comment for row in rows})
        digest = storage.sha256(raw)
        _verify_files(scope, before, path, digest)
        return dict(status='device_comments_editor_read', project=str(hcp), pid=pid, file=path.name,
                    sha256=digest, items=items, disk_matches_editor=True, opened=opened, saved=False)


def edit(*, project, pid, registration_file, changes, expected_sha256, dry_run=False, save=False,
         open_if_missing=False, backup_root=None, experimental=False):
    if save == dry_run or (save and (backup_root is None or not experimental)):
        raise BridgeError('Choose --dry-run or explicit --save with --experimental and --backup-root.')
    hcp = _project(project)
    request = storage.read_json(_outside(changes, hcp.parent))
    backup_root = _outside(backup_root, hcp.parent) if save else None
    result = dict(project=str(hcp), pid=pid, phase='preflight', saved=False, cell_edit_dispatched=False,
                  save_dispatched=False, backup=None)
    try:
        with _opened(hcp, pid, registration_file, open_if_missing=open_if_missing, expected_sha256=expected_sha256) as (
                scope, table, path, raw, rows, before, opened):
            plan, candidate = device_comments._build(hcp, scope.raw, path, raw, rows, request)
            preview = plan['preview']
            changed = [row for row in preview if row['action'] != 'unchanged']
            addresses = [row['address'] for row in preview]
            result.update(preview=preview, target=str(path), opened=opened, sha256=expected_sha256)
            result['editor_before'] = _live(table, addresses, {row['address']: row['before'] for row in preview})
            _verify_files(scope, before, path, expected_sha256)
            if dry_run or not changed:
                return dict(result, status='device_comments_editor_ready' if dry_run else 'unchanged')
            digest = storage.sha256(candidate)
            result['backup'] = str(storage.create_backup(path, raw, backup_root, 'device_comments_editor', digest))

            def checkpoint(active_editor=None):
                state = scope._session()
                edits = [item['hwnd'] for item in state['cell_edits']]
                if edits != ([] if active_editor is None else [active_editor]):
                    raise BridgeError('An unexpected AutoShop cell editor is active.')
                table.validate_handles()
                if table.window_message(table.user.GetParent(table.program_window), 0x0229) != table.program_window:
                    raise BridgeError('The active AutoShop tab changed.')
                storage.assert_hash(path, expected_sha256)

            def dispatched():
                result['cell_edit_dispatched'] = True

            result['phase'] = 'editor_buffer'
            for row in changed:
                table.write_comment(row['address'], row['before'] or '', row['after'] or '', checkpoint, dispatched)
            result['editor_after'] = _live(table, addresses, {row['address']: row['after'] for row in preview})
            checkpoint()
            _verify_files(scope, before, path, expected_sha256)
            result['buffer_verified'] = True
            result['disk_unchanged_before_save'] = True

            def saving():
                result['save_dispatched'] = True

            result['phase'] = 'explicit_save'
            table.save(before_dispatch=checkpoint, after_dispatch=saving)
            result['phase'] = 'disk_readback'
            actual = inventory.bounded_read(path)
            result['observed_sha256'] = storage.sha256(actual)
            native_rows = native.parse(actual)
            if actual != candidate:
                raise ConflictError('AutoShop saved device comments differ from the complete planned native table.')
            generated = _verify_files(scope, before, path, digest, saved=True)
            result['generated_files'] = generated
            return dict(result, status='device_comments_editor_saved', saved=True, sha256=digest,
                        disk_readback_verified=True, non_target_unchanged=not generated,
                        no_unexpected_file_changes=True, items=device_comments._rows(native_rows))
    except (OSError, BridgeError) as exc:
        if not result['cell_edit_dispatched'] and not result['save_dispatched']:
            raise
        if 'observed_sha256' not in result:
            try:
                result['observed_sha256'] = storage.sha256(inventory.bounded_read(path))
            except (OSError, BridgeError) as read_error:
                result['readback_error'] = str(read_error)
        return dict(result, status='partial', error=str(exc))
