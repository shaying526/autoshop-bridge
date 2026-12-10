"""Bind ordinary program tree operations to an exact clean AutoShop session."""

import ctypes
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.windows.new_objects import WindowsObjectCreation, require
from autoshop_bridge.windows.session import WindowsSession


class ProgramTree:
    def __init__(self, scope, change, source_sha256):
        self.scope = scope
        self.driver = scope.driver
        self.change = change
        self.project = scope.hcp
        self.path = scope.hcp.with_name(change['source'])
        self.source_sha256 = source_sha256
        self.creator = WindowsObjectCreation(scope.hcp, self.driver.identity['pid'])
        self.adapter = WindowsSession(scope.hcp.parent, change['source_alias'], self.driver.identity['pid'])
        self.tree = self.creator._tree(self.adapter)
        self.item = None

    def _nodes(self):
        nodes = self.adapter.accessible('tree_inventory', self.tree)['nodes']
        categories = [node['index'] for node in nodes if node['name'] == '程序块' and node['depth'] == 2]
        require(len(categories) == 1, 'Expected one ordinary program tree category.')
        return [node for node in nodes if node['parent'] == categories[0]]

    def state(self):
        state = self.scope._session()
        require(not state['dirty'] and not state['cell_edits'] and not self.creator._popups(self.adapter),
                'Program tree maintenance requires a clean project window.')
        return state

    def select(self):
        self.state()
        a = self.adapter
        caption = self.change['source_alias']
        matches = [node for node in self._nodes() if node['name'] == caption]
        require(len(matches) == 1, 'Expected one exact source alias in the ordinary program tree.')
        node, = matches
        item = a.window_message(self.tree, 0x112a, node['accessibility_id'])
        require(item, 'Cannot map the exact native program tree item.')
        foreground = a.user.GetForegroundWindow
        foreground.restype = ctypes.c_void_p
        if foreground() != a.main:
            a.user.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            a.user.SetForegroundWindow(a.main)
            a.wait_until(lambda: foreground() == a.main, 'AutoShop foreground for program tree operation')
        a.window_message(self.tree, 0x1114, 0, item)
        a.window_message(self.tree, 0x110b, 9, item)
        self.item = item
        self.guard_selection()
        require(a.window_message(self.tree, 0x112b, item) == node['accessibility_id'],
                'Native program tree identity changed during selection.')

    def guard_selection(self, *, modal=False):
        a = self.adapter
        if modal:
            self.driver._guard()
        else:
            self.state()
            require(a.main == a.user.GetForegroundWindow(), 'AutoShop lost foreground before dispatch.')
        require(a.window_message(self.tree, 0x110a, 9) == self.item, 'Selected native program tree item changed.')
        storage.assert_hash(self.path, self.source_sha256)

    def open_editor(self, action):
        self.guard_selection()
        key = 0x71 if action == 'rename' else 0x2e
        a = self.adapter
        require(a.user.PostMessageW(self.tree, 0x100, key, 0), 'Native program tree key dispatch failed.')
        a.user.PostMessageW(self.tree, 0x101, key, 0)

    def rename(self, before_commit):
        a = self.adapter
        edit = self.creator._wait(lambda: a.window_message(self.tree, 0x110f), 'native LiteST rename input')
        expected = self.change['source_alias'][4:]
        name = self.change['alias'][4:]
        submitted = False
        try:
            require(a.window_pid(edit) == a.pid and a.class_name(edit) == 'Edit' and a.control_text(edit) == expected,
                    'Native LiteST rename input does not match the selected program.')
            payload = ctypes.create_unicode_buffer(name)
            a.window_message(edit, 0x000c, 0, ctypes.addressof(payload))
            self.guard_selection()
            require(a.window_message(self.tree, 0x110f) == edit and a.control_text(edit) == name,
                    'Native LiteST rename input changed before submission.')
            before_commit(dict(kind='inline', previous=expected, requested=name))
            require(a.user.PostMessageW(edit, 0x100, 13, 0), 'Native LiteST rename submit failed.')
            submitted = True
            a.user.PostMessageW(edit, 0x101, 13, 0)
            self.creator._wait(lambda: not a.window_message(self.tree, 0x110f), 'submitted LiteST rename')
        finally:
            if (not submitted and a.window_message(self.tree, 0x110f) == edit and a.window_pid(edit) == a.pid
                    and a.class_name(edit) == 'Edit' and not self.driver._dialogs()):
                a.user.PostMessageW(edit, 0x100, 27, 0)

    def delete(self, before_commit):
        a = self.adapter
        prompts = self.creator._wait(self.driver._dialogs, 'native program deletion confirmation')
        require(len(prompts) == 1, 'Expected one native program deletion confirmation.')
        prompt, = prompts
        hwnd = prompt['hwnd']
        get_id = a.user.GetDlgCtrlID
        get_id.argtypes = [ctypes.c_void_p]
        get_id.restype = ctypes.c_int
        controls = [(get_id(child), a.class_name(child), a.text(child)) for child in a.children(hwnd)]
        standard = {(1, 'Button', '确定'), (2, 'Button', '取消'), (20, 'Static', ''),
                    (65535, 'Static', '确认删除文件？')}
        if (prompt['title'] != 'AutoShop' or a.user.GetParent(hwnd) != a.main
                or len(controls) != len(standard) or set(controls) != standard):
            raise BridgeError('Native program deletion dialog differs from the observed confirmation.')
        buttons = [child for child in a.children(hwnd) if get_id(child) == 1 and a.user.IsWindowEnabled(child)]
        require(len(buttons) == 1, 'Expected one enabled native deletion confirmation button.')
        submitted = False
        try:
            self.guard_selection(modal=True)
            require(self.driver._dialogs() == prompts, 'Native program deletion prompt changed before confirmation.')
            before_commit(dict(kind='confirmation', text='确认删除文件？'))
            require(a.user.PostMessageW(hwnd, 0x111, 1, buttons[0]), 'Native program delete submit failed.')
            submitted = True
            self.creator._wait(lambda: not self.driver._dialogs(), 'submitted native program delete')
        finally:
            if not submitted and self.driver._dialogs() == prompts and a.user.GetParent(hwnd) == a.main:
                a.user.PostMessageW(hwnd, 0x111, 2, 0)

    def verify_live(self):
        state = self.state()
        captions = [node['name'] for node in self._nodes()]
        if self.change['source_alias'] in captions or self.path.exists():
            raise ConflictError('Old program is still present in the live tree or project folder.')
        if self.change['target']:
            require(captions.count(self.change['alias']) == 1, 'Expected the renamed program once in the live tree.')
            path = Path(self.project.parent) / self.change['target']
            storage.assert_hash(path, self.source_sha256)
        return state
