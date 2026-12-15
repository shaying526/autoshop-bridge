"""Explicit Windows document lifecycle, with exact identity and readback checks."""

import base64
import ctypes
from ctypes import wintypes
import json
import subprocess
import time
from pathlib import Path

from autoshop_bridge.windows.editor import Win32Editor
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats.native import parse
from autoshop_bridge.formats.st import validate_program_edit
from autoshop_bridge.formats.fb import FBContainer, array_comment_display
from autoshop_bridge.formats.scalar_types import descriptor, STRING_DEFAULT_LENGTH
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.projects.types import array_ui_type_matches
from autoshop_bridge.projects.inventory import scan
from autoshop_bridge.storage import (
    assert_hash,
    create_backup,
    native_file,
    read_json,
    sha256,
    target_lock,
    utc_now,
    writable_target,
    write_json_new,
)

COLUMNS = {
    "row": "序号",
    "category": "类别",
    "name": "名称",
    "data_type": "数据类型",
    "initial_raw": "隐藏初始值",
    "initial_value": "初始值",
    "retention": "掉电保持",
    "comment": "注释",
    "id": "ID",
}
FC_COLUMNS = {key: value for key, value in COLUMNS.items()
              if key not in ("initial_raw", "initial_value", "retention")}


def confirm_string_length(adapter, length, expected_default=128):
    """Confirm only the observed normal STRING length dialog, exactly once.

    This can resume a known in-flight type selection. It does not open a cell,
    select a type, save, retry a command or handle any other modal prompt.
    Supported numeric limits are owned by the IDE, not a guessed whitelist.
    """
    if (type(length) is not int or length <= 0 or type(expected_default) is not int
            or expected_default <= 0):
        raise BridgeError("STRING length requires an explicit positive integer.")
    a=adapter
    for name,args,result in (
            ('GetWindow',[a.types.HWND,ctypes.c_uint],a.types.HWND),
            ('GetDlgCtrlID',[a.types.HWND],ctypes.c_int)):
        function=getattr(a.user,name)
        if hasattr(function,'argtypes'):
            function.argtypes=args;function.restype=result

    def identity():
        if (not a.user.IsWindow(a.main) or a.window_pid(a.main)!=a.pid
                or not a.is_autoshop(a.pid) or not a.title_matches(a.text(a.main))
                or not a.user.IsWindow(a.program_window)
                or a.window_pid(a.program_window)!=a.pid
                or not a.user.IsChild(a.main,a.program_window)
                or not a.program_title_matches(a.text(a.program_window))):
            raise BridgeError("STRING dialog project/program identity changed.")

    def dialogs():
        found=[]
        @a.callback_type
        def visit(hwnd,unused):
            if (a.window_pid(hwnd)==a.pid and a.user.IsWindowVisible(hwnd)
                    and a.class_name(hwnd)=='#32770'):found.append(hwnd)
            return True
        if not a.user.EnumWindows(visit,0):
            raise BridgeError("Cannot enumerate STRING modal windows.")
        return found

    def inspect(dialog):
        identity()
        if (dialogs()!=[dialog] or a.text(dialog)!='定义字符串'
                or a.user.IsWindowEnabled(a.main)):
            raise BridgeError("Only the exact observed STRING length modal is supported.")
        owner=a.user.GetWindow(dialog,4)
        seen=set()
        while owner and owner!=a.main:
            if owner in seen or len(seen)>=16 or a.window_pid(owner)!=a.pid:
                raise BridgeError("STRING dialog owner chain differs.")
            seen.add(owner);owner=a.user.GetWindow(owner,4)
        if owner!=a.main:raise BridgeError("STRING dialog is not owned by the target project window.")
        children=a.children(dialog)
        expected={('Button',1):'确定',('Button',2):'取消',('Static',-1):'长度：',('Edit',3023):None}
        controls={}
        if len(children)!=len(expected):raise BridgeError("STRING dialog control layout differs.")
        for child in children:
            key=(a.class_name(child),a.user.GetDlgCtrlID(child))
            if (key not in expected or key in controls or a.window_pid(child)!=a.pid
                    or a.user.GetParent(child)!=dialog or not a.user.IsWindowVisible(child)
                    or not a.user.IsWindowEnabled(child)
                    or (expected[key] is not None and a.text(child)!=expected[key])):
                raise BridgeError("STRING dialog control identity/text/state differs.")
            controls[key]=child
        return controls

    identity();current=dialogs()
    if len(current)!=1:raise BridgeError("Expected exactly one target STRING length modal.")
    dialog=current[0];controls=inspect(dialog);edit=controls[('Edit',3023)]
    if a.control_text(edit)!=str(expected_default):
        raise BridgeError("STRING dialog length differs from the expected baseline.")
    limit=a.window_message(edit,0x00D5)  # EM_GETLIMITTEXT; actual control constraint.
    desired=str(length)
    if limit<=0 or len(desired)>limit:raise BridgeError("STRING length text exceeds the actual edit control limit.")
    if length!=expected_default:
        payload=ctypes.create_unicode_buffer(desired)
        if not a.window_message(edit,0x000C,0,ctypes.addressof(payload)):
            raise BridgeError("STRING length edit rejected text.")
    if inspect(dialog)!=controls or a.control_text(edit)!=desired:
        raise BridgeError("STRING dialog changed before confirmation.")
    a.post(dialog,0x0111,1)  # Normal IDOK, one dispatch; never repeat after timeout.
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        identity();current=dialogs()
        if any(hwnd!=dialog for hwnd in current):
            raise BridgeError("Unexpected modal appeared after STRING confirmation; do not repeat.")
        if a.user.IsWindow(dialog):
            if (a.window_pid(dialog)!=a.pid or a.class_name(dialog)!='#32770'
                    or a.text(dialog)!='定义字符串'):
                raise BridgeError("STRING confirmation left a changed/unknown modal; do not repeat.")
        # IDOK can enable the frame before DestroyWindow completes. The exact
        # old dialog may retire asynchronously; its child controls and enabled
        # state are no longer a pre-confirmation baseline. No further message
        # is sent. Any other visible modal above still stops immediately.
        if (a.user.IsWindowEnabled(a.main) and not current
                and (not a.user.IsWindow(dialog) or not a.user.IsWindowVisible(dialog))):break
        time.sleep(0.05)
    else:
        raise BridgeError("STRING confirmation timed out; it may have completed, do not repeat.")
    a.validate_main();a.assert_no_cell_edit()
    return dict(status='string_length_confirmed',length=length,dialog=dialog,
                confirmation_dispatched_once=True,rows=a.grid())


def resolve_target(project, program, *, registration_receipt=None, live_observation=None, with_language=False):
    if registration_receipt is not None:
        from autoshop_bridge.projects.registration_evidence import verify_target_receipt
        verified = verify_target_receipt(project, program, registration_receipt, live_observation)
        return Path(verified["project"]), Path(verified["target"])
    inventory = scan(project)
    matches = [
        item
        for item in inventory["files"]
        if item.get("kind") in ("st_program", "function_block", "function")
        and (item.get("name") == program or Path(item["file"]).stem == program)
    ]
    if len(matches) != 1:
        raise BridgeError(
            "Expected one registered ST/FB program: {} (found {}).".format(
                program, len(matches)
            )
        )
    target = native_file(Path(matches[0]["path"]))
    if with_language:
        language = matches[0].get("language")
        if language == "LD" and inventory["registration_source"].get("possibly_stale"):
            raise BridgeError("LD FB declarations require an explicit closed-HCP project registration baseline.")
        return Path(inventory["project"]), target, language
    return Path(inventory["project"]), target


def normalize_rows(raw_rows, columns=None):
    columns = columns or COLUMNS
    result, names, row_numbers = [], set(), set()
    for raw in raw_rows:
        if set(raw) != set(columns.values()):
            raise BridgeError("Unsupported FB variable grid columns.")
        row = {key: raw[value] or "" for key, value in columns.items()}
        if row["row"] == columns["row"]:
            continue
        if not row["row"].isdigit() or row["row"] in row_numbers:
            raise BridgeError("Invalid/duplicate variable row number.")
        row_numbers.add(row["row"])
        if not row["name"]:
            # Spare rows have their sequence number but otherwise no values.
            if any(row[key] for key in columns if key != "row"):
                raise BridgeError("Incomplete spare variable row.")
            continue
        if row["name"].casefold() in names:
            raise BridgeError("Duplicate variable name in editor.")
        names.add(row["name"].casefold())
        result.append(row)
    return result


def assert_native_variables(container, rows):
    if len(rows) != len(container.variables):
        raise BridgeError("FB editor/native variable count differs.")
    for index, (var, row) in enumerate(zip(container.variables, rows)):
        expected = var.as_dict(index)
        if isinstance(container, FBContainer) and var.type_code == 128:
            expected["comment"] = array_comment_display(var.comment)
        for field in ("name", "category", "data_type", "comment"):
            if field=='data_type' and var.type_code==128 and expected[field]!=row[field]:
                try:array=array_descriptor(var.type_text)
                except FormatRejection as exc:
                    if exc.code!='array_type_profile_unobserved':raise
                    array=None
                if array is not None and var.type_text==array.canonical and array_ui_type_matches(array,row[field]):
                    continue
            string_descriptor=descriptor(var.type_text) if var.type_code==2048 else None
            if (field=='data_type' and string_descriptor is not None
                    and string_descriptor.string_length==STRING_DEFAULT_LENGTH
                    and var.type_text==string_descriptor.canonical and row[field]=='STRING'):
                continue  # The observed grid shows the base type, not capacity.
            if (field == "data_type" and var.type_code == 256
                    and isinstance(expected[field], str)
                    and row[field] == expected[field].upper()):
                continue  # Observed IDE spelling; no native bytes are changed.
            if expected[field] is None or expected[field] != row[field]:
                raise BridgeError(
                    "FB editor/native variable {} differs: {}.".format(index + 1, field)
                )
        if hasattr(var, "initial_raw") and var.type_code in (1, 4, 16, 32, 2048, 4096, 8192) and var.initial_raw != row["initial_raw"]:
            raise BridgeError("FB editor/native scalar initial value differs.")


def write_initializer_control(adapter, control, value):
    cls=adapter.class_name(control)
    count = adapter.window_message(control, 0x0146)  # CB_GETCOUNT
    limit=adapter.window_message(control,0x00D5)  # EM_GETLIMITTEXT, read-only evidence.
    adapter.last_initial_editor_profile=dict(class_name=cls,combo_count=count,text_limit=limit)
    atl=isinstance(cls,str) and cls.startswith('ATL:')
    text_editor=cls=='Edit' or (atl and count in (0,-1,0xffffffff,0xffffffffffffffff))
    if text_editor:
        adapter.last_initial_editor_profile['kind']='text'
        payload=ctypes.create_unicode_buffer(value)
        if not adapter.window_message(control,0x000C,0,ctypes.addressof(payload)):
            raise BridgeError('Inline initializer text editor rejected text.')
    elif (atl or cls=='ComboBox') and count==2:
        choices=[]
        for i in range(count):
            length=adapter.window_message(control,0x0149,i)
            if not 0<=length<=32:raise BridgeError('Unexpected BOOL initializer selector item.')
            text=ctypes.create_unicode_buffer(length+1)
            adapter.window_message(control,0x0148,i,ctypes.addressof(text));choices.append(text.value)
        if set(choices)!={'ON','OFF'} or value not in choices:
            raise BridgeError('Unsupported initializer selector choices/value.')
        adapter.last_initial_editor_profile.update(kind='bool_combo',choices=choices)
        adapter.window_message(control,0x014E,choices.index(value))
    else:
        raise BridgeError('Unsupported initializer editor class or selector profile.')

class WindowsSession(Win32Editor):
    def __init__(self, project, program, pid=None):
        super().__init__(project, program, pid, require_open=False)
        self.columns = COLUMNS

    def validate_main(self):
        if (
            self.window_pid(self.main) != self.pid
            or not self.is_autoshop(self.pid)
            or not self.title_matches(self.text(self.main))
        ):
            raise BridgeError("AutoShop project/session changed.")
        if not self.user.IsWindowEnabled(self.main):
            raise BridgeError(
                "AutoShop has a modal dialog; inspect it before continuing."
            )

    def accessible(self, action, target, **options):
        self.validate_main()
        request = dict(
            action=action,
            main=self.main,
            target=target,
            pid=self.pid,
            project=self.project,
            program=self.program,
            **options,
        )
        payload = base64.b64encode(
            json.dumps(request, ensure_ascii=True).encode()
        ).decode()
        helper = Path(__file__).with_name("accessibility.ps1")
        args = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
            "Bypass", "-File", str(helper), "-RequestBase64", payload,
        ]
        self.last_grid_transport = "powershell_source"
        if action == "grid":
            from autoshop_bridge.windows.grid_host import command, PROTOCOL

            grid_request = dict(request, protocol=PROTOCOL)
            grid_payload = base64.b64encode(json.dumps(grid_request, ensure_ascii=True).encode()).decode()
            compiled = command(grid_payload)
            if compiled is not None:
                args = compiled
                self.last_grid_transport = "precompiled_grid"
        try:
            call = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60 if action == "grid_warm_viewport" else 30,
                creationflags=0x08000000,
            )
            if len(call.stdout) > 8 * 1024 * 1024:
                raise ValueError("accessibility response exceeds 8 MiB")
            response = json.loads(call.stdout.decode("utf-8-sig"))
            if not isinstance(response, dict) or response.get("status") not in ("ok", "error"):
                raise ValueError("invalid accessibility response envelope")
            if response["status"] == "ok" and "result" not in response:
                raise ValueError("missing accessibility result")
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise BridgeError(
                "Windows accessibility helper failed: {}".format(exc)
            ) from exc
        if call.returncode or response.get("status") != "ok":
            raise BridgeError(
                "Accessibility: {}".format(response.get("error", "helper failed"))
            )
        result = response["result"]
        if action == "grid":
            from autoshop_bridge.windows.grid_protocol import unpack_grid

            result, self.last_grid_read = unpack_grid(result)
        return result

    def wait_until(self, check, description, seconds=4):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            # MFC briefly replaces the title while creating/closing an MDI.
            # Wait through that transition without issuing another mutation.
            if not self.user.IsWindowEnabled(self.main):
                raise BridgeError(
                    "AutoShop has a modal dialog; inspect it before continuing."
                )
            if self.window_pid(self.main) != self.pid or not self.title_matches(
                self.text(self.main)
            ):
                time.sleep(0.05)
                continue
            if check():
                return
            time.sleep(0.05)
        raise BridgeError("Timed out waiting for {}.".format(description))

    def ensure_open(self, allow_open=False):
        self.validate_main()
        if self.locate_editor(required=False):
            return False
        if not allow_open:
            raise BridgeError("Target program is not open; use --open or editor-open.")
        trees = []
        for h in self.children(self.main):
            if self.class_name(h) != "SysTreeView32":
                continue
            ancestor = self.user.GetParent(h)
            while ancestor and ancestor != self.main:
                if self.text(ancestor) == "工程管理":
                    trees.append(h)
                    break
                ancestor = self.user.GetParent(ancestor)
        if len(trees) != 1:
            raise BridgeError("Expected one project management tree.")
        self.accessible("open", trees[0])
        self.wait_until(
            lambda: self.locate_editor(required=False), "requested program to open"
        )
        return True

    def activate(self):
        self.validate_handles()
        mdi = self.user.GetParent(self.program_window)
        if self.window_message(mdi, 0x0229) == self.program_window:
            return
        self.window_message(mdi, 0x0222, self.program_window)  # WM_MDIACTIVATE
        self.wait_until(
            lambda: self.window_message(mdi, 0x0229) == self.program_window,
            "requested program activation",
        )

    def variable_grid(self):
        self.validate_handles()
        grids = [
            h
            for h in self.children(self.program_window)
            if self.class_name(h) == "VSFlexGrid8N" and self.user.IsWindowVisible(h)
        ]
        if len(grids) != 1:
            raise BridgeError("Expected one visible FB variable table.")
        return grids[0]

    def assert_no_cell_edit(self):
        self.validate_handles()
        edits = [
            h
            for h in self.children(self.program_window)
            if self.class_name(h).startswith("ATL:") and self.user.IsWindowVisible(h)
        ]
        if edits:
            raise BridgeError(
                "A variable cell is being edited; finish/cancel it before continuing."
            )

    def grid(self):
        self.assert_no_cell_edit()
        raw = self.accessible("grid", self.variable_grid())
        columns = getattr(self, "columns", COLUMNS)
        return normalize_rows(raw, columns)

    def dirty(self):
        return self.read().modified or self.text(self.program_window).endswith("*")

    def begin_cell(self, variable, field, expected):
        self.restore_for_cell_edit()
        self.activate()
        self.assert_no_cell_edit()
        grid = self.variable_grid()
        if (getattr(self, "columns", COLUMNS) == FC_COLUMNS
                and self.text(self.main).startswith("AutoShop V4.12.0.3  ")):
            self.reveal_fc_declaration_rows(grid)
        self.select_cell_for_edit(grid, variable, field, expected)
        self.post(grid, 0x100, 113)  # F2, targeted to the verified grid.
        self.post(grid, 0x101, 113)

        def cell_editors():
            return [
                h
                for h in self.children(grid)
                if self.class_name(h).startswith("ATL:")
                and self.user.IsWindowVisible(h)
            ]

        self.wait_until(lambda: len(cell_editors()) == 1, "FB cell editor")
        handle = cell_editors()[0]
        inline = self.control_text(handle)
        if inline != expected and not self._empty_parameterized_type_selector(handle, field, expected, inline):
            raise BridgeError(
                "Inline variable editor baseline differs; inspect before proceeding."
            )
        return grid, handle

    def _empty_parameterized_type_selector(self, handle, field, expected, inline):
        if field != "data_type" or inline != "":
            return False
        if (getattr(self, "kind", None) != "gvt"
                and not self.text(self.main).startswith("AutoShop V4.12.0.3  ")):
            return False
        scalar = descriptor(expected)
        if not (scalar and scalar.string_length is not None) and (
                "[" not in expected or array_descriptor(expected) is None):
            return False
        # The selected grid cell already proved its full displayed type. The
        # native combo lists only bare STRING and ARRAY, so it can open unselected.
        return self.window_message(handle, 0x0147) in (-1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)

    def select_cell_for_edit(self, grid, variable, field, expected):
        """Select and verify the live cell before begin_cell dispatches F2."""
        columns = getattr(self, "columns", COLUMNS)
        selected = self.accessible(
            "select_verified_cell", grid, variable=variable,
            column=columns[field], expected=expected,
        )
        if selected != "selection_verified":
            raise BridgeError("Variable cell selection was not verified.")

    def restore_for_cell_edit(self):
        """A minimized ActiveX grid can select cells but cannot enter F2 edit."""
        self.validate_main()
        if self.user.IsIconic(self.main):
            if not self.user.ShowWindowAsync(self.main, 9):  # SW_RESTORE
                raise BridgeError(
                    "Cannot restore the target AutoShop window for table editing."
                )
            self.wait_until(
                lambda: not self.user.IsIconic(self.main), "AutoShop window restore"
            )
            self.validate_main()

    def reveal_fc_declaration_rows(self, grid):
        """Expand the observed V4.12 FC splitter when only its header is visible."""
        self.validate_handles()
        user, w = self.user, self.types
        user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        user.GetDlgCtrlID.argtypes = [w.HWND]
        user.ScreenToClient.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]

        def bounds(handle):
            rect = w.RECT()
            if not user.GetWindowRect(handle, ctypes.byref(rect)):
                raise BridgeError("Cannot read FC declaration layout.")
            return rect

        def height(handle):
            rect = bounds(handle)
            return rect.bottom - rect.top

        declaration_height = height(grid)
        if declaration_height > 24:
            return
        pane = user.GetParent(grid)
        split = user.GetParent(pane)
        if (self.columns != FC_COLUMNS or grid != self.variable_grid()
                or not self.text(self.main).startswith("AutoShop V4.12.0.3  ")
                or self.class_name(pane) != "#32770" or self.class_name(split) != "AfxMDIFrame90u"
                or not 0 < declaration_height <= 24 or user.GetParent(split) != self.program_window
                or user.GetDlgCtrlID(pane) != 0xE900 or user.GetDlgCtrlID(split) != 0xE900
                or any(self.window_pid(handle) != self.pid for handle in (grid, pane, split))):
            raise BridgeError("Unrecognized collapsed FC declaration splitter.")
        editors = [handle for handle in self.children(split) if user.GetParent(handle) == split
                   and user.GetDlgCtrlID(handle) == 0xE910]
        if (len(editors) != 1 or self.class_name(editors[0]) != "AfxMDIFrame90u"
                or not user.IsChild(editors[0], self.hwnd) or not user.IsWindowVisible(editors[0])):
            raise BridgeError("Unrecognized FC source pane under declaration splitter.")
        panel, source, splitter = bounds(pane), bounds(editors[0]), bounds(split)
        if (not 3 <= source.top - panel.bottom <= 8
                or source.left > panel.left or source.right < panel.right
                or splitter.bottom - source.top < 180):
            raise BridgeError("FC declaration splitter geometry differs from the observed layout.")
        start = w.POINT((panel.left + panel.right) // 2, (panel.bottom + source.top) // 2)
        end = w.POINT(start.x, start.y + (splitter.bottom - start.y) // 3)
        for point in (start, end):
            if not user.ScreenToClient(split, ctypes.byref(point)) or not (
                    0 <= point.x <= 32767 and 0 <= point.y <= 32767):
                raise BridgeError("FC declaration splitter coordinates are outside the supported range.")
        self.validate_handles()
        self.assert_no_cell_edit()
        if self.variable_grid() != grid or height(grid) != declaration_height:
            raise BridgeError("FC declaration layout changed before expansion.")

        def dispatch(message, key, point):
            if not user.PostMessageW(split, message, key, (point.y << 16) | point.x):
                raise BridgeError("FC declaration splitter message failed.")

        dispatch(0x201, 1, start)
        try:
            dispatch(0x200, 1, end)
        finally:
            dispatch(0x202, 0, end)
        self.wait_until(lambda: height(grid) > declaration_height + 60, "FC declaration pane expansion")
        self.validate_handles()

    def control_text(self, handle):
        length = self.window_message(handle, 0x000E)
        if length > 1024 * 1024:
            raise BridgeError("Unexpected inline editor length.")
        value = ctypes.create_unicode_buffer(length + 1)
        copied = self.window_message(
            handle, 0x000D, length + 1, ctypes.addressof(value)
        )
        if copied != length:
            raise BridgeError("Inline editor text changed during read.")
        return value.value

    def post(self, hwnd, message, value):
        if not self.user.PostMessageW(hwnd, message, value, 0):
            raise BridgeError("Targeted UI message failed.")

    def selector_choices(self, variable, field, expected):
        """Inspect a known combo without committing a definition change."""
        grid, control = self.begin_cell(variable, field, expected)
        try:
            count = self.window_message(control, 0x0146)
            if not 1 <= count <= 4096:
                raise BridgeError("Unsupported selector item count.")
            choices = []
            for i in range(count):
                length = self.window_message(control, 0x0149, i)
                if not 0 <= length <= 512:
                    raise BridgeError("Unsupported selector item length.")
                value = ctypes.create_unicode_buffer(length + 1)
                self.window_message(control, 0x0148, i, ctypes.addressof(value))
                choices.append(value.value)
            return choices
        finally:
            self.post(control, 0x100, 27)
            self.post(control, 0x101, 27)
            self.wait_until(
                lambda: not self.user.IsWindowVisible(control), "selector cancel"
            )

    def set_cell(self, variable, field, expected, value):
        self.write_cell(variable, field, expected, value)
        return self.grid()

    def commit_multiline_comment(self, grid, control, variable, value):
        self.accessible("select_cell", grid, variable=variable,
                        column=getattr(self, "columns", COLUMNS)["name"], expected=variable)

    def write_cell(self, variable, field, expected, value):
        """Commit one verified cell; the caller must verify the full batch table.

        Only existing-field set batches defer the whole-table read. Structural
        edits retain set_cell and its immediate full-table verification.
        """
        grid, control = self.begin_cell(variable, field, expected)
        scalar=descriptor(value) if field=='data_type' else None
        array=array_descriptor(value) if field=='data_type' and value!='ARRAY' else None
        string_type=scalar is not None and scalar.string_length is not None
        selected_value='ARRAY' if array is not None else 'STRING' if string_type else value
        retention = field == "retention" and getattr(self, "kind", None) == "gvt"
        if field in ("data_type", "category") or retention:
            count = self.window_message(control, 0x0146)  # CB_GETCOUNT
            if retention and count != 2:
                raise BridgeError("Unsupported GVT retention selector item count.")
            if not 1 <= count <= 4096:
                raise BridgeError("Unsupported data-type selector.")
            choices = []
            for i in range(count):
                length = self.window_message(control, 0x0149, i)
                if not 0 <= length <= 512:
                    raise BridgeError("Unexpected data-type selector item.")
                text = ctypes.create_unicode_buffer(length + 1)
                self.window_message(control, 0x0148, i, ctypes.addressof(text))
                choices.append(text.value)
            if field == "category" and choices != ["VAR", "IN", "OUT", "INOUT"]:
                raise BridgeError("Unsupported FB category selector choices.")
            if retention and set(choices) != {"不保持", "保持"}:
                raise BridgeError("Unsupported GVT retention selector choices.")
            if choices.count(selected_value) != 1:
                raise BridgeError("Requested GVT retention value is unavailable." if retention else
                                  "Requested data type is unavailable or ambiguous.")
            self.window_message(control, 0x014E, choices.index(selected_value))
        elif field == "initial_value":
            write_initializer_control(self, control, value)
        else:
            payload = ctypes.create_unicode_buffer(value)
            if not self.window_message(control, 0x000C, 0, ctypes.addressof(payload)):
                raise BridgeError("Inline editor rejected text.")
        if self.control_text(control) != selected_value:
            raise BridgeError("Inline editor text readback differs.")
        columns = getattr(self, "columns", COLUMNS)
        # STRU may treat Enter as CRLF even for a one-line comment.
        multiline_comment = field == "comment" and (
            columns == FC_COLUMNS or getattr(self, "kind", None) == "stru"
        )
        if field == "comment" and getattr(self, "kind", None) == "gvt":
            style = self.user.GetWindowLongW
            style.argtypes = [wintypes.HWND, ctypes.c_int]
            style.restype = ctypes.c_long
            multiline_comment = bool(style(control, -16) & 0x0004)  # GWL_STYLE, ES_MULTILINE
        if multiline_comment:
            # Enter inserts a line break in these controls. Commit with focus loss
            # on a verified cell in the same declaration row.
            self.commit_multiline_comment(grid, control, variable, value)
        else:
            self.post(control, 0x100, 13)
            self.post(control, 0x101, 13)
        if string_type or array is not None:
            deadline=time.monotonic()+4
            while time.monotonic()<deadline:
                if (self.window_pid(self.main)!=self.pid or not self.is_autoshop(self.pid)
                        or not self.title_matches(self.text(self.main))):
                    raise BridgeError(('ARRAY' if array is not None else 'STRING')+' selection project identity changed; do not repeat.')
                if not self.user.IsWindowEnabled(self.main):
                    # MFC disables the frame before publishing its modal.
                    # Observe within this same deadline; do not resubmit the
                    # type or mistake that brief zero-dialog state for failure.
                    dialogs=[]
                    @self.callback_type
                    def visit(hwnd,unused):
                        if (self.window_pid(hwnd)==self.pid and self.user.IsWindowVisible(hwnd)
                                and self.class_name(hwnd)=='#32770'):dialogs.append(hwnd)
                        return True
                    if not self.user.EnumWindows(visit,0):
                        raise BridgeError('Cannot enumerate '+('ARRAY' if array is not None else 'STRING')+' selection modal; do not repeat.')
                    if dialogs:
                        if array is not None:
                            from autoshop_bridge.windows.array_dialog import confirm_array_definition
                            element=descriptor(array.element_type)
                            if element is not None and element.code==2048:
                                self.last_array_definition=confirm_array_definition(self,'STRING',list(array.dimensions),
                                                                                  string_length=element.string_length)
                            else:
                                previous = array_descriptor(expected) if "[" in expected else None
                                definition_options = {}
                                if previous is not None:
                                    axes = list(previous.dimensions)
                                    if len(axes) == 1:
                                        axes.append(1)
                                    definition_options["expected_state"] = dict(
                                        element_type=previous.element_type,
                                        dimensions=axes, two_dimensional=len(previous.dimensions) == 2)
                                self.last_array_definition=confirm_array_definition(
                                    self, array.element_type, list(array.dimensions), **definition_options)
                            return
                        previous = descriptor(expected)
                        initial_length = (previous.string_length if previous and previous.string_length is not None
                                          else STRING_DEFAULT_LENGTH)
                        result=confirm_string_length(self,scalar.string_length,initial_length)
                        self.last_string_length_confirmation=dict(
                            variable=variable,requested_type=value,native_type=scalar.canonical,
                            length=result['length'],dialog=result['dialog'],confirmation_dispatched_once=True)
                        return
                time.sleep(0.05)
            raise BridgeError(('ARRAY selection did not expose the observed definition dialog' if array is not None else
                               'STRING selection did not expose the observed length dialog')+'; inspect the partial buffer, do not repeat.')
        self.wait_until(
            lambda: not self.user.IsWindowVisible(control), "variable edit commit"
        )

    def save(self, *, before_dispatch=None, after_dispatch=None):
        self.assert_no_cell_edit()
        self.activate()
        if before_dispatch is not None:
            before_dispatch()
            self.assert_no_cell_edit()
            mdi = self.user.GetParent(self.program_window)
            if self.window_message(mdi, 0x0229) != self.program_window:
                raise BridgeError("Active AutoShop document changed before save.")
        # Standard MFC ID_FILE_SAVE; exact active MDI verified above.
        self.post(self.main, 0x0111, 0xE103)
        if after_dispatch is not None:
            after_dispatch()
        self.wait_until(lambda: not self.dirty(), "document save", seconds=8)

    def close(self):
        self.assert_no_cell_edit()
        if self.dirty():
            raise BridgeError("Refusing to close a document with unsaved changes.")
        self.activate()
        self.validate_handles()
        self.assert_no_cell_edit()
        if self.dirty():
            raise BridgeError("Refusing to close a document with unsaved changes.")
        handle = self.program_window
        mdi = self.user.GetParent(handle)
        if self.window_message(mdi, 0x0229) != handle:
            raise BridgeError("Active AutoShop document changed before close.")
        self.post(handle, 0x0010, 0)  # WM_CLOSE, only the clean requested MDI.
        self.wait_until(lambda: not self.user.IsWindow(handle), "document close")
        self.program_window = self.hwnd = 0


def snapshot(adapter, target):
    state = adapter.read()
    data = target.read_bytes()
    result = {
        "schema": 1,
        "project": adapter.project,
        "program": adapter.program,
        "target": str(target),
        "pid": adapter.pid,
        "source": state.source.decode("utf-8"),
        "source_sha256": sha256(state.source),
        "native_sha256": sha256(data),
        "modified": adapter.dirty(),
        "variables": None,
        "observed_at": utc_now(),
    }
    if target.suffix.lower() in (".fb", ".fc"):
        result["variables"] = adapter.grid()
    return result


def draft_snapshot(scope, adapter, target, *, disk_sha256=None):
    identity = scope.draft_identity(adapter, target)
    relative = target.relative_to(scope.hcp.parent).as_posix()
    digest = disk_sha256 if disk_sha256 is not None else scope.receipt["native_hashes"][relative]
    native = parse(assert_hash(target, digest), target.suffix.lower()[1:])
    value = snapshot(adapter, target)
    ending = adapter.read()
    if (value["native_sha256"] != digest or ending.source.decode("utf-8") != value["source"]
            or adapter.dirty() != value["modified"] or scope.draft_identity(adapter, target) != identity):
        raise BridgeError("Draft editor buffer or native baseline changed during capture.")
    assert_hash(target, digest)
    value.update(draft_identity=identity, saved_source_sha256=sha256(native.source))
    return value


class LadderDeclarationSession(WindowsSession):
    """Use the variable grid of a registered LD FB while keeping its canvas separate."""

    def locate_editor(self, required=True):
        from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow

        matches = []
        for child in self.children(self.main):
            if (self.program_title_matches(self.text(child))
                    and self.class_name(self.user.GetParent(child)) == "MDIClient"):
                canvases = LadderWindow.diagram_canvases(self, child)
                if len(canvases) == 1:
                    matches.append((child, canvases[0]))
        if len(matches) > 1 or (required and not matches):
            raise BridgeError("Expected one exact LD FB declaration document.")
        if matches:
            self.program_window, self.hwnd = matches[0]
        return bool(matches)

    def validate_handles(self):
        self.validate_main()
        if (not self.text(self.main).startswith("AutoShop V4.12.0.3  ")
                or self.window_pid(self.hwnd) != self.pid
                or not self.program_title_matches(self.text(self.program_window))
                or self.class_name(self.hwnd) != "AfxFrameOrView90u"
                or not self.user.IsChild(self.program_window, self.hwnd)):
            raise BridgeError("LD FB project, version, document or canvas changed.")

    def dirty(self):
        self.validate_handles()
        return self.text(self.program_window).endswith("*")


def connect(project, program, pid=None, open_if_missing=False, *,
            registration_receipt=None, live_observer=None, live_caption=None,
            allow_ladder_declarations=False):
    if live_caption is not None and (registration_receipt is not None or live_caption.casefold() != program.casefold()):
        raise BridgeError('Live program caption differs from the resolved registered object.')
    if registration_receipt is None:
        cls = WindowsSession
        if allow_ladder_declarations:
            directory, target, language = resolve_target(project, program, with_language=True)
            if target.suffix.lower() == ".fb" and language == "LD":
                cls = LadderDeclarationSession
        else:
            directory, target = resolve_target(project, program)
        adapter = cls(directory, live_caption or program, pid)
    else:
        from autoshop_bridge.projects.registration_evidence import receipt_identity
        from autoshop_bridge.windows.registration_observer import RegistrationObserver
        binding = receipt_identity(project, program, registration_receipt, pid)
        directory, target = Path(binding["project"]), Path(binding["target"])
        adapter = WindowsSession(directory, program, binding["pid"])
        live_observer = live_observer or RegistrationObserver(registration_receipt)
        live_observer.navigation_guard(adapter)
    adapter.columns = FC_COLUMNS if target.suffix.lower() == ".fc" else COLUMNS
    opened = adapter.ensure_open(open_if_missing)
    if registration_receipt is not None:
        adapter.registration_evidence = live_observer.verify(adapter)
        adapter.registration_observer = live_observer
    return adapter, target, opened


def open_program(project, program, pid=None):
    adapter, target, opened = connect(project, program, pid, True)
    adapter.activate()
    return dict(
        status="editor_opened" if opened else "editor_activated",
        project=adapter.project,
        program=program,
        pid=adapter.pid,
        target=str(target),
    )


def read_program(project, program, pid=None, open_if_missing=False, output=None,
                 registration_receipt=None):
    if registration_receipt is None:
        from autoshop_bridge.projects import registration_baseline
        provider = registration_baseline.current()
        live_caption = None
        if provider is not None:
            from autoshop_bridge.projects.inventory import registration
            rows = [row for row in registration(provider.raw).findall('file')
                    if (row.findtext('FileType'), row.findtext('ProgType')) == ('80', '1')
                    and program in (row.findtext('Caption'), row.findtext('Alias'))]
            if len(rows) == 1:
                stored = rows[0].findtext('Caption')
                alias = rows[0].findtext('Alias') or ''
                if stored != alias and alias.casefold() == stored.casefold():
                    aliases = [item['live_caption'] for item in provider.observe()['caption_aliases']
                               if item['registered_caption'] == stored]
                    if aliases != [alias]:
                        raise BridgeError('Renamed program alias differs from the proven live tree.')
                    program, live_caption = stored, alias
        adapter, target, opened = connect(project, program, pid, open_if_missing, live_caption=live_caption)
    else:
        adapter, target, opened = connect(project, program, pid, open_if_missing,
                                          registration_receipt=registration_receipt)
    value = snapshot(adapter, target)
    value.update(status="editor_read", opened=opened)
    if registration_receipt is not None:
        value["registration_evidence"] = adapter.registration_evidence
    if output is not None:
        write_json_new(output, value)
        result = {
            "status": "editor_read",
            "output": str(output.resolve()),
            "program": program,
            "modified": value["modified"],
            "variable_count": len(value["variables"] or []),
            "opened": opened,
        }
        if registration_receipt is not None:
            result["registration_evidence"] = value["registration_evidence"]
        return result
    return value


def assert_clean_native(adapter, target, raw, observed=None):
    state = adapter.read()
    container = parse(raw, target.suffix.lower()[1:])
    adapter.assert_no_cell_edit()
    if adapter.dirty() or state.source != container.source:
        raise BridgeError(
            "Document is dirty or cached editor source differs from native file."
        )
    if observed is not None:
        # The caller just captured this complete snapshot. Recheck cheap live
        # state after its grid read; never accept a stale/different target or an
        # edit made while that read was in progress.
        if (
            observed["target"] != str(target)
            or observed["native_sha256"] != sha256(raw)
            or observed["source"].encode("utf-8") != state.source
            or observed["modified"]
        ):
            raise BridgeError("Document baseline changed while taking snapshot.")
        assert_hash(target, observed["native_sha256"])
    if target.suffix.lower() in (".fb", ".fc"):
        rows = observed["variables"] if observed is not None else adapter.grid()
        assert_native_variables(container, rows)
    return container


def close_program(project, program, pid=None):
    adapter, target, _ = connect(project, program, pid)
    raw = target.read_bytes()
    assert_clean_native(adapter, target, raw)
    adapter.close()
    assert_hash(target, sha256(raw))
    return dict(
        status="editor_closed",
        project=adapter.project,
        program=program,
        pid=adapter.pid,
    )


def verify_saved(adapter, target, expected):
    if adapter.dirty() or adapter.read().source.decode("utf-8") != expected["source"]:
        raise BridgeError(
            "Save did not preserve the expected editor source/clean state."
        )
    raw = target.read_bytes()
    container = parse(raw, target.suffix.lower()[1:])
    if container.source.decode("utf-8") != expected["source"]:
        raise BridgeError("Saved native body differs from expected editor body.")
    if expected["variables"] is not None:
        rows = adapter.grid()
        if rows != expected["variables"]:
            raise BridgeError("Variable grid changed during save.")
        assert_native_variables(container, rows)
    return sha256(raw)


def load_editor_snapshot(snapshot_file):
    return validate_editor_snapshot(read_json(snapshot_file))


def validate_editor_snapshot(expected):
    if (
        not isinstance(expected, dict) or expected.get("schema") != 1
        or not all(
            isinstance(expected.get(k), str)
            for k in ("project", "program", "target", "source", "native_sha256")
        )
        or not isinstance(expected.get("modified"), bool)
        or "variables" not in expected
        or not (
            expected["variables"] is None or isinstance(expected["variables"], list)
        )
    ):
        raise BridgeError("Unsupported editor snapshot.")
    return expected


def save_snapshot(snapshot_file, pid=None, close_after=False, backup_root=None):
    return save_captured_snapshot(load_editor_snapshot(snapshot_file), pid, close_after, backup_root)


def assert_editor_snapshot(expected, current, message, *, draft=False):
    fields = ("project", "program", "target", "source", "variables", "native_sha256", "modified")
    if draft:
        fields += ("draft_identity", "source_sha256", "saved_source_sha256")
    for key in fields:
        if current[key] != expected.get(key):
            raise BridgeError(message.format(key))


def validate_draft_save(target, raw, expected):
    validate_program_edit(expected["source"].encode("utf-8"))
    original = parse(raw, target.suffix.lower()[1:])
    if expected["variables"] is not None:
        assert_native_variables(original, expected["variables"])
    return original


def verify_saved_draft(adapter, target, expected, original):
    digest = verify_saved(adapter, target, expected)
    if expected["variables"] is not None:
        after = parse(assert_hash(target, digest), target.suffix.lower()[1:])
        if ([original.raw[var.offset:var.end] for var in original.variables]
                != [after.raw[var.offset:var.end] for var in after.variables]):
            raise BridgeError("Saved native declaration records differ from the draft baseline.")
    return digest


def save_captured_snapshot(expected, pid=None, close_after=False, backup_root=None, *, draft_scope=None):
    if draft_scope is None and "draft_identity" in expected:
        raise BridgeError("Saving a scoped draft requires --project-registration-baseline.")
    adapter, target, _ = connect(
        Path(expected["project"]),
        expected["program"],
        pid if pid is not None else expected.get("pid"),
    )
    writable_target(target)
    def captured():
        return snapshot(adapter, target) if draft_scope is None else draft_snapshot(draft_scope, adapter, target)

    def check_snapshot(message):
        assert_editor_snapshot(expected, captured(), message, draft=draft_scope is not None)

    check_snapshot("Editor snapshot baseline changed: {}.")
    with target_lock(target):
        raw = assert_hash(target, expected["native_sha256"])
        if draft_scope is not None:
            original = validate_draft_save(target, raw, expected)
        saved = create_backup(target, raw, backup_root, "editor_save")
        write_json_new(saved / "editor_expected.json", expected)
        # Recheck the buffer and disk after durable backup, before saving.
        phase = "pre_dispatch"
        try:
            check_snapshot("Editor changed during save backup: {}.")
            assert_hash(target, expected["native_sha256"])
            if draft_scope is None:
                adapter.save()
            else:
                def recheck_draft():
                    draft_scope.get_registration(draft_scope.hcp)
                    check_snapshot("Editor changed before dispatching save: {}.")
                phase = "dispatch_or_save_confirmation"
                adapter.save(before_dispatch=recheck_draft)
            phase = "saved_readback"
            result_hash = (verify_saved(adapter, target, expected) if draft_scope is None
                           else verify_saved_draft(adapter, target, expected, original))
            if close_after:
                phase = "close_saved_tab"
                if draft_scope is not None:
                    draft_scope.draft_identity(adapter, target)
                adapter.close()
            result = dict(
                status="editor_saved_closed" if close_after else "editor_saved",
                backup=str(saved),
                target=str(target),
                sha256=result_hash,
                autoshop_compile_verified=False,
            )
            if draft_scope is not None:
                result.update(source_sha256=expected["source_sha256"], previous_native_sha256=expected["native_sha256"],
                              draft_identity=expected["draft_identity"])
            write_json_new(saved / "editor_save_result.json", result)
            return result
        except (BridgeError, OSError) as exc:
            if draft_scope is not None:
                try:
                    seen = sha256(native_file(target).read_bytes())
                except (BridgeError, OSError):
                    seen = None
                return dict(status="partial", phase=phase, error=str(exc), backup=str(saved),
                            target=str(target), observed_native_sha256=seen,
                            previous_native_sha256=expected["native_sha256"])
            raise BridgeError(
                "{} Save may have changed disk; inspect AutoShop. Backup: {}".format(
                    exc, saved
                )
            ) from exc
