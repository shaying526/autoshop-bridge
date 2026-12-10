"""Read, plan and apply display-folder changes without changing registration."""

from contextlib import ExitStack
import json
from pathlib import Path
import re
import uuid

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.projects import inventory, program_folders
from autoshop_bridge.projects.offline_guard import exclusive_project_file, read_locked
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot, _write_existing


def _layout(hcp_data, data, category='program'):
    registered = inventory.registration(hcp_data)
    if registered.findtext('ProjVersion') != 'AutoShop V4.12.0.3':
        raise BridgeError('Program folders require AutoShop V4.12.0.3 registration.')
    rows = registered.findall('file')
    ids = {row.get('id') for row in rows}
    if len(ids) != len(rows) or any(not re.fullmatch(r'[1-9][0-9]{0,9}', item or '') for item in ids):
        raise BridgeError('Program tree requires unique native HCP file registration IDs.')
    layout = program_folders.read(data, category)
    programs = program_folders.validate(layout, rows)
    return rows, layout, programs


def _build(hcp, native, old_folder, hashes, create, move, destination, category='program',
           rename_folder=None, move_folder=None, delete_folder=None, new_name=None):
    if sum(value is not None for value in (create, move, rename_folder, move_folder, delete_folder)) != 1:
        raise BridgeError('Choose exactly one folder or member operation.')
    if (new_name is None) != (rename_folder is None):
        raise BridgeError('Folder rename requires --new-name. Other operations do not use it.')
    if (rename_folder is not None or delete_folder is not None) and destination != '/':
        raise BridgeError('Use a destination with create or move, not with folder rename or delete.')
    rows, layout, programs = _layout(native, old_folder, category)
    parent = program_folders.folder_path(destination)
    if create is not None:
        entries = program_folders.create(layout, parent, create)
        change = dict(action='create', parent=destination, folder=create)
    elif move is not None:
        matches = [row for row in rows if row.findtext('FileName') in programs
                   and move in (row.findtext('Caption'), row.findtext('Alias'), row.findtext('FileName'))]
        if len(matches) != 1:
            raise BridgeError('Expected one exact registered object in category ' + category + ': ' + move)
        row, = matches
        file = row.findtext('FileName')
        source, entries = program_folders.move(layout, file, parent, programs)
        change = dict(action='move', source='/'.join(source.parent) or '/', parent=destination, file=file,
                      alias=row.findtext('Alias') or row.findtext('Caption'), registration_id=row.get('id'),
                      pou_id=int(programs[file][1]))
    else:
        operation, source_name = next((key, value) for key, value in
                                      (('rename_folder', rename_folder), ('move_folder', move_folder),
                                       ('delete_folder', delete_folder)) if value is not None)
        source = program_folders.folder_path(source_name)
        members = program_folders.folder_members(layout, source)
        if operation == 'delete_folder':
            entries = program_folders.delete_empty_folder(layout, source)
            target = None
        else:
            if operation == 'rename_folder':
                parent, name = source[:-1], new_name
            else:
                name = source[-1]
            entries = program_folders.relocate_folder(layout, source, parent, name)
            target = '/'.join(parent + (name,))
        change = dict(action=operation, source=source_name, target=target,
                      members=[item.name for item in members if item.kind == 'FILE'])
    candidate = layout.render(entries)
    after = program_folders.read(candidate, category)
    program_folders.validate(after, rows)
    request = dict(create=create, move=move, destination=destination)
    request.update({key: value for key, value in (('rename_folder', rename_folder), ('move_folder', move_folder),
                    ('delete_folder', delete_folder), ('new_name', new_name)) if value is not None})
    if category != 'program':
        request['category'] = category
        change['category'] = category
    document = _seal(dict(schema=1, kind='program_folder', project=str(hcp), request=request, change=change,
                          files=hashes, candidate_sha256=storage.sha256(candidate),
                          before=program_folders.summary(layout), after=program_folders.summary(after)))
    return document, candidate


def _closed_files(locks, hcp, *, writable=False):
    path = _member(hcp.parent, 'folder.txt')
    project = locks.enter_context(exclusive_project_file(hcp))
    folder = locks.enter_context(exclusive_project_file(path, writable=writable))
    return path, folder, {hcp.name: read_locked(project), path.name: read_locked(folder)}


def read(*, project, category='program'):
    hcp = _project(project)
    with ExitStack() as locks:
        path, _, original = _closed_files(locks, hcp)
        _, layout, _ = _layout(original[hcp.name], original[path.name], category)
        return dict(status='program_folder_read', project=str(hcp), category=category, entries=program_folders.summary(layout),
                    folder_sha256=storage.sha256(original[path.name]))


def plan(*, project, create, move, destination, output, registration_baseline=None, pid=None, category='program',
         rename_folder=None, move_folder=None, delete_folder=None, new_name=None):
    hcp = _project(project)
    output = _outside(output, hcp.parent)
    request = dict(create=create, move=move, destination=destination, category=category, rename_folder=rename_folder,
                   move_folder=move_folder, delete_folder=delete_folder, new_name=new_name)
    if registration_baseline is not None:
        from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
        scope = ProjectRegistrationScope(registration_baseline, hcp, pid)
        with scope.entered():
            document, _ = live_plan(scope, request)
    else:
        with ExitStack() as locks:
            path, _, original = _closed_files(locks, hcp)
            hashes = _snapshot(hcp, original)
            document, _ = _build(hcp, original[hcp.name], original[path.name], hashes, **request)
            if _snapshot(hcp, original) != hashes:
                raise ConflictError('Project changed during tree-folder planning.')
    storage.write_json_new(output, document)
    return dict(status='program_folder_ready', plan_file=str(output), plan_sha256=storage.sha256(output.read_bytes()),
                change=document['change'], before=document['before'], after=document['after'])


def live_plan(scope, request):
    hcp = scope.hcp
    hashes = _snapshot(hcp, {hcp.name: scope.raw})
    path = _member(hcp.parent, 'folder.txt')
    folder = storage.assert_hash(path, hashes[path.name])
    return _build(hcp, scope.raw, folder, hashes, **request)


def load_plan(plan_file, expect_plan_sha256):
    _no_links(plan_file)
    raw = storage.assert_hash(plan_file, expect_plan_sha256)
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise BridgeError('Invalid tree-folder plan JSON.') from exc
    if not isinstance(document, dict):
        raise BridgeError('Expected a reviewed tree-folder plan.')
    _verify(document)
    required = {'create', 'move', 'destination'}
    supported = required | {'category', 'rename_folder', 'move_folder', 'delete_folder', 'new_name'}
    if ((document.get('schema'), document.get('kind')) != (1, 'program_folder')
            or not isinstance(document.get('project'), str) or not isinstance(document.get('request'), dict)
            or not required <= set(document['request']) <= supported
            or any(value is not None and not isinstance(value, str) for value in document['request'].values())
            or document['request'].get('category', 'program') not in program_folders.CATEGORIES):
        raise BridgeError('Expected a reviewed program-folder plan.')
    return document, raw


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Folder write requires --experimental and a closed project.')
    approved, raw = load_plan(plan_file, expect_plan_sha256)
    hcp = _project(approved['project'])
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    with ExitStack() as locks:
        path, stream, original = _closed_files(locks, hcp, writable=True)
        hashes = _snapshot(hcp, original)
        if hashes != approved.get('files'):
            raise ConflictError('Project files differ from the reviewed program folder plan.')
        rebuilt, wanted = _build(hcp, original[hcp.name], original[path.name], hashes, **approved['request'])
        if rebuilt != approved:
            raise ConflictError('Rebuilt program folder plan differs from the reviewed plan.')
        run = backup_root / ('offline-program-folder-' + uuid.uuid4().hex)
        run.mkdir(parents=True)
        backup = storage.create_backup(path, original[path.name], run, 'program_folder', approved['candidate_sha256'])
        storage.write_new(run / 'plan.json', raw)
        storage.assert_hash(plan_file, expect_plan_sha256)
        if _snapshot(hcp, original) != hashes:
            raise ConflictError('Project changed while preparing program-folder backup.')
        result = dict(status='program_folder_applied', project=str(hcp), change=approved['change'], backup=str(backup))
        try:
            _write_existing(stream, wanted)
            expected = dict(hashes, **{path.name: approved['candidate_sha256']})
            if _snapshot(hcp, dict(original, **{path.name: read_locked(stream)})) != expected:
                raise ConflictError('Tree-folder write changed additional files or failed readback.')
        except (OSError, BridgeError) as exc:
            result.update(status='stopped', error=str(exc))
            try:
                _write_existing(stream, original[path.name])
            except (OSError, BridgeError) as recovery:
                result.update(status='partial', recovery_error=str(recovery))
        result.update(folder_sha256=storage.sha256(read_locked(stream)), non_targets_verified=result['status'] == 'program_folder_applied')
        storage.write_json_new(run / 'receipt.json', result)
        return result
