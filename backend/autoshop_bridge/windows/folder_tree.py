"""Native folder operations in an exact AutoShop project window."""

import ctypes

from autoshop_bridge.projects.program_folders import CATEGORIES
from autoshop_bridge.windows.new_objects import WindowsObjectCreation, require
from autoshop_bridge.windows.session import WindowsSession
from autoshop_bridge.windows.tree_drag import drag


class FolderTree:
    def __init__(self, scope, category='program'):
        self.scope = scope
        self.driver = scope.driver
        self.pid = self.driver.identity['pid']
        self.project = scope.hcp.parent
        self.category = category
        self.creator = WindowsObjectCreation(scope.hcp, self.pid)
        self.category_name = CATEGORIES[category]
        self.adapter = WindowsSession(self.project, self.category_name, self.pid)
        self.tree = self.creator._tree(self.adapter)

    def state(self):
        state = self.scope._session()
        require(not state['dirty'] and not state['cell_edits'] and not self.creator._popups(self.adapter),
                'Native folder operation requires a clean and unobstructed project window.')
        return state

    def _node(self, path, *, empty=False):
        nodes = self.adapter.accessible('tree_inventory', self.tree)['nodes']
        matches = [node for node in nodes if node['name'] == self.category_name and node['depth'] == 2]
        require(len(matches) == 1, 'Expected one native category in the verified tree: ' + self.category_name)
        node, = matches
        for name in path:
            matches = [item for item in nodes if item['parent'] == node['index'] and item['name'].casefold() == name.casefold()]
            require(len(matches) == 1, 'Expected one exact tree node under ' + node['name'] + ': ' + name)
            node, = matches
        if empty:
            require(not any(item['parent'] == node['index'] for item in nodes), 'The live folder is no longer empty.')
        return node

    def foreground(self):
        self.state()
        user = self.adapter.user
        user.GetForegroundWindow.restype = ctypes.c_void_p
        if user.GetForegroundWindow() != self.adapter.main:
            user.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user.SetForegroundWindow(self.adapter.main)
            self.adapter.wait_until(lambda: user.GetForegroundWindow() == self.adapter.main, 'project tree foreground')

    def move(self, source_path, destination, before_dispatch):
        self.foreground()
        first = self._node(source_path)
        last = self._node(destination)
        source = WindowsSession(self.project, first['name'], self.pid)
        target = WindowsSession(self.project, last['name'], self.pid)
        drag(source, target, self.tree, first['accessibility_id'], last['accessibility_id'], before_dispatch)

    def _select(self, path, *, empty=False):
        self.foreground()
        node = self._node(path, empty=empty)
        a = self.adapter
        handle = a.window_message(self.tree, 0x112a, node['accessibility_id'])
        require(handle, 'Cannot map the observed folder or category.')
        a.window_message(self.tree, 0x1114, 0, handle)
        a.window_message(self.tree, 0x110b, 9, handle)
        self.state()
        require(a.window_message(self.tree, 0x110a, 9) == handle
                and a.window_message(self.tree, 0x112b, handle) == node['accessibility_id'],
                'Native folder or category selection changed.')
        return handle

    def _menu(self, handle, index, before_dispatch):
        a = self.adapter
        before_dispatch()
        require(a.user.PostMessageW(self.tree, 0x007b, self.tree, -1), 'Native folder context dispatch failed.')
        popups = self.creator._wait(lambda: self.creator._popups(a), 'folder context menu')
        require(len(popups) == 1 and not self.driver._dialogs(), 'Expected one folder context menu.')
        popup, = popups
        self.creator._gvt_menu_command((a, self.tree, popup, handle), index)

    def create(self, parent, name, before_dispatch, before_commit):
        handle = self._select(parent)
        index = 2 if self.category == 'program' and parent else 1
        self._menu(handle, index, before_dispatch)
        a = self.adapter
        prompt = self.creator._wait(self.driver._dialogs, 'new program folder dialog')
        require(len(prompt) == 1 and prompt[0]['title'] == '新建文件夹', 'Expected the native new folder dialog.')
        hwnd = prompt[0]['hwnd']
        require(a.user.GetParent(hwnd) == a.main, 'New folder dialog ownership changed.')
        control_id = a.user.GetDlgCtrlID
        control_id.argtypes = [ctypes.c_void_p]
        control_id.restype = ctypes.c_int
        controls = {(control_id(child), a.class_name(child), a.text(child)): child for child in a.children(hwnd)}
        expected = {(1, 'Button', '确定'), (2, 'Button', '取消'), (-1, 'Static', '文件夹名称:'), (1380, 'Edit', '')}
        require(set(controls) == expected, 'New folder dialog controls differ from the observed layout.')
        edit = controls[1380, 'Edit', '']
        ok = controls[1, 'Button', '确定']
        submitted = False
        try:
            limit = a.window_message(edit, 0x00d5)
            require(limit == 128 and len(name.encode('utf-16-le')) <= limit * 2, 'Native folder input limit differs.')
            payload = ctypes.create_unicode_buffer(name)
            require(a.window_message(edit, 0x000c, 0, ctypes.addressof(payload)), 'Native folder name rejected.')
            self.driver._guard()
            require(self.driver._dialogs() == prompt and a.control_text(edit) == name and a.user.IsWindowEnabled(ok),
                    'New folder modal changed before submission.')
            before_commit()
            require(a.user.PostMessageW(hwnd, 0x111, 1, ok), 'Native new folder submit failed.')
            submitted = True
            self.creator._wait(lambda: not self.driver._dialogs(), 'submitted new folder dialog')
        finally:
            if not submitted and self.driver._dialogs() == prompt and a.user.GetParent(hwnd) == a.main:
                a.user.PostMessageW(hwnd, 0x111, 2, 0)

    def rename(self, path, name, before_dispatch, before_commit):
        handle = self._select(path)
        self._menu(handle, 3 if self.category == 'program' else 2, before_dispatch)
        a = self.adapter
        edit = self.creator._wait(lambda: a.window_message(self.tree, 0x110f), 'native folder rename input')
        require(a.window_pid(edit) == self.pid and a.class_name(edit) == 'Edit', 'Unexpected folder label editor identity.')
        submitted = False
        try:
            require(a.control_text(edit) == path[-1] and not self.driver._dialogs(), 'Folder label changed before rename.')
            require(a.window_message(edit, 0x00d5) >= len(name.encode('utf-16-le')) // 2,
                    'New label exceeds the native edit control limit.')
            value = ctypes.create_unicode_buffer(name)
            a.window_message(edit, 0x000c, 0, ctypes.addressof(value))
            self.driver._guard()
            require(a.window_message(self.tree, 0x110f) == edit and a.window_message(self.tree, 0x110a, 9) == handle
                    and a.control_text(edit) == name and not self.driver._dialogs(), 'Native folder rename input changed.')
            before_commit()
            require(a.user.PostMessageW(edit, 0x100, 13, 0), 'Native folder rename dispatch failed.')
            a.user.PostMessageW(edit, 0x101, 13, 0)
            submitted = True
            self.creator._wait(lambda: not a.window_message(self.tree, 0x110f), 'submitted folder rename')
        finally:
            if (not submitted and a.window_message(self.tree, 0x110f) == edit and not self.driver._dialogs()):
                a.user.PostMessageW(edit, 0x100, 27, 0)

    def delete(self, path, before_dispatch, before_commit):
        handle = self._select(path, empty=True)
        a = self.adapter
        identity = a.window_message(self.tree, 0x112b, handle)
        require(identity and not a.window_message(self.tree, 0x110a, 4, handle),
                'The selected native folder must be empty.')
        self._menu(handle, 6 if self.category == 'program' else 5, before_dispatch)
        prompts = self.creator._wait(self.driver._dialogs, 'empty folder deletion confirmation')
        require(len(prompts) == 1, 'Expected one native empty folder deletion dialog.')
        prompt, = prompts
        hwnd = prompt['hwnd']
        control_id = a.user.GetDlgCtrlID
        control_id.argtypes = [ctypes.c_void_p]
        control_id.restype = ctypes.c_int
        children = a.children(hwnd)
        controls = {(control_id(child), a.class_name(child), a.text(child)): child for child in children}
        expected = {(1, 'Button', '确定'), (2, 'Button', '取消'), (20, 'Static', ''),
                    (65535, 'Static', '确认删除文件？')}
        require(prompt['title'] == 'AutoShop' and a.user.GetParent(hwnd) == a.main and a.window_pid(hwnd) == self.pid
                and len(children) == len(expected) and controls.keys() == expected,
                'Empty folder deletion dialog differs from the observed native confirmation.')
        ok = controls[1, 'Button', '确定']
        submitted = False
        try:
            self.driver._guard()
            require(a.window_message(self.tree, 0x110a, 9) == handle
                    and a.window_message(self.tree, 0x112b, handle) == identity
                    and not a.window_message(self.tree, 0x110a, 4, handle)
                    and self.driver._dialogs() == prompts and a.user.IsWindowEnabled(ok),
                    'Empty folder selection or confirmation changed.')
            before_commit()
            require(a.user.PostMessageW(hwnd, 0x111, 1, ok), 'Native empty folder delete submit failed.')
            submitted = True
            self.creator._wait(lambda: not self.driver._dialogs(), 'submitted empty folder delete')
        finally:
            if not submitted and self.driver._dialogs() == prompts and a.user.GetParent(hwnd) == a.main:
                a.user.PostMessageW(hwnd, 0x111, 2, 0)
