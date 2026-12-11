"""Explicit project-baseline observation; no implicit project lifecycle or save."""

import base64
import copy
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.projects import inventory, program_folders, registration_baseline as baselines
from autoshop_bridge.projects import registration_evidence as evidence
from autoshop_bridge.storage import assert_hash, write_json_new, sha256
from autoshop_bridge.windows.registration_observer import RegistrationObserver, normalize_tree_inventory, CATEGORY_KINDS
from autoshop_bridge.workflows.object_creation import NATIVE_OBJECTS, actual_name

CREATION_SUFFIXES = {kind: suffix for kind, suffix in NATIVE_OBJECTS.values()}


def capture_project_registration(project, pid, output, *, driver=None):
    from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver
    hcp = inventory.select_project(Path(project))
    output = Path(output).resolve()
    if hcp.parent == output or hcp.parent in output.parents:
        raise BridgeError('Project registration baseline must be outside the project.')
    driver = driver or WindowsProjectDriver(hcp, pid)
    state = driver.snapshot()
    receipt = baselines.capture(hcp, state)
    if driver.snapshot() != state:
        raise BridgeError('Session changed during project registration capture.')
    write_json_new(output, receipt)
    return dict(status='project_registration_baseline_captured', output=str(output),
                scope=receipt['scope'], receipt_sha256=receipt['receipt_sha256'],
                lifecycle_dispatched=False, mutation_authorized=False)


class ProjectRegistrationScope:
    """One explicit command, with preflight file proof and fresh tree checks.

    This is a registration source, not a replacement for a mutation's native,
    buffer, backup or concurrency checks. Baselines expire after saved edits.
    """
    def __init__(self, receipt, project=None, pid=None, *, driver=None, adapter=None, allowed_targets=(),
                 registered_target_hashes=None):
        self.receipt = baselines.load(receipt)
        self.hcp = Path(self.receipt['project_file'])
        if project is not None and inventory.select_project(Path(project)) != self.hcp:
            raise BridgeError('Project registration baseline belongs to a different project.')
        if pid is not None and pid != self.receipt['closed_identity']['pid']:
            raise BridgeError('Project registration baseline belongs to a different process.')
        from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver
        from autoshop_bridge.windows.session import WindowsSession
        self.driver = driver or WindowsProjectDriver(self.hcp, self.receipt['closed_identity']['pid'])
        self.adapter = adapter or WindowsSession(self.hcp.parent, '__project_registration__', self.receipt['closed_identity']['pid'])
        self.raw = base64.b64decode(self.receipt['registration_raw_b64'])
        self.addition = None
        self.folder_preimage = None
        self.dialog = None
        self.active = False
        self.draft = False
        self.batch_drafts = {}
        self.verified_draft_saves = {}
        self.observed_draft_disks = {}
        self.verified_reference_changes = {}
        self.allowed_targets = set(allowed_targets)
        if not self.allowed_targets <= set(self.receipt['native_hashes']):
            raise BridgeError('Registration mutation target is outside the captured native set.')
        self.registered_target_hashes = dict(registered_target_hashes or {})
        self.allowed_targets.update(self.registered_target_hashes)

    def _protected_files(self):
        """Own targets retain their operation guards; all other files stay frozen."""
        hashes = evidence._native_hashes(self.hcp.parent, self.receipt['registration_rows'])
        expected = dict(self.receipt['native_hashes'])
        verified_changes = {**self.observed_draft_disks, **self.verified_reference_changes, **self.verified_draft_saves}
        expected.update(verified_changes)
        if self.addition is not None:
            name = self.addition['caption'] + CREATION_SUFFIXES[self.addition['kind']]
            new = [key for key in hashes if key.casefold() == name.casefold() and key not in expected]
            if len(new) != 1:
                raise BridgeError('Exactly one planned new native file is required.')
            del hashes[new[0]]
        for key in self.allowed_targets:
            hashes.pop(key, None); expected.pop(key, None)
        if hashes != expected:
            raise BridgeError('Protected native files changed during registration command.')
        states = evidence._registered_file_states(self.hcp.parent, self.receipt['registration_rows'])
        old = self.receipt['registered_file_states']
        if any(states[name] != (dict(state='present', sha256=verified_changes[name])
                               if name in verified_changes else value)
               for name, value in old.items() if name not in self.allowed_targets):
            raise BridgeError('Protected registered file presence/content changed during registration command.')
        try:
            direct = inventory._read_hcp(self.hcp)
        except PermissionError:
            return
        if direct == self.raw:
            return
        if self.addition is None:
            raise BridgeError('Direct registration changed during command.')
        old_root, new_root = inventory.registration(self.raw), inventory.registration(direct)
        old_nodes = {node.get('id'): ET.tostring(node, encoding='unicode') for node in old_root.findall('file')}
        rows = evidence._rows(direct, self.hcp.parent)  # Also reject duplicate ids/paths.
        new_nodes = {node.get('id'): ET.tostring(node, encoding='unicode') for node in new_root.findall('file')}
        delta = [row for row in rows if row['id'] not in old_nodes]
        suffix = CREATION_SUFFIXES[self.addition['kind']]
        expected_name = self.addition['caption']
        if (not all(new_nodes.get(key) == value for key, value in old_nodes.items())
                or len(delta) != 1 or delta[0]['caption'] != expected_name
                or Path(delta[0]['file']).suffix.lower() != suffix
                or Path(delta[0]['file']).stem != expected_name
                or (suffix == '.st' and (delta[0]['file_type'], delta[0]['program_type']) != ('80', '1'))
                or (suffix == '.ld' and (delta[0]['file_type'], delta[0]['program_type']) != ('1', '1'))
                or (suffix == '.gvt' and (delta[0]['file_type'], delta[0]['program_type']) != ('30', '3'))
                or (suffix == '.fc' and (delta[0]['file_type'], delta[0]['program_type']) != ('82', '8'))
                or len(inventory.member_path(delta[0]['file'])) != 1):
            raise BridgeError('Direct registration changed outside the single planned object; recapture after normal closure.')
        delta_id = delta[0]['id']
        new_root.remove(next(node for node in new_root.findall('file') if node.get('id') == delta_id))
        def shape(node):
            # Ignore indentation only, never meaningful leaf text/attributes.
            text = None if len(node) and not (node.text or '').strip() else node.text
            tail = node.tail if (node.tail or '').strip() else None
            return node.tag, node.attrib, text, tail, [shape(child) for child in node]
        if shape(new_root) != shape(old_root):
            raise BridgeError('Direct HCP metadata changed outside the planned registration; close and recapture.')

    def _session(self):
        state = self.driver.snapshot()
        if (state['identity'] != self.receipt['closed_identity'] or state['state'] != 'opened'
                or state['duplicates'] or state['project_file'] != str(self.hcp)):
            raise BridgeError('Project registration process/project identity changed.')
        if self.dialog is not None:
            if state['dialogs'] != self.dialog:
                raise BridgeError('Known creation dialog identity changed.')
        elif not state['enabled'] or state['dialogs']:
            raise BridgeError('Project registration encountered an unknown modal dialog.')
        if self.draft:
            if inventory.select_project(self.hcp.parent) != self.hcp:
                raise BridgeError('Cannot bind a draft to a unique matching HCP in the project directory.')
            if state['cell_edits']:
                raise BridgeError('Finish or cancel the active cell before reading or saving a draft.')
        allowed_documents = {Path(name).stem for name in self.allowed_targets}
        allowed_documents.update(row['caption'] for row in self.receipt['registration_rows']
                                 if row['file'] and '/'.join(inventory.member_path(row['file'])) in self.allowed_targets)
        allowed_documents.update(self.batch_drafts.values())
        if self.addition is not None:
            allowed_documents.add(self.addition['caption'])
        for item in [*state['dirty'], *state['cell_edits']]:
            document = item.get('document') if isinstance(item, dict) else item
            if not isinstance(document, str) or document.rstrip().rstrip('*').rstrip() not in allowed_documents:
                raise BridgeError('Unrelated dirty document or active cell appeared during registration command.')
        return state

    def draft_identity(self, adapter, target):
        if self.hcp.parent not in target.parents:
            raise BridgeError('Draft target is outside the captured project.')
        relative = target.relative_to(self.hcp.parent).as_posix()
        bound = (self.batch_drafts.get(relative) == adapter.program if self.batch_drafts
                 else self.allowed_targets == {relative})
        if not self.active or not self.draft or not bound:
            raise BridgeError('Draft requires its exact captured native target.')
        adapter.validate_handles()
        state = self._session()
        documents = [item for item in state['documents'] if adapter.program_title_matches(item['title'])]
        if (state['identity']['main'] != adapter.main or state['identity']['pid'] != adapter.pid
                or len(documents) != 1 or documents[0]['hwnd'] != adapter.program_window):
            raise BridgeError('Draft editor window no longer matches the project session.')
        if not self.batch_drafts and any(not adapter.program_title_matches(item['document']) for item in state['dirty']):
            raise BridgeError('Unrelated dirty document appeared during draft capture.')
        return dict(registration_receipt_sha256=self.receipt['receipt_sha256'],
                    document=adapter.program_window, editor=adapter.hwnd)

    def record_verified_draft_save(self, target, digest):
        relative = target.relative_to(self.hcp.parent).as_posix()
        if (not self.active or self.observed_draft_disks
                or relative not in self.batch_drafts or relative in self.verified_draft_saves):
            raise BridgeError('Draft save results require one verified file within the current batch.')
        assert_hash(target, digest)
        self.verified_draft_saves[relative] = digest

    def accept_verified_result(self, result):
        """Only the existing rename writer's exact verified reference hashes."""
        if result.get('reference_updates') and result.get('references_updated_by') != 'AutoShop':
            raise BridgeError('Reference changes require the existing verified AutoShop writer result.')
        for row in result.get('reference_updates', []):
            path = Path(row['file']).resolve()
            if self.hcp.parent not in path.parents:
                raise BridgeError('Reference update leaves the qualified project.')
            name = path.relative_to(self.hcp.parent).as_posix()
            if (path.suffix.lower() not in ('.st', '.fb', '.fc')
                    or self.receipt['native_hashes'].get(name) != row.get('before_sha256')
                    or row.get('after_sha256') != sha256(inventory.bounded_read(path))):
                raise BridgeError('Verified reference update differs from the registration baseline/result.')
            self.verified_reference_changes[name] = row['after_sha256']

    def observe(self, *, folder_layouts=None):
        before = self._session()
        if self.dialog is not None:
            return None  # Tree was frozen immediately before this exact dialog.
        expected = copy.deepcopy(self.receipt)
        # FC has an independently observed category in this project-level
        # protocol. Do not expand the old target-content receipt's scope.
        expected['tree_objects'].extend(dict(caption=row['caption'], kind='function')
            for row in self.receipt['registration_rows'] if row['file'] and Path(row['file']).suffix.lower() == '.fc')
        if self.addition is not None:
            expected['tree_objects'].append(dict(self.addition))
            if self.addition['kind'] in ('st_program', 'ladder_program'):
                expected['registration_rows'].append(dict(
                    file=self.addition['caption'] + CREATION_SUFFIXES[self.addition['kind']].upper(), program_type='1'))
        expected['tree_objects'].sort(key=lambda row: (row['kind'], row['caption']))
        a = self.adapter
        a.validate_main()
        if folder_layouts is not None:
            folders = folder_layouts
        elif self.addition is not None and self.folder_preimage is not None:
            folders = self._creation_folder_layouts()
        else:
            folders = baselines.read_folder_layouts(self.receipt, self.raw)
        mapped = normalize_tree_inventory(a.accessible('tree_inventory', RegistrationObserver._tree(a)), expected,
                                          category_kinds=dict(CATEGORY_KINDS, **{'函数(FC)': {'function'}}),
                                          folder_layouts=folders)
        after = self._session()
        left, right = dict(before), dict(after)
        if self.addition is not None:
            # AutoShop opens its newly created empty document asynchronously.
            # Target focus/title is checked by the content adapter later; all
            # clean/process/modal state and the complete tree remain strict.
            for key in ('title', 'documents'):
                left.pop(key, None); right.pop(key, None)
        if right != left:
            raise BridgeError('Project tree/session changed during registration observation.')
        return mapped

    def _creation_folder_layouts(self):
        rows = inventory.registration(self.raw).findall('file')
        existing = program_folders.grouped(self.folder_preimage, rows)
        disk = inventory.bounded_read(self.hcp.with_name('folder.txt'))
        kind = self.addition['kind']
        profiles = {'st_program': ('program', '80', '1'), 'ladder_program': ('program', '1', '1'),
                    'function_block': ('fb', '81', '7'), 'function': ('fc', '82', '8')}
        if kind not in profiles:
            roles = {row['file']: row['program_type'] for row in self.receipt['registration_rows'] if row['file']}
            for category, layout in existing.items():
                actual = program_folders.read(disk, category)
                if program_folders.display_order(actual, roles) != program_folders.display_order(layout, roles):
                    raise BridgeError('An existing object folder changed during creation.')
            return existing
        category, code, role = profiles[kind]
        filename = self.addition['caption'] + CREATION_SUFFIXES[kind].upper()
        layout = program_folders.read(self.folder_preimage, category)
        registered = program_folders.validate(layout, rows)
        entries = program_folders.insert_program(layout.entries, (), filename, registered)
        slot = '-1'
        if category == 'program':
            occupied = {value for current_role, value in registered.values() if current_role == '1'}
            slot = str(next(i for i in range(len(occupied) + 1) if str(i) not in occupied))
        # Only the folder comparison needs the not-yet-saved row. It never supplies HCP bytes.
        pending = ET.Element('file')
        for tag, value in (('FileName', filename), ('FileType', code), ('ProgType', role), ('POUID', slot)):
            ET.SubElement(pending, tag).text = value
        expected = layout.render(entries)
        if not (program_folders.verify_order_writeback(self.folder_preimage, disk, rows)
                or program_folders.verify_order_writeback(expected, disk, rows + [pending])):
            raise BridgeError('Folder file differs from the expected root object addition.')
        return program_folders.grouped(expected, rows + [pending])

    def get_registration(self, hcp):
        if not self.active or Path(hcp) != self.hcp:
            raise BridgeError('Scoped registration cannot be used outside its exact project/command.')
        if self.observed_draft_disks:
            raise BridgeError('Read-only disk observation cannot supply a registration provider for other commands.')
        self.observe()
        self._protected_files()
        return self.raw, dict(path=str(self.hcp), kind='closed_hcp_live_tree_verified',
            possibly_stale=False, current_hcp_verified=False,
            registration_mapping_scope='captured_objects_only',
            persistent_registration_pending=self.addition is not None,
            receipt_sha256=self.receipt['receipt_sha256'],
            opaque_hcpp_is_authority=False)

    @contextmanager
    def known_creation_dialog(self, hwnd):
        if self.dialog is not None:
            raise BridgeError('Nested creation dialog scope is unsupported.')
        actual = self.driver.snapshot()['dialogs']
        if len(actual) != 1 or actual[0]['hwnd'] != hwnd:
            raise BridgeError('Exact configured creation dialog is required.')
        self.dialog = actual
        try:
            yield
        finally:
            self.dialog = None

    def mark_creation(self, kind, name):
        if self.addition is not None or kind not in NATIVE_OBJECTS:
            raise BridgeError('Only one planned object may be added in a registration command.')
        self.addition = dict(caption=actual_name(kind, name), kind=NATIVE_OBJECTS[kind][0])

    @contextmanager
    def entered(self, *, allow_draft=False, batch_drafts=None, continued_draft_saves=None, observed_draft_disks=None):
        if batch_drafts:
            if (not allow_draft or self.allowed_targets
                    or not batch_drafts.keys() <= self.receipt['native_hashes'].keys()):
                raise BridgeError('A draft batch requires explicit registered native targets.')
        elif allow_draft and len(self.allowed_targets) != 1:
            raise BridgeError('A draft command requires one exact native target.')
        if continued_draft_saves and (not batch_drafts or not continued_draft_saves.keys() <= batch_drafts.keys()):
            raise BridgeError('Continued saves must be within the verified draft batch.')
        if observed_draft_disks and (continued_draft_saves or not batch_drafts
                                     or not observed_draft_disks.keys() <= batch_drafts.keys()):
            raise BridgeError('Read-only disk observations must belong to the verified draft batch.')
        verification = {'continued_draft_saves': continued_draft_saves} if continued_draft_saves else {}
        if observed_draft_disks:
            verification['observed_draft_disks'] = observed_draft_disks
        if self.registered_target_hashes:
            verification['registered_target_hashes'] = self.registered_target_hashes
        self.batch_drafts = dict(batch_drafts or {})
        self.verified_draft_saves.update(continued_draft_saves or {})
        self.observed_draft_disks.update(observed_draft_disks or {})
        self.draft = allow_draft
        try:
            state = self._session()
            if not allow_draft and (state['dirty'] or state['cell_edits']):
                raise BridgeError('Project registration requires a clean command starting point.')
            baselines.verify_files(self.receipt, **verification)
            folder_digest = self.receipt.get(baselines.PROGRAM_FOLDERS_KEY)
            if folder_digest is not None:
                self.folder_preimage = assert_hash(self.hcp.with_name('folder.txt'), folder_digest)
            self.observe()
            baselines.verify_files(self.receipt, **verification)
            self.active = True
            with baselines.scoped(self):
                yield self
                # A successful command cannot escape without a final complete
                # tree and non-target proof, including files changed late.
                self.observe()
                self._protected_files()
        finally:
            self.active = False
            self.draft = False
            self.batch_drafts.clear()
            self.verified_draft_saves.clear()
            self.observed_draft_disks.clear()
            self.folder_preimage = None


def _draft_scope(baseline, project, program, pid):
    receipt = baselines.load(baseline)
    targets = ['/'.join(inventory.member_path(row['file'])) for row in receipt['registration_rows']
               if row['file'] and Path(row['file']).suffix.lower() in ('.st', '.fb', '.fc')
               and (program == row['caption'] or program == Path(row['file']).stem)]
    if len(targets) != 1:
        raise BridgeError('Draft requires one exact registered ST, LiteST FB or FC.')
    return ProjectRegistrationScope(receipt, project, pid, allowed_targets=targets)


def read_draft(baseline, *, project, program, pid=None, output=None):
    from autoshop_bridge.windows.session import connect, draft_snapshot

    scope = _draft_scope(baseline, project, program, pid)
    if output is not None and scope.hcp.parent in output.resolve().parents:
        raise BridgeError('Draft snapshot output must be outside the project.')
    with scope.entered(allow_draft=True):
        adapter, target, _ = connect(project, program, scope.receipt['closed_identity']['pid'])
        value = draft_snapshot(scope, adapter, target)
    assert_hash(target, value['native_sha256'])
    value.update(status='editor_read', opened=False)
    if output is None:
        return value
    write_json_new(output, value)
    return dict(status='editor_read', output=str(output.resolve()), program=program, opened=False,
                modified=value['modified'], source_sha256=value['source_sha256'],
                native_sha256=value['native_sha256'], saved_source_sha256=value['saved_source_sha256'],
                variable_count=len(value['variables'] or []))


def bound_draft_scope(baseline, expected, pid):
    bound_pid = expected.get('pid')
    if type(bound_pid) is not int or (pid is not None and pid != bound_pid):
        raise BridgeError('Draft snapshot process does not match the requested PID.')
    if not isinstance(expected.get('draft_identity'), dict):
        raise BridgeError('Capture the selected draft with editor-read --draft first.')
    scope = _draft_scope(baseline, Path(expected['project']), expected['program'], bound_pid)
    if expected['draft_identity'].get('registration_receipt_sha256') != scope.receipt['receipt_sha256']:
        raise BridgeError('Draft snapshot belongs to a different project registration baseline.')
    return scope


def save_draft(baseline, snapshot_file, *, pid=None, close_after=False, backup_root=None):
    from autoshop_bridge.windows.session import load_editor_snapshot, save_captured_snapshot

    expected = load_editor_snapshot(snapshot_file)
    scope = bound_draft_scope(baseline, expected, pid)
    result = None
    try:
        with scope.entered(allow_draft=True):
            result = save_captured_snapshot(expected, expected['pid'], close_after, backup_root, draft_scope=scope)
    except (BridgeError, OSError) as exc:
        if result is None:
            raise
        return dict(status='partial', phase='project_readback', error=str(exc), operation_result=result)
    return result
