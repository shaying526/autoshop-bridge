"""Observe and edit native Modbus TCP dialogs in one AutoShop session."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from ipaddress import IPv4Address
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.windows.registration_observer import RegistrationObserver
from autoshop_bridge.windows.session import WindowsSession
from tools.diagnostics.modal_grid import ModalGridError, read_modal_grid
from tools.diagnostics.inspect_autoshop_compile import capture_png


MAPPING_COLUMNS = {
    '名称': 'name', '从站站号': 'station', '触发方式': 'mode', '触发条件': 'condition',
    '功能码': 'function_code', '从站寄存器地址': 'remote_start', '数量': 'length',
    '映射地址': 'local_start', '重发次数': 'retries',
}
NUMERIC_FIELDS = ('station', 'remote_start', 'length', 'retries')
POLLING = {'触发': 'triggered', '循环(ms)': 'cyclic'}
POLLING_CHOICES = ('循环(ms)', '触发')
FUNCTION_CHOICES = {
    3: '读寄存器(03)', 4: '读输入寄存器(04)', 16: '写寄存器(16)', 6: '写单个寄存器(06)',
    1: '读线圈(01)', 2: '读输入离散量(02)', 15: '写线圈(15)', 5: '写单个线圈(05)',
}
EDITABLE_CELLS = {'local_start': '映射地址', 'length': '数量', 'trigger': '触发条件', 'cycle_ms': '触发条件',
                  'remote_start': '从站寄存器地址', 'station': '从站站号', 'retries': '重发次数', 'name': '名称'}


def mapping_rows(nodes):
    """Extract complete display rows, treating selector buttons as controls."""
    rows, cells = [], {}
    section = {tuple(item['child_path']): item for item in nodes if item['role'] == 28}
    by_path = {path: [] for path in section}
    for item in nodes:
        parent = tuple(item['child_path'][:-1])
        if item['role'] == 29 and parent in by_path:
            by_path[parent].append(item)
    for path, row in section.items():
        ordinal = row['value']
        if ordinal == '0':
            names = {item['name'] for item in by_path[path]}
            if names != {'编号', *MAPPING_COLUMNS}:
                raise BridgeError('Unobserved Modbus mapping header.')
            continue
        if ordinal != str(len(rows) + 1):
            raise BridgeError('Missing or out-of-order Modbus mapping row.')
        fields = {}
        for cell in by_path[path]:
            title, value = cell['name'], cell['value']
            if title in ('映射地址', '触发条件') and value == '...':
                continue
            if not isinstance(value, str) or title in fields or cell['errors'].keys() & {'name', 'value'}:
                raise BridgeError('Unreadable or ambiguous Modbus mapping cell.')
            fields[title] = value
            cells[int(ordinal), title] = cell
        if fields.keys() != {'编号', *MAPPING_COLUMNS} or fields['编号'] != ordinal:
            raise BridgeError('Incomplete Modbus mapping row ' + ordinal + '.')
        result = {key: fields[title] for title, key in MAPPING_COLUMNS.items()}
        code = re.search(r'\(([0-9]{2})\)$', result['function_code'])
        if (code is None or result['mode'] not in POLLING
                or any(not re.fullmatch(r'[0-9]{1,10}', result[key]) for key in NUMERIC_FIELDS)):
            raise BridgeError('Unobserved Modbus mapping value in row ' + ordinal + '.')
        result.update({key: int(result[key]) for key in NUMERIC_FIELDS})
        result.update(row=int(ordinal), function_code=int(code[1]), mode=POLLING[result['mode']])
        rows.append(result)
    if not section or list(section.values())[0]['value'] != '0':
        raise BridgeError('The Modbus mapping header is missing.')
    return rows, cells


class ModbusDialog:
    opening_title = None
    tree_parent = 'ModbusTcp'

    def __init__(self, scope, name, title):
        self.scope = scope
        self.name = name
        self.title = title
        self.session = WindowsSession(scope.hcp.parent, self.name, scope.driver.identity['pid'])
        self.dialog = None
        self.buffer_touched = False
        self.restored_for_dialog = False
        if self.session.main != scope.driver.identity['main']:
            raise BridgeError('Modbus connection belongs to a different AutoShop window.')

    def _state(self):
        state = self.scope.driver.snapshot()
        if (state['identity'] != self.scope.receipt['closed_identity'] or state['state'] != 'opened'
                or state['project_file'] != str(self.scope.hcp) or state['duplicates'] or state['dirty']):
            raise ConflictError('The Modbus edit session changed or has unsaved documents.')
        return state

    def _guard(self):
        a = self.session
        state = self._state()
        if (state['dialogs'] != [dict(hwnd=self.dialog, title=self.title)]
                or a.user.GetWindow(self.dialog, 4) != a.main or a.window_pid(self.dialog) != a.pid):
            raise ConflictError('The owned Modbus dialog changed.')

    @staticmethod
    def _wait(condition, message):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            result = condition()
            if result:
                return result
            sleep(.1)
        raise BridgeError(message)

    def _opened_handle(self):
        a = self.session
        opening_handle = None

        def observed():
            nonlocal opening_handle
            dialogs = self._state()['dialogs']
            if not dialogs:
                return None
            handle, title = dialogs[0]['hwnd'], dialogs[0]['title']
            if (len(dialogs) != 1 or a.user.GetWindow(handle, 4) != a.main
                    or a.window_pid(handle) != a.pid
                    or (opening_handle is not None and handle != opening_handle)):
                raise BridgeError('AutoShop opened an unexpected modal dialog.')
            if title == self.title:
                return handle
            if self.opening_title is not None and title == self.opening_title:
                opening_handle = handle
                return None
            raise BridgeError(f'AutoShop opened an unexpected modal dialog: {title!r}.')

        return self._wait(observed, 'Wait for the exact Modbus dialog title timed out.')

    @contextmanager
    def opened(self):
        a = self.session
        self.scope._session()
        minimized = bool(a.user.IsIconic(a.main))
        a.restore_for_cell_edit()
        self.scope._session()
        if not a.user.IsWindowVisible(a.main):
            raise BridgeError('The target AutoShop window is hidden.')
        self.restored_for_dialog = minimized
        tree = RegistrationObserver._tree(a)
        nodes = a.accessible('tree_inventory', tree)['nodes']
        matches = [row for row in nodes if row['name'] == self.name]
        if (len(matches) != 1 or matches[0]['parent'] < 0 or nodes[matches[0]['parent']]['name'] != self.tree_parent):
            raise BridgeError('Expected one exact Modbus TCP connection in the AutoShop tree.')
        self._open_view(tree, matches[0])
        self.dialog = self._opened_handle()
        self._prepare()
        self._guard()
        yield self
        if self.dialog and not self.buffer_touched:
            self._close_clean()

    def _controls(self, class_name=None):
        a = self.session
        return [handle for handle in a.children(self.dialog)
                if a.window_pid(handle) == a.pid and a.user.IsWindowVisible(handle)
                and (class_name is None or a.class_name(handle) == class_name)]

    def _post(self, handle, message, value=0, point=0):
        a = self.session
        if a.window_pid(handle) != a.pid or not a.user.PostMessageW(handle, message, value, point):
            raise BridgeError('AutoShop rejected a Modbus mapping control message.')

    def _close_clean(self):
        a = self.session
        if (self._state()['dialogs'] != [dict(hwnd=self.dialog, title=self.title)]
                or a.user.GetWindow(self.dialog, 4) != a.main):
            raise ConflictError('Cannot dismiss a different AutoShop modal dialog.')
        self._post(self.dialog, 0x0010)
        self._closed()

    def _closed(self):
        def no_dialog():
            dialogs = self._state()['dialogs']
            if dialogs and dialogs != [dict(hwnd=self.dialog, title=self.title)]:
                raise ConflictError('An unexpected AutoShop dialog appeared.')
            return not dialogs

        self._wait(no_dialog, 'Modbus dialog did not close.')
        self.dialog = None

    def _text(self, handle):
        a = self.session
        if not a.user.IsWindowUnicode(handle):
            raise BridgeError('Unobserved non-Unicode Modbus editor.')
        length = a.window_message(handle, 0xE)
        if not 0 <= length < 256:
            raise BridgeError('Unexpected Modbus editor text length.')
        buffer = ctypes.create_unicode_buffer(length + 1)
        a.window_message(handle, 0xD, len(buffer), ctypes.addressof(buffer))
        return buffer.value

    def _set_text(self, handle, value):
        buffer = ctypes.create_unicode_buffer(str(value))
        self.buffer_touched = True
        if not self.session.window_message(handle, 0xC, 0, ctypes.addressof(buffer)) or self._text(handle) != str(value):
            raise BridgeError('AutoShop did not accept the Modbus control value.')

    def save(self, dispatched):
        self._guard()
        a = self.session
        buttons = [h for h in self._controls('Button') if a.text(h).strip() == '确定' and a.user.IsWindowEnabled(h)]
        if len(buttons) != 1:
            raise BridgeError('Cannot identify the available Modbus confirmation button.')
        self._post(buttons[0], 0x00f5)
        dispatched()
        self._closed()


class ModbusMappingDialog(ModbusDialog):
    opening_title = 'Modbus配置'

    def __init__(self, scope, connection):
        super().__init__(scope, connection.name, f'{connection.ip}:{connection.port} ModbusTcp配置')
        self.grid = None

    def _open_view(self, tree, node):
        if self.session.accessible('open', tree) != 'open_posted':
            raise BridgeError('AutoShop did not open the selected Modbus mapping dialog.')

    def _prepare(self):
        grids = self._controls('VSFlexGrid8N')
        if len(grids) != 1:
            raise BridgeError('Expected one native Modbus mapping grid.')
        self.grid = grids[0]

    def _guard(self):
        super()._guard()
        a = self.session
        if (a.user.GetParent(self.grid) != self.dialog or a.window_pid(self.grid) != a.pid
                or a.class_name(self.grid) != 'VSFlexGrid8N' or not a.user.IsWindowVisible(self.grid)):
            raise ConflictError('The owned Modbus mapping grid changed.')

    def read(self):
        self._guard()
        a = self.session
        try:
            data = read_modal_grid(main=a.main, process_id=a.pid, project=str(self.scope.hcp.parent),
                                   dialog=self.dialog, grid=self.grid, expected_title=self.title)
        except ModalGridError as exc:
            raise BridgeError(str(exc)) from exc
        self._guard()
        return mapping_rows(data['nodes'])

    def _inline_editors(self):
        a = self.session
        return [h for h in self._controls() if a.class_name(h) == 'Edit' or a.class_name(h).startswith('ATL:')]

    def _select_cell(self, ordinal, title, expected, cells):
        a = self.session
        cell = cells.get((ordinal, title))
        if (cell is None or cell['value'] != str(expected) or not cell['rect'] or self._inline_editors()):
            raise ConflictError('The target Modbus cell or existing inline editor differs.')
        x, y, width, height = cell['rect']
        x_offset = width // 4 if title == '映射地址' else width // 2
        point = wintypes.POINT(x + x_offset, y + height // 2)
        a.user.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        if width <= 2 or height <= 2 or not a.user.ScreenToClient(self.grid, ctypes.byref(point)):
            raise BridgeError('The target Modbus cell is not available in the current viewport.')
        rect = wintypes.RECT()
        a.user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        if not a.user.GetClientRect(self.grid, ctypes.byref(rect)) or not (
                0 <= point.x < rect.right and 0 <= point.y < rect.bottom):
            raise BridgeError('The target Modbus cell is outside the current viewport.')
        packed = (point.x & 0xffff) | ((point.y & 0xffff) << 16)
        self._guard()
        if not (cell.get('state') or 0) & 2:
            self._post(self.grid, 0x201, 1, packed)
            self._post(self.grid, 0x202, 0, packed)
            _, selected = self.read()
            actual = selected.get((ordinal, title), {})
            if actual.get('value') != str(expected) or not (actual.get('state') or 0) & 2:
                raise ConflictError('AutoShop did not select the requested Modbus cell.')
        return packed

    def _begin_cell(self, ordinal, title, expected):
        _, cells = self.read()
        packed = self._select_cell(ordinal, title, expected, cells)
        if title in ('触发方式', '触发条件', '功能码', '映射地址'):
            self._post(self.grid, 0x100, 0x71)  # VK_F2 opens the verified cell.
            self._post(self.grid, 0x101, 0x71)
        else:
            self._post(self.grid, 0x203, 1, packed)
            self._post(self.grid, 0x202, 0, packed)
        handles = self._wait(self._inline_editors, 'AutoShop did not open the Modbus cell editor.')
        self._guard()
        if len(handles) != 1 or self._text(handles[0]) != str(expected):
            raise ConflictError('The active Modbus editor holds a different original value.')
        return handles[0]

    def _commit_cell(self, handle):
        self._guard()
        self._post(handle, 0x100, 13)
        self._post(handle, 0x101, 13)
        self._wait(lambda: not self._inline_editors(), 'The Modbus cell value did not commit to the dialog buffer.')
        return self.read()[0]

    def set_cell(self, ordinal, field, expected, value):
        handle = self._begin_cell(ordinal, EDITABLE_CELLS[field], expected)
        self._set_text(handle, value)
        return self._commit_cell(handle)

    def append_row(self, expected):
        return self._row_action(expected, 3, '新增')

    def change_row_order(self, expected, ordinal, action):
        control, title = {'insert': (4, '插入'), 'delete': (33088, '删除'), 'move_up': (6, '上移')}[action]
        return self._row_action(expected, control, title, ordinal)

    def _row_action(self, expected, control, title, ordinal=None):
        observed, cells = self.read()
        if self._inline_editors() or observed != expected:
            raise ConflictError('The Modbus grid changed before a row action.')
        if ordinal is not None:
            self._select_cell(ordinal, '名称', expected[ordinal - 1]['name'], cells)
        a = self.session
        buttons = [handle for handle in self._controls('Button')
                   if a.user.GetParent(handle) == self.dialog and a.user.GetDlgCtrlID(handle) == control
                   and a.text(handle) == title and a.user.IsWindowEnabled(handle)]
        if len(buttons) != 1:
            raise BridgeError(f'Cannot identify the enabled Modbus button {title!r}.')
        self._guard()
        self.buffer_touched = True
        self._post(buttons[0], 0xf5)

        def new_rows():
            rows = self.read()[0]
            return rows if rows != expected else None

        return self._wait(new_rows, f'AutoShop did not apply Modbus row action {title!r}.')

    def set_polling_mode(self, ordinal, expected, value):
        labels = {mode: label for label, mode in POLLING.items()}
        return self._select_choice(ordinal, '触发方式', POLLING_CHOICES, labels[expected], labels[value])

    def set_function_code(self, ordinal, expected, value):
        return self._select_choice(ordinal, '功能码', tuple(FUNCTION_CHOICES.values()),
                                   FUNCTION_CHOICES[expected], FUNCTION_CHOICES[value])

    def _select_choice(self, ordinal, title, choices, expected, target):
        a = self.session
        handle = self._begin_cell(ordinal, title, expected)
        if (not a.class_name(handle).startswith('ATL:') or a.user.GetParent(handle) != self.grid
                or a.user.GetDlgCtrlID(handle) != 667 or a.window_message(handle, 0x146) != len(choices)):
            raise BridgeError(f'Unobserved Modbus selector for {title}.')
        for index, label in enumerate(choices):
            length = a.window_message(handle, 0x149, index)
            if length != len(label):
                raise BridgeError(f'Unexpected Modbus choice length for {title}.')
            text = ctypes.create_unicode_buffer(length + 1)
            if a.window_message(handle, 0x148, index, ctypes.addressof(text)) != length or text.value != label:
                raise BridgeError(f'Unexpected Modbus choices for {title}.')
        if a.window_message(handle, 0x147) != choices.index(expected):
            raise ConflictError(f'The Modbus selector for {title} is on a different original item.')
        self._guard()
        selected = choices.index(target)
        self.buffer_touched = True
        if a.window_message(handle, 0x14e, selected) != selected or self._text(handle) != target:
            raise BridgeError(f'AutoShop did not select the requested value for {title}.')
        return self._commit_cell(handle)

    def save(self, dispatched):
        self._guard()
        if self._inline_editors():
            raise BridgeError('The Modbus mapping cell editor is still open.')
        super().save(dispatched)


class ModbusPropertiesDialog(ModbusDialog):
    """Existing-connection IPv4, port, timeout and enable control."""

    def __init__(self, scope, connection):
        super().__init__(scope, connection.name if connection is not None else 'ModbusTcp', 'ModbusTcp配置')
        self.creating = connection is None
        if self.creating:
            self.tree_parent = '以太网'
        self.bound_controls = None

    def _owned_popups(self):
        a = self.session
        return [h for h in a.top_level_windows() if a.window_pid(h) == a.pid and a.user.IsWindowVisible(h)
                and a.user.GetParent(h) == a.main and ':800:' in a.class_name(h) and not a.text(h)]

    def _context_menu(self, tree, node, name, parent):
        a = self.session
        identity = node['accessibility_id']
        item = a.window_message(tree, 0x112a, identity)
        if not item or a.window_message(tree, 0x112b, item) != identity:
            raise ConflictError('The Modbus connection tree identity changed.')
        a.window_message(tree, 0x1114, 0, item)
        if not a.window_message(tree, 0x110b, 9, item) or a.window_message(tree, 0x110a, 9) != item:
            raise BridgeError('AutoShop did not select the Modbus connection.')
        rows = a.accessible('tree_inventory', tree)['nodes']
        matches = [row for row in rows if row['name'] == name and row['accessibility_id'] == identity]
        if (len(matches) != 1 or matches[0]['parent'] < 0 or rows[matches[0]['parent']]['name'] != parent
                or not matches[0]['state'] & 2 or self._owned_popups()):
            raise ConflictError('The selected Modbus connection or context menu changed.')
        self.scope._session()
        self._post(tree, 0x007b, tree, -1)
        menus = self._wait(self._owned_popups, 'AutoShop did not open the Modbus connection context menu.')
        if len(menus) != 1 or a.window_message(tree, 0x110a, 9) != item or self._state()['dialogs']:
            raise ConflictError('The Modbus connection context menu changed.')
        return menus[0], item

    def _open_view(self, tree, node):
        menu, item = self._context_menu(tree, node, self.name, self.tree_parent)
        if self.creating:
            self._choose_menu(tree, item, menu, 'add')
            return
        # The observed V4.12 connection menu labels Properties as 属性(P).
        self._post(menu, 0x100, ord('P'))

    def _tree_connections(self):
        a = self.session
        state = self.scope._session()
        tree = RegistrationObserver._tree(a)
        if state['dirty'] or state['cell_edits'] or self._owned_popups() or a.window_message(tree, 0x110f):
            raise ConflictError('The Modbus tree requires a clean editor and no active menu or label editor.')
        nodes = a.accessible('tree_inventory', tree)['nodes']
        roots = [row for row in nodes if row['name'] == 'ModbusTcp' and row['parent'] >= 0
                 and nodes[row['parent']]['name'] == '以太网']
        if len(roots) != 1:
            raise BridgeError('Expected one Modbus TCP tree category.')
        return tree, [row for row in nodes if row['parent'] == roots[0]['index']]

    def connection_names(self):
        return [row['name'] for row in self._tree_connections()[1]]

    def _choose_menu(self, tree, item, menu, action, before_dispatch=lambda: None):
        # The observed MFC toolbar exposes no accessible menu item names.
        # Match its complete rendered menu before targeting a relative row.
        connection_menu = '6399ca34547c53492e7ad2947104791ff2a865ffc3eb3ee1690261e30f4a72b4'
        shapes = {'add': ('b7fa482e867922c5ce96cec0c151b6a5a29c0e4bff5aa3185f25cb990251de14', 0, 1),
                  'rename': (connection_menu, 3, 4), 'delete': (connection_menu, 1, 4)}
        signature, index, count = shapes[action]
        a = self.session
        with TemporaryDirectory(prefix='autoshop-modbus-menu-') as directory:
            picture = Path(directory) / 'menu.png'
            capture_png(a, menu, picture)
            if storage.sha256(picture.read_bytes()) != signature:
                raise BridgeError('The Modbus tree menu does not match its observed native rendering.')
        bars = [handle for handle in a.children(menu) if a.window_pid(handle) == a.pid
                and a.user.GetParent(handle) == menu and a.user.IsWindowVisible(handle)
                and a.class_name(handle).startswith('Afx:ToolBar:')]
        if (len(bars) != 1 or self._owned_popups() != [menu] or self._state()['dialogs']
                or a.window_message(tree, 0x110a, 9) != item):
            raise ConflictError('The verified Modbus tree menu changed before dispatch.')
        a.user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        rect = wintypes.RECT()
        if not a.user.GetClientRect(bars[0], ctypes.byref(rect)) or not (50 < rect.right < 420 and 16 < rect.bottom < 220):
            raise BridgeError('The verified Modbus tree menu has unknown toolbar bounds.')
        point = rect.right // 2 | ((rect.bottom * (2 * index + 1) // (2 * count)) << 16)
        before_dispatch()
        if self._owned_popups() != [menu] or a.window_message(tree, 0x110a, 9) != item:
            raise ConflictError('The verified Modbus tree menu changed at dispatch.')
        for message, flags in ((0x200, 0), (0x201, 1), (0x202, 0)):
            self._post(bars[0], message, flags, point)

    def _action_menu(self, name, action, before_dispatch=lambda: None):
        tree, nodes = self._tree_connections()
        match = [row for row in nodes if row['name'] == name]
        if len(match) != 1:
            raise ConflictError('Expected one exact connection name before the Modbus tree action.')
        menu, item = self._context_menu(tree, match[0], name, 'ModbusTcp')
        self._choose_menu(tree, item, menu, action, before_dispatch)
        return tree, item

    def rename_connection(self, before, after):
        a = self.session
        tree, item = self._action_menu(before, 'rename')
        field = self._wait(lambda: a.window_message(tree, 0x110f), 'Modbus rename label did not open.')
        if (a.window_pid(field) != a.pid or a.user.GetParent(field) != tree or a.class_name(field) != 'Edit'
                or self._text(field) != before):
            raise ConflictError('Modbus rename label differs from the selected connection.')
        self._set_text(field, after)
        self.scope._session()
        if (a.window_message(tree, 0x110a, 9) != item or a.window_message(tree, 0x110f) != field
                or self._text(field) != after):
            raise ConflictError('Modbus rename label changed before submission.')
        self._post(field, 0x100, 13)
        self._post(field, 0x101, 13)
        self._wait(lambda: not a.window_message(tree, 0x110f), 'Modbus rename label did not commit.')

    def delete_connection(self, name, before_dispatch):
        self._action_menu(name, 'delete', before_dispatch)
        self._wait(lambda: not self._owned_popups(), 'Modbus delete menu did not close.')

    def save_project(self, before_dispatch):
        self._tree_connections()
        before_dispatch()
        self.scope._session()
        self.session.window_message(self.session.main, 0x111, 32861)

    def _locate_fields(self):
        a = self.session
        by_id = {}
        labels = set()
        for hwnd in self._controls():
            if a.user.GetParent(hwnd) != self.dialog:
                continue
            kind = a.class_name(hwnd)
            if kind == 'Static':
                labels.add(a.text(hwnd).strip())
                continue
            key = a.user.GetDlgCtrlID(hwnd)
            if key in by_id:
                raise BridgeError('Ambiguous Modbus properties control identity.')
            by_id[key] = (hwnd, kind)
        expected = {'ip': (2831, 'SysIPAddress32'), 'port': (2832, 'Edit'), 'timeout_ms': (1056, 'Edit'),
                    'enable_control': (2833, 'Edit'), 'enable_check': (1513, 'Button')}
        if (not {'IP地址：', '端口号：', '超时时间：', 'ms'} <= labels
                or any(key not in by_id or by_id[key][1] != kind for key, kind in expected.values())):
            raise BridgeError('Unobserved Modbus connection properties layout.')
        fields = {name: by_id[key][0] for name, (key, _) in expected.items()}
        if a.text(fields['enable_check']).strip() != '使能控制元件：':
            raise BridgeError('Unobserved Modbus enable checkbox.')
        return fields

    def _prepare(self):
        self.bound_controls = self._locate_fields()

    def _ip(self, container):
        a = self.session
        a.user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        octets = []
        for hwnd in a.children(container):
            rect = wintypes.RECT()
            if (a.window_pid(hwnd) != a.pid or a.class_name(hwnd) != 'Edit' or a.user.GetParent(hwnd) != container
                    or not a.user.IsWindowVisible(hwnd) or not a.user.GetWindowRect(hwnd, ctypes.byref(rect))):
                raise BridgeError('Unexpected native IPv4 address field.')
            octets.append((rect.left, self._text(hwnd)))
        if len(octets) != 4 or len({position for position, _ in octets}) != 4:
            raise BridgeError('The native IPv4 editor does not expose four distinct octets.')
        try:
            return str(IPv4Address('.'.join(value for _, value in sorted(octets))))
        except ValueError as exc:
            raise BridgeError('The native IPv4 editor does not hold a complete address.') from exc

    def read(self):
        self._guard()
        a = self.session
        fields = self._locate_fields()
        if fields != self.bound_controls:
            raise ConflictError('The Modbus properties controls changed during the operation.')
        checked = a.window_message(fields['enable_check'], 0xf0)
        control = self._text(fields['enable_control'])
        raw_port, raw_timeout = (self._text(fields[name]) for name in ('port', 'timeout_ms'))
        if (checked not in (0, 1) or bool(checked) != bool(a.user.IsWindowEnabled(fields['enable_control']))
                or (not checked and control) or not re.fullmatch(r'[0-9]{1,5}', raw_port)
                or not re.fullmatch(r'[0-9]{1,5}', raw_timeout)):
            raise BridgeError('Unexpected values in the Modbus properties dialog.')
        result = dict(ip=self._ip(fields['ip']), port=int(raw_port), timeout_ms=int(raw_timeout),
                      enable_control=control, enable_checked=bool(checked))
        self._guard()
        return result

    def set_property(self, field, value):
        self._guard()
        fields = self._locate_fields()
        if fields != self.bound_controls:
            raise ConflictError('The Modbus properties controls changed before editing.')
        a = self.session
        if field == 'ip':
            self.buffer_touched = True
            a.window_message(fields['ip'], 0x465, 0, int(IPv4Address(value)))  # IPM_SETADDRESS
        elif field == 'enable_control':
            checkbox, edit = fields['enable_check'], fields['enable_control']
            checked = bool(a.window_message(checkbox, 0xf0))
            if value and not checked:
                self.buffer_touched = True
                self._post(checkbox, 0xf5)
                self._wait(lambda: bool(a.window_message(checkbox, 0xf0)), 'Modbus enable checkbox did not turn on.')
            self._set_text(edit, value)
            if not value and checked:
                self._post(checkbox, 0xf5)
                self._wait(lambda: not a.window_message(checkbox, 0xf0), 'Modbus enable checkbox did not turn off.')
        else:
            self._set_text(fields[field], value)
        return self.read()
