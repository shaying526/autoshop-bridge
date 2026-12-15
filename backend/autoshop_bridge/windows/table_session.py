"""Windows adapter for native structure/global variable table documents."""

import copy
from contextlib import contextmanager
import ctypes
import json
import re
import stat
from pathlib import Path
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.windows.editor import EditorState
from autoshop_bridge.windows.session import WindowsSession
from autoshop_bridge.formats.tables import TYPES, UNALLOCATED_ADDRESS, comment_display, structure_comment_display
from autoshop_bridge.formats.scalar_types import descriptor, STRING_DEFAULT_LENGTH
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.projects.types import array_ui_type_matches

STRUCT_COLUMNS = dict(
    row="序号", name="成员变量名", data_type="数据类型", comment="注释", id="ID"
)
GLOBAL_COLUMNS = dict(
    row="序号",
    name="变量名",
    data_type="数据类型",
    comment="注释",
    id="ID",
    initial_raw="隐藏初始值",
    initial_value="初始值",
    retention="掉电保持",
    network="网络公开",
    device_address="软元件地址",
    allocated_address="分配地址",
    bit_length="长度",
    current_value="当前值",
    value1="数据值1",
    value2="数据值2",
    value3="数据值3",
    value4="数据值4",
    full_name="全名称",
)
GVT_RETENTION_DISPLAY = {False: "不保持", True: "保持"}
GVT_EDITOR_FIELDS = frozenset(("comment", "initial_value", "retention"))

_GVT_PHYSICAL_COLUMNS = (
    "序号", "变量名", "数据类型", "隐藏初始值", "初始值", "掉电保持", "网络公开", "注释",
    "软元件地址", "分配地址", "长度", "ID", "当前值", "数据值1", "数据值2", "数据值3", "数据值4", "全名称",
)
_GVT_REQUIRED_ROOT_FIELDS = (0, 1, 2, 5, 6, 10, 11)
_GVT_PLAIN_SCALARS = {"BOOL", "INT", "DINT", "REAL", "BYTE", "IP"}
_GVT_CACHE_EDIT_FIELDS = {2: "data_type", 3: "initial_value", 4: "initial_value", 5: "retention", 7: "comment"}
_GVT_MISSING_ROOT_MARKER = "HYBRID_ROOT_FIELDS_MISSING:"
_GVT_FRAME_REQUIRED_MARKER = "HYBRID_FRAME_REQUIRED:"
_GVT_COLD_OVERLAY_MARKER = "GVT_COLD_COMPACT_OVERLAY:"
_GVT_STALE_NUMBER_MARKER = "Invalid/duplicate declaration row"
_GVT_FLAT_NUMBER_MARKER = "Expected uniquely named flat GVT declarations with increasing display numbers"
_GVT_MONITOR_ORDER_MARKER = "Monitor root/order differs from declaration:"


def verify_prepared_gvt_rows(current, observed, record, dirty):
    if dirty:
        raise BridgeError('Metadata preparation changed table dirty state.')
    record['materialized_fields'].extend(gvt_metadata_growth(current, observed))
    return copy.deepcopy(observed)


def gvt_metadata_growth(current, observed):
    """Verify declaration equality with only blank display metadata filled."""
    if len(observed) != len(current):
        raise BridgeError('Declaration count changed during metadata preparation.')
    changes = []
    for before, after in zip(current, observed):
        if set(before) != set(after):
            raise BridgeError('Declaration columns changed during metadata preparation.')
        for field, value in before.items():
            actual = after[field]
            if actual == value:
                continue
            if field not in ('id', 'bit_length') or value != '':
                raise BridgeError('Existing declaration changed during metadata preparation: ' + before['name'] + '.' + field)
            pattern = r'[1-9][0-9]*' if field == 'id' else r'nBitLen:[1-9][0-9]*'
            if not isinstance(actual, str) or not re.fullmatch(pattern, actual):
                raise BridgeError('Unsupported actual declaration metadata during preparation: ' + field)
            changes.append(dict(name=before['name'], field=field, before=value, after=actual))
    return changes


def _materialized_global_fields(original, reply, name, physical, physical_rows):
    if (not isinstance(reply, dict) or reply.get("status") != "gvt_root_fields_observed"
            or reply.get("name") != name or reply.get("row") != physical or reply.get("physical_rows") != physical_rows
            or reply.get("selection_dispatched") is not False
            or type(reply.get("scroll_dispatches")) is not int or not 0 <= reply["scroll_dispatches"] <= 20):
        raise BridgeError("GVT root materialization receipt differs from the requested row.")
    values = reply.get("values")
    if (not isinstance(values, list) or len(values) != len(_GVT_PHYSICAL_COLUMNS)
            or any(not isinstance(value, str) for value in values)):
        raise BridgeError("GVT root materialization returned incomplete fields.")
    actual = dict(zip(_GVT_PHYSICAL_COLUMNS, values))
    stable = ["变量名", "数据类型", "掉电保持", "网络公开", "注释", "软元件地址", "分配地址", "全名称"]
    if original["数据类型"] in _GVT_PLAIN_SCALARS:
        stable.extend(("隐藏初始值", "初始值"))
    if (actual["序号"] != str(physical) or actual["变量名"] != name or actual["全名称"] != name
            or any(actual[key] != original[key] for key in stable)
            or not re.fullmatch(r"nBitLen:[1-9][0-9]*", actual["长度"])
            or not re.fullmatch(r"[1-9][0-9]*", actual["ID"])):
        raise BridgeError("Materialized GVT declaration differs from its original fields: " + name)
    fields = {key: actual[key] for key in ("长度", "ID") if not original[key]}
    if any(original[key] and original[key] != actual[key] for key in ("长度", "ID")):
        raise BridgeError("GVT root changed an already observed ID or length: " + name)
    return fields


def _same_global_declarations(captured, later):
    if len(captured) != len(later):
        return False
    columns = (*_GVT_PHYSICAL_COLUMNS[:12], "全名称")
    return all(new[key] == old[key] or (key in ("长度", "ID") and new[key] == "")
               for old, new in zip(captured, later) for key in columns)


def _real_initial_display_matches(raw, displayed):
    if raw == displayed:
        return True
    # AutoShop V4.12.0.3 can pad the visible GVT REAL column to six places
    # while keeping the exact entered text in the hidden/native field.
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]{1,6})?", raw) is None:
        return False
    whole, _, fraction = raw.partition(".")
    return displayed == whole + "." + fraction.ljust(6, "0")


def normalize_rows(raw, kind):
    columns = STRUCT_COLUMNS if kind == "stru" else GLOBAL_COLUMNS
    rows, names, positions = [], set(), set()
    for record in raw:
        if set(record) != set(columns.values()):
            raise BridgeError("Unsupported native table columns.")
        row = {key: record[label] or "" for key, label in columns.items()}
        if row["row"] == columns["row"]:
            continue
        if not row["row"].isdigit() or row["row"] in positions:
            raise BridgeError("Invalid/duplicate native table row position.")
        positions.add(row["row"])
        if not row["name"]:
            if any(v for k, v in row.items() if k != "row"):
                raise BridgeError("Incomplete native table spare row.")
            continue
        if row["name"].casefold() in names:
            raise BridgeError("Duplicate native table row name.")
        names.add(row["name"].casefold())
        rows.append(row)
    return rows


def assert_native_table(obj, rows, *, strict_array_names=(), strict_retention_names=(), exact_array_initials=(),
                        equivalent_scalar_initials=()):
    strict_arrays=set(strict_array_names);verified_arrays=[];unverified_arrays=[]
    strict_retentions = set(strict_retention_names)
    display_comment = structure_comment_display if obj.kind == 'stru' else comment_display
    if len(obj.rows) != len(rows):
        raise BridgeError("Table editor/native row count differs.")
    for native, ui in zip(obj.rows, rows):
        if (
            native.name != ui["name"]
            or display_comment(native.comment) != ui["comment"]
        ):
            raise BridgeError(
                "Table editor/native name or comment differs: {}.".format(native.name)
            )
        dtype = native.type_text or TYPES.get(native.type_code)
        native_array = None
        if native.type_code==128:
            try:
                if obj.kind=='gvt':
                    from autoshop_bridge.formats.array_types import from_gvt_row
                    native_array=from_gvt_row(native)
                else:
                    native_array=array_descriptor(native.type_text)
                if native_array is None:
                    raise FormatRejection('ARRAY native type text profile is not interpreted.',
                        code='array_type_profile_unobserved',context=dict(stage='array_type_descriptor',
                            field='type_text_raw',value=native.type_text,reason='native_array_text_unobserved'))
            except FormatRejection as exc:
                if (native.name in strict_arrays or exc.code!='array_type_profile_unobserved'
                        or exc.context.get('stage')!='array_type_descriptor'):
                    exc.context.setdefault('name',native.name)
                    raise
                # Existing native records remain byte protected by the editor
                # workflow, and their real complete UI rows stay frozen. An
                # unrelated unresolved ARRAY layout is no new write profile.
                fields=list(dict.fromkeys(['data_type',exc.context.get('field','native_descriptor')]))
                unverified_arrays.append(dict(name=native.name,fields=fields,
                    error_code=exc.code,error_context=exc.context))
            else:
                if ((obj.kind!='gvt' and native_array.canonical!=native.type_text)
                        or not array_ui_type_matches(native_array,ui['data_type'])):
                    raise BridgeError('Table editor/native ARRAY element type or dimensions differ: '+native.name)
                verified_arrays.append(native.name)
            if (obj.kind=='gvt' and native.name in strict_arrays
                    and descriptor(native_array.element_type) is not None and native.initial_raw!=''):
                raise BridgeError('New ARRAY native initializer differs from the observed empty default: '+native.name)
        string_descriptor=descriptor(native.type_text) if native.type_code==2048 else None
        string_display=(string_descriptor is not None and string_descriptor.string_length==STRING_DEFAULT_LENGTH
                        and native.type_text==string_descriptor.canonical
                        and ui['data_type']=='STRING')
        if native.type_code != 128 and dtype and dtype != ui["data_type"] and not string_display:
            raise BridgeError(
                "Table editor/native data type differs: {}.".format(native.name)
            )
        if obj.kind == "gvt":
            if native.type_code == 128 and native.name in exact_array_initials and native.initial_raw != ui["initial_raw"]:
                same_initial = False
                if (native_array is not None and native.name in equivalent_scalar_initials
                        and native.initial_raw and ui['initial_raw']):
                    from autoshop_bridge.formats.offline_globals import scalar_array_explicit_initials

                    same_initial = (scalar_array_explicit_initials(native.initial_raw, native_array)
                                    == scalar_array_explicit_initials(ui['initial_raw'], native_array))
                if not same_initial:
                    raise BridgeError("Table editor/native ARRAY initial value differs: " + native.name)
            if (native.name in strict_retentions
                    and GVT_RETENTION_DISPLAY.get(native.gvt_retention()) != ui["retention"]):
                raise BridgeError("Table editor/native GVT retention differs: " + native.name)
            if (
                native.type_code in (1, 4, 16, 32, 2048, 4096, 8192)
                and native.initial_raw != ui["initial_raw"]
            ):
                raise BridgeError("Table editor/native scalar initial value differs.")
            if native.metadata["device_address_text"] != ui["device_address"]:
                raise BridgeError("Table editor/native device address differs.")
            if (
                native.metadata["address_raw"] == UNALLOCATED_ADDRESS
                and not ui["allocated_address"]
            ):
                continue  # Saved new scalar: address allocation is still pending.
            try:
                address = int(ui["allocated_address"], 16)
            except ValueError as exc:
                raise BridgeError(
                    "Unsupported table allocation address display."
                ) from exc
            if address != native.metadata["address_raw"]:
                raise BridgeError("Table editor/native allocation address differs.")
    if verified_arrays or unverified_arrays:
        return dict(status='partial' if unverified_arrays else 'verified',
                    comparison_scope='ARRAY native element/dimensions/capacity versus actual displayed data_type; hidden initializer and preview are independent observations, not asserted equal here',
                    verified_names=verified_arrays,unverified_native_fields=unverified_arrays)


def add_row(adapter, before, op, kind, complex_type=False, preflight_types=(), before_insert=None):
    """Create a verified default row, then commit the requested fields."""
    position = len(before)
    if kind == "gvt" and ("before" in op or "after" in op):
        side = "before" if "before" in op else "after"
        matches = [i for i, existing in enumerate(before) if existing["name"] == op[side]]
        if len(matches) != 1:
            raise BridgeError("GVT insertion anchor differs from the current live declaration names.")
        position = matches[0] + (side == "after")
    siblings = before[:position] + [dict(row, row=str(i + 2)) for i, row in enumerate(before[position:], position)]

    def siblings_match(rows):
        return len(rows) == len(before) + 1 and rows[:position] + rows[position + 1:] == siblings

    if position == len(before):
        actual = adapter.set_cell("#row:" + str(position + 1), "name", "", op["name"])
    else:
        actual = adapter.insert_before(before[position]["name"], op["name"], before_dispatch=before_insert)
    if not siblings_match(actual):
        raise BridgeError("New table row altered existing rows.")
    row = actual[position]
    if not row["id"].isdigit() or row["id"] in {r["id"] for r in before}:
        raise BridgeError("New table row has an invalid/duplicate ID.")
    columns = STRUCT_COLUMNS if kind == "stru" else GLOBAL_COLUMNS
    expected = {key: "" for key in columns}
    expected.update(
        row=str(position + 1), id=row["id"], name=op["name"], data_type="BOOL"
    )
    if kind == "gvt":
        expected.update(
            initial_raw="OFF",
            initial_value="OFF",
            retention="不保持",
            network="私有",
            bit_length="nBitLen:1",
            full_name=op["name"],
        )
    if row != expected:
        raise BridgeError("Unsupported new table row defaults.")
    desired = copy.deepcopy(actual)
    choices = None
    if preflight_types:
        choices = adapter.selector_choices(op["name"], "data_type", "BOOL")
        if any(choices.count(name) != 1 for name in preflight_types):
            raise BridgeError("Requested project structure is unavailable or ambiguous after the first default row; inspect unsaved buffer.")
        if adapter.grid() != desired or not adapter.dirty():
            raise BridgeError("Deferred type-selector preflight changed the first-row buffer.")

    def commit(field, old, value):
        updated = adapter.set_cell(op["name"], field, old, value)
        if (kind == "gvt" and field == "initial_value" and op["data_type"] == "REAL"
                and len(updated) == len(desired)
                and _real_initial_display_matches(value, updated[position]["initial_value"])):
            desired[position]["initial_value"] = updated[position]["initial_value"]
        if updated != desired:
            raise BridgeError(
                "New table row full readback differs after {}.".format(field)
            )

    if op["data_type"] != "BOOL":
        scalar=descriptor(op['data_type'])
        array=array_descriptor(op['data_type'])
        if array is not None:
            if kind=='gvt' and op.get('initial_value','missing') is not None:
                raise BridgeError('ARRAY additions require null IDE initialization.')
            if choices is None:choices=adapter.selector_choices(op['name'],'data_type','BOOL')
            if choices.count('ARRAY')!=1 or adapter.grid()!=desired:
                raise BridgeError('ARRAY selector differs from the verified default row.')
            updated=adapter.set_cell(op['name'],'data_type','BOOL',op['data_type'])
            if not siblings_match(updated):
                raise BridgeError('ARRAY type change altered existing table rows.')
            if not array_ui_type_matches(array,updated[position]['data_type']):
                raise BridgeError('ARRAY type selection returned a different capacity, element type or dimensions.')
            expected_row=copy.deepcopy(desired[position]);expected_row['data_type']=updated[position]['data_type']
            if kind=='gvt':
                for field in ('initial_raw','initial_value','bit_length'):expected_row[field]=updated[position][field]
            if updated[position]!=expected_row:
                raise BridgeError('ARRAY type change altered element/dimensions or unrelated new-row fields.')
            desired=updated
        elif scalar is not None and scalar.code==2048:
            updated=adapter.set_cell(op['name'],'data_type','BOOL',op['data_type'])
            if not siblings_match(updated):
                raise BridgeError('STRING type change altered existing table rows.')
            allowed_types=(scalar.canonical,'STRING') if scalar.string_length==STRING_DEFAULT_LENGTH else (scalar.canonical,)
            if updated[position]['data_type'] not in allowed_types:
                raise BridgeError('STRING type change returned an unexpected display capacity.')
            desired[position]['data_type']=updated[position]['data_type']
            if kind=='gvt':
                # The normal STRING<20> save has empty hidden/display defaults
                # and 160 bits. No structure preview or scalar integer default.
                desired[position].update(initial_raw='',initial_value='',
                                   bit_length='nBitLen:'+str(scalar.string_length*8))
            if updated!=desired:
                raise BridgeError('STRING type change altered unrelated new-row fields or defaults.')
        elif kind=='gvt' and scalar is not None and scalar.code in (4096,8192):
            # Independent V4.11.0.5 GVT saves: BYTE is eight bits and IP is
            # thirty-two bits; both expose their complete literal defaults.
            bits,initial=(8,'0') if scalar.code==8192 else (32,'192.168.1.0')
            desired[position].update(data_type=op['data_type'],initial_raw=initial,
                               initial_value=initial,bit_length='nBitLen:'+str(bits))
            updated=adapter.set_cell(op['name'],'data_type','BOOL',op['data_type'])
            if updated!=desired:
                raise BridgeError('BYTE/IP type change altered defaults, bit length or unrelated GVT fields.')
        elif complex_type:
            if kind != "gvt" or op.get("initial_value", "missing") is not None:
                raise BridgeError("Complex GVT additions require null IDE initialization.")
            if choices is None:
                choices = adapter.selector_choices(op["name"], "data_type", "BOOL")
            if choices.count(op["data_type"]) != 1 or adapter.grid() != desired:
                raise BridgeError("Complex table type selector differs from the preflight.")
            updated = adapter.set_cell(op["name"], "data_type", "BOOL", op["data_type"])
            if not siblings_match(updated):
                raise BridgeError("Complex type change altered existing table rows.")
            # These are IDE-produced opaque display fields, not inferred native
            # initializer syntax or a guessed structure layout/bit length.
            allowed = {"data_type", "initial_value", "initial_raw", "bit_length"}
            expected_row = copy.deepcopy(desired[position])
            for field in allowed:
                expected_row[field] = updated[position][field]
            if updated[position] != expected_row or updated[position]["data_type"] != op["data_type"]:
                raise BridgeError("Complex type change altered unrelated new-row fields.")
            desired = updated
        else:
            desired[position]["data_type"] = op["data_type"]
            if kind == "gvt":
                bits = 32 if op["data_type"] in ("DINT", "REAL") else 16
                desired[position].update(
                    initial_raw="0", initial_value="0", bit_length="nBitLen:" + str(bits)
                )
            if kind == "gvt" and op["data_type"] == "REAL":
                updated = adapter.set_cell(op["name"], "data_type", "BOOL", "REAL")
                if not siblings_match(updated):
                    raise BridgeError("REAL type change altered existing table rows.")
                # Native REAL archives differ between FB and GVT and the IDE
                # owns its new-row default spelling. Freeze the actual default
                # while retaining every unrelated field and the known 32 bits.
                if not _real_initial_display_matches(updated[position]["initial_raw"], updated[position]["initial_value"]):
                    raise BridgeError("REAL hidden/display initializer differs.")
                desired[position].update(initial_raw=updated[position]["initial_raw"],
                                   initial_value=updated[position]["initial_value"])
                if updated != desired:
                    raise BridgeError("REAL type change altered unrelated new-row fields.")
            else:
                commit("data_type", "BOOL", op["data_type"])
    if kind == "gvt" and not complex_type and array_descriptor(op['data_type']) is None and op["initial_value"] != desired[position]["initial_value"]:
        old = desired[position]["initial_value"]
        desired[position].update(
            initial_raw=op["initial_value"], initial_value=op["initial_value"]
        )
        commit("initial_value", old, op["initial_value"])
    if op["comment"]:
        desired[position]["comment"] = (structure_comment_display if kind == 'stru' else comment_display)(op["comment"])
        commit("comment", "", desired[position]["comment"])
    return desired


class WindowsTableSession(WindowsSession):
    def __init__(self, project, program, kind, pid=None):
        if kind not in ("stru", "gvt"):
            raise BridgeError("Unsupported table document kind.")
        self.kind = kind
        super().__init__(project, program, pid)
        # WindowsSession initializes FB column labels. Restore the actual
        # table labels after it, before any name/first-row cell operation.
        self.columns = STRUCT_COLUMNS if kind == "stru" else GLOBAL_COLUMNS

    def locate_editor(self, required=True):
        found = []
        for child in self.children(self.main):
            if (
                not self.program_title_matches(self.text(child))
                or self.class_name(self.user.GetParent(child)) != "MDIClient"
            ):
                continue
            grids = [
                h
                for h in self.children(child)
                if self.class_name(h) == "VSFlexGrid8N" and self.user.IsWindowVisible(h)
            ]
            for grid in grids:
                found.append((child, grid))
        if len(found) > 1 or (required and not found):
            raise BridgeError(
                "Expected one table document/grid; found {}.".format(len(found))
            )
        if found:
            self.program_window, self.hwnd = found[0]
        return bool(found)

    def validate_handles(self):
        self.validate_main()
        if (
            self.window_pid(self.hwnd) != self.pid
            or not self.program_title_matches(self.text(self.program_window))
            or self.class_name(self.hwnd) != "VSFlexGrid8N"
            or not self.user.IsChild(self.program_window, self.hwnd)
            or not self.user.IsWindowVisible(self.hwnd)
        ):
            raise BridgeError("Target table document/grid changed.")

    def variable_grid(self):
        self.validate_handles()
        return self.hwnd

    def validate_insert_before(self):
        if self.kind != 'gvt' or not self.text(self.main).startswith('AutoShop V4.12.0.3  '):
            raise BridgeError('Positioned declaration insertion requires the observed AutoShop V4.12.0.3 GVT editor.')

    def insert_before(self, anchor, name, *, before_dispatch=None):
        from autoshop_bridge.windows.declaration_edit import NormalDeleteDriver, open_declaration_row_menu

        self.validate_insert_before()
        menu_driver = NormalDeleteDriver(self, 'gvt')
        menu_driver.validate()
        self.restore_for_cell_edit()
        self.activate()
        grid = self.variable_grid()
        rows, inventory, context = self._read_gvt_frame_pair()
        roots = [root for root in inventory['roots'] if root['full_name'] == anchor]
        if rows is None or len(roots) != 1:
            raise BridgeError('Cannot resolve the exact positioned GVT anchor in a complete live frame.')
        root = roots[0]
        physical = root['physical_row']
        self.select_cell_for_edit(grid, anchor, 'name', anchor)
        if before_dispatch:
            before_dispatch()
        self._gvt_prepare_guard(context['identity'], context['baseline'], context['handles'], context['dirty'])
        if self.window_message(self.user.GetParent(self.program_window), 0x0229) != self.program_window:
            raise BridgeError('The positioned GVT document is no longer active.')
        popup = open_declaration_row_menu(self, grid, menu_driver._owned_popups)
        self.post(popup, 0x100, ord('I'))  # Observed Insert Row (I) in this GVT menu.
        self.post(popup, 0x101, ord('I'))

        def editors():
            return [window for window in self.children(grid)
                    if self.class_name(window).startswith('ATL:') and self.user.IsWindowVisible(window)]

        self.wait_until(lambda: not menu_driver._owned_popups() and len(editors()) == 1,
                        'positioned GVT default name editor')
        control, = editors()
        pending = self.control_text(control)
        page = self.accessible('grid_diagnostic_page', grid, offset=physical, limit=2)
        visible = page.get('raw_rows', [])
        if (page.get('profile') != 'autoshop-gvt-raw-matrix-page-v1' or page.get('stable_two_pass') is not True
                or page.get('physical_rows') != inventory['physical_rows'] + 1 or page.get('offset') != physical
                or len(visible) != 2 or any(len(row) != len(_GVT_PHYSICAL_COLUMNS) for row in visible)
                or re.fullmatch(r'var_[1-9][0-9]*', pending) is None
                or pending.casefold() in {row['full_name'].casefold() for row in inventory['roots']}
                or visible[0][1:7] != [pending, 'BOOL', 'OFF', 'OFF', '不保持', '私有']
                or visible[0][17] != pending or visible[1][17] != anchor or visible[1][11] != root['row'][11]):
            raise BridgeError('AutoShop opened an unverified inserted GVT row; inspect the editor before continuing.')
        if before_dispatch:
            before_dispatch()
        if (self.variable_grid() != grid or editors() != [control] or self.control_text(control) != pending
                or self.window_message(self.user.GetParent(self.program_window), 0x0229) != self.program_window
                or self._gvt_prepare_process_identity() != context['identity']
                or self._gvt_prepare_source_states(context['baseline']) != context['baseline']['states']):
            raise BridgeError('Target or native baseline changed before committing the inserted GVT name.')
        payload = ctypes.create_unicode_buffer(name)
        if not self.window_message(control, 0x000C, 0, ctypes.addressof(payload)) or self.control_text(control) != name:
            raise BridgeError('Inserted GVT name editor rejected the requested name.')
        self.post(control, 0x100, 13)
        self.post(control, 0x101, 13)
        self.wait_until(lambda: not self.user.IsWindowVisible(control), 'positioned GVT name commit')
        try:
            return self.grid()
        except BridgeError as exc:
            if not any(marker in str(exc) for marker in (_GVT_STALE_NUMBER_MARKER, _GVT_FLAT_NUMBER_MARKER)):
                raise
        refreshed = self._gvt_warm_viewport(inserted=dict(physical_row=physical,
                                                          physical_rows=inventory['physical_rows'] + 1, variable=name))
        return normalize_rows(refreshed, self.kind)

    def read(self):
        self.validate_handles()
        return EditorState(
            source=b"",
            modified=self.text(self.program_window).endswith("*"),
            hwnd=self.hwnd,
            pid=self.pid,
            title=self.text(self.main),
        )

    def raw_grid(self, *, allow_view_preparation=True):
        self._flat_edit_candidate = None
        self.assert_no_cell_edit()
        if self.kind == "gvt":
            self._gvt_verified_frame = None
            self.last_field_readbacks = {}
            if any(field == "data_type" for _, field in getattr(self, "_gvt_field_edits", {})):
                # Changing an ARRAY length can relocate monitor roots and leave a
                # stale type in the compact cache. Verify both actual frames.
                rows, _, _ = self._read_gvt_frame_pair()
                return rows
        try:
            return self.accessible("grid", self.variable_grid())
        except BridgeError as exc:
            if self.kind != "gvt" or getattr(self, "_gvt_root_preparing", False):
                raise
            if getattr(self, '_gvt_rename_readback', False) and _GVT_MONITOR_ORDER_MARKER in str(exc):
                report = self.accessible('grid_gvt_rename_roots', self.variable_grid())
                if not report.get('stable_two_pass') or report.get('scope') != 'physical_gvt_rename_roots':
                    raise BridgeError('GVT rename requires complete stable physical rows.')
                self.last_gvt_rename_readback = {key: value for key, value in report.items() if key != 'rows'}
                return report['rows']
            move_readback = self._gvt_move_frame_action(self.dirty()) if getattr(self, '_gvt_move_readback', None) else None
            if _GVT_STALE_NUMBER_MARKER in str(exc):
                try:
                    return self._read_flat_gvt_declarations()
                except BridgeError as flat_error:
                    if not (move_readback and _GVT_FLAT_NUMBER_MARKER in str(flat_error)):
                        raise
                    return self._read_gvt_move_roots()
            if move_readback and _GVT_MONITOR_ORDER_MARKER in str(exc):
                return self._read_gvt_move_roots()
            if _GVT_COLD_OVERLAY_MARKER in str(exc):
                if not allow_view_preparation:
                    raise
                return self._gvt_warm_viewport()
            if not any(marker in str(exc) for marker in (_GVT_MISSING_ROOT_MARKER, _GVT_FRAME_REQUIRED_MARKER)):
                raise
            try:
                raw, inventory, context = self._read_gvt_frame_pair()
            except BridgeError as frame_error:
                if allow_view_preparation and _GVT_COLD_OVERLAY_MARKER in str(frame_error):
                    return self._gvt_warm_viewport()
                raise
            if raw is not None:
                return raw
            if not allow_view_preparation:
                raise BridgeError('The live GVT root fields are incomplete without view preparation.')
            return self._prepare_gvt_read_roots(inventory, context)

    @contextmanager
    def gvt_rename_readback(self):
        previous = getattr(self, '_gvt_rename_readback', False)
        self._gvt_rename_readback = True
        self.last_gvt_rename_readback = None
        try:
            yield
        finally:
            self._gvt_rename_readback = previous

    @contextmanager
    def gvt_move_readback(self, *, after_save=False):
        previous = getattr(self, '_gvt_move_readback', None)
        self._gvt_move_readback = 'saved' if after_save else 'editing'
        try:
            yield
        finally:
            self._gvt_move_readback = previous

    def _gvt_move_frame_action(self, dirty):
        mode = getattr(self, '_gvt_move_readback', None)
        if dirty and mode == 'editing':
            return 'grid_after_gvt_move'
        if not dirty and mode == 'saved':
            return 'grid_after_gvt_move_save'
        return None

    @contextmanager
    def gvt_move_removal(self, row):
        previous = getattr(self, '_gvt_move_removed_fields', None)
        self._gvt_move_removed_fields = [row[key] for key in
            ('row', 'name', 'data_type', 'initial_raw', 'initial_value', 'retention', 'network', 'comment')]
        try:
            yield
        finally:
            self._gvt_move_removed_fields = previous

    def _read_gvt_move_roots(self):
        rows, _, _ = self._read_gvt_frame_pair()
        if rows is None:
            raise BridgeError('GVT move readback has incomplete physical root fields.')
        return rows

    def _read_flat_gvt_declarations(self):
        parent = self.user.GetParent(self.program_window)
        handles = (self.main, self.pid, self.program_window, self.hwnd)
        identity = self._gvt_prepare_process_identity()
        baseline = self._gvt_prepare_source_baseline()
        dirty = self.dirty()
        self._gvt_prepare_guard(identity, baseline, handles, dirty)
        if self.window_message(parent, 0x0229) != self.program_window:
            raise BridgeError('Flat GVT declaration readback requires the exact active tab.')
        result = self.accessible('grid_flat_declarations', self.variable_grid())
        self._gvt_prepare_guard(identity, baseline, handles, dirty)
        if self.window_message(parent, 0x0229) != self.program_window:
            raise BridgeError('Active GVT tab changed during flat declaration readback.')
        if (not isinstance(result, dict) or result.get('stable_two_pass') is not True
                or not isinstance(result.get('rows'), list) or not isinstance(result.get('display_row_numbers'), list)
                or result.get('physical_rows') != len(result['rows']) + 2
                or len(result['display_row_numbers']) != len(result['rows'])):
            raise BridgeError('Incomplete flat GVT declaration readback.')
        self.last_grid_read = dict(read_scope='declarations', declaration_layout='flat_display_sequence',
                                   physical_rows=result['physical_rows'], stable_two_pass=True,
                                   display_row_numbers=result['display_row_numbers'])
        return result['rows']

    def draft_grid(self, *, int_array_names=(), require_array_previews=False, draft_array_types=None):
        if not int_array_names:
            return self.raw_grid(allow_view_preparation=False)
        if draft_array_types:
            rows, inventory, _ = self._read_gvt_frame_pair(draft_array_types=draft_array_types)
        else:
            rows, inventory, _ = self._read_gvt_frame_pair()
        if rows is None:
            raise BridgeError('The live GVT root fields are incomplete without view preparation.')
        # The compact declaration cache may still contain the old initializer
        # after an edit, or omit it entirely for a named structure array.
        initials = {root['full_name']: root['row'][3] for root in inventory['roots']
                    if root['full_name'] in int_array_names and root['row'][4] == '...'}
        missing = set(int_array_names) - initials.keys()
        if require_array_previews and missing:
            raise BridgeError('Missing physical GVT ARRAY initializer preview: ' + ', '.join(sorted(missing)))
        column = GLOBAL_COLUMNS['initial_raw']
        name_column = GLOBAL_COLUMNS['name']
        return [dict(row, **{column: initials.get(row[name_column], '')})
                if row[name_column] in int_array_names else row for row in rows]

    @contextmanager
    def gvt_array_initial_readback(self, names):
        previous = getattr(self, '_gvt_array_initial_names', ())
        self._gvt_array_initial_names = tuple(names)
        try:
            yield
        finally:
            self._gvt_array_initial_names = previous

    def _gvt_warm_viewport(self, *, inserted=None):
        """Scroll so that AutoShop materializes its own verified physical fields."""
        dirty = inserted is not None
        if self.dirty() is not dirty or getattr(self, "_gvt_viewport_preparing", False):
            raise BridgeError("GVT viewport refresh requires its qualified dirty state and an unprepared view.")
        self._gvt_viewport_preparing = True
        record = dict(status="preparing", scroll_dispatches=0, batches=0,
                      selection_dispatched=False, native_values_used=False)
        self.last_viewport_preparation = record
        try:
            handles = (self.main, self.pid, self.program_window, self.hwnd)
            identity, baseline = self._gvt_prepare_process_identity(), self._gvt_prepare_source_baseline()
            self._gvt_prepare_guard(identity, baseline, handles, dirty)
            self.restore_for_cell_edit()
            self.activate()
            full_names = None
            while True:
                self._gvt_prepare_guard(identity, baseline, handles, dirty)
                if dirty and self.window_message(self.user.GetParent(self.program_window), 0x0229) != self.program_window:
                    raise BridgeError('GVT insert viewport refresh requires the exact active table.')
                action = "grid_refresh_inserted_viewport" if dirty else "grid_warm_viewport"
                reply = self.accessible(action, self.variable_grid(), **(inserted or {}))
                self._gvt_prepare_guard(identity, baseline, handles, dirty)
                if (not isinstance(reply, dict) or reply.get("status") != "gvt_viewport_observed"
                        or reply.get("native_values_used") is not False or reply.get("selection_dispatched") is not False
                        or not isinstance(reply.get("physical_full_names"), list)
                        or not 2 <= len(reply["physical_full_names"]) <= 10000
                        or any(not isinstance(value, str) for value in reply["physical_full_names"])
                        or type(reply.get("scroll_dispatches")) is not int or not 0 <= reply["scroll_dispatches"] <= 12
                        or type(reply.get("remaining_row")) is not int
                        or reply.get("all_roots_materialized") is not (reply["remaining_row"] == 0)
                        or not 0 <= reply["remaining_row"] < len(reply["physical_full_names"]) - 1):
                    raise BridgeError("Incomplete GVT viewport observation.")
                names = reply["physical_full_names"]
                if full_names is not None and names != full_names:
                    raise BridgeError("GVT full-name order changed between viewport steps.")
                full_names = names
                record["scroll_dispatches"] += reply["scroll_dispatches"]
                record["batches"] += 1
                if reply["all_roots_materialized"]:
                    break
                if not reply["scroll_dispatches"] or record["scroll_dispatches"] > len(names) + 18:
                    raise BridgeError("Bounded GVT viewport preparation did not complete.")
            raw = self.raw_grid()
            self._gvt_prepare_guard(identity, baseline, handles, dirty)
            record["status"] = "prepared_and_complete_grid_verified"
            self.last_grid_read["viewport_preparation"] = copy.deepcopy(record)
            return raw
        except BaseException as exc:
            record.update(status="stopped", error=str(exc))
            raise
        finally:
            self._gvt_viewport_preparing = False

    @staticmethod
    def _gvt_hybrid_frame(value):
        """Validate one explicitly unverified real MSAA frame, not native data."""
        if (not isinstance(value, dict) or value.get("schema") != 1
                or value.get("profile") != "autoshop-gvt-hybrid-frame-v1"
                or value.get("stable_two_pass") is not False or value.get("atomic_snapshot") is not False
                or value.get("native_values_used") is not False
                or type(value.get("elapsed_ms")) is not int or value["elapsed_ms"] < 0
                or not isinstance(value.get("frame"), dict)):
            raise BridgeError("Unsupported/unqualified GVT hybrid frame.")
        frame = value["frame"]
        if (set(frame) != {"physical_rows", "accessible_children", "columns", "observed_cells", "row_shapes", "inventory", "grid"}
                or type(frame["physical_rows"]) is not int or type(frame["accessible_children"]) is not int
                or not 2 <= frame["physical_rows"] <= frame["accessible_children"] <= 10000
                or frame["columns"] != list(_GVT_PHYSICAL_COLUMNS)
                or not isinstance(frame["observed_cells"], list) or not isinstance(frame["row_shapes"], list)):
            raise BridgeError("GVT hybrid frame count/columns/shape differs.")
        shapes = frame["row_shapes"]
        if shapes != [[row, 28, 18] for row in range(frame["physical_rows"])]:
            raise BridgeError("GVT hybrid frame lacks complete physical row roles/shapes.")
        cells, previous = {}, (-1, -1)
        for cell in frame["observed_cells"]:
            if (not isinstance(cell, list) or len(cell) != 5
                    or type(cell[0]) is not int or not 0 <= cell[0] < frame["physical_rows"]
                    or type(cell[1]) is not int or not 0 <= cell[1] < 18
                    or type(cell[2]) is not int or cell[2] != 29
                    or cell[3] != _GVT_PHYSICAL_COLUMNS[cell[1]] or not isinstance(cell[4], str)
                    or (cell[0], cell[1]) <= previous):
                raise BridgeError("GVT hybrid frame cell identity/order differs.")
            previous = (cell[0], cell[1]); cells[previous] = cell[4]
        if (any((row, 17) not in cells for row in range(frame["physical_rows"]))
                or any(cells.get((0, column)) != label for column, label in enumerate(_GVT_PHYSICAL_COLUMNS))
                or any((frame["physical_rows"] - 1, column) not in cells for column in range(18))):
            raise BridgeError("GVT hybrid frame is missing full-name/header/spare observations.")
        inventory = frame["inventory"]
        if (not isinstance(inventory, dict) or inventory.get("stable_two_pass") is not False
                or inventory.get("physical_rows") != frame["physical_rows"]
                or inventory.get("accessible_children") != frame["accessible_children"]):
            raise BridgeError("GVT hybrid frame inventory qualification differs.")
        inventory = WindowsTableSession._gvt_root_inventory(inventory, expected_stability=False)
        preorder, current = [], None
        for row in range(1, frame["physical_rows"] - 1):
            full = cells[(row, 17)]
            if current is not None and (full.startswith(current + "[") or full.startswith(current + ".")):
                continue
            if not full or any(mark in full for mark in (".", "[", "]", "\r", "\n", "\0")):
                raise BridgeError("GVT hybrid frame full-name branch preorder is incomplete.")
            preorder.append((row, full)); current = full
        if preorder != [(root["physical_row"], root["full_name"]) for root in inventory["roots"]]:
            raise BridgeError("GVT hybrid frame root mapping differs from complete full-name preorder.")
        spare = frame["physical_rows"] - 1
        if cells[(spare, 0)] not in ("", str(spare)) or any(cells[(spare, column)] for column in range(1, 18)):
            raise BridgeError("GVT hybrid frame final spare row is not completely blank.")
        for root in inventory["roots"]:
            if (any(cells.get((root["physical_row"], column)) != content for column, content in enumerate(root["row"]))
                    or cells.get((root["physical_row"] - 1, 17)) != root["before_full_name"]
                    or cells.get((root["physical_row"] + 1, 17)) != root["after_full_name"]):
                raise BridgeError("GVT hybrid frame root row differs from its actual cells.")
        grid = frame["grid"]
        if grid is not None:
            if (not isinstance(grid, dict) or not isinstance(grid.get("metadata"), dict)
                    or grid["metadata"].get("stable_two_pass") is not False
                    or grid["metadata"].get("atomic_snapshot") is not False
                    or any(root["missing_fields"] for root in inventory["roots"])):
                raise BridgeError("GVT hybrid frame contains an unqualified complete grid.")
        elif not any(root["missing_fields"] for root in inventory["roots"]):
            raise BridgeError("GVT hybrid frame omits its complete mapped grid.")
        return copy.deepcopy(frame)

    @staticmethod
    def _draft_array_cache_edits(frame, saved_types):
        """Use the frozen type only to qualify a stale cache during a read-only draft capture."""
        grid = frame.get('grid')
        differences = grid['metadata'].get('observed_edit_cache_differences') if grid is not None else None
        if not isinstance(differences, list):
            raise BridgeError('Missing GVT draft ARRAY cache observations.')
        verified = {}
        for item in differences:
            if (not isinstance(item, list) or len(item) != 6 or not isinstance(item[0], str)
                    or item[1] != 2 or not isinstance(item[4], str) or not isinstance(item[5], str)
                    or saved_types.get(item[0]) != item[4]):
                raise BridgeError('Unexpected GVT cache difference outside a saved ARRAY type.')
            name, _, _, _, cached, live = item
            before, after = array_descriptor(cached), array_descriptor(live)
            if (before is None or after is None or before.element_type != after.element_type
                    or len(before.dimensions) != len(after.dimensions)):
                raise BridgeError('GVT draft cache differs outside a same-rank ARRAY resize: ' + name)
            verified[name, 'data_type'] = ({cached}, live)
        return verified

    @staticmethod
    def _verify_field_readbacks(frame, edits):
        """Check the actual physical values and their compact aliases after writes."""
        grid = frame.get("grid")
        if grid is None:
            raise BridgeError("Incomplete GVT declaration grid after a field edit.")
        differences = grid["metadata"].get("observed_edit_cache_differences")
        if not isinstance(differences, list):
            raise BridgeError("Missing GVT field cache observations.")
        roots = {record["full_name"]: record for record in frame["inventory"]["roots"]}
        readbacks = {}
        verified_values = {}
        for (name, field), (_, value) in edits.items():
            if name not in roots:
                raise BridgeError("GVT physical field readback lost the confirmed declaration: " + name)
            row = roots[name]["row"]
            if field == "initial_value" and row[2] not in _GVT_PLAIN_SCALARS:
                continue  # Keep the existing hidden-cache handling for strings and complex types.
            for col, configured in _GVT_CACHE_EDIT_FIELDS.items():
                if configured != field:
                    continue
                matches = (_real_initial_display_matches(value, row[col])
                           if field == "initial_value" and row[2] == "REAL" and col == 4
                           else row[col] == value)
                if field == "data_type" and value == "STRING<128>" and row[col] == "STRING":
                    matches = True
                if not matches:
                    raise BridgeError("GVT physical field readback differs from the confirmed edit: " + name + "." + field)
                verified_values[name, col] = row[col]
            readbacks.setdefault(field, dict(verified_edits=[], cache_differences=[]))["verified_edits"].append(name)
        cells = {(cell[0], cell[1]): cell[4] for cell in frame["observed_cells"]}
        expected_differences = set()
        physical_rows = {record["physical_row"] for record in roots.values()}
        removed_alias = frame["grid"]["metadata"].get("removed_move_alias")
        for compact in range(1, len(roots) + 1):
            if compact in physical_rows or (removed_alias and compact == removed_alias[1]):
                continue
            if (compact, 1) not in cells:
                raise BridgeError("Incomplete GVT compact field observations.")
            name = cells[compact, 1]
            if not name:
                continue
            if name not in roots:
                raise BridgeError("GVT compact field row has no corresponding declaration.")
            physical = roots[name]["physical_row"]
            row = roots[name]["row"]
            for col, field in _GVT_CACHE_EDIT_FIELDS.items():
                if field == "initial_value" and row[2] not in _GVT_PLAIN_SCALARS:
                    continue
                if (compact, col) not in cells:
                    raise BridgeError("Incomplete GVT compact field observations.")
                if cells[compact, col] != row[col]:
                    expected_differences.add((name, col, compact, physical, cells[compact, col], row[col]))
        checked = set()
        for difference in differences:
            if (not isinstance(difference, list) or len(difference) != 6
                    or not isinstance(difference[0], str) or any(type(n) is not int for n in difference[1:4])
                    or any(not isinstance(value, str) for value in difference[4:])):
                raise BridgeError("Invalid GVT field cache observation.")
            name, col, compact, physical, cached, displayed = difference
            field = _GVT_CACHE_EDIT_FIELDS.get(col)
            proposal = edits.get((name, field))
            observation = tuple(difference)
            if (proposal is None or cached not in proposal[0] or displayed != verified_values.get((name, col))
                    or observation not in expected_differences or observation in checked):
                raise BridgeError("Unexpected GVT field cache mismatch outside the proved edit.")
            checked.add(observation)
            observed = [name, compact, physical, cached, displayed]
            if field == "initial_value":
                observed.append(_GVT_PHYSICAL_COLUMNS[col])
            readbacks[field]["cache_differences"].append(observed)
        if checked != expected_differences:
            raise BridgeError("GVT field cache mismatch evidence is incomplete.")
        return readbacks

    def _read_gvt_frame_pair(self, context=None, *, draft_array_types=None):
        """Two bounded complete real frames, stable across the guarded calls."""
        from autoshop_bridge.storage import sha256
        from autoshop_bridge.windows.grid_protocol import unpack_grid

        self.validate_handles(); self.assert_no_cell_edit()
        self._gvt_verified_frame = None
        if context is None:
            dirty = self.dirty()
            context = dict(handles=(self.main, self.pid, self.program_window, self.hwnd),
                           identity=self._gvt_prepare_process_identity(), baseline=self._gvt_prepare_source_baseline(),
                           dirty=dirty)
        identity, baseline, handles = context["identity"], context["baseline"], context["handles"]
        record = dict(status="observing", source="two_complete_actual_hybrid_frames", stable_two_pass=False,
                      atomic_snapshot=False, native_values_used=False, expected_dirty=context["dirty"], completed_frames=0,
                      process_identity=copy.deepcopy(identity), native_source_baseline=copy.deepcopy(baseline["states"]))
        self.last_read_frame_verification = record
        edits = getattr(self, "_gvt_field_edits", {})
        observing_draft_types = bool(draft_array_types and context['dirty'] and not edits)
        move_action = self._gvt_move_frame_action(context['dirty'])
        if edits or observing_draft_types:
            action = move_action + "_field_edit" if move_action else "grid_after_field_edit"
        else:
            action = move_action or "grid_hybrid_frame"
        removed = getattr(self, '_gvt_move_removed_fields', None)
        options = {'removed_fields': removed} if move_action and removed else {}
        frames, elapsed = [], 0
        try:
            for _ in range(2):
                self._gvt_prepare_guard(identity, baseline, handles, context["dirty"])
                value = self.accessible(action, self.variable_grid(), **options)
                self._gvt_prepare_guard(identity, baseline, handles, context["dirty"])
                frames.append(self._gvt_hybrid_frame(value)); elapsed += value["elapsed_ms"]
                record["completed_frames"] += 1
            if frames[0] != frames[1]:
                raise BridgeError("Complete GVT hybrid observations changed between the two bounded frames.")
            frame = frames[1]
            if frame["grid"] is not None:
                alias = frame["grid"]["metadata"].get("removed_move_alias")
                if alias is not None:
                    if not options or alias != [removed[1], int(removed[0])]:
                        raise BridgeError("GVT removed-root cache differs from the authenticated move source.")
                    record["removed_move_alias"] = alias
            if observing_draft_types and frame['grid'] is not None:
                observed_edits = self._draft_array_cache_edits(frame, draft_array_types)
                readbacks = self._verify_field_readbacks(frame, observed_edits)
            else:
                readbacks = self._verify_field_readbacks(frame, edits) if edits else {}
            if readbacks:
                record["field_readbacks"] = readbacks
            inventory = copy.deepcopy(frame["inventory"]); inventory["stable_two_pass"] = True
            inventory = self._gvt_root_inventory(inventory)
            record.update(status="verified", stable_two_pass=True, elapsed_ms=elapsed,
                          observed_cells=len(frame["observed_cells"]), physical_rows=frame["physical_rows"],
                          process_identity=identity, protected_source_files=len(baseline["states"]),
                          frame_sha256=sha256(json.dumps(frame, ensure_ascii=True, sort_keys=True,
                                                       separators=(",", ":")).encode("ascii")))
            if frame["grid"] is None:
                return None, inventory, context
            grid = copy.deepcopy(frame["grid"])
            grid["metadata"].update(elapsed_ms=elapsed, stable_two_pass=True, atomic_snapshot=False,
                                    verification_scope="two_complete_frames_with_process_source_and_dirty_guards")
            rows, metadata = unpack_grid(grid)
            if (metadata["physical_rows"] != inventory["physical_rows"]
                    or metadata["accessible_children"] != inventory["accessible_children"]
                    or [row.get("变量名") for row in rows] != [root["full_name"] for root in inventory["roots"]]):
                raise BridgeError("Complete GVT grid does not match the stable root inventory.")
            self._gvt_validate_reader_roots(rows, inventory["roots"], record)
            self.last_grid_read = metadata
            # A complete read supplies a one-use checkpoint for the next
            # bounded cell selection. Every dispatch still checks live values.
            self._gvt_verified_frame = dict(frame=copy.deepcopy(frame), context=copy.deepcopy(context),
                                            frame_sha256=record["frame_sha256"])
            for proof in readbacks.values():
                proof["verified_edits"].sort()
                proof.update(frame_sha256=record["frame_sha256"], stable_two_pass=True, native_values_used=False)
            self.last_field_readbacks = readbacks
            return rows, inventory, context
        except BaseException as exc:
            record.update(status="stopped", error=str(exc), stable_two_pass=False)
            raise

    @staticmethod
    def _gvt_cell_checkpoint(frame, variable, field, expected):
        """Map only an authenticated frame's actual source/display cell rows."""
        if not isinstance(variable, str) or not isinstance(expected, str) or field not in GLOBAL_COLUMNS:
            raise BridgeError("GVT cell checkpoint requires an explicit variable/field/string baseline.")
        column = _GVT_PHYSICAL_COLUMNS.index(GLOBAL_COLUMNS[field])
        roots = frame["inventory"]["roots"]
        cells = {(cell[0], cell[1]): cell[4] for cell in frame["observed_cells"]}
        spare = variable.startswith("#row:")
        if spare:
            if variable != "#row:" + str(len(roots) + 1) or field != "name":
                raise BridgeError("GVT spare selection requires the exact next declaration name cell.")
            source = display = frame["physical_rows"] - 1
        else:
            matches = [index for index, root in enumerate(roots) if root["full_name"] == variable]
            if len(matches) != 1:
                raise BridgeError("GVT checkpoint has no unique exact declaration root.")
            index = matches[0]
            metadata = frame["grid"]["metadata"]
            physical = metadata.get("physical_root_rows")
            hidden = metadata.get("hidden_initializer_rows")
            if (physical != [root["physical_row"] for root in roots]
                    or not isinstance(hidden, list) or len(hidden) != len(roots)
                    or any(type(row) is not int or not 1 <= row < frame["physical_rows"] - 1 for row in hidden)):
                raise BridgeError("GVT cell source/display mapping differs from the authenticated root inventory.")
            display = roots[index]["physical_row"]
            source = hidden[index] if column == 3 else display
        try:
            source_values = [cells[(source, index)] for index in range(18)]
            display_values = [cells[(display, index)] for index in range(18)]
            before = cells[(display - 1, 17)]
            after = cells[(display + 1, 17)] if display + 1 < frame["physical_rows"] else ""
        except KeyError as exc:
            raise BridgeError("GVT checkpoint lacks a complete actual source/display row.") from exc
        if source_values[column] != expected:
            raise BridgeError("GVT checkpoint selected field differs from its requested original value.")
        if spare:
            if source_values[0] not in ("", str(source)) or any(source_values[1:]):
                raise BridgeError("GVT spare checkpoint is not the complete actual blank boundary.")
        else:
            if display_values[17] != variable or display_values[1] != variable:
                raise BridgeError("GVT display checkpoint differs from the exact declaration root.")
            if source != display and (column != 3 or any(source_values[i] != display_values[i] for i in (1, 2, 5, 6, 7))
                                      or source_values[11] and source_values[11] != display_values[11]):
                raise BridgeError("GVT hidden initializer source is not an authenticated same-name declaration row.")
        return dict(physical_rows=frame["physical_rows"], source_row=source, display_row=display,
                    column_index=column, expected_source_row=source_values, expected_display_row=display_values,
                    before_full_name=before, after_full_name=after, variable=variable, expected=expected, spare=spare)

    def select_cell_for_edit(self, grid, variable, field, expected):
        """Select one GVT cell from a one-use complete UI frame checkpoint."""
        self.last_cell_checkpoint_selection = None
        flat = getattr(self, '_flat_edit_candidate', None)
        self._flat_edit_candidate = None
        if self.kind != "gvt":
            return super().select_cell_for_edit(grid, variable, field, expected)
        if getattr(self, "_large_gvt_edit", None) is not None:
            checkpoint, context = self._large_gvt_cell_checkpoint(grid, variable, field, expected)
            return self._select_gvt_checkpoint(grid, context, "actual_large_grid_root", None, lambda: checkpoint)
        cached = getattr(self, "_gvt_verified_frame", None)
        if cached is None and flat and field in GVT_EDITOR_FIELDS and variable in flat['rows']:
            row = flat['rows'][variable]
            if row['data_type'] in _GVT_PLAIN_SCALARS and row['id'] and row['bit_length']:
                return self._select_flat_field(grid, flat, row, field, expected)
        if cached is None:
            self.raw_grid()  # A simple layout retains its original selector.
            cached = getattr(self, "_gvt_verified_frame", None)
            if cached is None:
                return super().select_cell_for_edit(grid, variable, field, expected)
        self._gvt_verified_frame = None  # Never replay a failed/pending selection.
        return self._select_gvt_checkpoint(grid, cached["context"], "actual_complete_frame_cell_checkpoint",
                                           cached["frame_sha256"],
                                           lambda: self._gvt_cell_checkpoint(cached["frame"], variable, field, expected))

    def commit_multiline_comment(self, grid, control, variable, value):
        selection = getattr(self, 'last_cell_checkpoint_selection', None)
        if self.kind != 'gvt' or selection is None:
            return super().commit_multiline_comment(grid, control, variable, value)
        checkpoint = selection['checkpoint']
        if (selection['status'] != 'selection_verified' or checkpoint['variable'] != variable
                or checkpoint['column_index'] != _GVT_PHYSICAL_COLUMNS.index(GLOBAL_COLUMNS['comment'])
                or checkpoint['source_row'] != checkpoint['display_row'] or checkpoint['spare']):
            raise BridgeError('GVT multiline comment has no verified declaration root.')

        def check_editor():
            if (self.variable_grid() != grid or self.window_pid(control) != self.pid
                    or not self.user.IsChild(grid, control) or not self.user.IsWindowVisible(control)
                    or self.control_text(control) != value
                    or self.window_message(self.user.GetParent(self.program_window), 0x0229) != self.program_window):
                raise BridgeError('GVT comment control or pending text changed before commit.')

        for field in ('name', 'data_type', 'retention', 'network', 'device_address'):
            column = _GVT_PHYSICAL_COLUMNS.index(GLOBAL_COLUMNS[field])
            focus = dict(checkpoint, column_index=column, expected=checkpoint['expected_display_row'][column])
            check_editor()
            observed = self.accessible('grid_cell_step', grid, step='observe', **focus)
            if observed['stop']:
                raise BridgeError('GVT multiline comment lost its verified declaration root before commit.')
            if not observed['visible_observed'] or observed['selection_verified']:
                continue
            check_editor()
            clicked = self.accessible('grid_cell_step', grid, step='select_once', **focus)
            if clicked['stop'] or not clicked['selection_dispatched_once']:
                raise BridgeError('GVT multiline comment focus change did not dispatch once.')
            return
        raise BridgeError('GVT multiline comment has no visible focus target in the same declaration.')

    def _select_gvt_checkpoint(self, grid, context, source, frame_sha256, checkpoint_builder, *, observe_only=False):
        identity, baseline, handles = context["identity"], context["baseline"], context["handles"]
        record = dict(status="selecting", source=source, native_values_used=False, frame_sha256=frame_sha256,
                      expected_dirty=context["dirty"], checkpoint_consumed_once=True, steps=[])
        self.last_cell_checkpoint_selection = record
        try:
            self._gvt_prepare_guard(identity, baseline, handles, context["dirty"])
            if grid != self.hwnd:
                raise BridgeError("GVT selection grid differs from its authenticated handle.")
            checkpoint = checkpoint_builder()
            record["checkpoint"] = copy.deepcopy(checkpoint)
            step, clicked, reveals = "observe", False, 0
            while True:
                self._gvt_prepare_guard(identity, baseline, handles, context["dirty"])
                receipt = self.accessible("grid_cell_step", self.variable_grid(), step=step, **checkpoint)
                record["steps"].append(copy.deepcopy(receipt))
                self._gvt_prepare_guard(identity, baseline, handles, context["dirty"])
                if (not isinstance(receipt, dict) or receipt.get("status") != "grid_cell_checkpoint_step"
                        or receipt.get("step") != step or receipt.get("stop") is not False
                        or receipt.get("post_guard_error") is not None or receipt.get("native_values_used") is not False
                        or receipt.get("global_preorder_verified") is not False
                        or any(receipt.get(key) != checkpoint[key] for key in (
                            "physical_rows", "source_row", "display_row", "column_index", "variable", "expected", "spare"))
                        or receipt.get("source_values") != checkpoint["expected_source_row"]
                        or receipt.get("display_values") != checkpoint["expected_display_row"]):
                    raise BridgeError("GVT cell checkpoint actual row/identity/guard receipt differs.")
                scroll, click = receipt.get("scroll_dispatched_once"), receipt.get("selection_dispatched_once")
                phase = ("scroll_dispatched" if scroll else "visible_observed") if step == "reveal_one" else (
                    ("selection_dispatched" if click else "already_selected_observed") if step == "select_once" else "observed")
                if (type(scroll) is not bool or type(click) is not bool or scroll and click
                        or type(receipt.get("visible_observed")) is not bool
                        or type(receipt.get("selection_verified")) is not bool
                        or receipt.get("needs_observe") is not (scroll or click)
                        or receipt.get("phase") != phase or scroll and step != "reveal_one"
                        or click and step != "select_once"):
                    raise BridgeError("GVT cell selection dispatch receipt differs.")
                if observe_only and not receipt['selection_verified']:
                    raise BridgeError('Flat GVT cell lost its selection before F2.')
                if scroll or click:
                    step = "observe"  # Dispatch never permits immediate F2.
                    continue
                if receipt["selection_verified"]:
                    if not receipt["visible_observed"]:
                        raise BridgeError("GVT selected cell has no verified visible geometry.")
                    record.update(status="selection_verified", selected_from_actual_checkpoint=True)
                    return None  # Existing begin_cell owns F2 and inline-text validation.
                if clicked:
                    raise BridgeError("GVT cell selection is still pending after one click; do not repeat.")
                if receipt["visible_observed"]:
                    step, clicked = "select_once", True
                else:
                    reveals += 1
                    if reveals > checkpoint["physical_rows"] + len(_GVT_PHYSICAL_COLUMNS):
                        raise BridgeError("Bounded GVT checkpoint reveal did not expose its actual cell.")
                    step = "reveal_one"
        except BaseException as exc:
            record.update(status="stopped", error=str(exc), selected_from_actual_checkpoint=False)
            raise

    def _gvt_prepare_process_identity(self):
        """Reuse the existing read-only process/start/liveness observation."""
        import ctypes
        from types import SimpleNamespace
        from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver

        self.kernel.GetProcessTimes.argtypes = [self.types.HANDLE] + [ctypes.POINTER(self.types.FILETIME)] * 4
        self.kernel.WaitForSingleObject.argtypes = [self.types.HANDLE, self.types.DWORD]
        self.kernel.WaitForSingleObject.restype = self.types.DWORD
        self.kernel.GetExitCodeProcess.argtypes = [self.types.HANDLE, ctypes.POINTER(self.types.DWORD)]
        self.kernel.GetExitCodeProcess.restype = self.types.BOOL
        return WindowsProjectDriver._identity(SimpleNamespace(a=self, c=ctypes, w=self.types))

    def _gvt_prepare_source_baseline(self):
        from autoshop_bridge.projects.inventory import scan, member_path
        from autoshop_bridge.projects.registration_evidence import SOURCE_SUFFIXES

        inventory = scan(Path(self.project))  # Retains any active registration scope/provider.
        directory = Path(inventory["project"])
        matches = [row for row in inventory["files"] if row.get("kind") == "global_variables"
                   and (row.get("name") == self.program or Path(row.get("file", "")).stem == self.program)]
        if len(matches) != 1:
            raise BridgeError("Root preparation requires one exact registered GVT target.")
        target = directory.joinpath(*member_path(matches[0]["file"]))
        registered = [directory.joinpath(*member_path(row["file"])) for row in inventory["files"]
                      if row.get("file") and Path(row["file"]).suffix.lower() in SOURCE_SUFFIXES]
        baseline = dict(directory=directory, registered=registered, target=target)
        baseline["states"] = self._gvt_prepare_source_states(baseline)
        key = target.relative_to(directory).as_posix()
        if baseline["states"].get(key, {}).get("state") != "readable":
            raise BridgeError("Root preparation requires a readable target native baseline.")
        return baseline

    def _gvt_prepare_source_states(self, baseline):
        from autoshop_bridge.projects.inventory import bounded_read
        from autoshop_bridge.projects.registration_evidence import SOURCE_SUFFIXES
        from autoshop_bridge.storage import sha256

        directory = baseline["directory"]
        paths = set(baseline["registered"])
        paths.update(path for path in directory.iterdir() if path.suffix.lower() in SOURCE_SUFFIXES)
        result = {}
        for path in sorted(paths):
            key = path.relative_to(directory).as_posix()
            # Check original components before resolve can hide a junction.
            for component in (path, *path.parents):
                if component == directory.parent:
                    break
                if not component.exists() and not component.is_symlink():
                    continue
                info = component.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise BridgeError("Root preparation source traverses a reparse point.")
            if directory.resolve() not in path.resolve().parents:
                raise BridgeError("Root preparation source resolves outside the project.")
            if not path.exists():
                result[key] = dict(state="missing")
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise BridgeError("Root preparation source is not a unique regular file.")
            try:
                raw = bounded_read(path)
            except OSError:
                # Unrelated locked inputs are not parsed or newly qualified.
                result[key] = dict(state="unreadable", size=info.st_size, mtime_ns=info.st_mtime_ns)
            else:
                after = path.stat()
                if (info.st_size, info.st_mtime_ns, info.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                    raise BridgeError("Root preparation source changed while reading.")
                result[key] = dict(state="readable", sha256=sha256(raw))
        return result

    def _gvt_prepare_guard(self, identity, baseline, handles, expected_dirty=False):
        self.validate_handles()
        self.assert_no_cell_edit()
        if (self.main, self.pid, self.program_window, self.hwnd) != handles:
            raise BridgeError("Root preparation target handles changed.")
        if self.dirty() is not expected_dirty:
            raise BridgeError("GVT observation/preparation dirty state changed.")
        if self._gvt_prepare_process_identity() != identity:
            raise BridgeError("Root preparation process/start identity changed.")
        if self._gvt_prepare_source_states(baseline) != baseline["states"]:
            raise BridgeError("Root preparation native/source baseline changed.")

    @staticmethod
    def _gvt_root_inventory(value, expected_stability=True):
        if (not isinstance(value, dict) or value.get("schema") != 1
                or value.get("profile") != "autoshop-gvt-root-inventory-v1"
                or value.get("columns") != list(_GVT_PHYSICAL_COLUMNS)
                or value.get("root_preorder_complete") is not True
                or value.get("stable_two_pass") is not expected_stability or value.get("native_values_used") is not False
                or type(value.get("physical_rows")) is not int
                or type(value.get("accessible_children")) is not int
                or not 2 <= value["physical_rows"] <= value["accessible_children"] <= 10000
                or not isinstance(value.get("roots"), list) or len(value["roots"]) > 4096):
            raise BridgeError("Unsupported/incomplete GVT root inventory.")
        names, positions, ids = set(), set(), set()
        for root in value["roots"]:
            if (not isinstance(root, dict) or type(root.get("physical_row")) is not int
                    or not 1 <= root["physical_row"] < value["physical_rows"] - 1
                    or root["physical_row"] in positions or root["physical_row"] <= max(positions, default=0)
                    or not isinstance(root.get("row"), list) or len(root["row"]) != 18
                    or not all(isinstance(cell, str) for cell in root["row"])
                    or not isinstance(root.get("full_name"), str) or not root["full_name"]
                    or any(mark in root["full_name"] for mark in (".", "[", "]"))
                    or root["full_name"].casefold() in names
                    or root["row"][17] != root["full_name"]
                    or root["row"][1] not in ("", root["full_name"])
                    or not isinstance(root.get("before_full_name"), str)
                    or not isinstance(root.get("after_full_name"), str)):
                raise BridgeError("Invalid/duplicate GVT root checkpoint.")
            names.add(root["full_name"].casefold()); positions.add(root["physical_row"])
            row = root["row"]
            missing = [_GVT_PHYSICAL_COLUMNS[index] for index in _GVT_REQUIRED_ROOT_FIELDS if not row[index]]
            if (root.get("missing_fields") != missing or root.get("complete_root_fields") is not (not missing)
                    or row[0] not in ("", str(root["physical_row"]))):
                raise BridgeError("GVT root inventory missing-field/sequence checkpoint differs.")
            if row[11]:
                if not re.fullmatch(r"[1-9][0-9]*", row[11]) or int(row[11]) in ids:
                    raise BridgeError("Invalid/duplicate actual GVT root ID.")
                ids.add(int(row[11]))
            if row[10] and not re.fullmatch(r"nBitLen:[1-9][0-9]*", row[10]):
                raise BridgeError("Invalid actual GVT root bit length.")
        return copy.deepcopy(value)

    @staticmethod
    def _gvt_validate_reader_roots(raw, roots, record):
        actual = normalize_rows(raw, "gvt")
        if ([row["name"] for row in actual] != [root["full_name"] for root in roots]
                or [row["row"] for row in actual] != [str(index + 1) for index in range(len(roots))]):
            raise BridgeError("Complete GVT reader root order/count differs from inventory.")
        keys = {label: key for key, label in GLOBAL_COLUMNS.items()}
        for root, row in zip(roots, actual):
            for index, label in enumerate(_GVT_PHYSICAL_COLUMNS):
                if index == 3 and root["row"][2] not in _GVT_PLAIN_SCALARS:
                    # The normal reader independently authenticates its mapped
                    # declaration-cache hidden value; physical complex roots
                    # may expose a different actual expanded display preview.
                    record.setdefault("complex_initializer_observations", []).append(dict(
                        name=root["full_name"], physical_root_hidden=root["row"][3],
                        declaration_hidden=row["initial_raw"], equality_asserted=False))
                    continue
                if index and root["row"][index] and row[keys[label]] != root["row"][index]:
                    raise BridgeError("Complete GVT reader differs from an observed root field.")

    def _prepare_gvt_read_roots(self, inventory=None, context=None):
        """Observe bounded ordinary view preparation, then rerun the full reader."""
        record = dict(status="preparing", source="actual_root_inventory_and_bounded_view_steps",
                      native_values_used=False, steps=[], materialized_fields=[], target_names=[])
        self.last_read_row_preparation = record
        self._gvt_root_preparing = True
        try:
            self.validate_handles(); self.assert_no_cell_edit()
            if self.dirty():
                raise BridgeError("Cannot prepare cold GVT root fields with unsaved changes.")
            if context is None:
                context = dict(handles=(self.main, self.pid, self.program_window, self.hwnd),
                               identity=self._gvt_prepare_process_identity(), baseline=self._gvt_prepare_source_baseline(), dirty=False)
            handles, identity, baseline = context["handles"], context["identity"], context["baseline"]
            self._gvt_prepare_guard(identity, baseline, handles)
            if inventory is None:
                _, inventory, _ = self._read_gvt_frame_pair(context)
            inventory = self._gvt_root_inventory(inventory)
            self._gvt_prepare_guard(identity, baseline, handles)
            roots = inventory["roots"]
            record.update(process_identity=identity, physical_rows=inventory["physical_rows"],
                          root_count=len(roots), protected_source_files=len(baseline["states"]),
                          native_source_baseline=copy.deepcopy(baseline["states"]),
                          complete_inventory_verified=True)
            if any(root["missing_fields"] for root in roots):
                # Only the identified cold-field path may expose/activate the
                # clean document for ordinary painting. Warm reads keep focus.
                self.restore_for_cell_edit()
                self.activate()
                self._gvt_prepare_guard(identity, baseline, handles)
                record["view_restored_and_activated_once"] = True
            for root in roots:
                expected = root["row"]
                if all(expected[index] != "" for index in _GVT_REQUIRED_ROOT_FIELDS):
                    continue
                record["target_names"].append(root["full_name"])
                step, selected, reveals = "observe", False, 0
                while True:
                    self._gvt_prepare_guard(identity, baseline, handles)
                    other_ids = [int(other["row"][11]) for other in roots
                                 if other is not root and other["row"][11]]
                    observed = self.accessible("grid_prepare_root_step", self.variable_grid(),
                        physical_rows=inventory["physical_rows"], physical_row=root["physical_row"],
                        expected_row=expected, before_full_name=root["before_full_name"],
                        after_full_name=root["after_full_name"], step=step, known_other_ids=other_ids)
                    record["steps"].append(copy.deepcopy(observed))
                    self._gvt_prepare_guard(identity, baseline, handles)
                    if (not isinstance(observed, dict) or observed.get("status") != "physical_root_preparation_step"
                            or observed.get("step") != step or observed.get("physical_row") != root["physical_row"]
                            or observed.get("physical_rows") != inventory["physical_rows"]
                            or observed.get("full_name") != root["full_name"] or observed.get("stop") is not False
                            or observed.get("post_guard_error") is not None or observed.get("native_values_used") is not False
                            or observed.get("nonempty_fields_preserved") is not True
                            or observed.get("known_id_conflicts_checked") is not True):
                        raise BridgeError("GVT root preparation step identity/guard receipt differs.")
                    row = observed.get("observed_row")
                    if (not isinstance(row, list) or len(row) != 18 or not all(isinstance(cell, str) for cell in row)
                            or row[17] != root["full_name"] or row[1] not in ("", root["full_name"])
                            or row[0] not in ("", str(root["physical_row"]))):
                        raise BridgeError("GVT root preparation returned an incomplete actual row.")
                    for index, (before, after) in enumerate(zip(expected, row)):
                        if before and before != after:
                            raise BridgeError("GVT root preparation changed a frozen nonempty field.")
                        if not before and after:
                            record["materialized_fields"].append(dict(name=root["full_name"],
                                column=_GVT_PHYSICAL_COLUMNS[index], before=before, after=after))
                    if row[11] and (not re.fullmatch(r"[1-9][0-9]*", row[11]) or int(row[11]) in other_ids):
                        raise BridgeError("GVT root preparation returned an invalid/duplicate actual ID.")
                    if row[10] and not re.fullmatch(r"nBitLen:[1-9][0-9]*", row[10]):
                        raise BridgeError("GVT root preparation returned invalid actual bit length.")
                    expected = root["row"] = list(row)
                    scroll, click = observed.get("scroll_dispatched_once"), observed.get("selection_dispatched_once")
                    phase = ("scroll_dispatched" if scroll else "visible_observed") if step == "reveal_one" else (
                        ("selection_dispatched" if click else "already_selected_observed") if step == "select_once" else "observed")
                    if (type(scroll) is not bool or type(click) is not bool or scroll and click
                            or type(observed.get("visible_observed")) is not bool
                            or type(observed.get("selection_verified")) is not bool
                            or observed.get("phase") != phase
                            or observed.get("needs_observe") is not (scroll or click)
                            or scroll and step != "reveal_one" or click and step != "select_once"):
                        raise BridgeError("GVT root preparation dispatch receipt differs.")
                    complete = all(row[index] != "" for index in _GVT_REQUIRED_ROOT_FIELDS)
                    if observed.get("complete_root_fields") is not complete:
                        raise BridgeError("GVT root preparation completion receipt differs.")
                    if scroll or click:
                        step = "observe"  # A dispatch never proves asynchronous completion.
                        continue
                    if complete:
                        break
                    if selected:
                        raise BridgeError("GVT root fields remain incomplete after one name selection; do not repeat.")
                    if observed.get("visible_observed") is True:
                        step, selected = "select_once", True
                    else:
                        reveals += 1
                        if reveals > inventory["physical_rows"] + len(_GVT_PHYSICAL_COLUMNS):
                            raise BridgeError("Bounded GVT root reveal did not expose complete fields.")
                        step = "reveal_one"
            self._gvt_prepare_guard(identity, baseline, handles)
            raw, _, _ = self._read_gvt_frame_pair(context)
            if raw is None:
                raise BridgeError("GVT root fields are still incomplete after preparation; do not repeat.")
            self._gvt_prepare_guard(identity, baseline, handles)
            self._gvt_validate_reader_roots(raw, roots, record)
            record["status"] = "prepared_and_complete_grid_verified"
            record["complete_reader_rerun"] = True
            return raw
        except BaseException as exc:
            record.update(status="stopped", error=str(exc), complete_reader_rerun=False)
            raise
        finally:
            self._gvt_root_preparing = False

    def grid(self):
        self._flat_edit_candidate = None
        names = getattr(self, '_gvt_array_initial_names', ())
        raw = self.draft_grid(int_array_names=names, require_array_previews=True) if names else self.raw_grid()
        rows = normalize_rows(raw, self.kind)
        prepared = getattr(self, "_large_gvt_edit", None)
        if prepared is not None:
            metadata = self.last_grid_read
            if (metadata.get("physical_rows") != prepared["physical_rows"]
                    or metadata.get("physical_root_rows") != prepared["positions"] or len(rows) != len(prepared["before"])):
                raise BridgeError("Large GVT declaration positions changed during field editing.")
            for row, before in zip(rows, prepared["before"]):
                if any(row[key] != before[key] for key in ("name", "full_name", "data_type")):
                    raise BridgeError("Large GVT declaration identity changed during field editing.")
                for key in ("id", "bit_length"):
                    if not row[key]:
                        row[key] = before[key]  # May be hidden again after moving the viewport.
            prepared["current"] = copy.deepcopy(rows)
        elif getattr(self, '_flat_edit_guard', None) and self._flat_field_layout(rows):
            self._flat_edit_candidate = dict(rows={row['name']: row.copy() for row in rows}, dirty=self.dirty())
        return rows

    def _flat_field_layout(self, rows):
        frame = self.last_grid_read or {}
        return (self.kind == 'gvt' and frame.get('watch_joined_by_name') is True
                and frame.get('declaration_value_source') == 'name_joined_live_overrides'
                and frame.get('appended_live_declaration_rows') == frame.get('expanded_monitor_rows') == 0
                and frame.get('physical_rows') == len(rows) + 2
                and frame.get('live_declaration_rows') == frame.get('declaration_rows') == len(rows)
                and len(rows) >= 32 and frame.get('accessible_children') == len(rows) + 20 <= 1024
                and all(row['name'] == row['full_name'] and row['row'] == str(i)
                        for i, row in enumerate(rows, 1)))

    def _select_flat_field(self, grid, flat, row, field, expected):
        """Previous read supplies expectations only. Recheck live order and the selected row."""
        from autoshop_bridge.windows.gvt_member_editor import _physical_names

        context = dict(self._flat_edit_guard, dirty=flat['dirty'])

        def guard():
            self._gvt_prepare_guard(context['identity'], context['baseline'], context['handles'], context['dirty'])
            mdi = self.user.GetParent(self.program_window)
            if grid != self.hwnd or self.window_message(mdi, 0x0229) != self.program_window:
                raise BridgeError('Flat GVT selection requires the original active grid.')

        guard()
        if row[field] != expected:
            raise BridgeError('Flat GVT cell baseline differs from the last complete read.')
        names = _physical_names(self, grid)
        guard()
        if names[1:-1] != list(flat['rows']):
            raise BridgeError('Flat GVT physical name order changed before selection.')
        number = int(row['row'])
        cells = {label: row[key] for key, label in GLOBAL_COLUMNS.items()}
        values = [cells[label] for label in _GVT_PHYSICAL_COLUMNS]
        checkpoint = dict(physical_rows=len(names), source_row=number, display_row=number,
                          column_index=_GVT_PHYSICAL_COLUMNS.index(GLOBAL_COLUMNS[field]),
                          expected_source_row=values, expected_display_row=values,
                          before_full_name=names[number - 1], after_full_name=names[number + 1],
                          variable=row['name'], expected=expected, spare=False)
        # Original selector resolves logical and physical identity before and after its click.
        super().select_cell_for_edit(grid, row['name'], field, expected)
        guard()
        self._select_gvt_checkpoint(grid, context, 'flat_verified_selection', None,
                                    lambda: checkpoint, observe_only=True)
        self.last_cell_checkpoint_selection = None  # Retain ordinary multiline comment handling.
        guard()

    def prepare_large_field_edit_rows(self, rows):
        frame = self.last_grid_read or {}
        self._flat_edit_guard = self._flat_edit_candidate = None
        if self._flat_field_layout(rows):
            self._flat_edit_guard = dict(identity=self._gvt_prepare_process_identity(),
                                         baseline=self._gvt_prepare_source_baseline(),
                                         handles=(self.main, self.pid, self.program_window, self.hwnd))
            return None  # Still prepare any missing actual IDs and lengths.
        if self.kind != "gvt" or frame.get("accessible_children", 0) <= 1024 or not frame.get("physical_root_rows"):
            return None
        positions = frame["physical_root_rows"]
        count = frame.get("physical_rows")
        if (not isinstance(positions, list) or len(positions) != len(rows) or type(count) is not int
                or any(type(row) is not int or not 1 <= row < count - 1 for row in positions)
                or positions != sorted(set(positions))):
            raise BridgeError("Large GVT edit requires one ordered physical root per declaration.")
        if frame.get("unmaterialized_roots"):
            raw = [{label: row[key] for key, label in GLOBAL_COLUMNS.items()} for row in rows]
            complete = normalize_rows(self._read_unmaterialized_gvt_fields(raw, frame), self.kind)
        else:
            complete = rows
        if (any(not re.fullmatch(r"[1-9][0-9]*", row["id"])
                or not re.fullmatch(r"nBitLen:[1-9][0-9]*", row["bit_length"]) for row in complete)
                or len({row["id"] for row in complete}) != len(complete)):
            raise BridgeError("Large GVT edit requires complete declaration ID and length evidence.")
        self._large_gvt_edit = dict(before=copy.deepcopy(complete), current=copy.deepcopy(complete),
                                    physical_rows=count, positions=positions.copy())
        return complete

    def _large_gvt_cell_checkpoint(self, grid, name, field, expected):
        if field not in GVT_EDITOR_FIELDS or grid != self.variable_grid():
            raise BridgeError("Large GVT field selection requires the exact prepared grid and editable field.")
        prepared = self._large_gvt_edit
        matches = [(i, row) for i, row in enumerate(prepared["current"]) if row["name"] == name]
        if len(matches) != 1 or matches[0][1][field] != expected:
            raise BridgeError("Large GVT field baseline differs from the prepared declaration.")
        index, original = matches[0]
        physical, physical_rows = prepared["positions"][index], prepared["physical_rows"]
        context = dict(identity=self._gvt_prepare_process_identity(), baseline=self._gvt_prepare_source_baseline(),
                       handles=(self.main, self.pid, self.program_window, self.hwnd), dirty=self.dirty())

        def guard():
            self._gvt_prepare_guard(context["identity"], context["baseline"], context["handles"], context["dirty"])
            if self.window_message(self.user.GetParent(self.program_window), 0x0229) != self.program_window:
                raise BridgeError("Large GVT field selection requires the exact active document.")

        guard()
        observed = self.accessible("gvt_name_selection", grid, step="edit_materialize", row=physical,
                                   physical_rows=physical_rows, variable=name, before_full="", after_full="")
        guard()
        raw = {label: original[key] for key, label in GLOBAL_COLUMNS.items()}
        _materialized_global_fields(raw, observed, name, physical, physical_rows)
        column = _GVT_PHYSICAL_COLUMNS.index(GLOBAL_COLUMNS[field])
        values = observed["values"]
        before_full, after_full = observed.get("before_full_name"), observed.get("after_full_name")
        if values[column] != expected or not isinstance(before_full, str) or not isinstance(after_full, str):
            raise BridgeError("Live large GVT field or adjacent row baseline differs.")
        return dict(physical_rows=physical_rows, source_row=physical, display_row=physical, column_index=column,
                    expected_source_row=values, expected_display_row=values, before_full_name=before_full,
                    after_full_name=after_full, variable=name, expected=expected, spare=False), context

    def read_complete_grid(self):
        rows = self.raw_grid()
        if self.kind == "gvt":
            frame = self.last_grid_read or {}
            if frame.get("unmaterialized_roots"):
                rows = self._read_unmaterialized_gvt_fields(rows, frame)
        return normalize_rows(rows, self.kind)

    def _read_unmaterialized_gvt_fields(self, rows, frame):
        if self.dirty():
            raise BridgeError("Complete large GVT readback requires a clean table before moving its view.")
        result = copy.deepcopy(rows)
        self.restore_for_cell_edit()
        self.activate()
        identity = self._gvt_prepare_process_identity()
        baseline = self._gvt_prepare_source_baseline()
        handles = (self.main, self.pid, self.program_window, self.hwnd)
        physical_rows = frame["physical_rows"]
        positions, observations = set(), []

        def guard():
            self._gvt_prepare_guard(identity, baseline, handles)
            mdi = self.user.GetParent(self.program_window)
            if self.window_message(mdi, 0x0229) != self.program_window:
                raise BridgeError("Large GVT field readback requires the exact active document.")

        for root in frame["unmaterialized_roots"]:
            if not isinstance(root, dict):
                raise BridgeError("Invalid GVT root materialization checkpoint.")
            index, physical = root.get("declaration_index"), root.get("row")
            if (type(index) is not int or not 0 <= index < len(rows) or index in positions
                    or type(physical) is not int or not 1 <= physical < physical_rows - 1
                    or root.get("name") != rows[index]["变量名"] or rows[index]["全名称"] != root["name"]
                    or any(not isinstance(root.get(key), str) for key in ("before_full", "after_full"))
                    or all(rows[index][key] for key in ("长度", "ID"))):
                raise BridgeError("Incomplete or inconsistent GVT root materialization checkpoint.")
            positions.add(index)
            guard()
            name = root["name"]
            observed = self.accessible("gvt_name_selection", self.variable_grid(), step="materialize",
                                       row=physical, physical_rows=physical_rows, variable=name,
                                       before_full=root["before_full"], after_full=root["after_full"])
            guard()
            fields = _materialized_global_fields(rows[index], observed, name, physical, physical_rows)
            result[index].update(fields)
            observations.append(dict(name=name, physical_row=physical, fields=fields,
                                     scroll_dispatches=observed["scroll_dispatches"]))
        ids = [row["ID"] for row in result]
        if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[1-9][0-9]*", value) for value in ids):
            raise BridgeError("Large GVT declaration IDs are missing or duplicated after observation.")
        guard()
        verified = self.raw_grid()
        guard()
        if not _same_global_declarations(result, verified):
            raise BridgeError("Large GVT declaration fields changed across complete readback.")
        self.last_grid_read = copy.deepcopy(frame)
        self.last_grid_read["root_field_readback"] = dict(
            status="all_root_fields_observed", records=observations, native_values_used=False,
            selection_dispatched=False, atomic_snapshot=False,
        )
        return result

    def large_gvt_navigation_size(self):
        self.assert_no_cell_edit()
        info = self.accessible('grid_columns', self.variable_grid())
        size = info.get('accessible_children') if isinstance(info, dict) else None
        if type(size) is not int or not 2 <= size <= 10000:
            raise BridgeError('Invalid variable-grid size for declaration navigation.')
        if size <= 1024:
            return None
        if info.get('columns') != list(_GVT_PHYSICAL_COLUMNS):
            raise BridgeError('Large GVT navigation requires the observed monitor-grid columns.')
        return size

    def set_cell(self, variable, field, expected, value):
        scalar = descriptor(expected) if field == "data_type" else None
        read_type = field == "data_type" and (scalar is None or scalar.string_length is not None)
        if self.kind != "gvt" or (field not in GVT_EDITOR_FIELDS and not read_type):
            return super().set_cell(variable, field, expected, value)
        self.write_cell(variable, field, expected, value)
        # write_cell confirms the cell and inline text, then observes the
        # inline control closing. The complete frames must prove the new value.
        if not hasattr(self, "_gvt_field_edits"):
            self._gvt_field_edits = {}
        key = (variable, field)
        prior, _ = self._gvt_field_edits.get(key, (set(), expected))
        self._gvt_field_edits[key] = (prior | {expected}, value)
        return self.grid()

    def prepare_edit_rows(self, rows=None, *, positioned=False):
        """Materialize sparse old GVT metadata from the actual visible grid.

        Positional insertion can prepare the whole table by scrolling before
        selecting an anchor. Other edits retain their targeted name selection.
        Only empty ID and bit-length fields may become known.
        """
        current=copy.deepcopy(self.grid() if rows is None else rows)
        record=dict(status='not_required',source='actual_name_cell_and_complete_grid',
                    native_values_used=False,targeted_names=[],materialized_fields=[])
        self.last_edit_row_preparation=record
        if self.kind!='gvt' or not current:return current
        missing=[row['name'] for row in current if row['id']=='' or row['bit_length']=='']
        if not missing:return current
        if self.dirty():raise BridgeError('Cannot prepare existing table metadata with unsaved changes.')
        record['status']='preparing'
        if positioned:
            record['source'] = 'actual_viewport_and_complete_grid'
            observed = normalize_rows(self._gvt_warm_viewport(), 'gvt')
            record['viewport'] = copy.deepcopy(self.last_viewport_preparation)
            current = verify_prepared_gvt_rows(current, observed, record, self.dirty())
        else:
            self.restore_for_cell_edit()
            self.activate()
            for name in missing:
                previous=next(row for row in current if row['name']==name)
                if previous['id']!='' and previous['bit_length']!='':continue
                self.assert_no_cell_edit()
                selected=self.accessible('select_verified_cell',self.variable_grid(),
                                         variable=name,column=GLOBAL_COLUMNS['name'],expected=name)
                if selected!='selection_verified':
                    raise BridgeError('Existing declaration name was not verified during metadata preparation.')
                record['targeted_names'].append(name)
                current = verify_prepared_gvt_rows(current, self.grid(), record, self.dirty())
                target=next(row for row in current if row['name']==name)
                if target['id']=='' or target['bit_length']=='':
                    raise BridgeError('Could not materialize complete existing declaration metadata from the GUI before writing: '+name)
        if any(row['id']=='' or row['bit_length']=='' for row in current):
            raise BridgeError('Existing declaration metadata is still incomplete before writing.')
        if len({row['id'] for row in current})!=len(current):
            raise BridgeError('Duplicate declaration IDs after actual metadata preparation.')
        record['status']='prepared_from_actual_grid'
        return current
