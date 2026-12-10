"""Plan and apply explicitly selected literal replacements in open body drafts."""

import json
from contextlib import ExitStack
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.storage import assert_hash, create_backup, read_json, sha256, target_lock, write_json_new
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.windows.session import assert_editor_snapshot, draft_snapshot, validate_draft_save, validate_editor_snapshot
from autoshop_bridge.workflows.editor_save_list import (
    _activate, _capture, _check_preserved, _guard_dirty, _hash, _participants, _preview, _summary,
)
from autoshop_bridge.workflows.offline import _no_links, _outside
from autoshop_bridge.workflows.source import LITERAL_REGIONS, find_literal, plan_patch


def _request(value):
    required = {'schema', 'search', 'replacement', 'targets'}
    if (not required <= value.keys() <= required | {'ignore_case', 'whole_word', 'region'}
            or type(value['schema']) is not int or value['schema'] != 1
            or not isinstance(value['search'], str) or not isinstance(value['replacement'], str)
            or any(type(value.get(key, False)) is not bool for key in ('ignore_case', 'whole_word'))
            or not isinstance(value['targets'], list) or not value['targets']):
        raise BridgeError('Replacement request requires schema 1, search, replacement and explicit targets.')
    if value.get('region', 'all') not in LITERAL_REGIONS:
        raise BridgeError('Replacement region must be all, code, comments or strings.')
    programs = []
    for row in value['targets']:
        if (not isinstance(row, dict) or not isinstance(row.get('program'), str) or not row['program']
                or not (set(row) == {'program', 'matches'} and isinstance(row['matches'], list) and row['matches']
                        or set(row) == {'program', 'all'} and row['all'] is True)):
            raise BridgeError('Each replacement target needs a program and match numbers or all=true.')
        programs.append(row['program'])
    if len(programs) != len(set(programs)):
        raise BridgeError('Replacement targets must be distinct.')
    return programs


def _plan(scope, request, programs, preserved, dirty, initial):
    document, values = _preview(scope, programs, preserved, dirty, initial)
    document.update(operation='editor_replace_list', request=request)
    for row, selection in zip(document['targets'], request['targets']):
        value = values[row['program']]
        found, patch = find_literal(value['source'].encode('utf-8'), request['search'],
                                    replacement=request['replacement'], whole_word=request.get('whole_word', False),
                                    ignore_case=request.get('ignore_case', False), selected=selection.get('matches', ()),
                                    replace_all=selection.get('all', False), region=request.get('region', 'all'))
        row.update(match_count=found['total_matches'], patch=patch, preview=found['replacement_preview'])
    return document, values


def plan(baseline, *, project, pid, request_file, output):
    scope = ProjectRegistrationScope(baseline, project, pid)
    request = read_json(request_file)
    programs = _request(request)
    output = _outside(output, scope.hcp.parent)
    if output.exists() or not output.parent.is_dir():
        raise BridgeError('Replacement plan needs a new output file in an existing directory.')
    preserved, bindings, dirty, initial = _participants(scope, programs)
    with scope.entered(allow_draft=True, batch_drafts=bindings):
        document, _ = _plan(scope, request, programs, preserved, dirty, initial)
    digest = _hash(document)
    write_json_new(output, dict(document, plan_sha256=digest))
    return dict(status='editor_replace_plan_ready', output=str(output), plan_sha256=digest,
                targets=document['targets'], preserved=document['preserved'])


def _before_fields(row):
    return {key: value for key, value in row.items() if key not in ('match_count', 'patch', 'preview')}


def _candidate(before, row):
    changed, preview = plan_patch(before['source'].encode('utf-8'), row['patch'])
    if preview != row['preview']:
        raise BridgeError('Replacement candidate differs from the approved preview: ' + row['program'])
    return dict(before, source=changed.decode('utf-8'), source_sha256=preview['after_sha256'],
                modified=before['modified'] or preview['edited'])


def _read_record(path):
    _no_links(path)
    return read_json(path) if path.exists() else None


def _prepare_resume(scope, claim, run_file, run_sha, approved_digest, rows, dirty, before, wanted, status):
    run_file = _outside(run_file, scope.hcp.parent)
    raw = assert_hash(run_file, run_sha)
    run = json.loads(raw)
    if (not isinstance(run, dict) or _read_record(claim) != dict(run=str(run_file), sha256=run_sha)
            or run.get('plan_sha256') != approved_digest
            or run.get('project') != str(scope.hcp) or run.get('schema') != 1
            or not isinstance(run.get('backups'), dict)
            or set(run['backups']) != {row['program'] for row in rows if row['preview']['edited']}):
        raise BridgeError('Replacement checkpoint differs from the approved plan.')
    for row in rows:
        name = row['program']
        _, target, observed = _capture(scope, name, dirty)
        backup_path = run['backups'].get(name)
        if backup_path is None:
            if _summary(observed) != _before_fields(row):
                raise BridgeError('Unchanged target differs from its approved draft: ' + name)
            before[name] = wanted[name] = observed
            status[name]['status'] = 'unchanged'
            continue
        backup = _outside(Path(backup_path), scope.hcp.parent)
        metadata = _read_record(backup / 'backup.json')
        if (metadata is None or metadata.get('target_path') != str(target)
                or metadata.get('reason') != 'editor_replace_list' or metadata.get('sha256') != row['native_sha256']):
            raise BridgeError('Replacement backup identity differs: ' + name)
        _no_links(backup / 'original.native')
        assert_hash(backup / 'original.native', row['native_sha256'])
        original = validate_editor_snapshot(_read_record(backup / 'editor_before.json'))
        if _summary(original) != _before_fields(row):
            raise BridgeError('Replacement backup draft differs: ' + name)
        status[name]['backup'] = str(backup)
        before[name], wanted[name] = original, _candidate(original, row)
        intent = _read_record(backup / 'dispatch_intent.json')
        after = _read_record(backup / 'editor_after.json')
        if intent is None:
            if after is not None:
                raise BridgeError('Replacement checkpoint has a result without intent: ' + name)
            assert_editor_snapshot(original, observed, 'Pending replacement draft changed: {}.', draft=True)
            continue
        if intent != _summary(wanted[name]):
            raise BridgeError('Replacement dispatch intent differs from its candidate: ' + name)
        status[name]['status'] = 'buffer_dispatch_unverified'
        assert_editor_snapshot(wanted[name], observed, 'Previously dispatched draft differs from the candidate: {}.', draft=True)
        if after is not None:
            assert_editor_snapshot(wanted[name], validate_editor_snapshot(after),
                                   'Replacement result checkpoint differs: {}.', draft=True)
        else:
            write_json_new(backup / 'editor_after.json', observed)
        status[name]['status'] = 'buffer_verified_prior'
    return dict(run=str(run_file), sha256=run_sha)


def apply(baseline, plan_file, *, expect_plan_sha256, output, experimental, backup_root=None,
          resume_run=None, expect_run_sha256=None):
    _no_links(plan_file)
    approved = read_json(plan_file)
    digest = approved.pop('plan_sha256', None)
    if (not experimental or digest != expect_plan_sha256 or digest != _hash(approved)
            or approved.get('operation') != 'editor_replace_list' or approved.get('schema') != 1
            or not isinstance(approved.get('request'), dict) or type(approved.get('pid')) is not int
            or not isinstance(approved.get('project'), str) or not isinstance(approved.get('targets'), list)
            or not isinstance(approved.get('preserved'), list)):
        raise BridgeError('Replacement requires --experimental and the exact approved plan hash.')
    programs = _request(approved['request'])
    if (len(approved['targets']) != len(programs)
            or [row.get('program') for row in approved['targets'] if isinstance(row, dict)] != programs
            or any(not isinstance(row.get('target'), str) or not isinstance(row.get('preview'), dict)
                   or not isinstance(row.get('patch'), dict) or type(row['preview'].get('edited')) is not bool
                   for row in approved['targets'])):
        raise BridgeError('Replacement plan targets differ from the approved request.')
    if (resume_run is None) != (expect_run_sha256 is None) or resume_run is not None and backup_root is not None:
        raise BridgeError('Continuation requires a run file and its hash. It reuses the existing backups.')
    scope = ProjectRegistrationScope(baseline, Path(approved['project']), approved['pid'])
    if scope.receipt['receipt_sha256'] != approved.get('registration_receipt_sha256'):
        raise BridgeError('Replacement plan belongs to a different registration baseline.')
    plan_file = _outside(plan_file, scope.hcp.parent)
    claim = plan_file.with_name(plan_file.name + '.replace-run.json')
    _no_links(claim)
    output = _outside(output, scope.hcp.parent)
    if output.exists() or not output.parent.is_dir():
        raise BridgeError('Replacement apply needs a new output directory in an existing directory.')
    backup_root = _outside(backup_root, scope.hcp.parent) if backup_root is not None else output / 'backups'
    rows = approved['targets']
    status = {row['program']: dict(program=row['program'], target=row['target'], status='not_dispatched') for row in rows}
    result = dict(status='editor_replace_refused', project=str(scope.hcp), plan_sha256=digest,
                  targets=list(status.values()), save_dispatched=False, native_verified=False, preserved_verified=False)
    output.mkdir()
    phase = 'preflight'
    try:
        preserved, bindings, dirty, initial = _participants(scope, programs)
        with ExitStack() as locks:
            locks.enter_context(target_lock(scope.hcp))
            for relative in sorted(path for path, name in bindings.items() if name in status):
                locks.enter_context(target_lock(scope.hcp.parent / relative))
            with scope.entered(allow_draft=True, batch_drafts=bindings):
                if resume_run is None:
                    if claim.exists():
                        raise BridgeError('This replacement plan already has a run. Use its continuation checkpoint.')
                    observed, before = _plan(scope, approved['request'], programs, preserved, dirty, initial)
                    if observed != approved:
                        raise BridgeError('Selected or preserved draft differs from the approved replacement plan.')
                    phase = 'backups'
                    wanted, backups = {}, {}
                    for row in rows:
                        name = row['program']
                        wanted[name] = _candidate(before[name], row)
                        if not row['preview']['edited']:
                            status[name]['status'] = 'unchanged'
                            continue
                        target = Path(row['target'])
                        raw = assert_hash(target, row['native_sha256'])
                        validate_draft_save(target, raw, before[name])
                        backup = create_backup(target, raw, backup_root, 'editor_replace_list')
                        write_json_new(backup / 'editor_before.json', before[name])
                        status[name]['backup'] = backups[name] = str(backup)
                    if backups:
                        run_file = output / 'run.json'
                        write_json_new(run_file, dict(schema=1, project=str(scope.hcp), plan_sha256=digest, backups=backups))
                        pointer = dict(run=str(run_file), sha256=sha256(run_file.read_bytes()))
                        write_json_new(claim, pointer)
                        result['run'] = pointer
                else:
                    before, wanted = {}, {}
                    result['run'] = _prepare_resume(scope, claim, resume_run, expect_run_sha256, digest,
                                                    rows, dirty, before, wanted, status)
                    preserved_values = {name: _capture(scope, name, dirty)[2] for name in preserved}
                    if [_summary(preserved_values[name]) for name in preserved] != approved['preserved']:
                        raise BridgeError('Preserved draft differs from the approved replacement plan.')
                    before.update(preserved_values)

                for name in programs:
                    entry = status[name]
                    if entry['status'] != 'not_dispatched':
                        continue
                    phase = 'buffer_pre_dispatch'
                    _check_preserved(scope, preserved, before, dirty)
                    scope.get_registration(scope.hcp)
                    adapter, target, current = _capture(scope, name, dirty)
                    assert_editor_snapshot(before[name], current, 'Replacement draft changed: {}.', draft=True)
                    backup = Path(entry['backup'])
                    write_json_new(backup / 'dispatch_intent.json', _summary(wanted[name]))
                    phase = 'buffer_dispatch'
                    entry['status'] = 'buffer_dispatch_unverified'
                    adapter.write(wanted[name]['source'].encode('utf-8'))
                    phase = 'buffer_readback'
                    current = draft_snapshot(scope, adapter, target)
                    assert_editor_snapshot(wanted[name], current, 'Replacement buffer readback differs: {}.', draft=True)
                    write_json_new(backup / 'editor_after.json', current)
                    entry['status'] = 'buffer_verified'
                    dirty.add(name)

                phase = 'project_readback'
                _check_preserved(scope, preserved, before, dirty)
                for name in programs:
                    assert_editor_snapshot(wanted[name], _capture(scope, name, dirty)[2],
                                           'Replacement final draft differs: {}.', draft=True)
                _activate(scope, initial, _guard_dirty(scope, dirty)['documents'])
        result.update(status='editor_replace_buffer_verified', native_verified=True, preserved_verified=True)
    except (BridgeError, OSError, ValueError) as exc:
        if any(row['status'].startswith('buffer_') for row in status.values()):
            result['status'] = 'partial'
        result.update(phase=phase, error=str(exc))
    result['receipt'] = str(output / 'result.json')
    write_json_new(output / 'result.json', result)
    return result
