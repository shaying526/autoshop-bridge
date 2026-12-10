"""Preview and save selected, already-open drafts in a single AutoShop session."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.projects import inventory
from autoshop_bridge.storage import (
    assert_hash, create_backup, read_json, sha256, target_lock, writable_target, write_json_new,
)
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.windows.session import (
    LadderDeclarationSession, assert_editor_snapshot, connect, draft_snapshot, validate_draft_save, verify_saved_draft,
)
from autoshop_bridge.workflows import ladder_draft_save, program_draft_save, table_draft_save
from autoshop_bridge.workflows.offline import _no_links, _outside


_DRAFT_SUFFIXES = table_draft_save.TABLE_SUFFIXES | {'.st', '.fb', '.fc', '.ld'}


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8'))


def _caption(title):
    return title.rstrip().removesuffix('*').rstrip()


def _dirty(state):
    return {_caption(item['document']) for item in state['dirty']}


def _participants(scope, programs):
    if not programs or len(programs) != len(set(programs)):
        raise BridgeError('List one or more distinct programs to save.')
    before = scope.driver.snapshot()
    dirty = _dirty(before)
    preserved = sorted(dirty.difference(programs))
    bindings = {}
    for program in [*programs, *preserved]:
        rows = [row for row in scope.receipt['registration_rows'] if row['file']
                and program in (row['caption'], Path(row['file']).stem)
                and Path(row['file']).suffix.lower() in _DRAFT_SUFFIXES]
        if len(rows) != 1:
            raise BridgeError(f'Cannot bind the open draft {program!r} to one registered ST, LD, FB, ST FC, GVT, STRU or FBI.')
        relative = '/'.join(inventory.member_path(rows[0]['file']))
        if relative in bindings:
            raise BridgeError(f'Duplicate registered native target for {program!r}.')
        bindings[relative] = program
    return preserved, bindings, dirty, _active_document(scope, before['documents'])


def _document_scope(scope, hwnd):
    a = scope.adapter
    parent = a.user.GetParent(hwnd)
    if (a.window_pid(hwnd) != a.pid or a.class_name(parent) != 'MDIClient'
            or not a.user.IsChild(a.main, hwnd)):
        raise BridgeError('The program tab no longer belongs to the bound AutoShop window.')
    return parent


def _active_document(scope, documents):
    for doc in documents:
        hwnd = doc['hwnd']
        parent = _document_scope(scope, hwnd)
        if scope.adapter.window_message(parent, 0x0229) == hwnd:  # WM_MDIGETACTIVE
            return hwnd
    raise BridgeError('Cannot identify the active AutoShop tab.')


def _activate(scope, hwnd, documents):
    if not any(doc['hwnd'] == hwnd for doc in documents):
        raise BridgeError('The required open AutoShop tab is missing.')
    a = scope.adapter
    parent = _document_scope(scope, hwnd)
    if a.window_message(parent, 0x0229) != hwnd:
        a.window_message(parent, 0x0222, hwnd)  # WM_MDIACTIVATE
        a.wait_until(lambda: a.window_message(parent, 0x0229) == hwnd, 'exact AutoShop tab activation')


def _guard_dirty(scope, expected):
    state = scope._session()
    if _dirty(state) != expected:
        raise BridgeError('The set of unsaved AutoShop documents changed.')
    return state


def _attach(scope, program, dirty):
    state = _guard_dirty(scope, dirty)
    matches = [doc for doc in state['documents'] if _caption(doc['title']) == program]
    if len(matches) != 1:
        raise BridgeError(f'Expected one already-open tab for {program!r}.')
    hwnd = matches[0]['hwnd']
    _activate(scope, hwnd, state['documents'])
    pid = state['identity']['pid']
    relative = next((relative for relative, name in scope.batch_drafts.items() if name == program), '')
    suffix = Path(relative).suffix.lower()
    if suffix in table_draft_save.TABLE_SUFFIXES:
        adapter, target = table_draft_save.attach(scope, relative, program, pid)
    elif suffix == '.ld':
        target = scope.hcp.parent / relative
        adapter = LadderDeclarationSession(scope.hcp.parent, program, pid)
        adapter.ensure_open(False)
    else:
        adapter, target, _ = connect(scope.hcp, program, pid, allow_ladder_declarations=suffix == '.fb')
    if adapter.program_window != hwnd:
        raise BridgeError('The activated tab differs from the registered editor.')
    return adapter, target


def _read_draft(scope, adapter, target, initial_instances=(), ladder_buffer=None):
    if ladder_buffer is not None:
        if not isinstance(adapter, LadderDeclarationSession):
            raise BridgeError('A ladder buffer receipt requires the exact open ladder tab.')
        return ladder_draft_save.capture(scope, adapter, target, ladder_buffer=ladder_buffer)
    if target.suffix.lower() in table_draft_save.TABLE_SUFFIXES:
        return table_draft_save.capture(scope, adapter, target, initial_instances)
    if isinstance(adapter, LadderDeclarationSession):
        return ladder_draft_save.capture(scope, adapter, target)
    return draft_snapshot(scope, adapter, target)


def _capture(scope, program, dirty, initial_instances=(), ladder_buffer=None):
    adapter, target = _attach(scope, program, dirty)
    observed = _read_draft(scope, adapter, target, initial_instances, ladder_buffer)
    if observed['modified'] != (program in dirty):
        raise BridgeError('The tab has inconsistent unsaved state.')
    return adapter, target, observed


def _summary(value):
    keys = ('program', 'target', 'modified', 'native_sha256', 'draft_identity')
    if value.get('draft_kind') == 'ld':
        summary = {**{key: value[key] for key in (*keys, 'draft_kind', 'graph_sha256')},
                   'graph_changes_sha256': _hash(value['changes']), 'declarations_sha256': _hash(value['declarations'])}
        if 'embedded' in value:
            summary.update(ladder_buffer=value['ladder_buffer'], embedded_sha256=_hash(value['embedded']))
        if 'graph_edit' in value:
            summary.update(ladder_buffer=value['ladder_buffer'], graph_edit_sha256=_hash(value['graph_edit']))
        if 'inferred_graph' in value:
            summary['inferred_graph_sha256'] = _hash(value['inferred_graph'])
        return summary
    if 'draft_kind' in value:
        if 'gvt_companion_sha256' in value:
            keys += ('gvt_companion_sha256',)
        summary = {**{key: value[key] for key in (*keys, 'draft_kind')}, 'declarations_sha256': _hash(value['rows'])}
        if value.get('fbi_initializers'):
            summary.update(fbi_initial_instances=list(value['fbi_initializers']),
                           fbi_initial_sha256=_hash(value['fbi_initializers']))
        return summary
    keys += ('source_sha256', 'saved_source_sha256')
    return {**{key: value[key] for key in keys}, 'variables_sha256': _hash(value['variables'])}


def _validate(target, raw, expected):
    if expected.get('draft_kind') == 'ld':
        return ladder_draft_save.validate(target, raw, expected)
    if target.suffix.lower() in table_draft_save.TABLE_SUFFIXES:
        return table_draft_save.validate(target, raw, expected)
    if target.suffix.lower() in ('.fb', '.fc'):
        return program_draft_save.validate(raw, target.suffix.lower()[1:], expected)
    return validate_draft_save(target, raw, expected)


def _assert_same(expected, current, message):
    if 'draft_kind' in expected:
        if expected != current:
            raise BridgeError(message.format('declarations or table identity'))
    else:
        assert_editor_snapshot(expected, current, message, draft=True)


def _verify_saved(scope, adapter, target, expected, original, *, record_native=False):
    if target.suffix.lower() in table_draft_save.TABLE_SUFFIXES:
        callback = scope.record_verified_draft_save if record_native else None
        return table_draft_save.verify(scope, adapter, target, expected, original, accept_native=callback)
    if expected.get('draft_kind') == 'ld':
        digest = ladder_draft_save.verify(scope, adapter, target, expected, original)
    elif isinstance(original, program_draft_save.InterfaceCandidate):
        digest = program_draft_save.verify(adapter, target, expected, original)
    else:
        digest = verify_saved_draft(adapter, target, expected, original)
    if record_native:
        scope.record_verified_draft_save(target, digest)
    return digest


def _preview(scope, programs, preserved, dirty, initial, fbi_initial=None, ladder_buffers=None):
    values = {name: _capture(scope, name, dirty, (fbi_initial or {}).get(name, ()),
                            (ladder_buffers or {}).get(name))[2]
              for name in [*programs, *preserved]}
    for name in programs:
        value = values[name]
        path = writable_target(Path(value['target']), allow_ld=value.get('draft_kind') == 'ld')
        _validate(path, assert_hash(path, value['native_sha256']), value)
        if (not value['modified'] and 'draft_kind' not in value
                and value['source_sha256'] != value['saved_source_sha256']):
            raise BridgeError('A clean selected tab differs from the saved native body.')
    _activate(scope, initial, _guard_dirty(scope, dirty)['documents'])
    return dict(schema=1, project=str(scope.hcp), pid=scope.receipt['closed_identity']['pid'],
                registration_receipt_sha256=scope.receipt['receipt_sha256'],
                targets=[_summary(values[name]) for name in programs],
                preserved=[_summary(values[name]) for name in preserved]), values


def plan(baseline, *, project, pid, programs, output, initial_instances=(), ladder_buffers=()):
    scope = ProjectRegistrationScope(baseline, project, pid)
    output = _outside(output, scope.hcp.parent)
    if output.exists() or not output.parent.is_dir():
        raise BridgeError('Save plan requires a new output file in an existing directory.')
    preserved, bindings, dirty, initial = _participants(scope, programs)
    fbi_initial = {}
    if initial_instances:
        tables = [name for relative, name in bindings.items()
                  if name in programs and Path(relative).suffix.lower() == '.fbi']
        if (len(tables) != 1 or len(initial_instances) > 32
                or any(not isinstance(name, str) or not name.isidentifier() or len(name) > 255 for name in initial_instances)
                or len({name.casefold() for name in initial_instances}) != len(initial_instances)):
            raise BridgeError('FBI initializer selection requires one selected FBI tab and distinct exact instance names.')
        fbi_initial[tables[0]] = sorted(initial_instances)
    selected_buffers = ladder_draft_save.select_buffers(scope, programs, ladder_buffers)
    with scope.entered(allow_draft=True, batch_drafts=bindings):
        document, _ = _preview(scope, programs, preserved, dirty, initial, fbi_initial, selected_buffers)
    digest = _hash(document)
    write_json_new(output, {**document, 'plan_sha256': digest})
    return dict(status='editor_save_plan_ready', output=str(output), plan_sha256=digest,
                targets=document['targets'], preserved=document['preserved'])


def _load_plan(plan_file, expected_hash):
    document = read_json(plan_file)
    if not isinstance(document, dict):
        raise BridgeError('Save plan must be a JSON object.')
    digest = document.pop('plan_sha256', None)
    if (document.get('schema') != 1 or type(document.get('pid')) is not int
            or not isinstance(document.get('project'), str)
            or not isinstance(document.get('targets'), list) or not document['targets']
            or not all(isinstance(row, dict) and isinstance(row.get('program'), str)
                       for row in document['targets'])
            or digest != expected_hash or digest != _hash(document)):
        raise BridgeError('Save plan has an invalid schema or differs from the approved plan hash.')
    return document


def _back_up(scope, programs, values, results, backup_root):
    original = {}
    for name in programs:
        value, row = values[name], results[name]
        path = writable_target(Path(value['target']), allow_ld=value.get('draft_kind') == 'ld')
        raw = assert_hash(path, value['native_sha256'])
        original[name] = _validate(path, raw, value)
        if not value['modified']:
            row.update(status='already_saved', sha256=value['native_sha256'])
            _record_clean_companion(value, row)
            continue
        backup = create_backup(path, raw, backup_root, 'editor_save_list')
        row['backup'] = str(backup)
        if value.get('draft_kind') == 'gvt':
            row['gvt_companion'] = table_draft_save.backup_companion(path, value['gvt_companion_sha256'], backup)
        write_json_new(backup / 'editor_expected.json', value)
    scope.get_registration(scope.hcp)
    return original


def _save_one(scope, name, expected, original, row, dirty, *, locked_targets=()):
    initial_instances = expected.get('fbi_initializers', ())
    ladder_buffer = expected.get('ladder_buffer')
    adapter, target, current = _capture(scope, name, dirty, initial_instances, ladder_buffer)
    _assert_same(expected, current, 'Selected draft changed before save: {}.')
    backup = Path(row['backup'])
    row['phase'] = 'pre_dispatch'
    files_before = None

    def before_dispatch():
        nonlocal files_before
        scope.get_registration(scope.hcp)
        _guard_dirty(scope, dirty)
        _assert_same(expected, _read_draft(scope, adapter, target, initial_instances, ladder_buffer),
                     'Selected draft changed at save dispatch: {}.')
        if 'gvt_companion' in row:
            table_draft_save.verify_companion_backup(target, backup, expected['gvt_companion_sha256'], row['gvt_companion'])
        if ladder_buffer is not None or 'inferred_graph' in expected:
            files_before = ladder_draft_save.project_files(scope, locked_targets)
            write_json_new(backup / 'native-files-before.json', files_before)
        write_json_new(backup / 'editor_save_intent.json', row)

    def after_dispatch():
        row.update(status='save_dispatched_unverified', phase='save_confirmation')
        write_json_new(backup / 'editor_save_dispatch.json', row)

    adapter.save(before_dispatch=before_dispatch, after_dispatch=after_dispatch)
    row['phase'] = 'saved_readback'
    digest = _verify_saved(scope, adapter, target, expected, original, record_native=True)
    if files_before is not None:
        actual_files = ladder_draft_save.project_files(scope, locked_targets)
        write_json_new(backup / 'native-files-after.json', actual_files)
        ladder_draft_save.verify_project_files(scope, target, digest, files_before, actual_files, row)
    if 'gvt_companion' in row:
        after = table_draft_save.companion_hash(target)
        row['gvt_companion'].update(after_sha256=after, changed=after != expected['gvt_companion_sha256'])
    row.update(status='saved', sha256=digest)
    write_json_new(backup / 'editor_save_result.json', row)
    dirty.remove(name)


def _check_preserved(scope, preserved, values, dirty):
    for name in preserved:
        _assert_same(values[name], _capture(scope, name, dirty)[2], 'Preserved draft changed: {}.')


def _record_clean_companion(value, row):
    if value.get('draft_kind') != 'gvt':
        return
    if 'gvt_companion_sha256' not in value:
        raise BridgeError('This GVT save plan has no companion CSV baseline. Prepare a new plan.')
    path = Path(value['target'])
    digest = value['gvt_companion_sha256']
    if table_draft_save.companion_hash(path) != digest:
        raise BridgeError('The clean GVT companion CSV changed since approval.')
    row['gvt_companion'] = dict(path=str(path.with_suffix('.csv')), before_sha256=digest, backup=None,
                                after_sha256=digest, changed=False)


def _check_saved_companions(results):
    for row in results.values():
        if 'gvt_companion' in row:
            if table_draft_save.companion_hash(Path(row['target'])) != row['gvt_companion']['after_sha256']:
                raise BridgeError(f'The GVT companion CSV changed after verification: {row["program"]}.')


def _prepare_apply(baseline, plan_file, expected, output, backup_root):
    _no_links(plan_file)
    approved = _load_plan(plan_file, expected)
    scope = ProjectRegistrationScope(baseline, Path(approved['project']), approved['pid'])
    if scope.receipt['receipt_sha256'] != approved.get('registration_receipt_sha256'):
        raise BridgeError('Save plan belongs to a different project registration baseline.')
    output = _outside(output, scope.hcp.parent)
    if output.exists() or not output.parent.is_dir():
        raise BridgeError('Save apply requires a new receipt directory within an existing directory.')
    backup_root = _outside(backup_root, scope.hcp.parent) if backup_root is not None else output / 'backups'
    plan_file = _outside(plan_file, scope.hcp.parent)
    claim = plan_file.with_name(plan_file.name + '.run.json')
    _no_links(claim)
    return approved, scope, output, backup_root, claim


def _checkpoint_run(scope, output, digest, results, link, parent=None):
    path = output / 'run.json'
    document = dict(schema=1, operation='editor_save_list', project=str(scope.hcp), plan_sha256=digest,
                    registration_receipt_sha256=scope.receipt['receipt_sha256'],
                    targets=list(results.values()), parent=parent)
    write_json_new(path, document)
    ref = dict(manifest=str(path), manifest_sha256=sha256(inventory.bounded_read(path)))
    write_json_new(link, ref)
    return ref


def _finish(output, project, approved, digest, results, phase, failure, run):
    if failure is not None:
        for row in results.values():
            if 'target' not in row:
                continue
            try:
                row['observed_native_sha256'] = sha256(inventory.bounded_read(Path(row['target'])))
            except (BridgeError, OSError):
                row['observed_native_sha256'] = None
            if 'gvt_companion' in row:
                try:
                    row['gvt_companion']['observed_sha256'] = table_draft_save.companion_hash(Path(row['target']))
                except (BridgeError, OSError) as exc:
                    row['gvt_companion']['observation_error'] = str(exc)
        unsure_or_saved = {'save_dispatched_unverified', 'saved', 'recovered_saved'}
        status = 'partial' if any(row['status'] in unsure_or_saved for row in results.values()) else 'editor_save_list_refused'
        result = dict(status=status, phase=phase, error=str(failure), preserved_verified=False)
    else:
        result = dict(status='editor_save_list_verified', preserved_verified=True)
    if run is not None:
        result['run'] = run
    result.update(project=str(project), plan_sha256=digest, targets=list(results.values()),
                  preserved=approved['preserved'], receipt=str(output / 'result.json'))
    write_json_new(output / 'result.json', result)
    return result


def apply(baseline, plan_file, *, expect_plan_sha256, output, backup_root=None):
    approved, scope, output, backup_root, claim = _prepare_apply(
        baseline, plan_file, expect_plan_sha256, output, backup_root)
    programs = [row['program'] for row in approved['targets']]
    results = {name: dict(program=name, status='not_dispatched') for name in programs}
    phase = 'preflight'
    failure = run = None
    output.mkdir()
    try:
        preserved, bindings, dirty, initial = _participants(scope, programs)
        with ExitStack() as locks:
            locks.enter_context(target_lock(scope.hcp))
            if claim.exists():
                raise BridgeError(f'This plan already has a save run. Inspect {claim} and use editor-save-resume.')
            locked_targets = tuple(scope.hcp.parent / relative for relative in
                                   sorted(name for name, program in bindings.items() if program in programs))
            for target in locked_targets:
                locks.enter_context(target_lock(target))
            with scope.entered(allow_draft=True, batch_drafts=bindings):
                initial_instances = {row['program']: row['fbi_initial_instances'] for row in approved['targets']
                                     if 'fbi_initial_instances' in row}
                ladder_buffers = {row['program']: row['ladder_buffer'] for row in approved['targets']
                                  if 'ladder_buffer' in row}
                observed, values = _preview(scope, programs, preserved, dirty, initial, initial_instances, ladder_buffers)
                if observed != approved:
                    raise BridgeError('Selected or preserved draft differs from the approved save plan.')
                for row in approved['targets']:
                    results[row['program']].update(target=row['target'], previous_native_sha256=row['native_sha256'])
                phase = 'backups'
                originals = _back_up(scope, programs, values, results, backup_root)
                if any(row['status'] != 'already_saved' for row in results.values()):
                    phase = 'run_checkpoint'
                    run = _checkpoint_run(scope, output, expect_plan_sha256, results, claim)
                for name in programs:
                    if results[name]['status'] == 'already_saved':
                        continue
                    phase = 'preserved_pre_dispatch'
                    _check_preserved(scope, preserved, values, dirty)
                    phase = 'save_target'
                    _save_one(scope, name, values[name], originals[name], results[name], dirty,
                              locked_targets=locked_targets)
                phase = 'project_readback'
                _check_preserved(scope, preserved, values, dirty)
                _check_saved_companions(results)
                _activate(scope, initial, _guard_dirty(scope, set(preserved))['documents'])
    except (BridgeError, OSError) as exc:
        failure = exc
    return _finish(output, scope.hcp, approved, expect_plan_sha256, results, phase, failure, run)


def _run_document(path, digest, project):
    path = _outside(path, project)
    raw = inventory.bounded_read(path)
    if sha256(raw) != digest:
        raise BridgeError('Save run manifest differs from the expected SHA-256.')
    try:
        document = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError('Invalid save run manifest.') from exc
    if (path.name != 'run.json' or not isinstance(document, dict) or document.get('schema') != 1
            or document.get('operation') != 'editor_save_list' or not isinstance(document.get('targets'), list)):
        raise BridgeError('Unsupported save run manifest.')
    return path, document


def _resume_source(scope, run_file, digest, approved_digest, claim):
    path, document = _run_document(run_file, digest, scope.hcp.parent)
    context = dict(project=str(scope.hcp), plan_sha256=approved_digest,
                   registration_receipt_sha256=scope.receipt['receipt_sha256'])
    if any(document.get(key) != value for key, value in context.items()):
        raise BridgeError('Save run belongs to a different approved plan or project baseline.')
    ref = dict(manifest=str(path), manifest_sha256=digest)
    parent = document.get('parent')
    if parent is not None:
        if (not isinstance(parent, dict) or not isinstance(parent.get('manifest'), str)
                or not isinstance(parent.get('manifest_sha256'), str)):
            raise BridgeError('Invalid prior save run reference.')
        previous, earlier = _run_document(Path(parent['manifest']), parent['manifest_sha256'], scope.hcp.parent)
        if any(earlier.get(key) != value for key, value in context.items()):
            raise BridgeError('Prior save run belongs to a different approved plan or project baseline.')
        claim = previous.parent / 'resume.json'
    _no_links(claim)
    if read_json(claim) != ref:
        raise BridgeError('Save run has no matching approval or predecessor link.')
    successor = path.parent / 'resume.json'
    _no_links(successor)
    if successor.exists():
        follow = read_json(successor)
        raise BridgeError(f'A continuation already exists: {follow.get("manifest")}. Use {successor}.')
    return document['targets'], ref, successor


def _prior_step(backup, filename, entry, status, phase):
    path = backup / filename
    _no_links(path)
    if not path.exists():
        return None
    found = read_json(path)
    keys = ('program', 'target', 'backup', 'previous_native_sha256')
    if (found.get('status') != status or found.get('phase') != phase
            or any(found.get(key) != entry[key] for key in keys)):
        raise BridgeError('Save step journal differs from its approved target: ' + filename)
    return found


def _resume_entries(scope, targets, entries, bindings, results):
    if len(targets) != len(entries):
        raise BridgeError('Save run target list differs from the approved plan.')
    by_program = {program: relative for relative, program in bindings.items()}
    pending, prior, changed = [], {}, {}
    for approved, entry in zip(targets, entries):
        name = approved['program']
        path = scope.hcp.parent / by_program[name]
        baseline = approved['native_sha256']
        if (not isinstance(entry, dict) or entry.get('program') != name or entry.get('target') != str(path)
                or approved['target'] != str(path) or entry.get('previous_native_sha256') != baseline):
            raise BridgeError('Save run target identity differs from the approved plan.')
        status = entry.get('status')
        results[name].update(target=str(path), previous_native_sha256=baseline)
        if approved['modified'] is False:
            if status != 'already_saved' or entry.get('backup') is not None or entry.get('sha256') != baseline:
                raise BridgeError('Originally clean target differs from its save run checkpoint.')
            results[name].update(status='already_saved', sha256=baseline)
            _record_clean_companion(approved, results[name])
            continue
        if (approved['modified'] is not True or status not in ('not_dispatched', 'saved', 'recovered_saved')
                or not isinstance(entry.get('backup'), str)):
            raise BridgeError('Unsupported save checkpoint state.')

        backup = _outside(Path(entry['backup']), scope.hcp.parent)
        meta, snapshot, original = (backup / filename for filename in ('backup.json', 'editor_expected.json', 'original.native'))
        for file in (meta, snapshot, original):
            _no_links(file)
        meta_contents, expected = read_json(meta), read_json(snapshot)
        try:
            matches_plan = (_summary(expected) == approved and (
                'draft_kind' in approved or sha256(expected['source'].encode('utf-8')) == approved['source_sha256']))
        except (KeyError, AttributeError, UnicodeError) as exc:
            raise BridgeError('Incomplete expected draft in save backup.') from exc
        if (meta_contents.get('target_path') != str(path) or meta_contents.get('sha256') != baseline
                or meta_contents.get('reason') != 'editor_save_list' or not matches_plan):
            raise BridgeError('Save backup does not match its approved draft and native hash.')
        raw = assert_hash(original, baseline)
        intent = _prior_step(backup, 'editor_save_intent.json', entry, 'not_dispatched', 'pre_dispatch')
        dispatch = _prior_step(backup, 'editor_save_dispatch.json', entry, 'save_dispatched_unverified', 'save_confirmation')
        saved = _prior_step(backup, 'editor_save_result.json', entry, 'saved', 'saved_readback')
        if (dispatch and not intent) or (saved and not dispatch) or (status == 'saved' and not saved):
            raise BridgeError('Save step journals are missing required preceding evidence.')
        original_table = None
        if expected.get('draft_kind') == 'gvt':
            if 'gvt_companion_sha256' not in expected:
                raise BridgeError('This prior GVT run has no companion CSV backup. Inspect the saved files before preparing a new plan.')
            before = expected['gvt_companion_sha256']
            companion = table_draft_save.verify_companion_backup(path, backup, before, entry.get('gvt_companion'))
            for journal in (intent, dispatch, saved):
                if journal is None:
                    continue
                evidence = journal.get('gvt_companion')
                if not isinstance(evidence, dict) or any(evidence.get(key) != value for key, value in companion.items()):
                    raise BridgeError('Save journal differs from the GVT companion CSV backup.')
            results[name]['gvt_companion'] = companion
            if intent:
                results[name].update(status='save_dispatched_unverified', backup=str(backup), attempted_in_prior_run=True)
            actual_csv = table_draft_save.companion_hash(path)
            if saved is not None:
                if 'after_sha256' not in saved['gvt_companion'] or saved['gvt_companion']['after_sha256'] != actual_csv:
                    raise BridgeError('Previously saved GVT companion CSV changed on disk.')
            elif actual_csv != before:
                if dispatch is not None:
                    original_table = _validate(path, raw, expected)
                removed = table_draft_save.verify_deleted_companion(
                    path, backup, original_table, expected['rows'], actual_csv) if original_table is not None else ()
                if not removed:
                    raise BridgeError('GVT companion CSV changed without a verified save journal or exact deletion proof.')
                companion.update(recovery='exact_deleted_monitor_block' if len(removed) == 1
                                 else 'exact_deleted_monitor_blocks', deleted_monitor_names=list(removed))
            if intent:
                companion.update(after_sha256=actual_csv, changed=actual_csv != before)
        if not intent:
            if status != 'not_dispatched':
                raise BridgeError('A previously saved target has no recorded save intent.')
            assert_hash(path, baseline)
            pending.append(name)
            continue

        results[name].update(status='save_dispatched_unverified', backup=str(backup), attempted_in_prior_run=True)
        actual = sha256(inventory.bounded_read(path))
        if (saved and saved.get('sha256') != actual) or (status != 'not_dispatched' and entry.get('sha256') != actual):
            raise BridgeError(f'Previously saved target changed on disk: {name}.')
        prior[name] = dict(expected=expected, original=original_table if original_table is not None else _validate(path, raw, expected), digest=actual,
                           status='saved' if saved else 'recovered_saved')
        changed[by_program[name]] = actual
    return pending, prior, changed


def _verify_resumed(scope, targets, preserved, dirty, prior, pending, results):
    expected_dirty = set(pending) | {item['program'] for item in preserved}
    if dirty != expected_dirty:
        raise BridgeError('Unsaved tabs differ from the approved remainder. An attempted save may still be unresolved.')
    values = {}
    for item in [*targets, *preserved]:
        name = item['program']
        if name in prior:
            current = prior[name]
            adapter, path = _attach(scope, name, dirty)
            if (str(path) != item['target']
                    or ('draft_kind' not in item and scope.draft_identity(adapter, path) != item['draft_identity'])
                    or _verify_saved(scope, adapter, path, current['expected'], current['original']) != current['digest']):
                raise BridgeError(f'Cannot verify the prior saved draft: {name}.')
            scope.draft_identity(adapter, path)
            results[name].update(status=current['status'], sha256=current['digest'])
        else:
            values[name] = _capture(scope, name, dirty, item.get('fbi_initial_instances', ()),
                                    item.get('ladder_buffer'))[2]
            if _summary(values[name]) != item:
                raise BridgeError(f'Unsent or preserved draft changed since approval: {name}.')
    return values


@contextmanager
def compile_input(scope, plan_file, plan_digest, result_file, result_digest, locks):
    """Requalify a finished editor save in the still-open, clean project."""
    plan_file = _outside(plan_file, scope.hcp.parent)
    result_file = _outside(result_file, scope.hcp.parent)
    approved = _load_plan(plan_file, plan_digest)
    raw_result = inventory.bounded_read(result_file)
    if sha256(raw_result) != result_digest:
        raise BridgeError('Save result differs from the expected SHA-256.')
    try:
        final = json.loads(raw_result.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError('Invalid editor save result JSON.') from exc
    if (approved['project'] != str(scope.hcp) or approved['pid'] != scope.receipt['closed_identity']['pid']
            or approved.get('registration_receipt_sha256') != scope.receipt['receipt_sha256']
            or result_file.name != 'result.json' or not isinstance(final, dict)
            or final.get('receipt') != str(result_file) or final.get('project') != approved['project']
            or final.get('plan_sha256') != plan_digest or final.get('status') != 'editor_save_list_verified'
            or final.get('preserved_verified') is not True or final.get('preserved') != approved.get('preserved')
            or not isinstance(final.get('targets'), list)):
        raise BridgeError('Compile requires the completed save result for this exact approved plan and session.')

    programs = [target['program'] for target in approved['targets']]
    _guard_dirty(scope, set())
    _, bindings, dirty, initial = _participants(scope, programs)
    if dirty:
        raise BridgeError('Compile after save requires an entirely clean session.')
    for relative in sorted(bindings):
        locks.enter_context(target_lock(scope.hcp.parent / relative))

    entries = final['targets']
    ref = final.get('run')
    if ref is None:
        if any(target.get('modified') is not False for target in approved['targets']):
            raise BridgeError('A changed save target requires its original run manifest.')
    else:
        if (not isinstance(ref, dict) or not isinstance(ref.get('manifest'), str)
                or not isinstance(ref.get('manifest_sha256'), str)):
            raise BridgeError('Save result has no valid run manifest reference.')
        claim = plan_file.with_name(plan_file.name + '.run.json')
        entries, _, _ = _resume_source(scope, Path(ref['manifest']), ref['manifest_sha256'], plan_digest, claim)

    results = {name: dict(program=name) for name in programs}
    pending, prior, changed = _resume_entries(scope, approved['targets'], entries, bindings, results)
    if pending:
        raise BridgeError('A save run still has unverified targets.')
    with scope.entered(allow_draft=True, batch_drafts=bindings, continued_draft_saves=changed):
        _verify_resumed(scope, approved['targets'], [], set(), prior, pending, results)
        keys = ('program', 'target', 'previous_native_sha256', 'backup', 'sha256', 'status', 'gvt_companion')
        _check_saved_companions(results)
        if (len(final['targets']) != len(results) or any(not isinstance(claimed, dict)
                or any(actual.get(key) != claimed.get(key) for key in keys)
                for actual, claimed in zip(results.values(), final['targets']))):
            raise BridgeError('Verified on-disk and live save evidence differs from the finished result.')
        _activate(scope, initial, _guard_dirty(scope, set())['documents'])
        yield dict(plan=str(plan_file), plan_sha256=plan_digest, result=str(result_file),
                   result_sha256=result_digest, run=ref, saved_native_hashes=changed)


def resume(baseline, plan_file, *, expect_plan_sha256, run_file, expect_run_sha256, output, backup_root=None):
    approved, scope, output, backup_root, claim = _prepare_apply(
        baseline, plan_file, expect_plan_sha256, output, backup_root)
    programs = [row['program'] for row in approved['targets']]
    results = {name: dict(program=name, status='not_dispatched') for name in programs}
    phase = 'resume_preflight'
    failure = run = None
    output.mkdir()
    try:
        with ExitStack() as locks:
            locks.enter_context(target_lock(scope.hcp))
            entries, parent, successor = _resume_source(scope, run_file, expect_run_sha256, expect_plan_sha256, claim)
            preserved, bindings, dirty, initial = _participants(scope, programs)
            if preserved != [item['program'] for item in approved['preserved']]:
                raise BridgeError('Preserved draft set differs from the approved save plan.')
            locked_targets = tuple(scope.hcp.parent / relative for relative in
                                   sorted(name for name, program in bindings.items() if program in programs))
            for target in locked_targets:
                locks.enter_context(target_lock(target))
            pending, prior, changed = _resume_entries(scope, approved['targets'], entries, bindings, results)
            with scope.entered(allow_draft=True, batch_drafts=bindings, continued_draft_saves=changed):
                values = _verify_resumed(scope, approved['targets'], approved['preserved'], dirty, prior, pending, results)
                _activate(scope, initial, _guard_dirty(scope, dirty)['documents'])
                if pending:
                    phase = 'backups'
                    originals = _back_up(scope, pending, values, results, backup_root)
                    phase = 'run_checkpoint'
                    run = _checkpoint_run(scope, output, expect_plan_sha256, results, successor, parent)
                    for name in pending:
                        phase = 'preserved_pre_dispatch'
                        _check_preserved(scope, preserved, values, dirty)
                        phase = 'save_target'
                        _save_one(scope, name, values[name], originals[name], results[name], dirty,
                                  locked_targets=locked_targets)
                phase = 'project_readback'
                _check_preserved(scope, preserved, values, dirty)
                _check_saved_companions(results)
                _activate(scope, initial, _guard_dirty(scope, set(preserved))['documents'])
                if run is None:
                    run = parent
    except (BridgeError, OSError) as exc:
        failure = exc
    return _finish(output, scope.hcp, approved, expect_plan_sha256, results, phase, failure, run)
