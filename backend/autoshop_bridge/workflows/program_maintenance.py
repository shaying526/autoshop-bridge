"""Plan and apply native rename or deletion of one ordinary subprogram."""

from contextlib import ExitStack
import json
import os
import uuid

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import fb, fc, st
from autoshop_bridge.projects import inventory, litest_registration
from autoshop_bridge.projects.offline_guard import dispose_locked_file, exclusive_project_file, read_locked
from autoshop_bridge.projects.query import source_chains
from autoshop_bridge.workflows.object_copy import _source
from autoshop_bridge.workflows.object_import import _executions, _model
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot, _write_existing
from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes


def _text_references(text, key, location):
    return [dict(location, evidence='litest_call_candidate', line=token['line'], column=token['column'])
            for token in source_chains(text)
            if token['call'] and len(token['names']) == 1 and token['names'][0].casefold() == key]


def _references(root, name, read):
    candidates, unread = [], []
    key = name.casefold()
    for row in root.findall('file'):
        native_type = row.findtext('FileType')
        file = row.findtext('FileName')
        if not file or native_type not in {'1', '45', '80', '81', '82'}:
            continue
        try:
            raw = read(file)
            if native_type in {'80', '81', '82'}:
                parse = {'80': st.parse, '81': fb.parse, '82': fc.parse}[native_type]
                candidates.extend(_text_references(parse(raw).source.decode('utf-8'), key, {'file': file}))
                continue
            graph = (inspect_program_bytes(raw, read_only_archive_62=True) if native_type == '1'
                     else inspect_bytes(raw, allow_archive_62=True))
        except (BridgeError, UnicodeError) as exc:
            unread.append(dict(file=file, reason=str(exc)))
            continue
        for node in graph['elements']:
            location = dict(file=file, network=node['network_marker_ordinal'], element_id=node['id'])
            words = node['text'].split()
            if len(words) == 2 and words[0].upper() == 'CALL' and words[1].casefold() == key:
                candidates.append(dict(location, evidence='native_ld_call_candidate'))
            if 'embedded_st' in node:
                candidates.extend(_text_references(node['embedded_st']['source'], key, location))
    return dict(candidates=candidates, unread_sources=unread, scope='direct_calls_in_supported_program_bodies',
                rewritten=False)


def _build(project, originals, hashes, action, selection, new_name):
    if action not in {'rename', 'delete'} or (action == 'rename') != bool(new_name):
        raise BridgeError('Rename requires --new-name. Delete accepts no new name.')
    root = inventory.registration(originals[project.name])
    entry = _source(root, selection)
    if entry['kind'] not in {'litest_subprogram', 'ld_subprogram'}:
        raise BridgeError('Expected an ordinary LiteST or LD subprogram.')
    if action == 'rename' and entry['kind'] != 'litest_subprogram':
        raise BridgeError('This rename layout applies to ordinary LiteST subprograms.')

    def read(file):
        if file in originals:
            return originals[file]
        if file not in hashes:
            raise BridgeError('Registered project body is missing: ' + file)
        return storage.assert_hash(_member(project.parent, file), hashes[file])

    file = entry['file']
    body = read(file)
    _, _, graph = _model(entry, body)
    executions = _executions(root, entry, graph)
    positions = {item['reference']: (item['row'], item['col']) for item in executions}
    hcp, folder, change = litest_registration.change_subprogram(originals[project.name], originals['folder.txt'],
                                                               file, entry['id'], positions, new_alias=new_name)
    candidates = {project.name: hcp, 'folder.txt': folder}
    target = change['target']
    if target:
        if target.casefold() in {name.casefold() for name in hashes}:
            raise ConflictError('Destination program file already exists: ' + target)
        candidates[target] = body
    registered = next(row for row in root.findall('file') if row.get('id') == entry['id'])
    change.update(source_alias=registered.findtext('Alias'), embedded=executions,
                  references=_references(root, entry['name'], read))
    plan = _seal(dict(schema=1, kind='offline_program_maintenance', project=str(project), action=action,
                      selection=selection, new_name=new_name, change=change, files=hashes,
                      candidates={name: storage.sha256(data) for name, data in candidates.items()}))
    return plan, candidates


def plan(*, project, action, selection, new_name, output):
    hcp = _project(project)
    folder = hcp.with_name('folder.txt')
    _no_links(folder)
    output = _outside(output, hcp.parent)
    with exclusive_project_file(hcp) as project_file, exclusive_project_file(folder) as folder_file:
        originals = {hcp.name: read_locked(project_file), folder.name: read_locked(folder_file)}
        hashes = _snapshot(hcp, originals)
        document, _ = _build(hcp, originals, hashes, action, selection, new_name)
        if _snapshot(hcp, originals) != hashes:
            raise ConflictError('Project changed during program maintenance planning.')
        return write_plan(output, document, 'offline_program_maintenance_ready')


def write_plan(output, document, status):
    storage.write_json_new(output, document)
    return dict(status=status, plan_file=str(output), plan_sha256=storage.sha256(output.read_bytes()),
                action=document['action'], change=document['change'])


def load_plan(plan_file, expect_plan_sha256):
    _no_links(plan_file)
    raw = storage.assert_hash(plan_file, expect_plan_sha256)
    try:
        approved = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise BridgeError('Invalid program maintenance plan JSON.') from exc
    if not isinstance(approved, dict):
        raise BridgeError('Expected an object in the program maintenance plan.')
    _verify(approved)
    valid_plan = (approved.get('schema') == 1 and approved.get('kind') == 'offline_program_maintenance'
                  and all(isinstance(approved.get(key), str) for key in ('project', 'action', 'selection'))
                  and (approved.get('new_name') is None or isinstance(approved['new_name'], str)))
    if not valid_plan:
        raise BridgeError('Expected a reviewed program maintenance plan.')
    return approved, raw


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Program maintenance requires --experimental and a closed project.')
    approved, raw = load_plan(plan_file, expect_plan_sha256)
    hcp = _project(approved['project'])
    folder = hcp.with_name('folder.txt')
    _no_links(folder)
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    with ExitStack() as locks:
        streams = {path.name: locks.enter_context(exclusive_project_file(path, writable=True)) for path in (hcp, folder)}
        originals = {name: read_locked(handle) for name, handle in streams.items()}
        hashes = _snapshot(hcp, originals)
        if hashes != approved.get('files'):
            raise ConflictError('Project files differ from the reviewed program maintenance plan.')
        rebuilt, candidates = _build(hcp, originals, hashes, approved['action'], approved['selection'], approved['new_name'])
        if rebuilt != approved:
            raise ConflictError('Rebuilt program maintenance candidates differ from the plan.')
        source = rebuilt['change']['source']
        source_path = _member(hcp.parent, source)
        if source_path.stat().st_nlink != 1:
            raise BridgeError('Expected an unlinked native program path.')
        with exclusive_project_file(source_path, deletable=True) as source_stream:
            if os.fstat(source_stream.fileno()).st_nlink != 1:
                raise ConflictError('Selected program acquired another hard link before removal.')
            originals[source] = read_locked(source_stream)
            if storage.sha256(originals[source]) != hashes[source]:
                raise ConflictError('Selected source changed before acquiring its exclusive handle.')
            run = backup_root / ('offline-program-' + uuid.uuid4().hex)
            run.mkdir(parents=True)
            backups = {name: str(storage.create_backup(hcp.parent / name, data, run, 'offline_program_maintenance',
                                                       rebuilt['candidates'].get(name))) for name, data in originals.items()}
            storage.write_new(run / 'plan.json', raw)
            storage.write_json_new(run / 'intent.json', dict(backups=backups, remove=source,
                                   candidates=rebuilt['candidates'], plan_sha256=expect_plan_sha256))
            storage.assert_hash(plan_file, expect_plan_sha256)
            if _snapshot(hcp, originals) != hashes:
                raise ConflictError('Project changed while preparing program maintenance backups.')
            result = _publish(hcp, source_stream, streams, locks, originals, approved, candidates, run, backups)
        _finish(hcp, streams, approved, result)
        try:
            path = run / 'receipt.json'
            storage.write_json_new(path, result)
            result['receipt'] = str(path)
        except (OSError, BridgeError) as exc:
            result.update(status='partial', receipt_error=str(exc))
        return result


def _publish(hcp, source_stream, streams, locks, originals, plan, candidates, run, backups):
    source = plan['change']['source']
    target = plan['change']['target']
    result = dict(status='offline_program_maintenance_applied', action=plan['action'], change=plan['change'],
                  project=str(hcp), backup_run=str(run), backups=backups, removal_dispatched=False)
    attempted = []
    try:
        if target:
            path = hcp.parent / target
            storage.write_new(path, candidates[target])
            streams[target] = locks.enter_context(exclusive_project_file(path))
        for name in ('folder.txt', hcp.name):
            attempted.append(name)
            _write_existing(streams[name], candidates[name])
        actual = {name: read_locked(handle) for name, handle in streams.items()}
        actual[source] = read_locked(source_stream)
        if _snapshot(hcp, actual) != dict(plan['files'], **plan['candidates']):
            raise ConflictError('Program maintenance readback differs before source removal.')
        dispose_locked_file(source_stream)
        result['removal_dispatched'] = True
    except (BridgeError, OSError) as exc:
        failures = {}
        for name in reversed(attempted):
            try:
                _write_existing(streams[name], originals[name])
            except (BridgeError, OSError) as recovery_error:
                failures[name] = str(recovery_error)
        result.update(status='stopped', error=str(exc), rollback_errors=failures)
    return result


def _finish(hcp, streams, plan, result):
    source = plan['change']['source']
    expected = dict(plan['files'], **plan['candidates'])
    del expected[source]
    try:
        observed = _snapshot(hcp, {name: read_locked(handle) for name, handle in streams.items()})
    except (BridgeError, OSError) as exc:
        result.update(status='partial', final_readback_error=str(exc), pair_verified=False)
        return
    affected = set(plan['candidates']) | {source}
    result['landed'] = {name: observed.get(name) for name in sorted(affected)}
    verified = result['removal_dispatched'] and observed == expected
    result['pair_verified'] = verified
    if not verified and observed != plan['files']:
        result['status'] = 'partial'
    if result['removal_dispatched'] and not verified:
        result.update(status='partial', error='Final file state differs after the source removal request.')
