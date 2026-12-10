"""Normal AutoShop object creation, with explicit per-object receipts.

Windows imports and session attachment are deferred until construction. No
native serializer, project switch, lifecycle action, compile or PLC call here.
"""
import ctypes
import json
import re
import time
from pathlib import Path

from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats.native import parse
from autoshop_bridge.formats.tables import parse as parse_table, structure_comment_display, TYPES
from autoshop_bridge.formats.scalar_types import descriptor, STRING_DEFAULT_LENGTH
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.projects.inventory import bounded_read, scan, select_project
from autoshop_bridge.projects.litest_registration import gvt_folder_bounds
from autoshop_bridge.projects.types import array_ui_type_matches
from autoshop_bridge.storage import create_backup, regular_file, writable_target, sha256, write_json_new, write_new
from autoshop_bridge.windows.creation import LANGUAGES, WindowsNewSTDialog, mirror_state
from autoshop_bridge.workflows.object_creation import LADDER_KINDS, NATIVE_OBJECTS, actual_name

SOURCE_SUFFIXES = {'.st', '.fb', '.fc', '.ld', '.stru', '.gvt', '.fbi'}


def require(value, message):
    if not value:
        raise BridgeError('Object creation: ' + message)


def _member_ui_type_matches(requested, actual):
    array=array_descriptor(requested)
    if array is not None:return array_ui_type_matches(array,actual)
    scalar=descriptor(requested)
    if scalar is None:return actual==requested
    return (actual==scalar.canonical or
            (scalar.string_length==STRING_DEFAULT_LENGTH and actual=='STRING'))


def _member_native_type_matches(requested, actual):
    array=array_descriptor(requested)
    if array is not None:return actual.type_code==128 and actual.type_text==array.canonical
    scalar=descriptor(requested)
    if scalar is None:return (actual.type_text or TYPES.get(actual.type_code))==requested
    if actual.type_code!=scalar.code:return False
    if scalar.string_length is not None:return actual.type_text==scalar.type_text
    return actual.type_text in ('',scalar.canonical)


def _member_native_type_name(requested):
    array=array_descriptor(requested)
    if array is not None:return array.canonical
    scalar=descriptor(requested)
    return scalar.canonical if scalar is not None else requested


def _saved_mirror_changed(mirror, before):
    """Only observe a dispatched save; its writer can briefly deny sharing."""
    try:
        return sha256(bounded_read(mirror)) != sha256(before)
    except PermissionError as exc:
        if getattr(exc, 'winerror', None) in (32, 33):
            return False
        raise


class NewFBDialog(WindowsNewSTDialog):
    CATEGORY = '功能块(FB)'
    DIALOG_PROFILE = 'autoshop-4.11.0.5-new-litest-fb'


class NewLDFBDialog(NewFBDialog):
    DIALOG_PROFILE = 'autoshop-4.12.0.3-new-ld-fb'
    LANGUAGE_INDEX = 0


class NewLDSubprogramDialog(WindowsNewSTDialog):
    DIALOG_PROFILE = 'autoshop-4.12.0.3-new-ld-subprogram'
    LANGUAGE_INDEX = 0


class NewStructureDialog(WindowsNewSTDialog):
    CATEGORY = '结构体'
    DIALOG_PROFILE = 'autoshop-4.11.0.5-new-structure'
    LANGUAGE_VISIBLE = False

    def configure(self, name):
        # The observed structure dialog hides both language controls. Do not
        # manipulate a hidden language selector as if this were a program.
        text = ctypes.create_unicode_buffer(name)
        require(self.session.window_message(self.controls[2816], 0xC, 0, ctypes.addressof(text)),
                'Structure name rejected')


class NewFCDialog(WindowsNewSTDialog):
    CATEGORY = '函数(FC)'
    DIALOG_PROFILE = 'autoshop-412-verified-fc-dialog-v1'


class WindowsObjectCreation:
    def __init__(self, project, pid=None, backup_root=None):
        from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver
        self.hcp = select_project(Path(project))
        self.project = self.hcp.parent
        self.driver = WindowsProjectDriver(self.hcp, pid)
        self.identity = dict(self.driver.identity)
        self.pid = self.identity['pid']
        self.backup_root = Path(backup_root).resolve() if backup_root else self.project.parent / 'object-creation-backups'
        require(self.backup_root != self.project and self.project not in self.backup_root.parents,
                'Creation backups must be outside the native project')
        self.dialog = None
        self.sequence = 0
        self.expected_initial = None

    def source_hashes(self):
        result = {}
        # Registered subdirectories are covered by the matched mirror below;
        # additionally reject unregistered root sources/name conflicts.
        paths = set(p for p in self.project.iterdir() if p.suffix.lower() in SOURCE_SUFFIXES)
        state = mirror_state(self.project)
        paths.update(self.project / name for name in state['matched'] if Path(name).suffix.lower() in SOURCE_SUFFIXES)
        for p in sorted(paths):
            p = regular_file(p)
            require(self.project in p.parents, 'Native path leaves the selected project')
            result[p.relative_to(self.project).as_posix()] = sha256(bounded_read(p))
        return result, state

    def snapshot(self):
        s = self.driver.snapshot()
        require(s['identity'] == self.identity and s['state'] == 'opened' and not s['duplicates'],
                'Exact project/process must remain open and unique')
        require(s['enabled'], 'Unknown modal dialog is open')
        hashes, state = self.source_hashes()
        self.baseline_state = state
        names = [value for node in state['root'].findall('file')
                 for value in [node.findtext('Caption') or Path(node.findtext('FileName') or '').stem] if value]
        result = dict(project=str(self.project), identity=dict(self.identity), native_hashes=hashes,
                    registration_sha256=sha256(state['raw']), object_names=names,
                    dirty_documents=s['dirty'], dialogs=s['dialogs'], cell_edits=s['cell_edits'])
        from autoshop_bridge.projects.registration_baseline import current
        provider = current()
        if provider is not None:
            result.update(project_registration_baseline=provider.receipt,
                          registration_sha256=sha256(state['saved_hcp']),
                          mirror_sha256=sha256(state['raw']))
        return result

    def backup(self, plan):
        state = self.baseline_state
        path = create_backup(state['mirror'], state['raw'], self.backup_root, 'before_ui_object_creation')
        qualified = 'project_registration_baseline' in plan['baseline']
        write_new(path / ('registration_from_closed_hcp.hcp' if qualified else 'registration_from_mirror.hcp'), state['saved_hcp'])
        if qualified:
            write_json_new(path / 'project-registration-baseline.json', plan['baseline']['project_registration_baseline'])
            write_json_new(path / 'mirror-diagnostic.json', state['mirror_diagnostic'])
        write_json_new(path / 'plan.json', plan)
        sources = []
        for relative, expected in plan['baseline']['native_hashes'].items():
            target = regular_file(self.project / relative)
            raw = bounded_read(target)
            require(sha256(raw) == expected, 'Source changed while backing up')
            saved = create_backup(target, raw, path / 'native', 'before_ui_object_creation')
            sources.append(dict(file=relative, sha256=expected, backup=str(saved)))
        write_json_new(path / 'sources.json', sources)
        from autoshop_bridge.projects.registration_baseline import PROGRAM_FOLDERS_KEY
        captured = plan['baseline'].get('project_registration_baseline', {})
        if plan['kind'] in LADDER_KINDS or plan['kind'] == 'gvt' or PROGRAM_FOLDERS_KEY in captured:
            folder = regular_file(self.project / 'folder.txt')
            self.ladder_folder_before = bounded_read(folder)
            write_new(path / 'folder.txt', self.ladder_folder_before)
        self.plan = plan
        self.backup_receipt = dict(path=str(path), verified=True, unique=True, source_count=len(sources),
                                   registration_source='closed_hcp_live_tree_verified' if qualified else 'verified_saved_mirror',
                                   direct_hcp_verified=state['direct_hcp_verified'])
        return self.backup_receipt

    def record(self, backup, value):
        self.sequence += 1
        write_json_new(Path(backup['path']) / ('%03d-stage.json' % self.sequence), value)

    def _tree(self, a):
        trees = []
        for h in a.children(a.main):
            if a.class_name(h) != 'SysTreeView32': continue
            ancestor = a.user.GetParent(h)
            while ancestor and ancestor != a.main:
                if a.text(ancestor) == '工程管理': trees.append(h); break
                ancestor = a.user.GetParent(ancestor)
        require(len(trees) == 1, 'Exactly one project-management tree required')
        return trees[0]

    def _popups(self, a):
        found = []
        @a.callback_type
        def top(h, unused):
            if (a.window_pid(h) == self.pid and a.user.IsWindowVisible(h) and
                a.user.GetParent(h) == a.main and ':800:' in a.class_name(h) and not a.text(h)):
                found.append(h)
            return True
        require(a.user.EnumWindows(top, 0), 'Cannot inspect normal context popup')
        return found

    @staticmethod
    def _wait(check, message):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            result = check()
            if result: return result
            time.sleep(.05)
        raise BridgeError('Object creation: timed out waiting for ' + message)

    def open_dialog(self, kind):
        from autoshop_bridge.windows.session import WindowsSession
        require(self.snapshot() == self.plan['baseline'], 'Baseline changed before dialog navigation')
        if kind == 'gvt':
            return
        cls = {'litest_fb': NewFBDialog, 'litest_fc': NewFCDialog, 'structure': NewStructureDialog,
               'ld_fb': NewLDFBDialog,
               'litest_st': WindowsNewSTDialog, 'ld_subprogram': NewLDSubprogramDialog}[kind]
        a = WindowsSession(self.project, cls.CATEGORY, self.pid)
        subprogram = kind in ('litest_st', 'ld_subprogram')
        if subprogram or kind in ('ld_fb', 'litest_fc'):
            require(a.text(a.main).startswith('AutoShop V4.12.0.3  '),
                    'This creation mode requires the observed V4.12.0.3 menu')
        a.user.IsIconic.argtypes = [ctypes.c_void_p]
        a.user.IsIconic.restype = ctypes.c_bool
        require(not a.user.IsIconic(a.main), 'Restore the target AutoShop window before creation')
        require(not self._popups(a), 'Unexpected existing context popup')
        require(a.accessible('tree_context_keyboard', self._tree(a)) == 'context_posted', 'Creation category was not selected')
        def popup():
            self.driver._guard()
            require(not self.driver._dialogs(), 'Unexpected modal before normal creation command')
            rows = self._popups(a)
            require(len(rows) <= 1, 'Ambiguous context popup')
            return rows[0] if rows else None
        h = self._wait(popup, 'owned category popup')
        # The program-block menu starts with Properties and New Folder;
        # Insert Subprogram is the third entry in the observed V4.12 menu.
        # The FB and structure menus begin with New. None creates anything
        # until a separately verified new-object dialog is submitted.
        keys = (36, 40, 40) if subprogram else (36,)
        for key in keys:
            require(popup() == h, 'Popup changed during New command navigation')
            require(a.user.PostMessageW(h, 0x100, key, 0), 'Cannot select normal New command')
            time.sleep(.15)
        require(popup() == h, 'Popup changed before New command')
        require(a.user.PostMessageW(h, 0x100, 13, 0), 'Cannot open normal New dialog')
        self._wait(lambda: self.driver._dialogs(), 'normal New dialog')
        self.dialog = cls(self.project, self.pid)
        initial = self.dialog.inspect()
        require(not initial['dirty_documents'], 'Existing dirty document before creation')
        self.dialog_initial = initial

    def configure_dialog(self, kind, name):
        if kind == 'gvt':
            require(name == self.plan['name'], 'Global table name changed')
            return
        self.dialog.configure(name)
        state = self.dialog.inspect()
        language = LANGUAGES[self.dialog.LANGUAGE_INDEX] if self.dialog.LANGUAGE_VISIBLE else self.dialog_initial['selected_language']
        require(state['dialog_hwnd'] == self.dialog_initial['dialog_hwnd'] and state['name'] == name
                and state['selected_language'] == language and not state['dirty_documents'],
                'Configured creation dialog differs')
        self.configured = state

    def guard_before_submit(self, plan):
        self.driver._guard()
        if plan['kind'] == 'gvt':
            require(self.snapshot() == plan['baseline']
                    and bounded_read(regular_file(self.project/'folder.txt')) == self.ladder_folder_before,
                    'Global table baseline changed before creation')
            return
        require(self.dialog.inspect() == self.configured, 'Creation dialog changed before submission')
        from contextlib import nullcontext
        from autoshop_bridge.projects.registration_baseline import current
        provider = current()
        with provider.known_creation_dialog(self.configured['dialog_hwnd']) if provider else nullcontext():
            hashes, state = self.source_hashes()
        registration = state['saved_hcp'] if provider else state['raw']
        require(hashes == plan['baseline']['native_hashes'] and sha256(registration) == plan['baseline']['registration_sha256'],
                'Native/registration baseline changed before submission')
        if provider:
            require(sha256(state['raw']) == plan['baseline']['mirror_sha256'], 'Mirror changed before submission')
        requested_names = {name.casefold() for name in (plan['name'], actual_name(plan['kind'], plan['name']))}
        require(not any(p.stem.casefold() in requested_names for p in self.project.iterdir()),
                'New object name is occupied on disk')
        if plan['kind'] in LADDER_KINDS:
            require(bounded_read(regular_file(self.project / 'folder.txt')) == self.ladder_folder_before,
                    'Project tree file changed before creation')

    def submit_dialog(self):
        self.driver._guard()
        if self.plan['kind'] == 'gvt':
            return self._create_gvt()
        from autoshop_bridge.projects.registration_baseline import current
        provider = current()
        if provider:
            provider.mark_creation(self.plan['kind'], self.plan['name'])
        self.dialog.submit()

    def _gvt_context(self, caption):
        from autoshop_bridge.windows.session import WindowsSession
        a = WindowsSession(self.project, caption, self.pid)
        require(a.text(a.main).startswith('AutoShop V4.12.0.3  ') and not self._popups(a),
                'Global table creation requires the observed AutoShop V4.12.0.3 menus')
        tree = self._tree(a)
        nodes = a.accessible('tree_inventory', tree)['nodes']
        groups = [node for node in nodes if node['name'] == '全局变量' and node['depth'] == 1]
        require(len(groups) == 1, 'Expected one global table category')
        group, = groups
        matches = [group] if caption == group['name'] else [
            node for node in nodes if node['parent'] == group['index'] and node['name'] == caption]
        require(len(matches) == 1, 'Expected one direct child of the global table category')
        tree_item = a.window_message(tree, 0x112a, matches[0]['accessibility_id'])  # TVM_MAPACCIDTOHTREEITEM
        require(tree_item, 'Cannot map the exact global table tree item')
        self.driver._guard()
        foreground = a.user.GetForegroundWindow
        foreground.restype = ctypes.c_void_p
        if foreground() != a.main:
            activate = a.user.SetForegroundWindow
            activate.argtypes = [ctypes.c_void_p]
            activate.restype = ctypes.c_int
            activate(a.main)
            a.wait_until(lambda: foreground() == a.main, 'exact AutoShop foreground before global table context')
        self.driver._guard()
        require(a.accessible('tree_gvt_context', tree) == 'context_posted', 'Global table context request was refused')

        def owned_popup():
            self.driver._guard()
            popups = self._popups(a)
            require(len(popups) <= 1 and not self.driver._dialogs(), 'Unexpected global table popup or modal')
            if popups:
                require(a.window_message(tree, 0x110a, 9) == tree_item, 'Global table context opened on another tree item')
            return popups[0] if popups else None

        popup = self._wait(owned_popup, 'global table context menu')
        return a, tree, popup, tree_item

    def _gvt_menu_command(self, menu, item):
        a, tree, popup, tree_item = menu
        for key in (36, *([40] * item), 13):
            self.driver._guard()
            require(self._popups(a) == [popup] and not self.driver._dialogs()
                    and a.window_message(tree, 0x110a, 9) == tree_item,
                    'Global table context menu changed')
            require(a.user.PostMessageW(popup, 0x100, key, 0), 'Global table menu command was refused')
            time.sleep(.15)

    def _create_gvt(self):
        from autoshop_bridge.formats.tables import new_empty_gvt
        from autoshop_bridge.projects.registration_baseline import current
        from autoshop_bridge.windows.table_session import WindowsTableSession

        self._gvt_menu_command(self._gvt_context('全局变量'), 0)
        baseline_names = self.plan['baseline']['native_hashes']

        def created():
            self.driver._guard()
            candidates = [path for path in self.project.glob('*.gvt') if path.name not in baseline_names]
            require(len(candidates) <= 1 and not self.driver._dialogs(), 'Unexpected new global table or modal')
            return candidates[0] if candidates else None

        target = self._wait(created, 'new native global table')
        raw = bounded_read(regular_file(target))
        require(re.fullmatch(r'变量表_[1-9][0-9]{0,8}', target.stem) and raw == new_empty_gvt(),
                'Unobserved automatically named global table')
        self.record(self.backup_receipt, dict(stage='automatic_global_table_created', native_path=str(target),
                                              native_sha256=sha256(raw)))
        self._verify_sources(self.plan, target)
        name = self.plan['name']
        if target.stem != name:
            tab = WindowsTableSession(self.project, target.stem, 'gvt', self.pid)
            if tab.locate_editor(required=False):
                require(not tab.dirty() and not tab.grid(), 'The new global table must be clean and empty before naming')
                tab.close()
            else:
                state = self.driver.snapshot()
                require(not any(state[key] for key in ('dirty', 'dialogs', 'cell_edits', 'duplicates'))
                        and not any(tab.program_title_matches(document['title']) for document in state['documents']),
                        'Global table editor state is inconsistent before naming')
            menu = self._gvt_context(target.stem)
            self._gvt_menu_command(menu, 3)
            adapter, tree, _, _ = menu
            edit = self._wait(lambda: adapter.window_message(tree, 0x110f), 'global table inline name editor')
            require(adapter.window_pid(edit) == self.pid and adapter.class_name(edit) == 'Edit'
                    and adapter.control_text(edit) == target.stem, 'Global table rename control differs')
            require(not (self.project/(name+'.gvt')).exists() and bounded_read(target) == raw,
                    'Global table name or native file changed before rename')
            text = ctypes.create_unicode_buffer(name)
            require(adapter.window_message(edit, 0xC, 0, ctypes.addressof(text))
                    and adapter.control_text(edit) == name, 'Global table name was rejected')
            self.record(self.backup_receipt, dict(stage='global_table_rename_dispatch', old=target.name, new=name+'.gvt'))
            require(adapter.user.PostMessageW(edit, 0x100, 13, 0)
                    and adapter.user.PostMessageW(edit, 0x101, 13, 0), 'Global table rename dispatch failed')
            self._wait(lambda: not adapter.window_message(tree, 0x110f) and not target.exists()
                       and (self.project/(name+'.gvt')).is_file(), 'renamed global table')
        named = self._target(self.plan)
        require(bounded_read(named) == raw, 'Global table bytes changed during native naming')
        provider = current()
        if provider:
            provider.mark_creation('gvt', name)
        self.verify_existing(self.plan)

    def _target(self, plan):
        _, suffix = NATIVE_OBJECTS[plan['kind']]
        name = actual_name(plan['kind'], plan['name'])
        paths = [p for p in self.project.iterdir()
                 if p.stem.casefold() == name.casefold() and p.suffix.lower() == suffix]
        require(len(paths) == 1, 'Exactly one newly created native object required')
        return regular_file(paths[0])

    def observe(self, plan):
        # Creation initializes document defaults asynchronously. Repeat only a
        # read if the native bytes changed during that read, never creation.
        for unused in range(3):
            result = self._observe_once(plan)
            if sha256(bounded_read(self._target(plan))) == result['native_sha256']:
                return result
            time.sleep(.1)
        raise ConflictError('New object did not stabilize during read-only observation.')

    def _observe_once(self, plan):
        self.driver._guard()
        target = self._target(plan)
        raw = bounded_read(target)
        requested = plan['kind']
        kind, suffix = NATIVE_OBJECTS[requested]
        result = dict(created=True, actual_name=target.stem, native_path=str(target), native_sha256=sha256(raw),
                      language='LD' if requested in LADDER_KINDS else None if kind in ('structure','global_variables') else 'ST', saved=False,
                      native_readback_verified=False, editor_readback_verified=False,
                      registration_verified=False, registration_source=None)
        require(raw.startswith(b'AutoShop'), 'New object does not have an AutoShop header')
        inv = scan(self.project)
        rows = [r for r in inv['files'] if r.get('path') == str(target) and r.get('kind') == kind]
        result.update(registration_verified=len(rows) == 1, registration_source=inv['registration_source'])
        try:
            if requested in LADDER_KINDS:
                from autoshop_bridge.formats import ladder_network
                from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow
                if requested == 'ld_fb':
                    native = ladder_network.inspect_empty_fb(raw, target.stem)
                    result['variable_count'] = len(native['variables'])
                    result['folder_entry_present'] = self._ladder_folder_entry(plan, target)
                else:
                    native = ladder_network.inspect_empty_subprogram(raw)
                result.update(native_readback_verified=True, network_count=len(native['networks']))
                window = LadderWindow(self.project, target.stem, pid=self.pid)
                require(window.before_title == target.stem and not self.driver.snapshot()['dirty'],
                        'New LD editor must be the exact clean active tab')
                # No buffer edit is requested for a blank object. Verify the
                # new live canvas and the saved graph independently.
                window.validate()
                result.update(saved=True, editor_tab_verified=True)
            elif requested == 'gvt':
                from autoshop_bridge.formats.tables import new_empty_gvt
                from autoshop_bridge.windows.table_session import WindowsTableSession
                a = WindowsTableSession(self.project, target.stem, 'gvt', self.pid)
                a.ensure_open(True)
                current = a.grid()
                result.update(saved=not a.dirty(), native_readback_verified=raw == new_empty_gvt(),
                              editor_readback_verified=not current, declaration_count=len(current))
            elif kind != 'structure':
                from autoshop_bridge.windows.session import WindowsSession
                a = WindowsSession(self.project, target.stem, self.pid)
                body = a.read(); obj = parse(raw, suffix[1:])
                native_name = getattr(obj, 'program_name', target.stem)
                name_matches = native_name == target.stem or (requested == 'litest_fc' and not native_name)
                result.update(saved=not body.modified and not a.dirty(),
                              native_readback_verified=(name_matches
                                                        and obj.source.decode('utf-8') == plan['initial']['source']),
                              editor_readback_verified=body.source.decode('utf-8') == plan['initial']['source'])
                if kind in ('function_block', 'function'):
                    result['variable_count'] = len(obj.variables)
            else:
                from autoshop_bridge.windows.table_session import WindowsTableSession, assert_native_table
                a = WindowsTableSession(self.project, target.stem, 'stru', self.pid)
                obj = parse_table(raw, 'stru'); rows = a.grid()
                array_names={member['name'] for member in plan['initial']['members']
                             if array_descriptor(member['data_type']) is not None}
                assert_native_table(obj, rows,strict_array_names=array_names)
                expected = plan['initial']['members']
                actual = [dict(name=r.name, data_type=r.type_text or TYPES.get(r.type_code), comment=structure_comment_display(r.comment)) for r in obj.rows]
                expected_native = [dict(row, data_type=_member_native_type_name(row['data_type']),
                                        comment=structure_comment_display(row['comment'])) for row in expected]
                native_matches=(obj.name==target.stem and actual==expected_native
                                and all(_member_native_type_matches(member['data_type'],row)
                                        for member,row in zip(expected,obj.rows)))
                editor_matches=(len(rows)==len(expected) and all(
                    row['name']==member['name'] and row['comment']==structure_comment_display(member['comment'])
                    and _member_ui_type_matches(member['data_type'],row['data_type'])
                    for member,row in zip(expected,rows)))
                result.update(saved=not a.dirty(), member_count=len(rows),
                              native_readback_verified=native_matches,
                              editor_readback_verified=native_matches and editor_matches)
        except BridgeError as exc:
            result['readback_error'] = str(exc)
        return result

    def initialize(self, plan, observed, backup):
        self.driver._guard()
        target = writable_target(self._target(plan), allow_ld=plan['kind'] == 'ld_subprogram')
        raw = bounded_read(target)
        require(sha256(raw) == observed['native_sha256'], 'New object changed before initialization')
        saved = create_backup(target, raw, self.backup_root, 'new_object_before_initial_content')
        self.record(backup, dict(stage='initial_content_backup', path=str(saved), native_sha256=sha256(raw)))
        if plan['kind'] == 'gvt':
            require(observed['saved'] and observed['native_readback_verified'] and observed['editor_readback_verified'],
                    'Cannot confirm the clean empty global table')
            self.verify_existing(plan)
        elif plan['kind'] in LADDER_KINDS:
            require(observed['saved'] and observed['native_readback_verified'] and observed.get('editor_tab_verified'),
                    'Cannot confirm the empty LD file and the exact clean editor tab')
            self.verify_existing(plan)
        elif plan['kind'] == 'litest_fc' and not plan['initial']['source']:
            require(observed['saved'] and observed['native_readback_verified']
                    and observed['editor_readback_verified'] and observed['variable_count'] == 0,
                    'Cannot confirm the clean empty FC and its editor tab')
            self.verify_existing(plan)
        elif plan['kind'] != 'structure':
            from autoshop_bridge.windows.session import WindowsSession
            a = WindowsSession(self.project, target.stem, self.pid)
            before = a.read()
            require(not before.source and not before.modified and not before.read_only and not a.dirty(),
                    'New program editor must be clean, writable and empty')
            content = plan['initial']['source'].encode('utf-8')
            self.verify_existing(plan)
            require(target.read_bytes() == raw, 'New program disk changed before initial write')
            a.write(content)
            require(a.read().source == content and a.dirty() and target.read_bytes() == raw,
                    'New program initial buffer proof failed')
            a.save()
        else:
            from autoshop_bridge.windows.table_session import WindowsTableSession, add_row, assert_native_table
            a = WindowsTableSession(self.project, target.stem, 'stru', self.pid)
            a.ensure_open(True)
            obj = parse_table(raw, 'stru'); current = a.grid(); assert_native_table(obj, current)
            require(not a.dirty(), 'New structure must have no unsaved content')
            members = plan['initial']['members']
            if current:
                default = [dict(row='1',name='member_1',data_type='BOOL',comment='',id='1')]
                require(current == default and len(obj.rows) == 1 and obj.name == target.stem,
                        'Unknown initial structure defaults')
                current = initialize_default_member(a, current, members[0])
                members = members[1:]
            else:
                require(not obj.rows, 'Empty structure editor/native mismatch')
            for member in members:
                self.driver._guard(); self.verify_existing(plan)
                require(target.read_bytes() == raw, 'Structure changed before member edit')
                current = add_row(a, current, dict(op='add', **member), 'stru')
            a.save()
            require(a.grid() == current and not a.dirty(), 'Saved initial members differ')

    def verify_existing(self, plan):
        created = self._target(plan)
        self._verify_sources(plan, created)
        if plan['kind'] in LADDER_KINDS:
            self._ladder_folder_entry(plan, created)
        elif plan['kind'] == 'gvt':
            folder = bounded_read(regular_file(self.project/'folder.txt'))
            if folder != self.ladder_folder_before:
                entry = ('\tFILE\t' + created.name + '\r\n').encode('utf-8')
                start, stop = gvt_folder_bounds(folder)
                require(folder.count(entry) == 1 and entry in folder[start:stop].splitlines(keepends=True)
                        and folder.replace(entry, b'', 1) == self.ladder_folder_before,
                        'Global table tree changed outside the planned entry')

    def _verify_sources(self, plan, created):
        self.driver._guard()
        baseline = plan['baseline']['native_hashes']
        for name, expected in baseline.items():
            require(sha256(bounded_read(regular_file(self.project / name))) == expected, 'Existing source changed: ' + name)
        for p in self.project.iterdir():
            if p.suffix.lower() in SOURCE_SUFFIXES:
                require(p.name in baseline or p == created, 'Unexpected additional source: ' + p.name)

    def _ladder_folder_entry(self, plan, created):
        folder = bounded_read(regular_file(self.project / 'folder.txt'))
        if plan['kind'] == 'ld_fb' and folder == self.ladder_folder_before:
            # The V4.12 FB tree can stay live-only until the normal project save.
            return False
        entry = ('\tFILE\t' + created.name + '\r\n').encode('utf-8')
        lines = folder.splitlines(keepends=True)
        require(lines.count(entry) == 1 and b''.join(line for line in lines if line != entry) == self.ladder_folder_before,
                'Project tree file changed outside the planned LD entry')
        if plan['kind'] == 'ld_fb':
            start, end = b'\r\nFB\r\nROOT\r\n', b'\r\nFC\r\nROOT\r\n'
            require(folder.count(start) == folder.count(end) == 1, 'Unknown FB tree section')
            fb_root = folder[folder.index(start) + len(start):folder.index(end) + 2]
            require(entry in fb_root.splitlines(keepends=True), 'New entry is outside the FB tree section')
        return True

    def save_project(self, plan, backup):
        # Separate explicit plan option: ordinary creation never silently saves
        # the entire project. Reject every dirty document/cell/unknown prompt.
        require(plan['save_project'] is True, 'Project-save permission missing from plan')
        s = self.driver.snapshot()
        require(s['identity'] == self.identity and s['state'] == 'opened' and s['enabled'] and
                not any(s[k] for k in ('dirty','dialogs','cell_edits','duplicates')),
                'Project save requires no unsaved user documents or active cell')
        self.verify_existing(plan)
        mirror = self.hcp.with_suffix('.hcpp'); before = bounded_read(regular_file(mirror))
        protected = create_backup(mirror, before, self.backup_root, 'before_explicit_project_registration_save')
        if plan['kind'] in LADDER_KINDS:
            return self._save_ld_registration(plan, backup, protected)
        if plan['kind'] in ('gvt', 'litest_fc'):
            self.record(backup, dict(stage='project_save_dispatch', mirror_backup=str(protected), command=32861))
            self.driver.a.window_message(self.driver.a.main, 0x111, 32861)
            self.driver.verify_responsive(s)
            self.verify_existing(plan)
            return dict(project_command_returned=True, direct_hcp_verified=False)
        self.record(backup, dict(stage='project_save_dispatch', mirror_backup=str(protected), command=32861))
        self.driver._guard()
        require(self.driver.a.user.PostMessageW(self.driver.a.main,0x111,32861,0), 'Project-save dispatch failed')
        def refreshed():
            self.driver._guard()
            require(not self.driver._dialogs(), 'Unknown prompt after project-save request')
            return _saved_mirror_changed(mirror, before)
        self._wait(refreshed, 'saved registration mirror update; do not repeat save blindly')
        self.verify_existing(plan)

    def _save_ld_registration(self, plan, backup, protected):
        from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow
        target = self._target(plan)
        window = LadderWindow(self.project, target.stem, pid=self.pid)
        require(window.before_title == target.stem, 'Exact clean LD tab required before save')
        window.window_message(window.hwnd, 0x21, window.main, (0x201 << 16) | 1)
        # V4.12 can keep HCPP byte-identical after both native saves. Confirm
        # command return and a stable clean window. Direct HCP requires closure.
        for name, command in (('ld_document_save_dispatch', 57603), ('project_save_dispatch', 32861)):
            self.verify_existing(plan)
            state = self.driver.snapshot()
            require(state['state'] == 'opened' and not any(state[k] for k in ('dirty', 'dialogs', 'cell_edits', 'duplicates')),
                    'Clean unique project required before LD save')
            window.validate()
            self.record(backup, dict(stage=name, mirror_backup=str(protected), command=command))
            window.window_message(window.main, 0x111, command)
            self.driver.verify_responsive(state)
        self.verify_existing(plan)
        return dict(document_command_returned=True, project_command_returned=True, direct_hcp_verified=False)


def initialize_default_member(adapter, before, member):
    """Only the observed software-created member_1/BOOL/id1, never user rows."""
    import copy
    require(before == [dict(row='1',name='member_1',data_type='BOOL',comment='',id='1')],
            'Exact software-created initial member required')
    current = copy.deepcopy(before)
    for field, value in (('name', member['name']), ('data_type', member['data_type']),
                         ('comment', structure_comment_display(member['comment']))):
        old = current[0][field]
        if value == old: continue
        identity = current[0]['name']
        desired = copy.deepcopy(current); desired[0][field] = value
        actual = adapter.set_cell(identity, field, old, value)
        if field=='data_type':
            require(isinstance(actual,list) and len(actual)==1 and isinstance(actual[0],dict)
                    and _member_ui_type_matches(value,actual[0].get('data_type')),
                    'Initial member data type/capacity display differs')
            desired[0]['data_type']=actual[0]['data_type']
        require(actual == desired, 'Initial member full-row verification failed after ' + field)
        current = actual
    return current


def plan(project, kind, name, source_file=None, members_file=None, pid=None, output=None, save_project=False, backend=None):
    from autoshop_bridge.workflows.object_creation import ObjectCreationWorkflow
    kind = kind.replace('-', '_')
    try:
        source = bounded_read(regular_file(Path(source_file))).decode('utf-8-sig') if source_file is not None else None
        members = json.loads(bounded_read(regular_file(Path(members_file))).decode('utf-8-sig')) if members_file is not None else None
    except (UnicodeError, ValueError) as exc:
        raise BridgeError('Initial content must be UTF-8 source or a JSON member list: ' + str(exc)) from exc
    adapter = backend or WindowsObjectCreation(project, pid)
    result = ObjectCreationWorkflow(adapter).prepare(kind, name, source=source, members=members,save_project=save_project)
    if output:
        output = Path(output)
        project_root = Path(result['plan']['baseline']['project'])
        if not output.is_absolute() or output == project_root or project_root in output.parents:
            raise BridgeError('Creation plan output must be an absolute path outside the native project.')
        write_json_new(output, result['plan'])
        return dict(status=result['status'], plan_file=str(Path(output).resolve()),
                    plan_sha256=result['plan']['plan_sha256'], created=False, saved=False,
                    compile_outcome='not_run')
    return result


def create(plan_file, experimental=False, backup_root=None, backend=None):
    from autoshop_bridge.workflows.object_creation import ObjectCreationWorkflow, validate_plan
    from autoshop_bridge.storage import read_json, target_lock
    value = read_json(Path(plan_file))
    validate_plan(value)
    if not experimental: raise BridgeError('Object creation requires --experimental.')
    baseline = value['baseline']
    adapter = backend or WindowsObjectCreation(baseline['project'], baseline['identity']['pid'], backup_root)
    with target_lock(select_project(Path(baseline['project']))):
        return ObjectCreationWorkflow(adapter).create(value, experimental=True)
