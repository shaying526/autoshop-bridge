"""Perform reviewed ladder edits through the normal AutoShop controls."""

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import ladder_network as layout
from autoshop_bridge.windows.ladder_controls import LadderControls, NetworkDialogs, read_graph
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.workflows.offline import _digest
from autoshop_bridge.workflows.offline_fb_creation import _snapshot


require = layout.require


class Editor(NetworkDialogs, LadderControls):
    standalone_62 = False

    def __init__(self, hcp, program, pid, receipt, target):
        super().__init__(hcp.parent, program, pid)
        self.target = target
        self.name = target.relative_to(hcp.parent).as_posix()
        try:
            scope = ProjectRegistrationScope(receipt, hcp, pid, allowed_targets=(self.name,))
        except BridgeError as exc:
            if "Expected one AutoShop project window" in str(exc):
                raise FormatRejection(str(exc), code="ladder_editor_window_not_found") from exc
            raise
        self.scope = scope
        self.lock = self.target.with_name(self.target.name + ".autoshop_bridge.lock")

    def _state(self, dirty, dialog=None, *, inline=False, dialog_title="网络注释", inline_suggestion=False,
               cell_edit=None, embedded_editor=None):
        state = self.scope.driver.snapshot()
        require(state["state"] == "opened" and state["project_file"] == str(self.scope.hcp)
                and state["identity"] == self.scope.receipt["closed_identity"] and not state["duplicates"],
                "The specified project path or AutoShop process is no longer active.")
        title = self.program + " *" if dirty else self.program
        if not dirty and (state["dirty"] or (state["cell_edits"] and cell_edit is None)):
            raise FormatRejection("An unsaved document or active cell edit is present.",
                                  code="ladder_editor_dirty")
        matches = [d for d in state["documents"] if d["title"] == title]
        if len(matches) != 1 or not state["title"].endswith("[" + title + "]"):
            raise FormatRejection("The exact LD tab must be open and active with the expected edit state.",
                                  code="ladder_editor_location_failed")
        cells = [] if cell_edit is None else [dict(document=title, hwnd=cell_edit, cls="Edit")]
        expected_dirty = [dict(document=title, reason="dirty_title")] if dirty else []
        if dirty and embedded_editor is not None:
            expected_dirty.append(dict(document=title, reason="modified_scintilla", hwnd=embedded_editor))
        require(state["cell_edits"] == cells and state["dirty"] == expected_dirty,
            "An unexpected dirty document or cell edit is present.")
        if inline:
            dialogs = state["dialogs"]
            if inline_suggestion and len(dialogs) > 1:
                dialogs = self._verified_inline_dialogs(state)
            require(state["enabled"] and len(dialogs) == 1 and dialogs[0]["title"] == "",
                    "Expected only the selected inline Edit.")
        elif dialog is not None:
            require(state["dialogs"] == [{"hwnd": dialog, "title": dialog_title}],
                    "Expected only the selected ladder dialog.")
        else:
            require(state["enabled"] and not state["dialogs"], "An unexpected AutoShop dialog is open.")
        return state, matches[0]["hwnd"]

    def _verified_inline_dialogs(self, state):
        dialogs = state["dialogs"]
        a = self.scope.driver.a
        if len(dialogs) > 3 or any(item["title"] for item in dialogs):
            return dialogs
        owners = {item["hwnd"]: a.user.GetParent(item["hwnd"]) for item in dialogs}
        inline = [item for item in dialogs if owners[item["hwnd"]] == state["identity"]["main"]]
        if len(inline) != 1:
            return dialogs
        editor = inline[0]["hwnd"]
        observed = set()
        for popup, owner in owners.items():
            if popup == editor:
                continue
            if owner != editor:
                return dialogs
            children = [h for h in a.children(popup) if a.user.IsWindowVisible(h)]
            if not children:
                shape = "empty"
            elif self.target.suffix.lower() == ".fb" and self._fb_identifier_list(a, popup, children):
                shape = "fb_identifier_list"
            else:
                return dialogs
            if shape in observed:
                return dialogs
            observed.add(shape)
        return inline

    @staticmethod
    def _fb_identifier_list(window, popup, children):
        from ctypes import c_int, wintypes

        listings = [h for h in children if window.class_name(h) == "SysListView32"]
        headers = [h for h in children if window.class_name(h) == "SysHeader32"]
        if len(children) != 2 or len(listings) != 1 or len(headers) != 1:
            return False
        listing, header = listings[0], headers[0]
        window.user.GetDlgCtrlID.argtypes = [wintypes.HWND]
        window.user.GetDlgCtrlID.restype = c_int
        return (all(window.window_pid(h) == window.pid and window.text(h) == "" for h in children)
                and window.user.GetParent(listing) == popup and window.user.GetParent(header) == listing
                and window.user.GetDlgCtrlID(listing) == 2818 and window.user.GetDlgCtrlID(header) == 0)

    def read(self, *, dirty):
        state, document = self._state(dirty)
        window = self._window()
        require(window.main == state["identity"]["main"] and window.program_window == document,
                "The located diagram window differs from the active document.")
        graph, _ = read_graph(window, standalone_62=self.standalone_62)
        require(self._state(dirty) == (state, document), "AutoShop session changed during graph read.")
        return graph, dict(identity=state["identity"], document=document, canvas=window.hwnd,
                           graph_sha256=_digest(graph), dirty=dirty)

    def files(self, *, locked):
        return _snapshot(self.scope.hcp, {self.scope.hcp.name: self.scope.raw},
                         ignored=(self.lock,) if locked else ())

    def _guard(self, files, state, *, dirty, dialog=None, inline=False, dialog_title="网络注释", inline_suggestion=False,
               cell_edit=None, embedded_editor=None):
        current, document = self._state(dirty, dialog, inline=inline, dialog_title=dialog_title,
                                        inline_suggestion=inline_suggestion, cell_edit=cell_edit,
                                        embedded_editor=embedded_editor)
        require(current["identity"] == state["identity"] and document == state["document"],
                "AutoShop process or document was replaced before dispatch.")
        require(self.files(locked=True) == files, "Native target or non-target files changed before dispatch.")

    def insert_header(self, row, title, files, state, on_dispatch):
        self._insert_header(self._position(row, 0), title, files, state, on_dispatch)

    def _insert_header(self, window, title, files, state, on_dispatch):
        dialog, edits, _ = self._open(window, 33070, adding=True)
        self._set(window, edits[1123]["hwnd"], title)
        self._set(window, edits[1364]["hwnd"], "1")
        self._guard(files, state, dirty=state["dirty"], dialog=dialog["hwnd"])
        on_dispatch()
        self._button(window, dialog, 1)

    def insert_inline(self, row, cursor_steps, command, files, state, *, dirty=True, on_dispatch=None):
        ld_fb = self.standalone_62 and self.target.suffix.lower() == ".fb"

        def guard():
            self._guard(files, state, dirty=dirty, inline=True, inline_suggestion=ld_fb)
            if on_dispatch is not None:
                on_dispatch()
        self.mutation_guard = guard
        self._inline(self._position(row, cursor_steps), "", command, confirm_dialog=ld_fb)


class EmbeddedEditor(Editor):
    @classmethod
    def _selected_execute_body(cls, window, network):
        from itertools import count
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from autoshop_bridge.formats.ladder_position import selected_execute_editor

        with TemporaryDirectory(prefix="autoshop-execute-view-") as directory:
            capture_number = count()

            def locate():
                geometry = window.viewport_geometry()
                image = Path(directory) / "selected-{}.png".format(next(capture_number))
                window.capture_viewport(image)
                if window.viewport_geometry() != geometry:
                    return None
                handle = selected_execute_editor(image, geometry, network)
                require(handle is not None,
                        "The exact EXECUTE editor for selected network {} could not be verified.".format(network))
                return handle, tuple(item["editor"] for item in geometry["editors"])

            binding = locate()
            handle, controls = binding if binding is not None else cls._wait(locate, "stable EXECUTE viewport")
        return window._read_embedded_control(handle, controls)

    def read_body(self, *, dirty, network=None, reveal_row=None, native_sha256=None):
        from autoshop_bridge.workflows.editor_navigation import _goto_ladder_row
        from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow

        window = LadderWindow(self.scope.hcp.parent, self.program, pid=self.scope.driver.identity["pid"])
        require(window.text(window.main).startswith("AutoShop V4.12.0.3  "),
                "Embedded source editing requires the observed AutoShop V4.12.0.3 editor.")
        if reveal_row is not None and (network is not None or not window.embedded_source_controls()):
            self._state(False)
            _goto_ladder_row(window, reveal_row + 1, self.target, native_sha256, {})
            window.wait_until(lambda: bool(window.embedded_source_controls()), "embedded source editor")
        observed = (window.read_embedded_source() if network is None else self._selected_execute_body(window, network))
        state_options = {"embedded_editor": observed["editor"]} if dirty else {}
        state, document = self._state(dirty, **state_options)
        require(window.main == state["identity"]["main"] and window.program_window == document,
                "The embedded source window differs from the active LD document.")
        require(observed["modified"] == dirty,
                "Unexpected modification state or identity for the embedded source.")
        require(self._state(dirty, **state_options) == (state, document),
                "AutoShop session changed during embedded source read.")
        token = dict(identity=state["identity"], document=document, canvas=window.hwnd,
                     editor=observed["editor"], source_sha256=observed["source_sha256"], dirty=dirty)
        if network is not None:
            token["network"] = network
        return window, token

    def write_body(self, request, files, state, on_dispatch):
        import ctypes

        self._guard(files, state, dirty=False)
        window, observed = self.read_body(dirty=False, network=state.get("network"))
        require(observed == state and observed["source_sha256"] == request["expected_source_sha256"],
                "The reviewed embedded source editor or original text changed.")
        handle = observed["editor"]
        payload = ctypes.create_string_buffer(request["source"].encode("utf-8") + bytes(4))
        window.validate()
        require(handle in window.embedded_source_controls() and window.user.IsWindowUnicode(handle)
                and not window.window_message(handle, 2140), "The embedded source control is no longer writable.")
        on_dispatch()
        require(window.window_message(handle, 0x000c, 0, ctypes.addressof(payload)),
                "Native embedded source write failed.")

    def save_body(self, files, token, on_dispatch):
        from autoshop_bridge.windows.session import LadderDeclarationSession

        network = token.get("network")
        window, observed = self.read_body(dirty=True, network=network)
        require(observed == token, "The verified embedded source buffer changed before save.")
        tab = LadderDeclarationSession(self.scope.hcp.parent, self.program, window.pid)
        tab.ensure_open(False)
        require(tab.program_window == token["document"] and tab.main == token["identity"]["main"],
                "The embedded source save target changed.")

        def before_dispatch():
            self._guard(files, token, dirty=True, embedded_editor=token["editor"])
            _, fresh = self.read_body(dirty=True, network=network)
            require(fresh == token, "The verified embedded source buffer changed during save preparation.")

        tab.save(before_dispatch=before_dispatch, after_dispatch=on_dispatch)


def observe_embedded_draft(scope, target, program, *, dirty, network, reveal_row=None, digest=None):
    """Read the registered embedded control while other batch tabs remain open."""
    from autoshop_bridge.workflows.editor_navigation import _goto_ladder_row
    from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow

    state = scope._session()
    require(state["title"].startswith("AutoShop V4.12.0.3  "), "Exact AutoShop version required.")
    window = LadderWindow(scope.hcp.parent, program, pid=state["identity"]["pid"])
    identity = scope.draft_identity(window, target)
    entries = [item for item in state["dirty"] if window.program_title_matches(item["document"])]
    if reveal_row is not None and (network is not None or not window.embedded_source_controls()):
        require(not dirty and not entries, "Cannot relocate a dirty embedded source.")
        _goto_ladder_row(window, reveal_row + 1, target, digest, {})
        window.wait_until(lambda: bool(window.embedded_source_controls()), "embedded source editor")
    source = (window.read_embedded_source() if network is None
              else EmbeddedEditor._selected_execute_body(window, network))
    title = window.text(window.program_window)
    expected = [dict(document=title, reason="dirty_title"),
                dict(document=title, reason="modified_scintilla", hwnd=source["editor"])] if dirty else []
    require(source["modified"] == dirty and entries == expected
            and scope.draft_identity(window, target) == identity and scope._session() == state,
            "The bound EXECUTE editor or its modification state changed.")
    token = dict(identity=state["identity"], document=identity["document"], canvas=identity["editor"],
                 editor=source["editor"], source_sha256=source["source_sha256"], dirty=dirty)
    if network is not None:
        token["network"] = network
    return token


class StandaloneEditor(Editor):
    version = "4.12.0.3"
    standalone_62 = True

    def _position_header(self, row, title):
        window = self._position(row, 0)
        window.whole = False
        selected, _ = read_graph(window, standalone_62=True, whole=False)
        headers = [(node["id"], node["text"]) for node in selected["elements"] if node["kind_raw"] == 11]
        require(selected["selection"]["top"] == row and selected["selection"]["left"] == 0
                and headers == [(row * 100, title)],
                "Selected editor network is not the planned header.")
        return window

    def insert_network_header(self, network, files, state, on_dispatch, *, selected_window=None):
        row = network["row_raw"]
        successor = network["successor_title"]
        selected_row = network["anchor_row_raw"] if successor is None else row
        selected_title = network["anchor_title"] if successor is None else successor
        window = selected_window
        if window is None:
            window = self._position_header(selected_row, selected_title)
        self._guard(files, state, dirty=False)
        if successor is None:
            self.insert_call_header(row, network["title"], files, state, on_dispatch)
        else:
            self._insert_header(window, network["title"], files, state, on_dispatch)

    def set_network_title(self, network, files, state, on_dispatch, *, selected_window=None):
        window = selected_window
        if window is None:
            window = self._position_header(network["row_raw"], network["previous"])
        self._guard(files, state, dirty=False)
        dialog, edits, buttons = self._open(window, 33081, adding=False)
        entry = edits[1123]["hwnd"]
        require(dialog["title"] == "网络注释" and buttons[1]["title"] == "确定" and buttons[2]["title"] == "取消"
                and self._text(window, entry) == network["previous"],
                "Network title dialog or its original title differs from the approved header.")
        self._guard(files, state, dirty=False, dialog=dialog["hwnd"])
        self._set(window, entry, network["title"])
        self._guard(files, state, dirty=False, dialog=dialog["hwnd"])
        require(self._text(window, entry) == network["title"] and window.user.IsWindowEnabled(buttons[1]["hwnd"]),
                "Network title or confirmation changed before commit.")
        on_dispatch()
        self._button(window, dialog, 1)

    def delete_network_header(self, network, files, state, on_dispatch):
        window = self._position_header(network["row_raw"], network["title"])
        require(network["only_comment_records"] and network["element_count"] == 1,
                "The planned network is no longer a single comment header.")
        self._guard(files, state, dirty=state["dirty"])
        window.validate()
        on_dispatch()
        window.window_message(window.main, 0x111, 33071, 0)

    def deletion_view(self, *, dirty):
        state, document = self._state(dirty)
        window = self._window()
        require(window.main == state["identity"]["main"] and window.program_window == document,
                "The visible ladder deletion canvas differs from the active document.")
        return window, dict(identity=state["identity"], document=document, canvas=window.hwnd, dirty=dirty)

    def select_network_for_deletion(self, network, files, state):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from autoshop_bridge.formats.ladder_position import selected_network
        from autoshop_bridge.workflows.editor_navigation import _goto_ladder_row
        from tools.diagnostics.inspect_autoshop_compile import capture_png

        dirty = state["dirty"]
        window, token = self.deletion_view(dirty=dirty)
        require(token == state, "The reviewed ladder deletion canvas changed.")
        _goto_ladder_row(window, network["row_raw"] + 1, self.target, files[self.name], {})
        self._guard(files, state, dirty=dirty)
        with TemporaryDirectory(prefix="autoshop-ld-delete-view-") as directory:
            image = Path(directory) / "selected.png"
            window.validate()
            capture_png(window, window.hwnd, image)
            require(selected_network(image) == network["marker_ordinal"],
                    "The live selection differs from the reviewed original network number.")
        window.validate()
        return window

    def verify_network_cell(self, row, cursor_steps, command, files, state):
        opcode, _, operand = command.partition(" ")
        expected = command if opcode in ("SET", "RST") else operand
        window = self._position(row, cursor_steps)
        self._guard(files, state, dirty=True)
        self._inline(window, expected)
        self._guard(files, state, dirty=True)

    def insert_call_header(self, row, title, files, state, on_dispatch):
        window = self._position(row - 1, 0)
        # Go To clamps beyond the last occupied drawing row. Advance once to
        # the empty slot and independently probe its inline Edit before insert.
        self._key(window, window.hwnd, 40)
        self._inline(window, "")
        self._insert_header(self._window(), title, files, state, on_dispatch)

    def join_parallel_coil(self, row, operand, files, state, on_dispatch):
        window = self._position(row, 1)
        self._inline(window, operand)
        self._guard(files, state, dirty=True)
        on_dispatch()
        window.window_message(window.main, 0x111, 32935, 0)
        self._guard(files, state, dirty=True)

    def expand_parallel_network(self, successor, files, state, on_dispatch):
        _, token = self.deletion_view(dirty=False)
        require(token == {key: value for key, value in state.items() if key != "graph_sha256"},
                "The ladder canvas changed before the branch expansion.")
        window = self.select_network_for_deletion(successor, files, token)
        self._guard(files, state, dirty=False)
        on_dispatch()
        window.window_message(window.main, 0x111, 32864, 0)

    def split_first_parallel_branch(self, network, files, state, on_dispatch):
        window = self._position(network["row_raw"], 1)
        self._inline(window, network["coil"]["operand"])
        self._guard(files, state, dirty=False)
        on_dispatch()
        window.window_message(window.main, 0x111, 32930, 0)

    def delete_first_parallel_contact(self, network, files, state, on_dispatch):
        window = self._position(network["row_raw"] + 2, 0)
        self._inline(window, network["previous_contacts"][1]["operand"])
        self._guard(files, state, dirty=True)
        on_dispatch()
        window.window_message(window.main, 0x111, 57632, 0)

    def parallel_branch_command(self, report, action, files, state, on_dispatch):
        row = report["row_raw"]
        if action == "delete_contact":
            column, target_row = 0, row+4
            operand, command = report["previous_contacts"][-1]["operand"], 57632
        else:
            require(action in ("join", "split"), "Unknown existing parallel branch editor action.")
            column, target_row = 1, row+2
            operand, command = "", 32935 if action == "join" else 32930
        window = self._position(target_row, column)
        self._inline(window, operand)
        self._guard(files, state, dirty=state["dirty"])
        window.validate()
        on_dispatch()
        window.window_message(window.main, 0x111, command, 0)

    def insert_drawing_row(self, row, files, state, on_dispatch):
        window = self._position(row, 0)
        self._inline(window, "")
        self._guard(files, state, dirty=True)
        on_dispatch()
        window.window_message(window.main, 0x111, 32864, 0)
        self._guard(files, state, dirty=True)

    def edit_series_column(self, network, expected_text, files, state, on_dispatch, *, delete=False, native_node=None):
        series = network["series"]
        element_id = network["removed"]["id"] if delete else series["original_right_id"]
        window = self._position(network["row_raw"], series["cursor_steps"])
        if native_node is None:
            window.whole = False
            graph, _ = read_graph(window, standalone_62=True, whole=False)
            require([(node["id"], node["text"]) for node in graph["elements"]]
                    == [(element_id, expected_text)], "Selected editor cell differs from the reviewed ladder element.")
        else:
            require((native_node["id"], native_node["text"]) == (element_id, expected_text),
                    "Native series anchor differs from the reviewed element.")
            if native_node["kind_raw"] == 14:
                self._probe_comparison_inputs(window, native_node, files, state)
                window = self._position(network["row_raw"], series["cursor_steps"])
            else:
                self._inline(window, expected_text)
        self._guard(files, state, dirty=False)
        window.validate()
        on_dispatch()
        window.window_message(window.main, 0x111, 33392 if delete else 33388, 0)

    def replace_series_contact_with_wire(self, network, expected, files, state, on_dispatch):
        window = self._position(network["row_raw"], network["series"]["cursor_steps"])
        self._guard(files, state, dirty=False)
        self._inline(window, expected)
        self._guard(files, state, dirty=False)
        window.validate()
        on_dispatch()
        window.window_message(window.main, 0x111, 32937, 0)

    def _probe_comparison_inputs(self, window, node, files, state):
        pins = [(pin["name"], pin["actual"]) for pin in node["block"]["pins"]]
        self._probe_block_operands(window, pins, files, state)

    def _probe_block_operands(self, window, pins, files, state):
        dirty = state["dirty"]
        self._guard(files, state, dirty=dirty)
        self._key(window, window.hwnd, 13)
        control = None
        for name, operand in pins:
            if control is not None:
                self._guard(files, state, dirty=dirty, cell_edit=control)
                self._key(window, control, 40)
            control = self._wait(lambda: self._pin_editor(window, control, operand), "block operand " + name)
        self._guard(files, state, dirty=dirty, cell_edit=control)
        self._key(window, control, 27)
        self._wait(lambda: not self.scope.driver.snapshot()["cell_edits"], "block operand probe closed")
        self._guard(files, state, dirty=dirty)

    def check_rung_clipboard(self):
        from tools.diagnostics.inspect_autoshop_ladder_editor import WinClipboard
        from tools.diagnostics.ladder_clipboard_snapshot import snapshot_hglobal

        clipboard = WinClipboard()
        try:
            snapshot_hglobal(clipboard)
        finally:
            clipboard.close()

    def paste_rung(self, row, payload, files, state, on_dispatch):
        import os
        from ctypes import wintypes
        from tools.diagnostics.inspect_autoshop_ladder_editor import WinClipboard
        from tools.diagnostics.ladder_clipboard import FORMAT
        from tools.diagnostics.ladder_clipboard_snapshot import restore_hglobal, snapshot_hglobal

        window = self._position(row, 0)
        self._inline(window, "")
        dirty = state["dirty"]
        self._guard(files, state, dirty=dirty)
        clipboard = WinClipboard()
        owner = os.getpid()
        staged = None
        try:
            snapshot = snapshot_hglobal(clipboard)
            register = clipboard.user.RegisterClipboardFormatW
            register.argtypes = [wintypes.LPCWSTR]
            register.restype = wintypes.UINT
            fmt = register(FORMAT)
            require(49152 <= fmt <= 65535, "Cannot register the native ladder clipboard format.")
            try:
                with clipboard.opened():
                    require((clipboard.sequence(), clipboard.owner_pid()) == (snapshot.sequence, snapshot.owner_pid),
                            "Clipboard changed before the LD paste.")
                    try:
                        clipboard.replace({fmt: payload})
                    finally:
                        if clipboard.owner_pid() == owner and clipboard.sequence() != snapshot.sequence:
                            staged = clipboard.sequence()
                with clipboard.opened():
                    require((clipboard.sequence(), clipboard.owner_pid()) == (staged, owner)
                            and clipboard.formats() == [dict(format=fmt, name=FORMAT)]
                            and clipboard.data(fmt) == payload, "Staged ladder clipboard data differs.")
                self._guard(files, state, dirty=dirty)
                require((clipboard.sequence(), clipboard.owner_pid()) == (staged, owner),
                        "Clipboard changed before dispatch.")
                on_dispatch()
                if dirty:
                    # The header already made the editor dirty. Keep the staged
                    # data live until the paste handler has returned.
                    window.window_message(window.main, 0x111, 57637, 0)
                    self._guard(files, state, dirty=True)
                else:
                    require(window.user.PostMessageW(window.main, 0x111, 57637, 0), "Ladder paste dispatch failed.")

                def modified():
                    current = self.scope.driver.snapshot()
                    require(current["identity"] == state["identity"] and not current["dialogs"],
                            "The AutoShop session changed or showed a prompt during the ladder paste.")
                    if current["dirty"]:
                        self._state(True)
                        return True

                if not dirty:
                    self._wait(modified, "single ladder paste to mark the target dirty")
            finally:
                if staged is not None:
                    restoration = restore_hglobal(clipboard, snapshot, expected_current_sequence=staged,
                                                 expected_owner_pid=owner)
            return restoration
        finally:
            clipboard.close()

    paste_project_call = paste_rung

    def verify_copied_project_call(self, report, expected, files, state):
        row = report["row_raw"]
        native = {node["id"]: node for node in expected["elements"]}
        selected = []
        for column in (0, 1):
            window = self._position(row, column)
            self._guard(files, state, dirty=True)
            window.whole = False
            graph, _ = read_graph(window, standalone_62=True, whole=False)
            nodes = graph["elements"]
            identity = row * 100 + column
            require(len(nodes) == 1 and nodes[0]["id"] == identity, "Selected editor cell differs from the copied rung.")
            node = nodes[0]
            planned = native[identity]
            keys = ("kind_raw", "layout_u16_raw", "text", "block", "tail_fields_raw")
            require(all(node.get(key) == planned.get(key) for key in keys),
                    "The copied call's visible contact, instance or named pins differ from the candidate.")
            selected.append(node)
            self._guard(files, state, dirty=True)
        contact, block = selected
        require(contact["left_connection"] == 0 and contact["right_connection"] == block["left_connection"]
                and block["left_connection"] and block["right_connection"] != block["left_connection"]
                and block["right_connection"], "The copied call's visible connections differ from the candidate.")

    def verify_copied_parallel_operands(self, report, files, state):
        row = report["row_raw"]
        for index, contact in enumerate(report["parallel_contacts"]):
            opcode = layout.CONTACT_SPECS[contact["type"]][1]
            self.verify_network_cell(row + 2 * index, 0, opcode + " " + contact["operand"], files, state)
        self.verify_network_cell(row, 1, "OUT " + report["coil"]["operand"], files, state)

    def switch_contact(self, network, files, state, on_dispatch):
        operand = network["operand"]
        opcode = layout.CONTACT_SPECS[network["current"]][1]
        self._replace_device(network, layout.CONTACT_KINDS[network["previous"]], operand,
                             opcode + " " + operand, files, state, on_dispatch)

    def set_operand(self, network, files, state, on_dispatch):
        kind = network["kind"]
        self._replace_device(network, layout.OPERAND_KINDS[kind], layout.operand_text(kind, network["previous"]),
                             layout.operand_text(kind, network["current"]), files, state, on_dispatch)

    def _pin_editor(self, window, previous, expected):
        from ctypes import c_int

        current = self.scope.driver.snapshot()
        edits = current["cell_edits"]
        if current["dialogs"] or len(edits) != 1:
            return None
        hwnd = edits[0]["hwnd"]
        if hwnd == previous:
            return None
        window.user.GetDlgCtrlID.argtypes = [window.types.HWND]
        window.user.GetDlgCtrlID.restype = c_int
        require(window.window_pid(hwnd) == window.pid and window.user.GetParent(hwnd) == window.hwnd
                and window.class_name(hwnd) == "Edit" and window.user.GetDlgCtrlID(hwnd) == 1380,
                "Unknown project FB pin editor control.")
        return hwnd if self._text(window, hwnd) == expected else None

    def set_project_pin(self, network, files, state, on_dispatch):
        call = network["call"]
        window = self._position(call["row_raw"], call["column_raw"])
        window.whole = False
        selected, _ = read_graph(window, standalone_62=True, whole=False)
        nodes = selected["elements"]
        require(len(nodes) == 1 and nodes[0]["id"] == call["id"] and nodes[0]["kind_raw"] == 15,
                "Selected editor cell is not the planned project FB call.")
        block = nodes[0]["block"]
        before = network["pin_values_before"]
        require(block["name"] == call["target"] and block["instance_name"] == call["instance"]
                and [p["name"] for p in block["pins"]] == [p["name"] for p in call["pins"]]
                and [p["actual"] for p in block["pins"]] == before,
                "Project FB call or original pin operands differ from preflight.")
        self._set_verified_block_pin(window, network, files, state, on_dispatch)

    def verify_selected_timer_pins(self, timer, files, state):
        window = self._position(timer["row_raw"], timer["column_raw"])
        self._probe_block_operands(window, [(name, timer["pins"][name]) for name, _ in layout.TIMER_PINS], files, state)

    verify_selected_tonr_pins = verify_selected_timer_pins

    def verify_selected_block_operands(self, report, files, state):
        window = self._position(report["row_raw"], report.get("cursor_steps", report["column_raw"]))
        self._probe_block_operands(window, [(pin["name"], pin["actual"]) for pin in report["block"]["pins"]],
                                   files, state)

    def set_timer_pin(self, network, files, state, on_dispatch, *, native_node=None):
        self.set_instruction_operand(network, network["timer"], files, state, on_dispatch, native_node=native_node)

    def set_instruction_operand(self, network, report, files, state, on_dispatch, *, native_node=None):
        instruction = report["block"]["name"]
        steps = report.get("cursor_steps", report["column_raw"])
        window = self._position(report["row_raw"], steps)
        if native_node is None:
            window.whole = False
            selected, _ = read_graph(window, standalone_62=True, whole=False)
            nodes = selected["elements"]
        else:
            nodes = [native_node]
        require(len(nodes) == 1 and nodes[0]["id"] == report["id"] and nodes[0]["kind_raw"] == 14,
                f"Selected editor cell does not match the planned {instruction}.")
        block = nodes[0]["block"]
        expected = report["block"]
        pins = [dict(pin, actual=actual) for pin, actual in zip(expected["pins"], network["pin_values_before"])]
        require(len(pins) == len(expected["pins"]) and block == dict(expected, pins=pins),
                f"Existing {instruction} descriptors or selector operands differ from preflight.")
        if native_node is not None:
            self._probe_block_operands(window, [(pin["name"], pin["actual"]) for pin in block["pins"]], files, state)
            window = self._position(report["row_raw"], steps)
        self._set_verified_block_pin(window, network, files, state, on_dispatch)

    def verify_selected_comparison_inputs(self, node, files, state):
        window = self._position(node["row_raw"], node["column_raw"])
        self._probe_comparison_inputs(window, node, files, state)

    def set_comparison_operand(self, network, files, state, on_dispatch, *, native_node=None):
        expected = network["comparison"]
        window = self._position(expected["row_raw"], expected["column_raw"])
        if native_node is None:
            window.whole = False
            graph, _ = read_graph(window, standalone_62=True, whole=False)
            nodes = graph["elements"]
            require(len(nodes) == 1 and nodes[0]["id"] == expected["id"],
                    "The selected editor cell is not the planned comparison contact.")
        else:
            nodes = [native_node]
        node = nodes[0]
        before = dict(expected, left=network["pin_values_before"][0], right=network["pin_values_before"][1])
        record = layout._comparison_record(before, node["left_connection"], node["right_connection"])
        require(layout._matches_element_records(nodes, [record], verify_mapping=False),
                "The selected comparison instruction or its original operands differ from preflight.")
        if native_node is not None:
            self._probe_comparison_inputs(window, node, files, state)
            window = self._position(expected["row_raw"], expected["column_raw"])
        self._set_verified_block_pin(window, network, files, state, on_dispatch)

    def _set_verified_block_pin(self, window, network, files, state, on_dispatch):
        before = network["pin_values_before"]
        self._guard(files, state, dirty=False)
        self._key(window, window.hwnd, 13)
        previous = None
        for index, actual in enumerate(before[:network["pin_index"] + 1]):
            if index:
                self._guard(files, state, dirty=False, cell_edit=previous)
                self._key(window, previous, 40)
            expected = "" if actual == "-" else actual
            previous = self._wait(lambda: self._pin_editor(window, previous, expected),
                                  "named block pin editor with expected original operand")
        self._guard(files, state, dirty=False, cell_edit=previous)
        on_dispatch()
        self._set(window, previous, network["current"])
        self._guard(files, state, dirty=False, cell_edit=previous)
        self._key(window, previous, 13)
        self._wait(lambda: True if not self.scope.driver.snapshot()["cell_edits"] else None,
                   "block pin editor closed")

    def _replace_device(self, network, kind, operand, replacement, files, state, on_dispatch):
        row, column = network["row_raw"], network["column_raw"]
        window = self._position(row, column)
        window.whole = False
        selected, _ = read_graph(window, standalone_62=True, whole=False)
        require(len(selected["elements"]) == 1, "Expected a single selected contact or coil before replacement.")
        node = selected["elements"][0]
        require((node["id"], node["row_raw"], node["column_raw"], node["text"], node["kind_raw"])
                == (network["element_id"], row, column, operand, kind),
                "Selected live contact or coil differs from the approved original position, operand or kind.")
        self._guard(files, state, dirty=False)

        def guard():
            self._guard(files, state, dirty=False, inline=True, inline_suggestion=True)
            on_dispatch()

        self.mutation_guard = guard
        if self.target.suffix.lower() == ".fb":
            self._inline(window, operand, replacement, confirm_dialog=True)
        else:
            self._inline(window, operand, replacement)

    @staticmethod
    def _call_target_controls(dialogs):
        if len(dialogs) != 1 or dialogs[0]["title"] != "调用子程序":
            return None
        dialog = dialogs[0]
        keys = {(1045, "ComboBox", ""), (1370, "Button", "脉冲型指令"),
                (1, "Button", "确定"), (2, "Button", "取消")}
        controls = [c for c in dialog["children"] if (c["id"], c["cls"], c["title"]) in keys]
        if len(controls) != len(keys) or len({c["id"] for c in controls}) != len(keys):
            return None
        return dialog["hwnd"], {c["id"]: c["hwnd"] for c in controls}

    def _call_target_dialog(self, window):
        def ready():
            dialogs = self._dialogs(window)
            selectors = [dialog for dialog in dialogs if dialog["title"] == "调用子程序"]
            observed = self._call_target_controls(selectors)
            if observed is None:
                return None
            if len(dialogs) == 1:
                return observed, None
            other = [dialog for dialog in dialogs if dialog["hwnd"] != observed[0]]
            if len(other) != 1 or other[0]["title"] != "":
                return None
            children = {(c["id"], c["cls"]): c["hwnd"] for c in other[0]["children"]}
            if set(children) != {(1057, "Edit"), (1, "Button"), (2, "Button"), (1059, "Button"),
                                 (2149, "ComboBoxEx32"), (2149, "ComboBox")}:
                return None
            return observed, children[1057, "Edit"]

        selected, companion = self._wait(ready, "existing CALL selector and its observed controls")
        if companion is not None:
            require(ready() == (selected, companion) and self._text(window, companion) == ""
                    and window.text(window.main).endswith("[" + window.before_title + "]"),
                    "CALL selector's companion entry changed before it could be dismissed.")
            self._key(window, companion, 27)
        confirmed = self._wait(lambda: self._call_target_controls(self._dialogs(window)), "CALL selector alone")
        require(confirmed == selected, "CALL selector identity changed after opening.")
        return confirmed

    def set_call_target(self, row, column, old, target, files, state, on_dispatch):
        import ctypes

        window = self._position(row, column)
        window.validate()
        self._key(window, window.hwnd, 13)
        read_controls = lambda: self._call_target_controls(self._dialogs(window))
        dialog, controls = self._call_target_dialog(window)
        guard = dict(dirty=False, dialog=dialog, dialog_title="调用子程序")
        self._guard(files, state, **guard)
        combo = controls[1045]
        require(window.user.IsWindowUnicode(combo) and window.window_pid(combo) == window.pid,
                "The CALL selector is not a same-process Unicode combo box.")
        count = window.window_message(combo, 0x146)
        require(0 < count <= 4096, "Unsupported CALL selector size.")
        choices = []
        for index in range(count):
            length = window.window_message(combo, 0x149, index)
            require(0 < length <= 256, "Unsupported CALL selector item length.")
            text = ctypes.create_unicode_buffer(length + 1)
            require(window.window_message(combo, 0x148, index, ctypes.addressof(text)) == length,
                    "CALL selector changed while reading its items.")
            choices.append(text.value)
        prior = window.window_message(combo, 0x147)
        require(choices.count(old) == choices.count(target) == 1 and prior == choices.index(old)
                and window.window_message(controls[1370], 0xF0) == 0,
                "Existing CALL target or non-pulse selector state differs from the reviewed request.")
        selected = choices.index(target)
        self._guard(files, state, **guard)
        require(read_controls() == (dialog, controls) and window.window_message(combo, 0x147) == prior,
                "CALL selector changed before choosing the target.")
        require(window.window_message(combo, 0x14E, selected) == selected, "CALL selector rejected the target.")
        window.window_message(dialog, 0x111, 1045 | (1 << 16), combo)
        self._guard(files, state, **guard)
        require(read_controls() == (dialog, controls) and window.window_message(combo, 0x147) == selected
                and window.window_message(controls[1370], 0xF0) == 0
                and window.user.IsWindowEnabled(controls[1]),
                "CALL selection is no longer ready to commit.")
        on_dispatch()
        self._button(window, {"hwnd": dialog}, 1)


class ExecuteInsertionEditor(StandaloneEditor):
    allow_materialized_embedded = True

    def insert_execute(self, row, source, files, state, on_dispatch):
        import ctypes

        window = self._position(row, 1)
        self._inline(window, "")
        self._guard(files, state, dirty=True)
        previous = set(window.embedded_source_controls())
        window.validate()
        on_dispatch("editor_execute_insert")
        window.window_message(window.main, 0x111, 33969, 0)

        def materialized():
            controls = tuple(sorted(window.embedded_source_controls()))
            created = set(controls) - previous
            require(len(created) <= 1, "More than one new EXECUTE source control appeared.")
            return (next(iter(created)), controls) if created else None

        handle, controls = self._wait(materialized, "the new native EXECUTE editor")
        initial = window._read_embedded_control(handle, controls)
        require(initial["source_text"] == "" and not window.window_message(handle, 2140),
                "The new EXECUTE source is not a blank writable buffer.")
        self._guard(files, state, dirty=True)
        require(window._read_embedded_control(handle, controls) == initial,
                "The reviewed new EXECUTE editor changed before writing.")
        payload = ctypes.create_string_buffer(source.encode("utf-8") + bytes(4))
        on_dispatch("editor_execute_source")
        require(window.window_message(handle, 0x000C, 0, ctypes.addressof(payload)), "EXECUTE source write failed.")
        value = window._read_embedded_control(handle, controls)
        require(value["source_text"] == source and value["modified"], "The new EXECUTE source failed complete buffer readback.")
        self._guard(files, state, dirty=True, embedded_editor=handle)
        return dict(state, editor=handle, controls=controls, source_sha256=value["source_sha256"])

    def save_execute(self, files, token, on_dispatch):
        from autoshop_bridge.windows.session import LadderDeclarationSession

        window = self._window()
        require(window.hwnd == token["canvas"] and window.program_window == token["document"],
                "The EXECUTE diagram changed before save.")
        tab = LadderDeclarationSession(self.scope.hcp.parent, self.program, window.pid)
        tab.ensure_open(False)
        require(tab.program_window == token["document"] and tab.main == token["identity"]["main"],
                "The EXECUTE save target changed.")

        def guard():
            value = window._read_embedded_control(token["editor"], token["controls"])
            require(value["modified"] and value["source_sha256"] == token["source_sha256"],
                    "The verified EXECUTE source changed before save.")
            self._guard(files, token, dirty=True, embedded_editor=token["editor"])

        tab.save(before_dispatch=guard, after_dispatch=on_dispatch)
