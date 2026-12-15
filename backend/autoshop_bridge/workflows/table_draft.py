"""Append one STRU comment to an existing draft or reverse only its latest verified addition."""

from contextlib import nullcontext
import json
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats import tables
from autoshop_bridge.projects import inventory, registration_baseline
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.windows.table_session import WindowsTableSession
from autoshop_bridge.workflows.offline import _member, _no_links, _outside
from autoshop_bridge.workflows.offline_fb_creation import _snapshot
from autoshop_bridge.workflows.table_diff import _table_member


def _digest(data):
    return storage.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode('utf-8'))


def _head(folder):
    """Each attempt consumes one sequence number, even when dispatch later fails."""
    _no_links(folder)
    if not folder.exists():
        return 0, None
    files = sorted(folder.iterdir())
    for ordinal, path in enumerate(files, 1):
        _no_links(path)
        if path.name != f'{ordinal:010}.json' or not path.is_file():
            raise ConflictError('Unexpected or incomplete table draft history.')
    return len(files), storage.read_json(files[-1]) if files else None


def _capture(scope, adapter, target, digest, locked):
    def identity():
        binding = scope.draft_identity(adapter, target)
        mdi = adapter.user.GetParent(adapter.program_window)
        if (adapter.window_message(mdi, 0x0229) != adapter.program_window or not adapter.dirty()
                or len(scope.driver.snapshot()['dirty']) != 1):
            raise ConflictError('Keep the exact modified structure tab active.')
        return dict(binding, grid=adapter.variable_grid())

    binding = identity()
    ignored = (target.with_name(target.name + '.autoshop_bridge.lock'),) if locked else ()
    hashes = _snapshot(scope.hcp, {scope.hcp.name: scope.raw}, ignored=ignored)
    rows = adapter.grid()
    if identity() != binding or adapter.grid() != rows or identity() != binding:
        raise ConflictError('Structure tab or full declaration grid changed during capture.')
    storage.assert_hash(target, digest)
    return dict(project=str(scope.hcp), target=str(target), process=scope.receipt['closed_identity'],
                modified=True, native_sha256=digest, files=hashes, rows=rows, **binding)


def _transition(native, before, operation):
    rows = before['rows']
    if not before['modified'] or len(rows) != len(native.rows):
        raise ConflictError('Expected an existing comment-only draft with unchanged row count.')
    if (not isinstance(operation, dict) or set(operation) != {'name', 'expected', 'value'}
            or not isinstance(operation['name'], str) or operation['expected'] == operation['value']):
        raise BridgeError('Provide one exact member and a different comment.')
    for text in (operation['expected'], operation['value']):
        tables.validate_value(None, 'comment', text)
    edits, matches = [], []
    for index, (row, original) in enumerate(zip(rows, native.rows)):
        if (set(row) != {'row', 'name', 'data_type', 'comment', 'id'} or not row['id']
                or row['row'] != str(index + 1) or row['name'] != original.name
                or row['data_type'] != original.document()['data_type']
                or tables.structure_comment_display(original.comment) != original.comment):
            raise ConflictError('Structure draft contains an unrelated declaration change.')
        if row['name'] == operation['name']:
            matches.append(index)
        if row['comment'] != original.comment:
            edits.append(dict(op='set', name=row['name'], field='comment', expected=original.comment, value=row['comment']))
    if len(matches) != 1 or not edits or len({row['id'] for row in rows}) != len(rows):
        raise ConflictError('Expected unique rows and a pre-existing comment difference.')
    index, = matches
    if not (rows[index]['comment'] == native.rows[index].comment == operation['expected']):
        raise ConflictError('The selected member must still have its exact saved comment.')
    # Validate the same operations with the native grammar, without writing the candidate.
    native.rebuild([*edits, dict(op='set', field='comment', **operation)])
    updated = list(rows)
    updated[index] = dict(rows[index], comment=operation['value'])
    return dict(before, rows=updated)


def _dispatch(scope, adapter, target, capture, folder, head, intent, backup_root, approve):
    before, after = intent['before'], intent['after']
    op = intent['operation']
    raw = storage.assert_hash(target, before['native_sha256'])
    backup = storage.create_backup(target, raw, backup_root, 'table_draft_' + intent['action'])
    storage.write_json_new(backup/'intent.json', intent)
    scope.get_registration(scope.hcp)
    if (capture() != before or _head(folder) != head or storage.read_json(backup/'intent.json') != intent):
        raise ConflictError('Draft, history or intent changed during backup.')
    storage.assert_hash(backup/'original.native', before['native_sha256'])
    approve()
    folder.mkdir(parents=True, exist_ok=True)
    sequence = head[0]+1
    event = dict(action=intent['action'], backup=str(backup), intent_sha256=_digest(intent))
    storage.write_json_new(folder/f'{sequence:010}.json', event)
    try:
        actual = adapter.set_cell(op['name'], 'comment', op['expected'], op['value'])
        if actual != after['rows'] or capture() != after or _head(folder) != (sequence, event):
            raise ConflictError('Full declaration readback or project state differs after the cell change.')
        receipt = backup/'verified.json'
        storage.write_json_new(receipt, dict(intent, sequence=sequence, backup=str(backup)))
        digest = storage.sha256(receipt.read_bytes())
        storage.write_json_new(backup/'completed.json', dict(receipt_sha256=digest, sequence=sequence))
        return dict(status='table_draft_' + ('undone' if intent['action']=='undo' else 'applied'),
                    backup=str(backup), receipt=str(receipt), receipt_sha256=digest,
                    operation=op, modified=True, saved=False, requires_manual_save=True)
    except (OSError, BridgeError) as exc:
        raise FormatRejection(str(exc), code='table_draft_attempted',
                              context=dict(backup=str(backup), saved=False, inspect_before_retry=True)) from exc


def _run(*, project, table, pid, registration, experimental, backup_root, operation=None,
         expect_draft_sha256=None, receipt=None, expect_undo_sha256=None):
    undoing = receipt is not None
    if type(pid) is not int or pid <= 0:
        raise BridgeError('An exact positive PID is required.')
    if (experimental != (undoing or expect_draft_sha256 is not None) or experimental != (backup_root is not None)):
        raise BridgeError('Writes require --experimental, the expected digest and an external --backup-root.')
    hcp = inventory.select_project(project)
    registration = _outside(registration, hcp.parent)
    baseline = registration_baseline.load(registration)
    name, caption, kind = _table_member(baseline, table)
    if kind != 'stru' or name not in baseline['native_hashes']:
        raise BridgeError('Only an existing registered STRU comment draft is supported.')
    target = _member(hcp.parent, name)
    native_hash = baseline['native_hashes'][name]
    native = tables.parse(storage.assert_hash(target, native_hash), kind)
    session = _digest([str(target), baseline['closed_identity']])
    folder = _outside(registration.parent/('.table-draft-'+session[:32]), hcp.parent)
    if experimental:
        backup_root = _outside(backup_root, hcp.parent)
        if folder == backup_root or folder in backup_root.parents:
            raise BridgeError('Keep backups separate from table draft history.')
    scope = ProjectRegistrationScope(baseline, hcp, pid, allowed_targets=(name,))
    lock = storage.target_lock(target) if experimental else nullcontext()
    with lock, scope.entered(allow_draft=True):
        adapter = WindowsTableSession(hcp.parent, caption, kind, pid)
        adapter.ensure_open(False)

        def capture():
            if registration_baseline.load(registration) != baseline:
                raise ConflictError('Registration file changed during draft operation.')
            return _capture(scope, adapter, target, native_hash, experimental)

        head = _head(folder)
        before = capture()
        if undoing:
            path = _outside(receipt, hcp.parent)

            def approve():
                for file in ('original.native', 'intent.json', 'completed.json'):
                    _no_links(path.parent/file)
                storage.assert_hash(path, expect_undo_sha256)
                storage.assert_hash(path.parent/'original.native', native_hash)
                if (storage.read_json(path.parent/'intent.json') != original or storage.read_json(path) != data
                        or storage.read_json(path.parent/'completed.json') != dict(
                            receipt_sha256=expect_undo_sha256, sequence=head[0])):
                    raise ConflictError('Original edit intent changed.')

            storage.assert_hash(path, expect_undo_sha256)
            data = storage.read_json(path)
            if (head[1] is None or head[1].get('action') != 'comment' or path.name != 'verified.json'
                    or head[1].get('backup') != str(path.parent) or data.get('sequence') != head[0]
                    or data.get('after') != before or data.get('registration') != str(registration)):
                raise ConflictError('Undo requires the latest unconsumed edit in its unchanged session.')
            _no_links(path.parent/'intent.json')
            original = storage.read_json(path.parent/'intent.json')
            if (_digest(original) != head[1].get('intent_sha256')
                    or data != dict(original, backup=str(path.parent), sequence=head[0])):
                raise ConflictError('Undo receipt does not match the recorded intent.')
            op = original['operation']
            after = original['before']
            if _transition(native, after, op) != before:
                raise ConflictError('Original edit does not reproduce the current draft.')
            operation = dict(op, expected=op['value'], value=op['expected'])
            approve()
        else:
            after = _transition(native, before, operation)

            def approve():
                if _digest(intent) != expect_draft_sha256:
                    raise ConflictError('Draft or operation changed since preview.')

        intent = dict(schema=1, action='undo' if undoing else 'comment', registration=str(registration),
                      prior_sequence=head[0], before=before, operation=operation, after=after)
        if not experimental:
            return dict(status='table_draft_ready', read_only=True, saved=False, operation=operation,
                        target=str(target), draft_sha256=_digest(intent), before=before['rows'], after=after['rows'])
        approve()
        return _dispatch(scope, adapter, target, capture, folder, head, intent, backup_root, approve)


def comment(*, member, expected, value, **kwargs):
    return _run(operation=dict(name=member, expected=expected, value=value), **kwargs)


def undo(*, receipt, expect_undo_sha256, **kwargs):
    return _run(receipt=receipt, expect_undo_sha256=expect_undo_sha256, **kwargs)
