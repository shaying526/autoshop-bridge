"""Patch or undo one captured AutoShop body draft without saving it."""

import json
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.native import parse
from autoshop_bridge.storage import assert_hash, create_backup, read_json, regular_file, sha256, target_lock, write_json_new
from autoshop_bridge.windows.project_registration import bound_draft_scope
from autoshop_bridge.windows.session import (
    assert_editor_snapshot, assert_native_variables, connect, draft_snapshot, load_editor_snapshot, validate_editor_snapshot,
)
from autoshop_bridge.workflows.editor_positions import _body_binding, _load_position, _source_point
from autoshop_bridge.workflows.offline import _no_links, _outside
from autoshop_bridge.workflows.source import find_literal, plan_patch, preview_patch


def _undo_files(folder):
    files = {}
    for name in ('backup.json', 'original.native', 'editor_before.json', 'editor_after.json', 'patch.json'):
        path = folder / name
        _no_links(path)
        files[name] = regular_file(path).read_bytes()
    fingerprints = {name: sha256(raw) for name, raw in files.items()}
    return files, sha256(json.dumps(fingerprints, sort_keys=True).encode('utf-8'))


def _load_undo(folder, expected):
    files, digest = _undo_files(folder)
    if digest != expected:
        raise BridgeError('Editor patch backup SHA-256 differs.')
    try:
        meta = json.loads(files['backup.json'])
        before = validate_editor_snapshot(json.loads(files['editor_before.json']))
        after = validate_editor_snapshot(json.loads(files['editor_after.json']))
        request = json.loads(files['patch.json'])
        old = before['source'].encode('utf-8')
    except ValueError as exc:
        raise BridgeError('Editor patch backup contains invalid JSON or source encoding.') from exc
    raw = files['original.native']
    if (not isinstance(meta, dict) or meta.get('schema') != 1 or meta.get('reason') != 'editor_patch'
            or meta.get('target_path') != before['target'] or meta.get('size') != len(raw)
            or meta.get('sha256') != before['native_sha256'] or sha256(raw) != before['native_sha256']
            or type(before.get('pid')) is not int or before['pid'] != after.get('pid')
            or not all(isinstance(state.get('draft_identity'), dict) and isinstance(state.get('saved_source_sha256'), str)
                       for state in (before, after))):
        raise BridgeError('Expected an exact unsaved editor patch backup.')
    changed, preview = plan_patch(old, request)
    if not preview['edited'] or before.get('source_sha256') != preview['before_sha256']:
        raise BridgeError('Editor patch backup has no verified change to undo.')
    assert_editor_snapshot(dict(before, source=changed.decode('utf-8'), source_sha256=preview['after_sha256'],
                                modified=True), after, 'Editor patch backup does not reproduce its result: {}.', draft=True)
    return before, after


def patch_draft(baseline, snapshot_file, patch_file, *, output=None, pid=None,
                dry_run=False, experimental=False, backup_root=None):
    return _change_draft(baseline, load_editor_snapshot(snapshot_file), read_json(patch_file), output=output,
                         pid=pid, dry_run=dry_run, experimental=experimental, backup_root=backup_root)


def find_draft(baseline, snapshot_file, search, *, pid=None, ignore_case=False, whole_word=False, region='all',
               offset=0, limit=20, replacement=None, selected=(), replace_all=False, patch_output=None):
    expected = load_editor_snapshot(snapshot_file)
    scope = bound_draft_scope(baseline, expected, pid)
    if (replacement is None) != (patch_output is None):
        raise BridgeError('--replace and --patch-output must be used together.')
    if patch_output is not None:
        patch_output = _outside(patch_output, scope.hcp.parent)
        if patch_output.exists() or not patch_output.parent.is_dir():
            raise BridgeError('Replacement patch output must be new and its parent must exist.')
    with scope.entered(allow_draft=True):
        adapter, target, _ = connect(Path(expected['project']), expected['program'], expected['pid'])
        current = draft_snapshot(scope, adapter, target)
        assert_editor_snapshot(expected, current, 'Editor find baseline changed: {}.', draft=True)
        result, patch = find_literal(current['source'].encode('utf-8'), search, ignore_case=ignore_case,
                                     whole_word=whole_word, region=region, offset=offset, limit=limit, replacement=replacement,
                                     selected=selected, replace_all=replace_all)
    assert_hash(target, expected['native_sha256'])
    if patch is not None:
        write_json_new(patch_output, patch)
        result['patch'] = str(patch_output)
    return dict(result, status='editor_find', target=str(target), native_sha256=current['native_sha256'],
                modified=current['modified'], buffer_write_dispatched=False, save_dispatched=False)


def comment_draft(baseline, snapshot_file, position_file, expect_position_sha256, action, *,
                  output=None, pid=None, dry_run=False, experimental=False, backup_root=None):
    expected = load_editor_snapshot(snapshot_file)
    position = _load_position(position_file, expect_position_sha256)
    identity = expected.get('draft_identity')
    project = Path(position['project'])
    if (position['kind'] != 'body' or not isinstance(identity, dict)
            or position['program'] != expected['program'] or project.parent != Path(expected['project'])
            or project.parent / position['file'] != Path(expected['target'])
            or position['identity'].get('pid') != expected.get('pid')
            or position['native_sha256'] != expected['native_sha256']
            or position['registration_receipt_sha256'] != identity.get('registration_receipt_sha256')
            or position['document'] != identity.get('document') or position['control'] != identity.get('editor')
            or not isinstance(expected.get('source_sha256'), str)
            or any(position.get(key) != value for key, value in _body_binding(expected).items())):
        raise BridgeError('Captured body selection differs from the target draft.')
    view = position['view']
    source = expected['source'].encode('utf-8')
    if _source_point(source, view['caret']) != (view['line'], view['column']):
        raise BridgeError('Captured selection caret offset disagrees with its source coordinates.')
    start, end = sorted((view['anchor'], view['caret']))
    first_line, first_column = _source_point(source, start)
    last_line, last_column = _source_point(source, end)
    document = dict(schema=3, source_sha256=expected['source_sha256'], operations=[
        dict(action=action, start=dict(line=first_line, column=first_column),
             end=dict(line=last_line, column=last_column))])
    return _change_draft(baseline, expected, document, output=output, pid=pid, dry_run=dry_run,
                         experimental=experimental, backup_root=backup_root)


def undo_patch(baseline, patch_backup, expect_undo_sha256, *, output=None, pid=None, dry_run=False,
               experimental=False, backup_root=None):
    _no_links(patch_backup)
    folder = Path(patch_backup).resolve(strict=True)
    before, after = _load_undo(folder, expect_undo_sha256)
    request = dict(patch_backup=str(folder), undo_sha256=expect_undo_sha256)
    return _change_draft(baseline, after, request, output=output, pid=pid, dry_run=dry_run,
                         experimental=experimental, backup_root=backup_root, restore=before)


def _change_draft(baseline, expected, document, *, output, pid, dry_run, experimental, backup_root, restore=None):
    if not dry_run and (not experimental or output is None):
        raise BridgeError('Applying an editor patch requires --experimental and a new --output snapshot.')
    action = 'editor_patch' if restore is None else 'editor_patch_undo'
    scope = bound_draft_scope(baseline, expected, pid)
    if output is not None:
        output = _outside(output, scope.hcp.parent)
        if output.exists() or not output.parent.is_dir():
            raise BridgeError('Editor patch output must be new and its parent must exist.')
    result = None
    phase = 'pre_dispatch'
    try:
        with scope.entered(allow_draft=True):
            adapter, target, _ = connect(Path(expected['project']), expected['program'], expected['pid'])
            current = draft_snapshot(scope, adapter, target)
            assert_editor_snapshot(expected, current, 'Editor patch baseline changed: {}.', draft=True)
            if restore is None:
                changed, preview = plan_patch(current['source'].encode('utf-8'), document)
            else:
                changed = restore['source'].encode('utf-8')
                preview = preview_patch(current['source'].encode('utf-8'), changed)
                preview.update(document)
            modified = True if restore is None else restore['modified']
            if not modified and parse(assert_hash(target, expected['native_sha256']),
                                      target.suffix.lower()[1:]).source != changed:
                raise BridgeError('Cannot restore a clean state when the original draft differs from the native body.')
            preview.update(target=str(target), native_sha256=current['native_sha256'],
                           modified_before=current['modified'], save_dispatched=False)
            if restore is not None:
                preview['modified_after'] = modified
            if dry_run:
                return dict(preview, status=action + '_ready')

            if preview['edited']:
                _no_links(backup_root or target.parent / '.autoshop_bridge_backups')
                with target_lock(target):
                    raw = assert_hash(target, expected['native_sha256'])
                    if current['variables'] is not None:
                        assert_native_variables(parse(raw, target.suffix.lower()[1:]), current['variables'])
                    saved = create_backup(target, raw, backup_root, action)
                    write_json_new(saved / 'editor_before.json', current)
                    write_json_new(saved / ('patch.json' if restore is None else 'undo_request.json'), document)
                    scope.get_registration(scope.hcp)
                    before = draft_snapshot(scope, adapter, target)
                    assert_editor_snapshot(current, before, 'Editor changed before patch dispatch: {}.', draft=True)
                    if restore is not None and _undo_files(Path(document['patch_backup']))[1] != document['undo_sha256']:
                        raise BridgeError('Editor patch backup changed before undo dispatch.')
                    phase = 'buffer_dispatch'
                    result = dict(preview, backup=str(saved), buffer_dispatch_attempted=True)
                    adapter.write(changed)
                    phase = 'buffer_readback'
                    current = draft_snapshot(scope, adapter, target)
                    wanted = dict(before, source=changed.decode('utf-8'),
                                  source_sha256=preview['after_sha256'], modified=modified)
                    if not modified and current['modified']:
                        assert_editor_snapshot(dict(wanted, modified=True), current,
                                               'Restored body differs before marking it clean: {}.', draft=True)
                        assert_hash(target, expected['native_sha256'])
                        phase = 'restore_save_point'
                        result['save_point_dispatch_attempted'] = True
                        adapter.mark_saved_point(changed)
                        current = draft_snapshot(scope, adapter, target)
                    assert_editor_snapshot(wanted, current, 'Editor patch readback differs: {}.', draft=True)
                    current.update(status='editor_read', opened=False)
                    write_json_new(saved / 'editor_after.json', current)
                    phase = 'project_readback'
            else:
                current.update(status='editor_read', opened=False)
        phase = 'snapshot_output'
        assert_hash(target, expected['native_sha256'])
        write_json_new(output, current)
        if preview['edited'] and restore is None:
            phase = 'undo_checkpoint'
            result['undo_sha256'] = _undo_files(saved)[1]
        status = 'editor_patched_not_saved' if restore is None else 'editor_patch_undone_not_saved'
        return dict(result or preview, status=status if preview['edited'] else 'unchanged',
                    output=str(output), modified=current['modified'], native_unchanged=True)
    except (BridgeError, OSError) as exc:
        if result is None:
            raise
        return dict(result, status='partial', phase=phase, error=str(exc))
