"""Shared controls for the observed AutoShop 4.11.0.5 ladder editor."""

import time

from autoshop_bridge.errors import BridgeError


VERSION = "4.11.0.5"


def require(condition, message):
    if not condition:
        raise BridgeError("LD editor: " + message)


class CopyResultWaiter:
    """Wait for one copy dispatch's result; never redispatch the copy."""
    def __init__(self, window, clipboard, *, timeout=2, clock=time.monotonic, sleep=time.sleep):
        self.window, self.clipboard = window, clipboard
        self.timeout, self.clock, self.sleep = timeout, clock, sleep

    def __getattr__(self, name):
        return getattr(self.window, name)

    def copy(self):
        sequence = self.clipboard.sequence()
        self.window.copy()
        deadline = self.clock() + self.timeout
        while self.clipboard.sequence() == sequence:
            self.window.validate()
            require(self.clock() < deadline, "Single copy dispatch did not update clipboard before timeout; no redispatch")
            self.sleep(.02)


def read_graph(window, *, standalone_62=False, whole=True):
    from tools.diagnostics.inspect_autoshop_ladder_editor import WinClipboard, copy_payload
    from tools.diagnostics.ladder_clipboard import FORMAT, decode

    clipboard = WinClipboard()
    try:
        copied = copy_payload(CopyResultWaiter(window, clipboard), clipboard, preserve_supported_clipboard=True)
        payloads = [item["data"] for item in copied["records"]
                    if item.get("name") == FORMAT and "data" in item]
        require(len(payloads) == 1, "Expected one LD clipboard payload")
        restoration = copied["clipboard_restoration"]
        require(restoration.get("verified_after_reopen") is True, "Clipboard restoration not verified")
        return decode(payloads[0], whole_requested=whole, standalone_62=standalone_62), restoration
    finally:
        clipboard.close()


class LadderControls:
    allow_materialized_embedded = False
    version = VERSION

    def __init__(self, project, program, pid):
        self.project, self.program, self.pid = project, program, pid
        self.known_dirty_buffer = False
        self.mutation_guard = None

    def _guard_mutation(self):
        require(callable(self.mutation_guard), "Registration/native mutation guard missing")
        self.mutation_guard()

    def _window(self):
        from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow
        window = LadderWindow(self.project, self.program, pid=self.pid, activate=False, whole=True)
        require(window.text(window.main).startswith("AutoShop V" + self.version + "  "), "Exact AutoShop version required")
        require(self.allow_materialized_embedded or not window.embedded_source_controls(),
                "Materialized embedded ST blocks whole copy/edit")
        require(not self._dialogs(window), "Unexpected owned dialog; inspect before any canvas command")
        return window

    @staticmethod
    def _dialogs(window):
        found = []
        @window.callback_type
        def callback(handle, unused):
            if (window.window_pid(handle) == window.pid and window.class_name(handle) == "#32770"
                    and window.user.IsWindowVisible(handle) and window.user.GetParent(handle) == window.main):
                found.append(dict(hwnd=handle, title=window.text(handle), children=[
                    dict(hwnd=child, cls=window.class_name(child), title=window.text(child))
                    for child in window.children(handle) if window.user.IsWindowVisible(child)]))
            return True
        require(window.user.EnumWindows(callback, 0), "Dialog enumeration failed")
        return found

    @staticmethod
    def _wait(check, label):
        deadline = time.monotonic() + 4
        previous = None
        while time.monotonic() < deadline:
            value = check()
            if value is not None and value == previous:
                return value
            previous = value
            time.sleep(.05)
        raise BridgeError("LD editor timed out waiting for " + label + "; no retry")

    @staticmethod
    def _key(window, target, key):
        require(window.window_pid(target) == window.pid, "Key target PID changed")
        for message in (0x100, 0x101):
            require(window.user.PostMessageW(target, message, key, 0), "Targeted key post failed")

    @staticmethod
    def _text(window, handle):
        import ctypes
        require(window.window_pid(handle) == window.pid and window.class_name(handle) == "Edit", "Expected same-PID standard Edit")
        length = window.window_message(handle, 0xE)
        require(0 <= length <= 65536, "Edit text exceeds limit")
        text = ctypes.create_unicode_buffer(length + 1)
        window.window_message(handle, 0xD, len(text), ctypes.addressof(text))
        return text.value

    @classmethod
    def _set(cls, window, handle, value):
        import ctypes
        require(window.user.IsWindowUnicode(handle), "Standard Edit must be Unicode")
        text = ctypes.create_unicode_buffer(value)
        require(window.window_message(handle, 0xC, 0, ctypes.addressof(text)), "Edit set failed")
        require(cls._text(window, handle) == value, "Edit readback differs")

    @classmethod
    def _ready_goto(cls, dialogs):
        if len(dialogs) != 1 or dialogs[0]["title"] != "查找/替换/定位":
            return None
        children = dialogs[0]["children"]
        edits = [c for c in children if c["cls"] == "Edit"]
        go = [c for c in children if c["cls"] == "Button" and c["title"] == "转至"]
        cancel = [c for c in children if c["cls"] == "Button" and c["title"] == "取消"]
        return (dialogs[0], edits[0], go[0], cancel[0]) if len(edits) == len(go) == len(cancel) == 1 else None

    def _position(self, row, column):
        window = self._window()
        require(not self._dialogs(window), "Unexpected existing dialog")
        window.window_message(window.hwnd, 0x21, window.main, (0x201 << 16) | 1)
        require(window.user.PostMessageW(window.main, 0x111, 32866, 0), "Goto command post failed")
        dialog, edit, go, cancel = self._wait(lambda: self._ready_goto(self._dialogs(window)), "fully captioned goto controls")
        require(window.user.IsWindowEnabled(window.main), "Expected modeless goto")
        self._set(window, edit["hwnd"], str(row + 1))
        window.window_message(go["hwnd"], 0xF5)
        window.window_message(cancel["hwnd"], 0xF5)
        self._wait(lambda: True if not self._dialogs(window) else None, "goto closed")
        window = self._window()
        window.window_message(window.hwnd, 0x21, window.main, (0x201 << 16) | 1)
        for key in [36] + [39] * column:
            self._key(window, window.hwnd, key)
            time.sleep(.03)
        return window

    def _inline(self, window, expected, replacement=None, *, confirm_dialog=False):
        window.validate()
        require(not self._dialogs(window), "Unexpected dialog before inline cell probe")
        self._key(window, window.hwnd, 13)
        def ready():
            dialogs = self._dialogs(window)
            if len(dialogs) != 1 or dialogs[0]["title"] != "":
                return None
            edits = [c for c in dialogs[0]["children"] if c["cls"] == "Edit"]
            return (dialogs[0], edits[0]) if len(edits) == 1 else None
        dialog, edit = self._wait(ready, "unnamed single Edit")
        require(window.user.IsWindowEnabled(window.main), "Expected modeless inline editor")
        require(self._text(window, edit["hwnd"]) == expected, "Selected cell old text differs; editor left for inspection")
        if replacement is None:
            self._key(window, edit["hwnd"], 27)
        else:
            self._set(window, edit["hwnd"], replacement)
            self._guard_mutation()
            fresh = ready()
            require(fresh is not None and fresh[0]["hwnd"] == dialog["hwnd"]
                    and fresh[1]["hwnd"] == edit["hwnd"] and window.user.IsWindowEnabled(window.main)
                    and self._text(window, edit["hwnd"]) == replacement,
                    "Inline dialog changed before commit")
            if confirm_dialog:
                buttons = [c for c in fresh[0]["children"]
                           if (c.get("id"), c["cls"], c["title"]) == (1, "Button", "确定")]
                require(len(buttons) == 1 and window.user.IsWindowEnabled(buttons[0]["hwnd"]),
                        "Inline confirmation button is unavailable.")
                require(window.user.PostMessageW(fresh[0]["hwnd"], 0x111, 1, buttons[0]["hwnd"]),
                        "Inline confirmation post failed.")
            else:
                self._key(window, edit["hwnd"], 13)
        self._wait(lambda: True if not self._dialogs(window) else None, "inline editor closed")

    def save(self, *, on_dispatch=None):
        window = self._window()
        require(window.before_title.rstrip().endswith("*"), "Expected modified target before save")
        require(not self._dialogs(window), "Unexpected dialog before save")
        window.validate()
        window.window_message(window.hwnd, 0x21, window.main, (0x201 << 16) | 1)
        self._guard_mutation()
        require(window.user.PostMessageW(window.main, 0x111, 57603, 0), "Save command post failed")
        if on_dispatch is not None:
            on_dispatch()
        self._wait(lambda: True if window.text(window.program_window) == self.program else None, "saved document title")
        self.known_dirty_buffer = False


class NetworkDialogs:
    """Shared verified controls for the network comment dialog."""
    @staticmethod
    def _dialogs(window):
        from ctypes import c_int, wintypes
        window.user.GetDlgCtrlID.argtypes = [wintypes.HWND]
        window.user.GetDlgCtrlID.restype = c_int
        dialogs = LadderControls._dialogs(window)
        for dialog in dialogs:
            for child in dialog["children"]:
                child["id"] = window.user.GetDlgCtrlID(child["hwnd"])
        return dialogs

    @staticmethod
    def _controls(dialogs, adding):
        if not dialogs:
            return None
        require(len(dialogs) == 1, "Unexpected modal dialog count; no retry")
        dialog = dialogs[0]
        expected_edits = {1123, 1364} if adding else {1123}
        edits = [c for c in dialog["children"] if c["cls"] == "Edit"]
        require(len(edits) == len(expected_edits) and {c["id"] for c in edits} == expected_edits,
                 "Unknown network dialog Edit layout; left for inspection")
        buttons = {}
        for identity in (1, 2):
            found = [c for c in dialog["children"] if c["cls"] == "Button" and c["id"] == identity]
            require(len(found) == 1, "Unknown network dialog buttons; left for inspection")
            buttons[identity] = found[0]
        return dialog, {c["id"]: c for c in edits}, buttons

    def _open(self, window, command, *, adding):
        window.validate()
        require(not self._dialogs(window), "Unexpected dialog before network command")
        require(window.user.PostMessageW(window.main, 0x111, command, 0), "Network command post failed")
        return self._wait(lambda: self._controls(self._dialogs(window), adding), "observed network controls")

    def _button(self, window, dialog, identity):
        require(window.window_pid(dialog["hwnd"]) == window.pid, "Network dialog PID changed")
        require(window.user.PostMessageW(dialog["hwnd"], 0x111, identity, 0), "Network button post failed")
        self._wait(lambda: True if not self._dialogs(window) else None, "network dialog closed")

