"""Reviewed AutoShop tree maintenance with a separate closed-project readback."""

import json
from pathlib import Path
import uuid

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.litest_registration import compare_saved_registration as _registration_matches
from autoshop_bridge.projects.offline_guard import exclusive_project_file, read_locked
from autoshop_bridge.windows.program_tree import ProgramTree
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.workflows import program_maintenance as native
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


def _current(scope, action, selection, new_name):
    hcp = scope.hcp
    folder = _member(hcp.parent, 'folder.txt')
    hashes = _snapshot(hcp, {hcp.name: scope.raw})
    originals = {hcp.name: scope.raw, 'folder.txt': storage.assert_hash(folder, hashes['folder.txt'])}
    return native._build(hcp, originals, hashes, action, selection, new_name)


def plan(*, project, action, selection, new_name, output, registration_baseline, pid=None):
    scope = ProjectRegistrationScope(registration_baseline, project, pid)
    output = _outside(output, scope.hcp.parent)
    with scope.entered():
        document, _ = _current(scope, action, selection, new_name)
        if _snapshot(scope.hcp, {scope.hcp.name: scope.raw}) != document['files']:
            raise ConflictError('Project changed during editor program planning.')
    return native.write_plan(output, document, 'editor_program_ready')


def _backup(scope, plan, backup_root, plan_raw, candidates):
    hcp = scope.hcp
    before = plan['files']
    declared = {'/'.join(inventory.member_path(row['file'])) for row in scope.receipt['registration_rows'] if row['file']}
    protected = (declared | {'folder.txt', hcp.with_suffix('.hcpp').name, 'steps.dat'}) & before.keys()
    run = backup_root / ('editor-program-' + uuid.uuid4().hex)
    run.mkdir(parents=True)
    backups = {hcp.name: str(storage.create_backup(hcp, scope.raw, run, 'editor_program_maintenance'))}
    for name in sorted(protected - {hcp.name}):
        path = _member(hcp.parent, name)
        raw = storage.assert_hash(path, before[name])
        backups[name] = str(storage.create_backup(path, raw, run, 'editor_program_maintenance'))
    storage.write_new(run / 'plan.json', plan_raw)
    storage.write_new(run / 'expected-hcp.native', candidates[hcp.name])
    storage.write_json_new(run / 'intent.json', dict(project=str(hcp), backups=backups, change=plan['change']))
    return run, backups


def _changes(hcp, plan, observed, *, direct):
    before = plan['files']
    expected = dict(before, **plan['candidates'])
    del expected[plan['change']['source']]
    changes = {name: dict(before=before.get(name), after=observed.get(name)) for name in sorted(before.keys() | observed)
               if before.get(name) != observed.get(name)}
    permitted = {hcp.name}
    mirror = hcp.with_suffix('.hcpp').name
    if mirror in observed:
        permitted.add(mirror)
    if not direct:
        permitted.add('folder.txt')  # Its exact state is checked after normal closure.
    if plan['action'] == 'delete':
        if 'CrossTable.crs' in before and 'CrossTable.crs' in observed:
            permitted.add('CrossTable.crs')
        if 'steps.dat' not in observed:
            permitted.add('steps.dat')
    unexpected = [name for name in sorted(expected.keys() | observed)
                  if name not in permitted and expected.get(name) != observed.get(name)]
    return changes, unexpected


def apply(*, plan_file, expect_plan_sha256, registration_baseline, backup_root, experimental=False, pid=None):
    if not experimental:
        raise BridgeError('Editor program maintenance requires --experimental and an open project.')
    approved, raw = native.load_plan(plan_file, expect_plan_sha256)
    scope = ProjectRegistrationScope(registration_baseline, approved['project'], pid)
    hcp = scope.hcp
    backup_root = _outside(backup_root, hcp.parent)
    _outside(plan_file, hcp.parent)
    with scope.entered():
        rebuilt, candidates = _current(scope, approved['action'], approved['selection'], approved['new_name'])
        if rebuilt != approved:
            raise ConflictError('Project or candidates differ from the reviewed editor program plan.')
        run, backups = _backup(scope, approved, backup_root, raw, candidates)
    tree = ProgramTree(scope, approved['change'], approved['files'][approved['change']['source']])
    result = dict(status='stopped', project=str(hcp), editor_identity=scope.receipt['closed_identity'],
                  backup_run=str(run), backups=backups, plan_sha256=expect_plan_sha256, change=approved['change'],
                  dispatch_attempted=False, save_attempted=False, registration_verified=False)

    def before_commit(detail):
        if _snapshot(hcp, {hcp.name: scope.raw}) != approved['files']:
            raise ConflictError('Project changed before native program confirmation.')
        storage.write_json_new(run / 'commit-intent.json', detail)
        result['dispatch_attempted'] = True

    try:
        tree.select()
        storage.assert_hash(plan_file, expect_plan_sha256)
        result['tree_command_attempted'] = True
        tree.open_editor(approved['action'])
        if approved['action'] == 'rename':
            tree.rename(before_commit)
        else:
            tree.delete(before_commit)
        tree.verify_live()
        result['live_tree_verified'] = True
        result['save_attempted'] = True
        state = tree.state()
        tree.adapter.window_message(tree.adapter.main, 0x111, 32861)
        tree.driver.verify_responsive(state)
        tree.verify_live()
        observed = _snapshot(hcp, {hcp.name: scope.raw})
        changes, unexpected = _changes(hcp, approved, observed, direct=False)
        result.update(status='editor_program_saved_pending_readback', files_changed=changes, unexpected_files=unexpected)
        if unexpected:
            raise ConflictError('AutoShop changed project files outside the reviewed program operation.')
    except (BridgeError, OSError) as exc:
        result.update(status='partial' if result['dispatch_attempted'] else 'stopped', error=str(exc))
    output = run / 'run.json'
    try:
        storage.write_json_new(output, _seal(result))
        result.update(run_file=str(output), run_sha256=storage.sha256(output.read_bytes()))
    except (BridgeError, OSError) as exc:
        result.update(status='partial', receipt_error=str(exc))
    return result


def verify(*, run_file, expect_run_sha256, output=None):
    _no_links(run_file)
    try:
        run = json.loads(storage.assert_hash(run_file, expect_run_sha256))
    except (ValueError, UnicodeError) as exc:
        raise BridgeError('Invalid program editor run receipt JSON.') from exc
    if not isinstance(run, dict):
        raise BridgeError('Expected a program editor run receipt.')
    _verify(run)
    if run.get('status') != 'editor_program_saved_pending_readback':
        raise BridgeError('Expected an editor program run with an observed save and pending closed readback.')
    directory = Path(run_file).parent
    plan, _ = native.load_plan(directory / 'plan.json', run['plan_sha256'])
    hcp = _project(plan['project'])
    _outside(run_file, hcp.parent)
    if output is not None:
        output = _outside(output, hcp.parent)
    expected_hcp = inventory.registration(storage.assert_hash(directory / 'expected-hcp.native', plan['candidates'][hcp.name]))
    with exclusive_project_file(hcp) as hcp_file, exclusive_project_file(hcp.with_name('folder.txt')) as folder_file:
        raw = read_locked(hcp_file)
        actual_hcp = inventory.registration(raw)
        observed = _snapshot(hcp, {hcp.name: raw, 'folder.txt': read_locked(folder_file)})
        changes, unexpected = _changes(hcp, plan, observed, direct=True)
        xml_matches, metadata = _registration_matches(actual_hcp, expected_hcp)
        verified = xml_matches and not unexpected
        result = dict(status='editor_program_persistent_verified' if verified else 'partial', project=str(hcp),
                      pair_verified=verified, registration_verified=xml_matches, files_changed=changes,
                      unexpected_files=unexpected, native_save_metadata=metadata,
                      native_hcp_sha256=observed[hcp.name], change=plan['change'])
        if output is not None:
            storage.write_json_new(output, result)
        return result
