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


def _source_context(locks, project, source_project, paths):
    if source_project is None:
        return None
    source = _project(source_project)
    if source.parent == project.parent or source.parent in project.parents or project.parent in source.parents:
        raise BridgeError('Module transfer requires independent closed source and target projects.')
    for path in paths:
        _outside(path, source.parent)
    folder = source.with_name('folder.txt')
    _no_links(folder)
    originals = {p.name: read_locked(locks.enter_context(exclusive_project_file(p))) for p in (source, folder)}
    return source, originals, _snapshot(source, originals)


def _check_source(context):
    if context and _snapshot(context[0], context[1]) != context[2]:
        raise ConflictError('Module source changed during observation.')


def _build(project, originals, files, copies, stamp, module_request=None, *, source_context=None):
    hcp, folder = originals[project.name], originals['folder.txt']
    root = inventory.registration(hcp)
    if root.findtext('ProjVersion') != 'AutoShop V4.12.0.3':
        raise BridgeError('Object copy requires the observed V4.12.0.3 registration.')
    reserved = {Path(path).stem.casefold() for path in files if Path(path).parent == Path('.')}
    rows, candidates = [], {}
    groups = []
    group_by_target = {}
    original_sites = {}
    origin, original_root, source_files = project, root, files
    if source_context is not None:
        if module_request is None:
            raise BridgeError('A separate source requires --module-groups.')
        origin, source_originals, source_files = source_context
        original_root = inventory.registration(source_originals[origin.name])
        if (not root.findtext('GCMModal') or root.findtext('GCMModal') != original_root.findtext('GCMModal')
                or original_root.findtext('ProjVersion') != 'AutoShop V4.12.0.3'):
            raise BridgeError('Cross-project module groups require the same model and V4.12.0.3 registrations.')
    if module_request is not None:
        from autoshop_bridge.workflows.object_module import groups_request
        groups = groups_request(module_request)
        for group in groups:
            if source_context and (group['globals'] or group['instances']):
                raise BridgeError('Cross-project groups copy objects only. GVT and FBI mappings require the same project.')
            for _, target in _requests(group['objects']):
                if target.casefold() in group_by_target:
                    raise ConflictError('Duplicate module copy destination: ' + target)
                group_by_target[target.casefold()] = group['name']
        copies = [item for group in groups for item in group['objects']]
    for source, target in _requests(copies):
        entry = _source(original_root, source)
        kind, role = entry['kind'], entry['type']
        if target.casefold() in reserved:
            raise ConflictError('An existing root file already uses the copy destination: ' + target)
        file = entry['file']
        if file not in source_files:
            raise BridgeError('The registered source object has no readable root file: ' + file)
        original = storage.assert_hash(_member(origin.parent, file), source_files[file])
        if groups and kind in ('ld_subprogram', 'ld_fb') and file not in original_sites:
            from autoshop_bridge.workflows.object_module import _coil_sites
            original_sites[file] = _coil_sites(original, kind == 'ld_fb')
        candidate = object_copy.clone_native(original, kind, entry['name'], target)
        native_name = target + KINDS[role][1]
        hcp, folder, registration = _registration(hcp, folder, kind, target, stamp)
        declarations, body, diagram = _observations(entry, original)
        embedded = _executions(original_root, entry, diagram) if kind in ('ld_subprogram', 'ld_fb') else []
        if embedded:
            is_fb = kind == 'ld_fb'
            hcp, candidate = _add_executions(hcp, registration['registration_id'], embedded, stamp, candidate,
                                              function_block=is_fb)
            locations = {item['target_reference']: (item['row'], item['col']) for item in embedded}
            litest_registration.verify_execute_rows(inventory.registration(hcp), registration['registration_id'],
                                                     locations, program_type=role[1])
        rows.append(dict(source=file, target=native_name, kind=kind, file_type=role[0], program_type=role[1],
                         source_registration_id=entry['id'], source_sha256=source_files[file], **registration,
                         declared_types=[dict(declaration=name, type_code=code, type_text=text)
                                         for name, code, text, _ in declarations],
                         source_call_candidates=[item for item in source_chains(body) if item['call']],
                         ladder_call_candidates=[dict(id=node['id'], text=node['text']) for node in diagram
                                                 if node['text'].upper().startswith(('CALL ', 'CALL_FB '))],
                         embedded_bindings=embedded))
        if groups:
            rows[-1]['module_group'] = group_by_target[target.casefold()]
        candidates[native_name] = candidate
        reserved.add(target.casefold())
    extra = {}
    if source_context:
        extra.update(source_project=str(origin), source_files=source_files,
                     dependency_scope='selected_objects_only_unmapped_references_preserved_by_name')
    policy = 'preserve_source_references'
    if groups:
        from autoshop_bridge.workflows.object_module import bind_groups
        extra.update(module_request=module_request, groups=bind_groups(project, root, files, groups, rows, candidates))
        if original_sites:
            from autoshop_bridge.workflows.object_module import output_review
            extra['output_review'] = output_review(project, root, files, rows, candidates, original_sites)
        policy = 'rebind_selected_module_names'
    candidates.update({'folder.txt': folder, project.name: hcp})
    document = _seal(dict(schema=1, kind='offline_object_copy', project=str(project), stamp=stamp,
                          requested=copies, reference_policy=policy, objects=rows, files=files,
                          candidates={file: storage.sha256(raw) for file, raw in candidates.items()}, **extra))
    return document, candidates


def plan(*, project, copies=None, output, module_groups=None, source_project=None):
    hcp = _project(project)
    folder = hcp.with_name('folder.txt')
    _no_links(folder)
    output = _outside(output, hcp.parent)
    if (copies is None) == (module_groups is None):
        raise BridgeError('Supply object copies or one module group request.')
    module_request = storage.read_json(storage.regular_file(_outside(module_groups, hcp.parent))) if module_groups else None
    with ExitStack() as locks, exclusive_project_file(hcp) as hcp_stream, exclusive_project_file(folder) as folder_stream:
        source = _source_context(locks, hcp, source_project, (output,))
        originals = {hcp.name: read_locked(hcp_stream), folder.name: read_locked(folder_stream)}
        files = _snapshot(hcp, originals)
        document, _ = _build(hcp, originals, files, copies, datetime.now().strftime(litest_registration.STAMP_FORMAT),
                             module_request, source_context=source)
        _check_source(source)
        if _snapshot(hcp, originals) != files:
            raise ConflictError('Project changed during object copy planning.')
        storage.write_json_new(output, document)
    result = dict(status='offline_copy_ready', plan_file=str(output), plan_sha256=storage.sha256(output.read_bytes()),
                  objects=document['objects'], reference_policy=document['reference_policy'])
    if 'groups' in document:
        result['groups'] = document['groups']
    if 'output_review' in document:
        result['output_review'] = document['output_review']
    if source:
        result.update(source_project=str(source[0]), dependency_scope=document['dependency_scope'])
    return result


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
        source = _source_context(locks, hcp, approved.get('source_project'), (plan_file, backup_root))
        handles = {path.name: locks.enter_context(exclusive_project_file(path, writable=True)) for path in (hcp, folder)}
        originals = {name: read_locked(handle) for name, handle in handles.items()}
        files = _snapshot(hcp, originals)
        if files != approved['files']:
            raise ConflictError('Project files differ from the reviewed object copy plan.')
        rebuilt, candidates = _build(hcp, originals, files, approved['requested'], approved['stamp'],
                                     approved.get('module_request'), source_context=source)
        if rebuilt != approved:
            raise ConflictError('Rebuilt object copy candidates differ from the plan.')
        target_types = {row['target']: (row['file_type'], row['program_type']) for row in approved['objects']}
        edited_tables = sorted((candidates.keys() & files.keys()) - originals.keys())
        for name in edited_tables:
            path = _member(hcp.parent, name)
            stream = locks.enter_context(exclusive_project_file(path, writable=True))
            originals[name] = read_locked(stream)
            if storage.sha256(originals[name]) != files[name]:
                raise ConflictError('Module table changed during copy planning: ' + name)
            handles[name] = stream
        run = backup_root / ('offline-copy-' + uuid.uuid4().hex)
        run.mkdir(parents=True)
        backups = {name: str(storage.create_backup(hcp.parent / name, raw, run, 'offline_object_copy',
                                                   approved['candidates'][name])) for name, raw in originals.items()}
        storage.write_new(run / 'plan.json', raw_plan)
        storage.write_json_new(run / 'intent.json', dict(project=str(hcp), absent_before=list(target_types), backups=backups,
                               candidates=approved['candidates'], plan_sha256=expect_plan_sha256))
        storage.assert_hash(plan_file, expect_plan_sha256)
        _check_source(source)
        if _snapshot(hcp, originals) != files:
            raise ConflictError('Project changed while preparing copy backups.')
        result = dict(status='offline_copy_applied', project=str(hcp), backup_run=str(run), objects=approved['objects'],
                      reference_policy=approved['reference_policy'], non_targets_verified=False)
        if 'groups' in approved:
            result['groups'] = approved['groups']
        if 'output_review' in approved:
            result['output_review'] = approved['output_review']
        if source:
            result.update(source_project=str(source[0]), dependency_scope=approved['dependency_scope'])
        publish_registered_bodies(hcp, candidates, target_types, originals, files, handles, locks, result,
                                  edited_tables=edited_tables)
        if source:
            try:
                _check_source(source)
                result['source_files_verified'] = True
            except (BridgeError, OSError) as exc:
                result.update(status='partial', source_files_verified=False, source_check_error=str(exc))
        path = run / 'receipt.json'
        try:
            storage.write_json_new(path, result)
            result['receipt'] = str(path)
        except (OSError, BridgeError) as exc:
            result.update(status='partial', receipt_error=str(exc))
        return result
