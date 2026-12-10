"""Plan and publish new names for closed-project native objects in the same HCP."""

import json
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PureWindowsPath

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import fc, object_copy
from autoshop_bridge.projects import inventory, litest_registration
from autoshop_bridge.projects.identifiers import require_new_identifier
from autoshop_bridge.projects.offline_guard import exclusive_project_file, read_locked
from autoshop_bridge.projects.query import source_chains
from autoshop_bridge.workflows.object_import import _add_executions, _executions, _model
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot, publish_registered_bodies


KINDS = {('80', '1'): ('litest_subprogram', '.ST'), ('1', '1'): ('ld_subprogram', '.LD'),
         ('81', '7'): ('litest_fb', '.FB'), ('45', '7'): ('ld_fb', '.FB'),
         ('82', '8'): ('litest_fc', '.FC'), ('31', '3'): ('structure', '.stru')}


def _requests(copies):
    if not isinstance(copies, list) or not copies:
        raise BridgeError('Expected one or more explicit source=destination copies.')
    targets = set()
    for request in copies:
        if not isinstance(request, str) or request.count('=') != 1:
            raise BridgeError('Copy selection must be exact source=destination.')
        source, target = request.split('=', 1)
        if not source:
            raise BridgeError('Copy selection needs an exact source caption or filename.')
        require_new_identifier(target)
        if target.casefold() in targets:
            raise BridgeError('Each copy destination must be distinct.')
        targets.add(target.casefold())
        yield source, target


def _registration(hcp, folder, kind, name, stamp):
    if kind in ('litest_subprogram', 'ld_subprogram'):
        if not name.startswith('SBR_'):
            raise BridgeError('A copied subprogram destination requires its full SBR_ name.')
        hcp, folder, ident, pou = litest_registration.add_subprogram(hcp, folder, name[4:], stamp,
                                                                    ladder=kind == 'ld_subprogram')
        return hcp, folder, dict(registration_id=ident, pou_id=pou)
    if kind == 'structure':
        hcp, folder, ident = litest_registration.add_structure(hcp, folder, name, stamp)
    elif kind == 'litest_fc':
        hcp, folder, ident = litest_registration.add_fc(hcp, folder, name, stamp)
    else:
        hcp, folder, ident, _ = litest_registration.add_imported_fb(hcp, folder, name, stamp,
                                                                   '81' if kind == 'litest_fb' else '45')
    return hcp, folder, dict(registration_id=ident)


def _source(root, identifier):
    matches = [row for row in root.findall('file') if row.findtext('FileName')
               and identifier in (row.findtext('FileName'), row.findtext('Caption'), row.findtext('Alias'))]
    if len(matches) != 1:
        raise BridgeError('Expected one exact registered source object: ' + identifier)
    row, = matches
    file = row.findtext('FileName')
    role = row.findtext('FileType'), row.findtext('ProgType')
    path = PureWindowsPath(file)
    name = path.stem
    alias = row.findtext('Alias') or ''
    # Normal AutoShop rename of a plain LiteST subprogram uppercases the
    # stored filename and Caption, but keeps the typed spelling in Alias.
    native_renamed_st = role == ('80', '1') and name == name.upper() and alias.upper() == name
    if (role not in KINDS or path.name != file or path.suffix.lower() != KINDS[role][1].lower()
            or name != row.findtext('Caption') or (name != alias and not native_renamed_st)
            or row.findtext('Encrypted') != '0' or row.findtext('SysSTFunc') != '0'):
        raise BridgeError('Source object has an unsupported registration or archive kind: ' + file)
    return dict(file=file, name=name, kind=KINDS[role][0], id=row.get('id'), type=role)


def _observations(entry, raw):
    if entry['kind'] == 'litest_fc':
        native = fc.parse(raw)
        declarations = [(row.name, row.type_code, row.type_text, None) for row in native.variables]
        return declarations, native.source.decode('utf-8'), ()
    return _model(entry, raw)


def _build(project, originals, files, copies, stamp):
    hcp, folder = originals[project.name], originals['folder.txt']
    root = inventory.registration(hcp)
    if root.findtext('ProjVersion') != 'AutoShop V4.12.0.3':
        raise BridgeError('Object copy requires the observed V4.12.0.3 registration.')
    reserved = {Path(path).stem.casefold() for path in files if Path(path).parent == Path('.')}
    rows, candidates = [], {}
    for source, target in _requests(copies):
        entry = _source(root, source)
        kind, role = entry['kind'], entry['type']
        if target.casefold() in reserved:
            raise ConflictError('An existing root file already uses the copy destination: ' + target)
        file = entry['file']
        if file not in files:
            raise BridgeError('The registered source object has no readable root file: ' + file)
        original = storage.assert_hash(_member(project.parent, file), files[file])
        candidate = object_copy.clone_native(original, kind, entry['name'], target)
        native_name = target + KINDS[role][1]
        hcp, folder, registration = _registration(hcp, folder, kind, target, stamp)
        declarations, body, diagram = _observations(entry, original)
        embedded = _executions(root, entry, diagram) if kind in ('ld_subprogram', 'ld_fb') else []
        if embedded:
            is_fb = kind == 'ld_fb'
            hcp, candidate = _add_executions(hcp, registration['registration_id'], embedded, stamp, candidate,
                                              function_block=is_fb)
            locations = {item['target_reference']: (item['row'], item['col']) for item in embedded}
            litest_registration.verify_execute_rows(inventory.registration(hcp), registration['registration_id'],
                                                     locations, program_type=role[1])
        rows.append(dict(source=file, target=native_name, kind=kind, file_type=role[0], program_type=role[1],
                         source_registration_id=entry['id'], source_sha256=files[file], **registration,
                         declared_types=[dict(declaration=name, type_code=code, type_text=text)
                                         for name, code, text, _ in declarations],
                         source_call_candidates=[item for item in source_chains(body) if item['call']],
                         ladder_call_candidates=[dict(id=node['id'], text=node['text']) for node in diagram
                                                 if node['text'].upper().startswith(('CALL ', 'CALL_FB '))],
                         embedded_bindings=embedded))
        candidates[native_name] = candidate
        reserved.add(target.casefold())
    candidates.update({'folder.txt': folder, project.name: hcp})
    document = _seal(dict(schema=1, kind='offline_object_copy', project=str(project), stamp=stamp,
                          requested=copies, reference_policy='preserve_source_references', objects=rows,
                          files=files, candidates={file: storage.sha256(raw) for file, raw in candidates.items()}))
    return document, candidates


def plan(*, project, copies, output):
    hcp = _project(project)
    folder = hcp.with_name('folder.txt')
    _no_links(folder)
    output = _outside(output, hcp.parent)
    with exclusive_project_file(hcp) as hcp_stream, exclusive_project_file(folder) as folder_stream:
        originals = {hcp.name: read_locked(hcp_stream), folder.name: read_locked(folder_stream)}
        files = _snapshot(hcp, originals)
        document, _ = _build(hcp, originals, files, copies, datetime.now().strftime(litest_registration.STAMP_FORMAT))
        if _snapshot(hcp, originals) != files:
            raise ConflictError('Project changed during object copy planning.')
        storage.write_json_new(output, document)
    return dict(status='offline_copy_ready', plan_file=str(output), plan_sha256=storage.sha256(output.read_bytes()),
                objects=document['objects'], reference_policy=document['reference_policy'])


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Object copy requires --experimental and a closed project.')
    _no_links(plan_file)
    raw_plan = storage.assert_hash(plan_file, expect_plan_sha256)
    try:
        approved = json.loads(raw_plan)
    except (ValueError, UnicodeError) as exc:
        raise BridgeError('Invalid object copy plan JSON.') from exc
    if not isinstance(approved, dict):
        raise BridgeError('Object copy plan must be a JSON object.')
    _verify(approved)
    if ((approved.get('schema'), approved.get('kind')) != (1, 'offline_object_copy')
            or not isinstance(approved.get('project'), str) or not isinstance(approved.get('stamp'), str)
            or not isinstance(approved.get('files'), dict) or not isinstance(approved.get('requested'), list)):
        raise BridgeError('Expected a reviewed object copy plan.')
    hcp = _project(approved['project'])
    folder = hcp.with_name('folder.txt')
    _no_links(folder)
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    with ExitStack() as locks:
        handles = {path.name: locks.enter_context(exclusive_project_file(path, writable=True)) for path in (hcp, folder)}
        originals = {name: read_locked(handle) for name, handle in handles.items()}
        files = _snapshot(hcp, originals)
        if files != approved['files']:
            raise ConflictError('Project files differ from the reviewed object copy plan.')
        rebuilt, candidates = _build(hcp, originals, files, approved['requested'], approved['stamp'])
        if rebuilt != approved:
            raise ConflictError('Rebuilt object copy candidates differ from the plan.')
        target_types = {row['target']: (row['file_type'], row['program_type']) for row in approved['objects']}
        run = backup_root / ('offline-copy-' + uuid.uuid4().hex)
        run.mkdir(parents=True)
        backups = {name: str(storage.create_backup(hcp.parent / name, raw, run, 'offline_object_copy',
                                                   approved['candidates'][name])) for name, raw in originals.items()}
        storage.write_new(run / 'plan.json', raw_plan)
        storage.write_json_new(run / 'intent.json', dict(project=str(hcp), absent_before=list(target_types), backups=backups,
                               candidates=approved['candidates'], plan_sha256=expect_plan_sha256))
        storage.assert_hash(plan_file, expect_plan_sha256)
        if _snapshot(hcp, originals) != files:
            raise ConflictError('Project changed while preparing copy backups.')
        result = dict(status='offline_copy_applied', project=str(hcp), backup_run=str(run), objects=approved['objects'],
                      reference_policy=approved['reference_policy'], non_targets_verified=False)
        publish_registered_bodies(hcp, candidates, target_types, originals, files, handles, locks, result)
        path = run / 'receipt.json'
        try:
            storage.write_json_new(path, result)
            result['receipt'] = str(path)
        except (OSError, BridgeError) as exc:
            result.update(status='partial', receipt_error=str(exc))
        return result
