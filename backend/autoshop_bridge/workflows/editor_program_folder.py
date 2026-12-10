"""Apply a reviewed program folder plan in AutoShop and verify after normal closure."""

from contextlib import ExitStack
import json
from pathlib import Path
import uuid

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.projects import inventory, program_folders
from autoshop_bridge.windows.folder_tree import FolderTree
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.workflows import program_folder
from autoshop_bridge.workflows.editor_program import _registration_matches
from autoshop_bridge.workflows.offline import _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


def apply(*, plan_file, expect_plan_sha256, registration_baseline, backup_root, experimental=False, pid=None):
    if not experimental:
        raise BridgeError('Editor folder changes require --experimental.')
    approved, raw_plan = program_folder.load_plan(plan_file, expect_plan_sha256)
    scope = ProjectRegistrationScope(registration_baseline, approved['project'], pid)
    hcp = scope.hcp
    backup_root = _outside(backup_root, hcp.parent)
    _outside(plan_file, hcp.parent)
    with scope.entered():
        rebuilt, candidate = program_folder.live_plan(scope, approved['request'])
        if rebuilt != approved:
            raise ConflictError('Project or folder candidate differs from the reviewed plan.')
        change = approved['change']
        category = approved['request'].get('category', 'program')
        run = backup_root / ('editor-program-folder-' + uuid.uuid4().hex)
        run.mkdir(parents=True)
        originals = {hcp.name: scope.raw}
        for name in ('folder.txt', hcp.with_suffix('.hcpp').name):
            if name in approved['files']:
                originals[name] = storage.assert_hash(hcp.parent / name, approved['files'][name])
        backups = {name: str(storage.create_backup(hcp.parent / name, data, run, 'editor_program_folder'))
                   for name, data in originals.items()}
        storage.write_new(run / 'plan.json', raw_plan)
        storage.write_new(run / 'expected-folder.native', candidate)
        storage.write_json_new(run / 'intent.json', dict(project=str(hcp), change=change, backups=backups,
                               plan_sha256=expect_plan_sha256))

    adapter = FolderTree(scope, category)
    desired = program_folders.grouped(candidate, inventory.registration(scope.raw).findall('file'))
    result = dict(status='stopped', project=str(hcp), change=change, backups=backups, backup_run=str(run),
                  plan_sha256=expect_plan_sha256, dispatch_attempted=False, save_attempted=False)

    def check_baseline():
        storage.assert_hash(plan_file, expect_plan_sha256)
        if _snapshot(hcp, {hcp.name: scope.raw}) != approved['files']:
            raise ConflictError('Project changed before the native folder operation.')

    def before_dispatch():
        adapter.state()
        check_baseline()
        result['dispatch_attempted'] = True
        storage.write_json_new(run / 'dispatch.json', dict(change=change, pid=adapter.pid))

    try:
        action = change['action']
        if action == 'create':
            parent = program_folders.folder_path(change['parent'])
            adapter.create(parent, change['folder'], before_dispatch, check_baseline)
        elif action == 'move':
            parent = program_folders.folder_path(change['parent'])
            source = program_folders.folder_path(change['source']) + (change['alias'],)
            adapter.move(source, parent, before_dispatch)
        elif action == 'rename_folder':
            source = program_folders.folder_path(change['source'])
            target = program_folders.folder_path(change['target'])
            adapter.rename(source, target[-1], before_dispatch, check_baseline)
        elif action == 'move_folder':
            source = program_folders.folder_path(change['source'])
            target = program_folders.folder_path(change['target'])
            adapter.move(source, target[:-1], before_dispatch)
        else:
            adapter.delete(program_folders.folder_path(change['source']), before_dispatch, check_baseline)
        observation = scope.observe(folder_layouts=desired)
        storage.write_json_new(run / 'tree-after.json', observation['raw_tree'])
        result['live_tree_verified'] = True
        state = adapter.state()
        result['save_attempted'] = True
        adapter.adapter.window_message(adapter.adapter.main, 0x111, 32861)
        adapter.driver.verify_responsive(state)
        scope.observe(folder_layouts=desired)
        hashes = _snapshot(hcp, {hcp.name: scope.raw})
        if _unexpected(hcp, approved['files'], hashes):
            raise ConflictError('AutoShop changed unrelated project files while saving the folder tree.')
        result.update(status='editor_program_folder_saved_pending_readback', files_changed=_delta(approved['files'], hashes))
    except (BridgeError, OSError) as exc:
        result.update(status='partial' if result['dispatch_attempted'] else 'stopped', error=str(exc))
        if result['dispatch_attempted'] and not result.get('live_tree_verified'):
            try:
                storage.write_json_new(run / 'tree-stopped.json', adapter.adapter.accessible('tree_inventory', adapter.tree))
            except (BridgeError, OSError) as observation:
                result['tree_observation_error'] = str(observation)
    output = run / 'run.json'
    try:
        storage.write_json_new(output, _seal(result))
        result.update(run_file=str(output), run_sha256=storage.sha256(output.read_bytes()))
    except (BridgeError, OSError) as exc:
        result.update(status='partial', receipt_error=str(exc))
    return result


def _delta(before, after):
    return {name: dict(before=before.get(name), after=after.get(name)) for name in sorted(before.keys() | after)
            if before.get(name) != after.get(name)}


def _unexpected(hcp, before, after):
    return sorted(_delta(before, after).keys() - {hcp.name, hcp.with_suffix('.hcpp').name, 'folder.txt'})


def verify(*, run_file, expect_run_sha256, output=None):
    _no_links(run_file)
    try:
        run = json.loads(storage.assert_hash(run_file, expect_run_sha256))
    except (ValueError, UnicodeError) as exc:
        raise BridgeError('Invalid program folder editor receipt.') from exc
    if not isinstance(run, dict):
        raise BridgeError('Expected a saved program folder editor receipt.')
    _verify(run)
    if run.get('status') != 'editor_program_folder_saved_pending_readback':
        raise BridgeError('Require an observed editor save pending closed readback.')
    directory = Path(run_file).parent
    approved, _ = program_folder.load_plan(directory / 'plan.json', run['plan_sha256'])
    hcp = _project(approved['project'])
    _outside(run_file, hcp.parent)
    if output is not None:
        output = _outside(output, hcp.parent)
    planned = storage.assert_hash(directory / 'expected-folder.native', approved['candidate_sha256'])
    previous = inventory.registration(storage.assert_hash(Path(run['backups'][hcp.name]) / 'original.native',
                                                         approved['files'][hcp.name]))
    with ExitStack() as locks:
        path, _, actual = program_folder._closed_files(locks, hcp)
        raw = actual[hcp.name]
        observed = _snapshot(hcp, actual)
        project_ok, metadata = _registration_matches(inventory.registration(raw), previous)
        category = approved['request'].get('category', 'program')
        rows, _, _ = program_folder._layout(raw, actual[path.name], category)
        folders_ok = program_folders.verify_order_writeback(planned, actual[path.name], rows)
        unexpected = _unexpected(hcp, approved['files'], observed)
        verified = project_ok and folders_ok and not unexpected
        result = dict(status='editor_program_folder_persistent_verified' if verified else 'partial',
                      project=str(hcp), change=approved['change'], registration_verified=project_ok,
                      folders_verified=folders_ok, native_save_metadata=metadata, unexpected_files=unexpected,
                      files_changed=_delta(approved['files'], observed))
        if output is not None:
            storage.write_json_new(output, result)
        return result
