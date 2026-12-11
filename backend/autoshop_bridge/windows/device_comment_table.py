"""Navigate and edit the Easy522 device table through its native controls."""

import ctypes

from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver
from autoshop_bridge.windows.table_session import WindowsTableSession


CAPTION = '软元件表'
_AREA_COMMAND = {'X': 33144, 'Y': 33145, 'M': 33146, 'D': 33157}
_NAVIGATION = {2978, 2979, 2985}


def _control_ids(adapter, pane):
    identifier = adapter.user.GetDlgCtrlID
    identifier.argtypes = [adapter.types.HWND]
    identifier.restype = ctypes.c_int
    controls = {}
    for hwnd in adapter.children(pane):
        if adapter.user.GetParent(hwnd) != pane or not adapter.user.IsWindowVisible(hwnd):
            continue
        key = identifier(hwnd)
        if key in _NAVIGATION | {2986}:
            if key in controls or adapter.window_pid(hwnd) != adapter.pid:
                raise BridgeError('Device table navigation control identity changed.')
            controls[key] = hwnd
    if (adapter.class_name(pane) != '#32770' or set(controls) != _NAVIGATION | {2986}
            or any(adapter.class_name(controls[key]) != 'Edit' for key in _NAVIGATION)
            or adapter.class_name(controls[2986]) != 'Button' or adapter.text(controls[2986]) != '跳转'):
        raise BridgeError('Unsupported device table navigation controls.')
    return controls


class DeviceProjectDriver(WindowsProjectDriver):
    """Recognize the three always-present navigation edits in this one table."""

    def snapshot(self):
        state = super().snapshot()
        documents = [row['hwnd'] for row in state['documents'] if row['title'].rstrip(' *') == CAPTION]
        if not documents or not state['cell_edits']:
            return state
        if len(documents) != 1:
            raise BridgeError('Device table document is ambiguous.')
        a = self.a
        grids = [h for h in a.children(documents[0])
                 if a.class_name(h) == 'VSFlexGrid8N' and a.user.IsWindowVisible(h)]
        if len(grids) != 1 or a.window_pid(grids[0]) != a.pid:
            raise BridgeError('Expected the unique native device table grid.')
        pane = a.user.GetParent(grids[0])
        controls = _control_ids(a, pane)
        navigation = {controls[key] for key in _NAVIGATION}
        state['cell_edits'] = [row for row in state['cell_edits'] if row['hwnd'] not in navigation]
        return state


class DeviceCommentTable(WindowsTableSession):
    def __init__(self, project, pid):
        super().__init__(project, CAPTION, 'gvt', pid)
        self.area = None

    def _cell(self, address, action='read', **arguments):
        base = 8 if address[0] in 'XY' else 10
        return self.accessible('device_comment_' + action, self.variable_grid(), variable=address,
                               column=str(int(address[1:], base)), **arguments)

    def move_to(self, address):
        self.activate()
        self.assert_no_cell_edit()
        grid = self.variable_grid()
        area = address[0]
        if area != self.area:
            toolbars = [h for h in self.children(self.program_window)
                        if self.class_name(h).startswith('Afx:ToolBar:')
                        and self.user.GetParent(h) == self.program_window and self.user.IsWindowVisible(h)]
            if (len(toolbars) != 1 or self.window_pid(toolbars[0]) != self.pid
                    or self.window_message(toolbars[0], 0x418) != 21):
                raise BridgeError('Unsupported device area toolbar.')
            if self.window_message(self.program_window, 0x111, _AREA_COMMAND[area]) != 1:
                raise BridgeError('AutoShop did not acknowledge device area selection.')
            self.area = area
        self._jump(grid, address[1:])
        return self._cell(address)['comment']

    def _jump(self, grid, text):
        self.validate_handles()
        controls = _control_ids(self, self.user.GetParent(grid))
        self._write_text(controls[2985], text)
        self.window_message(controls[2986], 0xF5)

    def _write_text(self, hwnd, text):
        payload = ctypes.create_unicode_buffer(text)
        if (not self.window_message(hwnd, 0xC, 0, ctypes.addressof(payload))
                or self.control_text(hwnd) != text):
            raise BridgeError('AutoShop device field did not retain the requested text.')

    def _editor(self, grid):
        found = [h for h in self.children(grid)
                 if self.user.IsWindowVisible(h) and self.class_name(h).startswith('ATL:')]
        if not found:
            return None
        if (len(found) != 1 or self.user.GetParent(found[0]) != grid or self.window_pid(found[0]) != self.pid
                or self.user.GetDlgCtrlID(found[0]) != 666):
            raise BridgeError('Unexpected active device comment editor.')
        return found[0]

    def write_comment(self, address, before, after, checkpoint, dispatched):
        checkpoint()
        actual = self.move_to(address)
        if actual != before:
            raise ConflictError(f'Device comment differs in the active editor for {address}.')
        selected = self._cell(address, 'select', expected=before)
        if selected != {'comment': before, 'selected': True}:
            raise BridgeError('AutoShop did not confirm selection of the exact comment cell.')
        grid = self.variable_grid()
        checkpoint()
        dispatched()
        self.post(grid, 0x100, 113)
        self.post(grid, 0x101, 113)
        self.wait_until(lambda: self._editor(grid) is not None, 'device comment editor')
        edit = self._editor(grid)
        style = self.user.GetWindowLongW
        style.argtypes = [self.types.HWND, ctypes.c_int]
        style.restype = ctypes.c_long
        if edit is None or not style(edit, -16) & 4 or self.control_text(edit) != before:
            raise BridgeError('Expected the verified multiline comment editor and original text.')
        checkpoint(active_editor=edit)
        self._write_text(edit, after)
        checkpoint(active_editor=edit)
        self._cell(address, 'finish', expected=address)
        self.wait_until(lambda: self._editor(grid) is None, 'device comment edit commit')
        if self._cell(address)['comment'] != after:
            raise BridgeError(f'AutoShop did not commit the expected device comment for {address}.')
