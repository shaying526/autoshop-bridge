"""Plan, apply and verify supported ladder network operations."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import uuid

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import fb, instances, ladder_network as layout, st
from autoshop_bridge.projects import inventory, litest_registration, registration_baseline, registration_evidence
from autoshop_bridge.projects.offline_guard import exclusive_hcp, exclusive_project_file, read_locked
from autoshop_bridge.workflows.offline import _digest, _no_links, _outside, _replace
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot, _write_existing
from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes


require = layout.require
PLAN_FIELDS = {"schema", "profile", "mode", "project", "program", "target", "request",
               "files", "candidate_sha256", "network", "registration", "editor"}
STANDALONE_EDITS = {
    layout.MC_RUNG_PROFILE: (layout.insert_mc_rung, layout.verify_mc_rung),
    layout.CALL_PROFILE: (layout.append_call, layout.verify_call),
    layout.INSERT_NETWORK_PROFILE: (layout.insert_network, layout.verify_insert_network),
    layout.NETWORK_TITLE_PROFILE: (layout.set_network_title, layout.network_title_readback),
    layout.DELETE_PROFILE: (layout.delete, layout.verify_deletion),
    layout.INSERT_CALL_PROFILE: (layout.insert_call, layout.verify_insert_call),
    layout.SET_CALL_TARGET_PROFILE: (layout.set_call_target, layout.verify_call_target),
    layout.CONTACT_PROFILE: (layout.set_contact, layout.contact_readback),
    layout.OPERAND_PROFILE: (layout.set_operand, layout.operand_readback),
    layout.EMBEDDED_PROFILE: (layout.replace_embedded_st, layout.embedded_readback),
    layout.COIL_PROFILE: (layout.insert_coil_rung, layout.verify_coil_rung),
    layout.TONR_PROFILE: (layout.insert_timer_rung, layout.verify_insert_timer),
    layout.TONR_PIN_PROFILE: (layout.set_timer_pin, layout.verify_timer_pin),
    layout.TIMER_PROFILE: (layout.insert_timer_rung, layout.verify_insert_timer),
    layout.TIMER_PIN_PROFILE: (layout.set_timer_pin, layout.verify_timer_pin),
    layout.WORD_RUNG_PROFILE: (layout.insert_word_rung, layout.verify_word_rung),
    layout.WORD_OPERAND_PROFILE: (layout.set_word_operand, layout.verify_word_operand),
    layout.COMPARISON_PROFILE: (layout.insert_comparison_rung, layout.verify_comparison_rung),
    layout.COMPARISON_OPERAND_PROFILE: (layout.set_comparison_operand, layout.verify_comparison_operand),
    layout.SERIES_COMPARISON_PROFILE: (layout.insert_series_comparison, layout.verify_series_comparison),
    layout.SERIES_CONTACT_INSERT_PROFILE: (layout.insert_series_contact, layout.verify_series_contact_insert),
    layout.SERIES_CONTACT_DELETE_PROFILE: (layout.delete_series_contact, layout.verify_series_contact_deletion),
    layout.PARALLEL_CONTACTS_PROFILE: (layout.set_parallel_contacts, layout.verify_parallel_contacts),
    layout.PROJECT_CALL_PROFILE: (layout.insert_project_call, layout.verify_project_call),
    layout.PROJECT_PIN_PROFILE: (layout.set_project_pin, layout.project_pin_readback),
    layout.PROJECT_PIN_NAMES_PROFILE: (layout.set_project_pin_names, layout.project_pin_names_readback),
    layout.PROJECT_INPUT_PROFILE: (layout.add_project_input, layout.project_input_readback),
    layout.NETWORK_REUSE_PROFILE: (layout.reuse_network, layout.verify_network_reuse),
}
RESTORE_PROFILE = "ld-standalone-native-restore-v1"
RESTORE_EXECUTE_PROFILE = "ld-62-restore-execute-insert-v1"
PARALLEL_RESTORE_BACKUP = "ld-62-restore-parallel-with-execute-v1"
RESTORE_EXECUTE_OPS = {"restore_execute_insert": ("insert_execute",), "restore_execute_delete": ("delete",),
                       "restore_execute_insert_network": ("insert_network",),
                       "restore_execute_network_reuse": ("move_network", "copy_network"),
                       "restore_execute_tonr": ("insert_tonr_rung", "restore_execute_tonr"),
                       "restore_execute_timer": ("insert_timer_rung", "restore_execute_timer"),
                       "restore_execute_word": ("insert_word_rung", "restore_execute_word"),
                       "restore_execute_comparison": ("insert_comparison_rung", "restore_execute_comparison"),
                       "restore_execute_series_comparison": ("insert_series_comparison", "restore",
                                                             "restore_execute_series_comparison"),
                       "restore_execute_parallel_contacts": ("set_parallel_contacts", "restore",
                                                             "restore_execute_parallel_contacts")}
PAIRED_EDIT_BACKUPS = {layout.DELETE_PROFILE: "ld-62-delete-execute-networks-v1",
                       layout.INSERT_NETWORK_PROFILE: "ld-62-insert-network-with-execute-v1",
                       layout.NETWORK_REUSE_PROFILE: "ld-62-reuse-network-with-execute-v1",
                       layout.TONR_PROFILE: "ld-62-tonr-insertion-with-execute-v1",
                       layout.TIMER_PROFILE: "ld-62-timer-insertion-with-execute-v1",
                       layout.WORD_RUNG_PROFILE: "ld-62-word-insertion-with-execute-v1",
                       layout.COMPARISON_PROFILE: "ld-62-comparison-insertion-with-execute-v1",
                       layout.SERIES_COMPARISON_PROFILE: "ld-62-series-comparison-with-execute-v1",
                       layout.PARALLEL_CONTACTS_PROFILE: "ld-62-parallel-expansion-with-execute-v1"}
RESTORE_BY_BACKUP_REASON = {layout.INSERT_EXECUTE_PROFILE: "restore_execute_insert",
                            RESTORE_EXECUTE_PROFILE: "restore_execute_insert",
                            PAIRED_EDIT_BACKUPS[layout.DELETE_PROFILE]: "restore_execute_delete",
                            PAIRED_EDIT_BACKUPS[layout.INSERT_NETWORK_PROFILE]: "restore_execute_insert_network",
                            PAIRED_EDIT_BACKUPS[layout.NETWORK_REUSE_PROFILE]: "restore_execute_network_reuse",
                            PAIRED_EDIT_BACKUPS[layout.TONR_PROFILE]: "restore_execute_tonr",
                            PAIRED_EDIT_BACKUPS[layout.TIMER_PROFILE]: "restore_execute_timer",
                            PAIRED_EDIT_BACKUPS[layout.WORD_RUNG_PROFILE]: "restore_execute_word",
                            PAIRED_EDIT_BACKUPS[layout.COMPARISON_PROFILE]: "restore_execute_comparison",
                            PAIRED_EDIT_BACKUPS[layout.SERIES_COMPARISON_PROFILE]: "restore_execute_series_comparison",
                            PAIRED_EDIT_BACKUPS[layout.PARALLEL_CONTACTS_PROFILE]: "restore_execute_parallel_contacts",
                            PARALLEL_RESTORE_BACKUP: "restore_execute_parallel_contacts"}
PAIRED_PROFILES = {layout.INSERT_EXECUTE_PROFILE, RESTORE_EXECUTE_PROFILE}
FILE_PROGRAM_PROFILES = frozenset(STANDALONE_EDITS) | {RESTORE_PROFILE}
CALL_PROFILES = {layout.CALL_PROFILE, layout.INSERT_CALL_PROFILE, layout.SET_CALL_TARGET_PROFILE}
DEVICE_REPLACEMENT_PROFILES = {layout.CONTACT_PROFILE, layout.OPERAND_PROFILE}
EXISTING_ELEMENT_PROFILES = DEVICE_REPLACEMENT_PROFILES | {layout.NETWORK_TITLE_PROFILE, layout.DELETE_PROFILE,
                                                         layout.SERIES_CONTACT_DELETE_PROFILE}
PROJECT_EDITOR_PROFILES = {layout.PROJECT_CALL_PROFILE, layout.PROJECT_PIN_PROFILE}
TIMER_INSERT_BINDINGS = {layout.TONR_PROFILE: "selected_tonr", layout.TIMER_PROFILE: "selected_timer"}
TIMER_PIN_BINDINGS = {layout.TONR_PIN_PROFILE: "selected_tonr_pin", layout.TIMER_PIN_PROFILE: "selected_timer_pin"}
TIMER_PROFILES = {*TIMER_INSERT_BINDINGS, *TIMER_PIN_BINDINGS}
SELECTED_TIMER_BINDINGS = {*TIMER_INSERT_BINDINGS.values(), *TIMER_PIN_BINDINGS.values()}
WORD_BINDINGS = {layout.WORD_RUNG_PROFILE: "selected_word", layout.WORD_OPERAND_PROFILE: "selected_word_operand"}
SELECTED_WORD_BINDINGS = set(WORD_BINDINGS.values())
MIXED_SELECTED_PROFILES = {*TIMER_PROFILES, *WORD_BINDINGS, layout.COMPARISON_OPERAND_PROFILE}
COMPARISON_PROFILES = {layout.COMPARISON_PROFILE, layout.COMPARISON_OPERAND_PROFILE, layout.SERIES_COMPARISON_PROFILE}
SERIES_INSERT_PROFILES = {layout.SERIES_COMPARISON_PROFILE, layout.SERIES_CONTACT_INSERT_PROFILE}
RELOCATABLE_RUNGS = {"insert_tonr_rung": layout.insert_timer_rung,
                     "insert_timer_rung": layout.insert_timer_rung,
                     "insert_word_rung": layout.insert_word_rung,
                     "insert_comparison_rung": layout.insert_comparison_rung,
                     "insert_series_comparison": layout.insert_series_comparison}
RELOCATABLE_RUNG_PROFILES = {*TIMER_INSERT_BINDINGS, layout.COMPARISON_PROFILE,
                             layout.SERIES_COMPARISON_PROFILE, layout.WORD_RUNG_PROFILE}
STANDALONE_EDITOR_PROFILES = (CALL_PROFILES | EXISTING_ELEMENT_PROFILES | PROJECT_EDITOR_PROFILES
                              | TIMER_PROFILES | WORD_BINDINGS.keys() | COMPARISON_PROFILES | SERIES_INSERT_PROFILES
                              | {layout.COIL_PROFILE, layout.PARALLEL_CONTACTS_PROFILE,
                                 layout.INSERT_NETWORK_PROFILE, layout.NETWORK_REUSE_PROFILE})
EDITOR_PROFILES = STANDALONE_EDITOR_PROFILES | {layout.PROFILE, layout.EMBEDDED_PROFILE, layout.INSERT_EXECUTE_PROFILE}


def _request(value):
    if type(value) is dict and value.get("op") in ("move_network", "copy_network"):
        return layout.NETWORK_REUSE_PROFILE, layout.network_reuse_intent(value)
    if type(value) is dict and value.get("op") in tuple(RESTORE_EXECUTE_OPS):
        require(set(value) == {"op", "backup"} and isinstance(value["backup"], str)
                and Path(value["backup"]).is_absolute(), "Expected an absolute paired EXECUTE backup directory.")
        return RESTORE_EXECUTE_PROFILE, value
    if type(value) is dict and value.get("op") == "insert_execute":
        return layout.INSERT_EXECUTE_PROFILE, layout.insert_execute_intent(value)
    if type(value) is dict and value.get("op") == "restore":
        require(set(value) == {"op", "backup"} and isinstance(value["backup"], str)
                and Path(value["backup"]).is_absolute(),
                "Restore requires the absolute path to one existing backup directory.")
        return RESTORE_PROFILE, value
    if type(value) is dict and value.get("op") == "delete":
        return layout.DELETE_PROFILE, layout.deletion_intent(value)
    if type(value) is dict and value.get("op") == "append_call":
        return layout.CALL_PROFILE, layout.call_intent(value)
    if type(value) is dict and value.get("op") == "insert_network":
        return layout.INSERT_NETWORK_PROFILE, layout.insert_network_intent(value)
    if type(value) is dict and value.get("op") == "set_network_title":
        return layout.NETWORK_TITLE_PROFILE, layout.network_title_intent(value)
    if type(value) is dict and value.get("op") == "insert_call":
        return layout.INSERT_CALL_PROFILE, layout.insert_call_intent(value)
    if type(value) is dict and value.get("op") == "set_call_target":
        return layout.SET_CALL_TARGET_PROFILE, layout.set_call_target_intent(value)
    if type(value) is dict and value.get("op") == "set_contact":
        return layout.CONTACT_PROFILE, layout.contact_intent(value)
    if type(value) is dict and value.get("op") == "set_operand":
        return layout.OPERAND_PROFILE, layout.operand_intent(value)
    if type(value) is dict and value.get("op") == "replace_embedded_st":
        return layout.EMBEDDED_PROFILE, layout.embedded_intent(value)
    if type(value) is dict and value.get("op") == "insert_coil_rung":
        return layout.COIL_PROFILE, layout.coil_intent(value)
    if type(value) is dict and value.get("op") == "insert_tonr_rung":
        return layout.TONR_PROFILE, layout.timer_insert_intent(value)
    if type(value) is dict and value.get("op") == "set_tonr_pin":
        return layout.TONR_PIN_PROFILE, layout.timer_pin_intent(value)
    if type(value) is dict and value.get("op") == "insert_timer_rung":
        return layout.TIMER_PROFILE, layout.timer_insert_intent(value)
    if type(value) is dict and value.get("op") == "set_timer_pin":
        return layout.TIMER_PIN_PROFILE, layout.timer_pin_intent(value)
    if type(value) is dict and value.get("op") == "insert_mc_rung":
        return layout.MC_RUNG_PROFILE, layout.mc_rung_intent(value)
    if type(value) is dict and value.get("op") == "insert_word_rung":
        return layout.WORD_RUNG_PROFILE, layout.word_rung_intent(value)
    if type(value) is dict and value.get("op") == "set_word_operand":
        return layout.WORD_OPERAND_PROFILE, layout.word_operand_intent(value)
    if type(value) is dict and value.get("op") == "insert_comparison_rung":
        return layout.COMPARISON_PROFILE, layout.comparison_intent(value)
    if type(value) is dict and value.get("op") == "set_comparison_operand":
        return layout.COMPARISON_OPERAND_PROFILE, layout.comparison_operand_intent(value)
    if type(value) is dict and value.get("op") == "insert_series_comparison":
        return layout.SERIES_COMPARISON_PROFILE, layout.series_comparison_intent(value)
    if type(value) is dict and value.get("op") == "insert_series_contact":
        return layout.SERIES_CONTACT_INSERT_PROFILE, layout.series_contact_insert_intent(value)
    if type(value) is dict and value.get("op") == "delete_series_contact":
        return layout.SERIES_CONTACT_DELETE_PROFILE, layout.series_contact_delete_intent(value)
    if type(value) is dict and value.get("op") == "set_parallel_contacts":
        return layout.PARALLEL_CONTACTS_PROFILE, layout.parallel_contacts_intent(value)
    if type(value) is dict and value.get("op") == "insert_project_call":
        return layout.PROJECT_CALL_PROFILE, layout.project_call_intent(value)
    if type(value) is dict and value.get("op") == "set_project_call_pin":
        return layout.PROJECT_PIN_PROFILE, layout.project_pin_intent(value)
    if type(value) is dict and value.get("op") == "rename_project_call_pins":
        return layout.PROJECT_PIN_NAMES_PROFILE, layout.project_pin_names_intent(value)
    if type(value) is dict and value.get("op") == "add_project_call_input":
        return layout.PROJECT_INPUT_PROFILE, layout.project_input_intent(value)
    return layout.PROFILE, layout.intent(value)


def _ld_program(hcp, raw, name, *roles):
    rows = [row for row in registration_evidence._rows(raw, hcp.parent)
            if row["file"] and Path(row["file"]).suffix.lower() == ".ld"
            and (row["caption"].casefold() == name.casefold() or Path(row["file"]).stem.casefold() == name.casefold())]
    require(len(rows) == 1, "Expected one exact registered LD program: " + name)
    row = rows[0]
    require(row["caption"] == name and row["file"] and Path(row["file"]).stem == name
            and Path(row["file"]).suffix.lower() == ".ld"
            and row["file_type"] == "1" and row["program_type"] in roles,
            "Registered LD program does not have the required role: " + name)
    target = hcp.parent.joinpath(*inventory.member_path(row["file"]))
    _no_links(target)
    return storage.regular_file(target)


def _called_program(hcp, raw, name):
    types = {".ld": "1", ".st": "80"}
    rows = [row for row in registration_evidence._rows(raw, hcp.parent)
            if Path(row["file"]).suffix.lower() in types
            and (row["caption"].casefold() == name.casefold() or Path(row["file"]).stem.casefold() == name.casefold())]
    require(len(rows) == 1, "Expected one exact registered LD or LiteST subprogram: " + name)
    row = rows[0]
    file = Path(row["file"])
    require(row["caption"] == name and file.stem == name and row["program_type"] == "1"
            and row["file_type"] == types[file.suffix.lower()],
            "The CALL target must be an exact ordinary LD or LiteST subprogram registration: " + name)
    target = hcp.parent.joinpath(*inventory.member_path(row["file"]))
    return row, storage.regular_file(target)


def _fb_registration(hcp, raw, program):
    rows = registration_evidence._rows(raw, hcp.parent)
    rows = [r for r in rows if r["caption"].casefold() == program.casefold() or
            (r["file"] and Path(r["file"]).stem.casefold() == program.casefold())]
    require(len(rows) == 1, "Expected one exact registered project FB.")
    row = rows[0]
    file = Path(row["file"])
    require(row["caption"] == program and file.stem == program and file.suffix.lower() == ".fb"
            and row["program_type"] == "7" and row["file_type"] in ("45", "81"),
            "The named object is not an exact project FB registration.")
    return row


def _target(hcp, raw, program, *, writable=True):
    row = _fb_registration(hcp, raw, program)
    require(row["file_type"] == "45",
            "The named object is not an exact LD FB registration.")
    path = hcp.parent.joinpath(*inventory.member_path(row["file"]))
    _no_links(path)
    return storage.writable_target(path) if writable else storage.regular_file(path)


def _device_target(hcp, raw, program, *, program_roles=("0", "1"), writable=True):
    paths = [Path(row["file"]) for row in registration_evidence._rows(raw, hcp.parent)
             if Path(row["file"]).suffix.lower() in (".fb", ".ld")
             and (row["caption"].casefold() == program.casefold()
                  or Path(row["file"]).stem.casefold() == program.casefold())]
    require(len(paths) == 1, "Expected one exact registered ladder program or FB: " + program)
    if paths[0].suffix.lower() == ".fb":
        return _target(hcp, raw, program, writable=writable)
    target = _ld_program(hcp, raw, program, *program_roles)
    return storage.writable_target(target, allow_ld=True) if writable else target


def _native_edit_graph(raw, target):
    if target.suffix.lower() == ".fb":
        return inspect_bytes(raw, allow_archive_62=True)
    return inspect_program_bytes(raw, read_only_archive_62=True)


def _project_call_dependencies(hcp, hcp_raw, request, files, *, allow_unassigned=False, host=None,
                               include_pin_types=False, frozen=None):
    row = _fb_registration(hcp, hcp_raw, request["block"])
    definition = hcp.parent.joinpath(*inventory.member_path(row["file"]))

    def read_frozen(path):
        name = path.relative_to(hcp.parent).as_posix()
        data = _read_target(path) if frozen is None else frozen.get(name)
        require(data is not None and files.get(name) == storage.sha256(data), "Project call dependency changed: " + name)
        return data, dict(file=name, sha256=files[name])

    definition_raw, definition_evidence = read_frozen(definition)
    dependencies = dict(definition=definition_evidence)
    if host is not None:
        registration = inventory.registration(hcp_raw)
        require((registration.findtext("ProjVersion"), registration.findtext("GCMModal"))
                == ("AutoShop V4.12.0.3", "H6UA16") and row["file_type"] == "81",
                "LD FB local calls require the observed V4.12.0.3 Easy522 LiteST FB interface.")
        path, raw = host
        declarations = fb.parse_ladder_declarations(raw)
        found = [var for var in declarations.variables if var.name.casefold() == request["instance"].casefold()]
        require(len(found) == 1 and found[0].name == request["instance"] and found[0].type_code == 256
                and found[0].fields[0] == 0 and found[0].type_text in (request["block"], request["block"].upper()),
                "The exact local VAR FB instance is missing or has a different registered type.")
        dependencies["local_instance"] = dict(
            file=path.relative_to(hcp.parent).as_posix(), name=found[0].name,
            record_sha256=storage.sha256(raw[found[0].offset:found[0].end]))
    else:
        rows = [item for item in registration_evidence._rows(hcp_raw, hcp.parent)
                if Path(item["file"]).suffix.lower() == ".fbi"]
        require(len(rows) == 1 and (rows[0]["file_type"], rows[0]["program_type"]) == ("47", "3"),
                "Expected one directly registered global FB instance table.")
        instance_table = hcp.parent.joinpath(*inventory.member_path(rows[0]["file"]))
        table_raw, table_evidence = read_frozen(instance_table)
        found = [item for item in instances.parse(table_raw)["instances"] if item["name"] == request["instance"]]
        require(len(found) == 1 and found[0]["type_code"] == 256
                and found[0]["type_text_raw"] == request["block"],
                "The exact global FB instance is missing or has a different registered type.")
        dependencies["instances"] = table_evidence
    if row["file_type"] == "81":
        language = "LiteST"
        block = fb.parse(definition_raw)
        require(st.is_archive_62(block.inner.raw), "LiteST project FB call requires an observed 6.2 FB body.")
        data = block.variable_document()
    else:
        language = "LD"
        data = inspect_bytes(definition_raw, allow_archive_62=True, require_archive_62=True)
    require(data["program_name"] == request["block"], "Native FB name differs from its direct registration.")
    interface = layout.project_call_interface(data["variables"], request["pins"], language=language,
                                              allow_unassigned=allow_unassigned)
    if include_pin_types:
        dependencies["pin_types"] = {var["name"]: var["data_type"] for var in data["variables"]
                                     if var["name"] in request["pins"]}
    return interface, dependencies


def _verify_project_call_interface(hcp, hcp_raw, request, files, network, *, host=None, frozen=None):
    pins = network["call"]["pins"]
    interface, dependencies = _project_call_dependencies(
        hcp, hcp_raw, dict(request, pins={pin["name"]: pin["actual"] for pin in pins}), files,
        allow_unassigned=True, host=host, frozen=frozen)
    require(interface == [(pin["name"], pin["direction_code"]) for pin in pins],
            "Existing project call pins differ from the registered FB declaration order or direction.")
    network["dependencies"] = dependencies


def _build_edit(profile, raw, target, request, interface=None):
    build, _ = STANDALONE_EDITS[profile]
    if profile in (EXISTING_ELEMENT_PROFILES | TIMER_PROFILES | WORD_BINDINGS.keys() | COMPARISON_PROFILES
                   | SERIES_INSERT_PROFILES | {layout.COIL_PROFILE, layout.PROJECT_PIN_PROFILE,
                                               layout.NETWORK_REUSE_PROFILE, layout.EMBEDDED_PROFILE,
                                               layout.INSERT_NETWORK_PROFILE, layout.PARALLEL_CONTACTS_PROFILE}):
        return build(raw, request, fb=target.suffix.lower() == ".fb")
    if profile == layout.PROJECT_CALL_PROFILE:
        return build(raw, request, interface, fb=target.suffix.lower() == ".fb")
    return build(raw, request)


def _editor_network_reuse_steps(raw, target, request, report):
    function_block = target.suffix.lower() == ".fb"
    native = _native_edit_graph(raw, target)
    source = request["network"]
    parallel = layout.parallel_network_intent(native, source, allow_three=True)
    mixed = layout.mixed_parallel_members(native, source)
    commands = [] if parallel or mixed else layout.editor_network_rebuild(native, source)
    moving = request["op"] == "move_network"
    if moving:
        _, insertion = layout.reuse_network(raw, dict(request, op="copy_network"), fb=function_block,
                                            allow_execute=True)
    else:
        insertion = report
    placed, = (entry for entry in insertion["execution_order"] if entry["copied"])
    networks = native["networks"]
    insert_number, row = placed["after"], placed["row_raw"]
    append = insert_number > len(networks)
    if append:
        try:
            layout.editor_network_rebuild(native, len(networks))
        except BridgeError:
            require(row == layout._insert_network_tail_row(native), "Editor tail reuse requires an observed final network.")
        else:
            require(row == networks[-1]["row_raw"] + 3,
                    "Editor tail reuse requires the observed final three-row network.")
    anchor = networks[-1] if append else networks[insert_number - 1]
    steps = dict(anchor=anchor, append=append, inserted_ordinal=insert_number, inserted_row=row,
                 title=placed["title"], commands=commands,
                 retired_connections=insertion["connections_allocated"] if moving else 0)
    if parallel:
        branches = len(parallel["parallel_contacts"])
        if not append:
            successor, = (entry for entry in insertion["execution_order"] if entry["after"] == insert_number + 1)
            require(successor["row_raw"] == row + 2 * branches + 1,
                    "Editor parallel reuse requires the observed network footprint for its branch count.")
        steps["parallel_rung"] = dict(row_raw=row + 1, parallel_contacts=parallel["parallel_contacts"],
                                      coil=dict(operand=parallel["coil"]))
        steps["retired_connections"] += 2 if moving else int(branches == 2)
    if mixed:
        branches, _ = mixed
        if not append:
            successor, = (entry for entry in insertion["execution_order"] if entry["after"] == insert_number + 1)
            require(successor["row_raw"] == row + 2 * branches + 1,
                    "Editor mixed network reuse requires the observed drawing height for its branch count.")
        steps["mixed_parallel_branches"] = branches
        if moving:
            common = {node["network_marker_ordinal"] for node, _, contacts in layout._parallel_common_rungs(native)
                      if len(contacts) == 2} if not function_block and branches == 2 else set()
            common_pair = source in common and request["anchor_network"] in common
            steps["retired_connections"] += 1 if common_pair else 2
    if moving:
        previous, = (entry for entry in insertion["execution_order"] if entry["before"] == source and not entry["copied"])
        steps["remove_after_insert"] = dict(marker_ordinal=previous["after"], row_raw=previous["row_raw"])
    return steps


def _editor_reuse_binding(raw, target, request, report, candidate):
    if "source_object" in report or "project_call" in report:
        return report["editor_steps"]
    if "moved_source_execute" not in report:
        return _editor_network_reuse_steps(raw, target, request, report)

    # Move each intervening ordinary network in the opposite direction. The
    # EXECUTE controls and child references stay in the diagram throughout.
    fb = target.suffix.lower() == ".fb"
    source, destination = request["network"], report["ordinal"]
    direction = 1 if source < destination else -1
    iterations = []
    for current in range(source, destination, direction):
        before = _native_edit_graph(raw, target)
        neighbor = before["networks"][current + direction - 1]
        execute = before["networks"][current - 1]
        require(not any(node["network_marker_ordinal"] == neighbor["marker_ordinal"] and "embedded_st" in node
                        for node in before["elements"]),
                "Editor EXECUTE movement cannot cross another EXECUTE network. Use closed file mode.")
        inverse = dict(op="move_network", network=neighbor["marker_ordinal"], anchor_network=current,
                       position="before" if direction == 1 else "after",
                       expected_title=neighbor["title"], expected_anchor_title=execute["title"])
        next_raw, move_report = layout.reuse_network(raw, inverse, fb=fb, allow_execute=True)
        step = _editor_network_reuse_steps(raw, target, inverse, move_report)
        require(len(step.get("parallel_rung", {}).get("parallel_contacts", ())) != 3
                and "mixed_parallel_branches" not in step,
                "Moving an EXECUTE across a three-branch or mixed parallel neighbor requires closed file mode.")
        final = _native_edit_graph(next_raw, target)
        step.update(source=neighbor, execute_after=final["networks"][current + direction - 1])
        iterations.append(step)
        raw = next_raw
    require(layout.same_archive_records(candidate, raw, function_block=fb),
            "The editor's sequence of network moves differs from the requested EXECUTE graph.")
    return dict(iterations=iterations, retired_connections=sum(step["retired_connections"] for step in iterations))


def _editor_reuse_numbering(steps):
    operations = steps.get("iterations", [steps])
    result = dict(retired=steps["retired_connections"],
                  parallel_move=any("parallel_rung" in step and "remove_after_insert" in step for step in operations))
    if "mixed_parallel_branches" in steps and "remove_after_insert" in steps:
        result["mixed_move"] = True
    return result


def _approved(path, digest):
    _no_links(path)
    require(type(digest) is str and re.fullmatch("[0-9a-f]{64}", digest), "Expected a SHA-256 digest.")
    raw = inventory.bounded_read(path)
    require(storage.sha256(raw) == digest, "Approved plan or receipt SHA-256 differs.")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError("Invalid approved plan or receipt JSON.") from exc
    require(type(value) is dict, "Expected an approved plan or receipt object.")
    return value


def _read_target(path):
    _no_links(path)
    return inventory.bounded_read(path)


def _restoration_summary(before, after, saved, target):
    def counts(document):
        if target.suffix.lower() == ".fb":
            require(document["program_name"] == target.stem, "Native LD FB identity differs from the registered target.")
        return {key: len(document[key]) for key in ("networks", "elements", "connections")}

    return dict(operation="restore", source_backup=str(saved), before=counts(before), after=counts(after))


def _restore_candidate(hcp, hcp_raw, target, original, request):
    saved = _outside(request["backup"], hcp.parent)
    meta_path = saved / "backup.json"
    _no_links(meta_path)
    metadata = storage.read_json(storage.regular_file(meta_path))
    reason = metadata.get("reason")
    if isinstance(reason, str) and reason in RESTORE_BY_BACKUP_REASON:
        raise BridgeError("An EXECUTE backup requires the paired " + RESTORE_BY_BACKUP_REASON[reason] + " operation.")
    source_path = metadata.get("target_path")
    require(metadata.get("schema") == 1 and isinstance(source_path, str) and Path(source_path) == target,
            "The backup must belong to this exact registered LD file.")
    candidate = _read_target(saved / "original.native")
    require(metadata.get("sha256") == storage.sha256(candidate) and metadata.get("size") == len(candidate),
            "LD backup integrity check failed.")
    before = _native_edit_graph(original, target)
    after = _native_edit_graph(candidate, target)
    network = _restoration_summary(before, after, saved, target)
    registration = None
    if layout.execute_locations(before) != layout.execute_locations(after):
        require(reason in (layout.PARALLEL_CONTACTS_PROFILE, layout.SERIES_CONTACT_DELETE_PROFILE),
                "This backup would change EXECUTE registration. A matching paired restore is required.")
        registration = _coordinate_registration(hcp, hcp_raw, target, before, after, network)
        if reason == layout.SERIES_CONTACT_DELETE_PROFILE:
            network["restore_operation"] = "restore_execute_series_comparison"
    return candidate, registration, network


def _execute_parent(hcp, hcp_raw, target):
    root = inventory.registration(hcp_raw)
    relative = target.relative_to(hcp.parent).as_posix()
    parents = [row for row in root.findall("file") if (row.findtext("FileName") or "").replace("\\", "/") == relative]
    require(len(parents) == 1, "Expected one HCP row for the selected LD object.")
    return root, parents[0]


def _coordinate_registration(hcp, hcp_raw, target, before, after, network, *, allow_removal=False):
    root, parent = _execute_parent(hcp, hcp_raw, target)
    fb = target.suffix.lower() == ".fb"
    role = "7" if fb else "1"
    require(root.findtext("ProjVersion") == "AutoShop V4.12.0.3"
            and parent.findtext("ProgType") == role and (not fb or before["program_name"] == target.stem),
            "Relocating EXECUTE requires the exact V4.12.0.3 LD subprogram or LD FB registration.")
    prior = layout.execute_locations(before)
    locations = layout.execute_locations(after)
    identifier = parent.get("id")
    registration = litest_registration.relocate_execute_rows(hcp_raw, identifier, prior, locations,
                                                             program_type=role, allow_removal=allow_removal)
    network["execute_registration"] = dict(
        parent_id=identifier, removed_references=sorted(prior.keys() - locations.keys()),
        moved_execute_rows=[dict(reference=name, before=list(prior[name]), after=list(locations[name]))
                            for name in sorted(locations) if prior[name] != locations[name]],
        hcp_candidate_sha256=storage.sha256(registration))
    return registration


def _prepare_execute_delete(hcp, hcp_raw, target, original, before, request):
    candidate, network = layout.delete(original, request, fb=target.suffix.lower() == ".fb", allow_execute=True)
    registration = _coordinate_registration(hcp, hcp_raw, target, before, _native_edit_graph(candidate, target),
                                            network, allow_removal=True)
    return candidate, registration, network


def _prepare_relocatable_rung(hcp, hcp_raw, target, original, before, request):
    insert = RELOCATABLE_RUNGS[request["op"]]
    candidate, network = insert(original, request, fb=target.suffix.lower() == ".fb", allow_execute_relocation=True)
    after = _native_edit_graph(candidate, target)
    registration = None
    if layout.execute_locations(after) != layout.execute_locations(before):
        registration = _coordinate_registration(hcp, hcp_raw, target, before, after, network)
    return candidate, registration, network


def _prepare_series_delete(hcp, hcp_raw, target, original, before, request):
    fb = target.suffix.lower() == ".fb"
    candidate, network = layout.delete_series_contact(original, request, fb=fb, allow_execute_relocation=True)
    if "compile_execute_relocation" in network:
        root, parent = _execute_parent(hcp, hcp_raw, target)
        role = "7" if fb else "1"
        require(root.findtext("ProjVersion") == "AutoShop V4.12.0.3" and parent.findtext("ProgType") == role,
                "EXECUTE comparison removal requires the observed V4.12.0.3 registration.")
        litest_registration.verify_execute_rows(root, parent.get("id"), layout.execute_locations(before),
                                                 program_type=role)
    return candidate, None, network


def _prepare_parallel_edit(hcp, hcp_raw, target, original, before, request):
    candidate, network = layout.set_parallel_contacts(original, request, fb=target.suffix.lower() == ".fb",
                                                       allow_execute_relocation=True)
    after = _native_edit_graph(candidate, target)
    locations = layout.execute_locations(before)
    if layout.execute_locations(after) != locations:
        return candidate, _coordinate_registration(hcp, hcp_raw, target, before, after, network), network
    number = request["network"]
    if len(request["value"]) < len(request["expected"]) and number < len(before["networks"]):
        cut = before["networks"][number]["row_raw"]
        references = sorted(ref for ref, position in locations.items() if position[0] >= cut)
        if references:
            require(cut - before["networks"][number-1]["row_raw"] == 2*len(request["expected"])+1,
                    "EXECUTE branch removal requires the observed network height.")
            root, parent = _execute_parent(hcp, hcp_raw, target)
            role = "7" if target.suffix.lower() == ".fb" else "1"
            require(root.findtext("ProjVersion") == "AutoShop V4.12.0.3" and parent.findtext("ProgType") == role,
                    "EXECUTE branch removal requires the observed V4.12.0.3 registration.")
            litest_registration.verify_execute_rows(root, parent.get("id"), locations, program_type=role)
            network["compile_execute_relocation"] = dict(references=references, row_shift=-2)
    return candidate, None, network


@contextmanager
def _hold_external_copy_source(target_hcp, request, *artifacts):
    if "source_project" not in request:
        yield None
        return
    path = Path(request["source_project"])
    require(path.is_absolute() and path.suffix.casefold() == ".hcp", "Expected an absolute source project HCP path.")
    source_hcp = _project(path)
    source_root, target_root = source_hcp.parent, target_hcp.parent
    require(source_root != target_root and source_root not in target_root.parents and target_root not in source_root.parents,
            "Cross-project network copying requires independent project directories.")
    for artifact in artifacts:
        if artifact is not None:
            _outside(artifact, source_root)
    with exclusive_hcp(source_hcp) as raw:
        source_target = _device_target(source_hcp, raw, request["source_program"], writable=False)
        relative = source_target.relative_to(source_root).as_posix()
        with exclusive_project_file(source_target) as handle:
            native = read_locked(handle)
            initial = _snapshot(source_hcp, {source_hcp.name: raw, relative: native})
            yield source_hcp, raw, source_target, native, initial
            require(_snapshot(source_hcp, {source_hcp.name: raw, relative: read_locked(handle)}) == initial,
                    "The external source project changed during the ladder operation.")


def _network_copy_source(hcp, hcp_raw, target, request, files, external=None):
    program = request["source_program"]
    if external is None:
        require("source_project" not in request, "Missing independent source project lock.")
        source = _device_target(hcp, hcp_raw, program, writable=False)
        source_raw = _read_target(source)
    else:
        hcp, hcp_raw, source, source_raw, files = external
    require(source != target, "Cross-object copying requires a different registered source object.")
    relative = source.relative_to(hcp.parent).as_posix()
    digest = storage.sha256(source_raw)
    require(files is not None and files.get(relative) == digest, "The source network's native file changed during preflight.")
    source_fb = source.suffix.lower() == ".fb"
    require(source_fb or layout.is_archive_62(source_raw), "Cross-object copying requires a 6.2 source archive.")
    source_graph = layout.execute_insert_document(source_raw, fb=source_fb)
    require(not source_fb or source_graph["program_name"] == source.stem, "Native source FB identity differs from HCP.")
    number = request["network"]
    require(number <= len(source_graph["networks"]) and source_graph["networks"][number - 1]["title"] == request["expected_title"],
            "The cross-object source network ordinal or title differs.")
    descriptor = dict(program=program, file=relative, sha256=digest)
    if external is not None:
        descriptor.update(project=str(hcp), hcp_sha256=storage.sha256(hcp_raw), project_files_sha256=_digest(files))
    return source_raw, source_graph, descriptor


def _prepare_cross_object_copy(target, original, before, request, source_graph, source_object):
    number = request["network"]
    mixed = layout.mixed_parallel_members(source_graph, number)
    if mixed is not None:
        return _prepare_mixed_cross_object_copy(target, original, before, request, source_graph, source_object, mixed)
    parallel = layout.parallel_network_intent(source_graph, number, allow_three=True)
    branch_count = len(parallel["parallel_contacts"]) if parallel else 0
    rung = parallel or layout.serial_network_intent(source_graph, number)
    mapping = request.get("operand_map", {})
    operands = set()
    contacts_field = "parallel_contacts" if parallel is not None else "contacts"
    if rung is not None:
        operands.add(rung["coil"])
        if contacts_field in rung:
            operands.update(contact["operand"] for contact in rung[contacts_field])
        else:
            operands.add(rung["contact"])
    require(mapping.keys() <= operands, "Operand mapping contains a name absent from the source network.")
    bindings = {operand: mapping.get(operand, operand) for operand in sorted(operands)}

    fb = target.suffix.lower() == ".fb"
    header = dict(op="insert_network", network=request["anchor_network"], position=request["position"],
                  expected_title=request["expected_anchor_title"], title=request["expected_title"])
    span = 2 * branch_count + 1 if parallel is not None else 3
    candidate, report = layout.insert_network(original, header, fb=fb, span=span)
    ordinal = report["ordinal"]
    commands, written = [], None
    if rung is not None:
        rung.update(network=ordinal, coil=bindings[rung["coil"]])
        if contacts_field in rung:
            rung[contacts_field] = [dict(contact, operand=bindings[contact["operand"]])
                                    for contact in rung[contacts_field]]
        else:
            rung["contact"] = bindings[rung["contact"]]
        layout.coil_intent(rung)
        if parallel is None:
            commands = layout.serial_editor_commands(_native_edit_graph(candidate, target), rung)
        candidate, written = layout.insert_coil_rung(candidate, rung, fb=fb)
    append = report["successor_title"] is None
    anchor = before["networks"][-1 if append else ordinal - 1]
    steps = dict(anchor=anchor, append=append, inserted_ordinal=ordinal, inserted_row=report["row_raw"],
                 title=report["title"], commands=commands, retired_connections=int(branch_count == 2))
    if parallel is not None:
        report["parallel_rung"] = written
    report.update(operation="copy_network", source_ordinal=request["network"], source_object=source_object,
                  operand_bindings=bindings,
                  editor_steps=steps)
    return candidate, report


def _prepare_mixed_cross_object_copy(target, original, before, request, source_graph, source_object, mixed):
    branches, members = mixed
    operands = {node["text"] for node in members if node["text"]}
    mapping = request.get("operand_map", {})
    require(mapping.keys() <= operands, "Operand mapping contains a name absent from the source network.")
    bindings = {operand: mapping.get(operand, operand) for operand in sorted(operands)}
    fb = target.suffix.lower() == ".fb"
    header = dict(op="insert_network", network=request["anchor_network"], position=request["position"],
                  expected_title=request["expected_anchor_title"], title=request["expected_title"])
    header_raw, report = layout.insert_network(original, header, fb=fb, span=2 * branches + 1)
    ordinal = report["ordinal"]
    candidate = layout.insert_mixed_parallel_rung(header_raw, _native_edit_graph(header_raw, target), source_graph,
                                                 request["network"], ordinal, bindings, fb=fb)
    append = report["successor_title"] is None
    steps = dict(anchor=before["networks"][-1 if append else ordinal - 1], append=append, inserted_ordinal=ordinal,
                 inserted_row=report["row_raw"], title=report["title"], commands=[], retired_connections=0,
                 mixed_parallel_branches=branches)
    report.update(operation="copy_network", source_ordinal=request["network"], source_object=source_object,
                  operand_bindings=bindings, mixed_parallel_branches=branches, editor_steps=steps)
    return candidate, report


def _copy_project_call(hcp, hcp_raw, target, original, before, request, files, source, external):
    source_raw, source_graph, source_object = source or (original, before, None)
    if external is not None:
        source_hcp, source_hcp_raw, source_path, _, source_files = external
    else:
        source_hcp, source_hcp_raw, source_files = hcp, hcp_raw, files
        source_path = target if source_object is None else hcp.parent / source_object["file"]
    call, interface, height = layout.project_call_network_intent(source_graph, request["network"])
    source_host = (source_path, source_raw) if source_path.suffix.lower() == ".fb" else None
    source_interface, source_dependencies = _project_call_dependencies(
        source_hcp, source_hcp_raw, call, source_files, host=source_host, include_pin_types=True)
    require(source_interface == interface, "The source FB pin order differs from its registered interface.")
    mapping = request.get("operand_map", {})
    operands = {call["execute"], *call["pins"].values()}
    require(mapping.keys() <= operands, "Operand mapping contains a name absent from the source project call.")
    bindings = {operand: mapping.get(operand, operand) for operand in sorted(operands)}
    call.update(instance=request.get("target_instance", call["instance"]), execute=bindings[call["execute"]],
                pins={name: bindings[operand] for name, operand in call["pins"].items()})
    fb = target.suffix.lower() == ".fb"
    target_host = (target, original) if fb else None
    target_interface, target_dependencies = _project_call_dependencies(
        hcp, hcp_raw, layout.project_call_intent(call), files, host=target_host, include_pin_types=True)
    require(target_interface == interface and target_dependencies["pin_types"] == source_dependencies["pin_types"],
            "The target FB pin order, directions or declared types differ from the source FB.")
    header = dict(op="insert_network", network=request["anchor_network"], position=request["position"],
                  expected_title=request["expected_anchor_title"], title=request["expected_title"])
    candidate, network = layout.insert_network(original, header, fb=fb, span=height + 1)
    ordinal = network["ordinal"]
    call["network"] = ordinal
    candidate, copied = layout.insert_project_call(candidate, call, interface, fb=fb)
    append = network["successor_title"] is None
    anchor = before["networks"][-1 if append else ordinal - 1]
    steps = dict(anchor=anchor, append=append, inserted_ordinal=ordinal, inserted_row=network["row_raw"],
                 title=network["title"], commands=[], retired_connections=0, call_height=height)
    network.update(operation="copy_network", source_ordinal=request["network"], project_call=copied,
                   operand_bindings=bindings, editor_steps=steps,
                   source_dependencies=source_dependencies, target_dependencies=target_dependencies)
    if source_object is not None:
        network["source_object"] = source_object
    return candidate, network


def _prepare_header_or_reuse(hcp, hcp_raw, target, original, before, request, *, files=None, external=None):
    fb = target.suffix.lower() == ".fb"
    require(not fb or before["program_name"] == target.stem, "Native LD FB identity differs from HCP.")
    source = _network_copy_source(hcp, hcp_raw, target, request, files, external) if "source_program" in request else None
    source_graph = source[1] if source is not None else before
    members = [node for node in source_graph["elements"] if node["network_marker_ordinal"] == request["network"]]
    copying_call = request["op"] == "copy_network" and any(node["kind_raw"] == 15 for node in members)
    require(copying_call or "target_instance" not in request, "A target instance applies only to a copied project FB call.")
    if request["op"] == "insert_network":
        candidate, network = layout.insert_network(original, request, fb=fb)
    elif request["op"] == "copy_network" and any("embedded_st" in node for node in members):
        return _prepare_execute_network_copy(hcp, hcp_raw, target, original, before, request, source=source,
                                             external=external)
    elif copying_call:
        candidate, network = _copy_project_call(hcp, hcp_raw, target, original, before, request, files, source, external)
    elif source is not None:
        candidate, network = _prepare_cross_object_copy(target, original, before, request, source_graph, source[2])
    else:
        candidate, network = layout.reuse_network(original, request, fb=fb, allow_execute=True)
        if request["op"] == "move_network":
            references = sorted(node["embedded_st"]["reference"] for node in before["elements"]
                                if node["network_marker_ordinal"] == request["network"] and "embedded_st" in node)
            if references:
                network["moved_source_execute"] = references
    blocks = layout.execute_locations(before)
    registration = None
    if blocks:
        after = _native_edit_graph(candidate, target)
        if layout.execute_locations(after) != blocks:
            registration = _coordinate_registration(hcp, hcp_raw, target, before, after, network)
        elif request["op"] == "insert_network":
            root, parent = _execute_parent(hcp, hcp_raw, target)
            role = "7" if fb else "1"
            require(parent.findtext("ProgType") == role,
                    "Editing a diagram with EXECUTE requires a registered LD subprogram or LD FB.")
            litest_registration.verify_execute_rows(root, parent.get("id"), blocks, program_type=role)
            network["parent_registration_id"] = parent.get("id")
    return candidate, registration, network


def _execute_copy_intents(original, before, request, source):
    if source is None:
        return layout.execute_network_copy_intents(original, before, request)
    return layout.execute_network_copy_intents(source[0], source[1], request, target_document=before)


def _execute_copy_source_registration(hcp, hcp_raw, source, reference):
    path = hcp.parent.joinpath(*inventory.member_path(source["file"]))
    root, parent = _execute_parent(hcp, hcp_raw, path)
    identifier = reference.removeprefix("_STB")
    matches = [row for row in root.findall("file") if row.get("id") == identifier or row.findtext("Caption") == reference]
    require(len(matches) == 1 and matches[0].get("id") == identifier and matches[0].findtext("Caption") == reference
            and matches[0].findtext("FileType") == "84" and matches[0].findtext("StbParentID") == parent.get("id")
            and matches[0].findtext("ProgType") == parent.findtext("ProgType"),
            "The source EXECUTE reference lacks an exact HCP child registration.")
    return dict(source, parent_id=parent.get("id"), execute_id=identifier)


def _prepare_execute_network_copy(hcp, hcp_raw, target, original, before, request, *, source=None, external=None):
    fb = target.suffix.lower() == ".fb"
    header_request, rung_request, source_reference = _execute_copy_intents(original, before, request, source)
    source_hcp, source_raw = external[:2] if external is not None else (hcp, hcp_raw)
    source_object = (_execute_copy_source_registration(source_hcp, source_raw, source[2], source_reference)
                     if source is not None else None)
    intermediate, header = layout.insert_network(original, header_request, fb=fb)
    middle = _native_edit_graph(intermediate, target)
    intermediate_hcp = _coordinate_registration(hcp, hcp_raw, target, before, middle, {})
    candidate, registration, rung = _prepare_execute(hcp, intermediate_hcp, target, intermediate, rung_request,
                                                     keep_row_cache=True)
    after = _native_edit_graph(candidate, target)
    prior, locations = layout.execute_locations(before), layout.execute_locations(after)
    ordinal = header["ordinal"]
    order = []
    for net in after["networks"]:
        number = net["marker_ordinal"]
        copied = number == ordinal
        old = request["network"] if copied else number - (number > ordinal)
        order.append(dict(before=old, after=number, copied=copied, title=net["title"], row_raw=net["row_raw"]))
    network = dict(header, operation="copy_network", source_ordinal=request["network"], execution_order=order,
                   network_count=len(order), elements_copied=3, connections_allocated=2,
                   copied_execute=dict(source_reference=source_reference, source_sha256=rung["source_sha256"],
                                       candidate_reference=rung["reference"], row_raw=rung["row_raw"], column_raw=1,
                                       intermediate_sha256=storage.sha256(intermediate)),
                   execute_registration=dict(parent_id=rung["parent_registration_id"], removed_references=[],
                                             moved_execute_rows=[dict(reference=name, before=list(prior[name]),
                                                                      after=list(locations[name]))
                                                                 for name in sorted(prior) if prior[name] != locations[name]],
                                             hcp_candidate_sha256=storage.sha256(registration)))
    if source_object is not None:
        contact, = (node["text"] for node in source[1]["elements"]
                    if node["network_marker_ordinal"] == request["network"] and node["kind_raw"] == 0)
        network.update(source_object=source_object, operand_bindings={contact: rung_request["contact"]})
    return candidate, registration, network


def _prepare_execute(hcp, hcp_raw, target, original, request, *, keep_row_cache=False):
    root, parent = _execute_parent(hcp, hcp_raw, target)
    identifier = parent.get("id")
    fb = target.suffix.lower() == ".fb"
    role = "7" if fb else "1"
    before = layout.execute_insert_document(original, fb=fb)
    require(not fb or before["program_name"] == target.stem, "Native LD FB identity differs from HCP.")
    old_locations = layout.execute_locations(before)
    litest_registration.verify_execute_rows(root, identifier, old_locations, program_type=role)
    operation = request["op"]
    if operation in RESTORE_EXECUTE_OPS:
        saved = _outside(request["backup"], hcp.parent)
        intent = storage.read_json(storage.regular_file(saved / "intent.json"))
        require(intent.get("schema") == 1 and intent.get("operation") in RESTORE_EXECUTE_OPS[operation]
                and intent.get("project") == str(hcp) and intent.get("target") == str(target),
                "The paired backup must match the EXECUTE operation and exact LD program.")
        require(all(isinstance(intent.get(key), dict) and set(intent[key]) == {"native", "hcp"}
                    for key in ("before", "after", "backups")), "Incomplete paired EXECUTE backup manifest.")
        current = {"native": storage.sha256(original), "hcp": storage.sha256(hcp_raw)}
        require(current in (intent.get("before"), intent.get("after")),
                "The LD and HCP do not match the recorded pair. Inspect changes before restoring.")
        restored = {}
        for kind, path in (("native", target), ("hcp", hcp)):
            name = intent.get("backups", {}).get(kind)
            require(isinstance(name, str) and name and name == Path(name).name and not Path(name).drive
                    and name not in (".", ".."),
                    "Unexpected paired backup path.")
            directory = saved / name
            _no_links(directory)
            meta = storage.read_json(storage.regular_file(directory / "backup.json"))
            data = _read_target(directory / "original.native")
            require(meta.get("schema") == 1 and meta.get("target_path") == str(path)
                    and meta.get("size") == len(data)
                    and meta.get("sha256") == intent["before"].get(kind) == storage.sha256(data),
                    "Invalid paired backup content for " + kind)
            restored[kind] = data
        after = layout.execute_insert_document(restored["native"], fb=fb)
        require(not fb or after["program_name"] == target.stem, "Restored LD FB identity differs from HCP.")
        litest_registration.verify_execute_rows(inventory.registration(restored["hcp"]), identifier,
                                                 layout.execute_locations(after), program_type=role)
        return restored["native"], restored["hcp"], dict(operation=operation, source_backup=str(saved))

    number = request["network"]
    require(number <= len(before["networks"]), "Selected LD network does not exist.")
    row = before["networks"][number - 1]["row_raw"] + 1
    stamp = parent.findtext("CreateTime")
    add_child = litest_registration.add_imported_execute if fb else litest_registration.add_subprogram_execute
    _, reference = add_child(hcp_raw, identifier, row, 1, stamp)
    candidate, network = layout.insert_execute_rung(original, request, reference, fb=fb, keep_row_cache=keep_row_cache)
    after = layout.execute_insert_document(candidate, fb=fb)
    locations = layout.execute_locations(after)
    moved = {name: position for name, position in locations.items() if name != reference}
    registration_candidate = litest_registration.relocate_execute_rows(
        hcp_raw, identifier, old_locations, moved, program_type=role)
    registration_candidate, inserted = add_child(registration_candidate, identifier, row, 1, stamp)
    require(inserted == reference, "EXECUTE registration allocator changed during preflight.")
    litest_registration.verify_execute_rows(inventory.registration(registration_candidate), identifier, locations, program_type=role)
    network["parent_registration_id"] = identifier
    network["moved_execute_rows"] = [{"reference": name, "before": old_row, "after": moved[name][0]}
                                     for name, (old_row, _) in old_locations.items() if old_row != moved[name][0]]
    return candidate, registration_candidate, network


def _prepare(hcp, hcp_raw, program, request, *, mode, registration=None, editor=None, ignored=(), locked_target=None,
             external=None):
    profile, request = _request(request)
    require(profile in EDITOR_PROFILES or mode == "file", "This ladder operation requires closed file mode.")
    callee = None
    if profile in CALL_PROFILES:
        target = storage.writable_target(_ld_program(hcp, hcp_raw, program, "0"), allow_ld=True)
        row, dependency = _called_program(hcp, hcp_raw, request["subprogram"])
        require(dependency != target, "MAIN.LD cannot call itself.")
    elif profile in PAIRED_PROFILES:
        target = _device_target(hcp, hcp_raw, program, program_roles=("1",))
    elif (profile in EXISTING_ELEMENT_PROFILES | PROJECT_EDITOR_PROFILES | TIMER_PROFILES | WORD_BINDINGS.keys()
          | COMPARISON_PROFILES | SERIES_INSERT_PROFILES
          or profile in {RESTORE_PROFILE, layout.NETWORK_REUSE_PROFILE, layout.EMBEDDED_PROFILE,
                         layout.INSERT_NETWORK_PROFILE, layout.COIL_PROFILE, layout.PARALLEL_CONTACTS_PROFILE}):
        target = _device_target(hcp, hcp_raw, program)
    elif profile in FILE_PROGRAM_PROFILES:
        target = storage.writable_target(_ld_program(hcp, hcp_raw, program, "0", "1"), allow_ld=True)
    else:
        target = _target(hcp, hcp_raw, program)
    held = {hcp.name: hcp_raw}
    if locked_target is not None:
        require(target == locked_target[0], "Locked LD target differs from project registration.")
        held[target.relative_to(hcp.parent).as_posix()] = locked_target[1]
    files = _snapshot(hcp, held, ignored=ignored)
    original = locked_target[1] if locked_target is not None else _read_target(target)
    require(files[target.relative_to(hcp.parent).as_posix()] == storage.sha256(original),
            "Target changed during project snapshot.")
    if profile in CALL_PROFILES and (profile != layout.CALL_PROFILE
                                     or dependency.suffix.lower() == ".st" or mode == "editor"):
        raw = _read_target(dependency)
        digest = storage.sha256(raw)
        relative = dependency.relative_to(hcp.parent).as_posix()
        litest = dependency.suffix.lower() == ".st"
        language = "LiteST" if litest else "LD"
        require(files.get(relative) == digest, language + " CALL target changed during project snapshot.")
        if litest:
            require(st.is_archive_62(raw), "LiteST CALL target requires an observed standalone 6.2 ST archive.")
            st.parse(raw, allow_line_count_mismatch=True)
        callee = dict(file=relative, language=language, registration_id=row["id"], sha256=digest)
    registration_candidate = None
    editor_execute = editor is not None and profile == layout.INSERT_EXECUTE_PROFILE
    delete_graph = _native_edit_graph(original, target) if profile == layout.DELETE_PROFILE else None
    execute_delete = delete_graph is not None and any(
        "embedded_st" in node and node["network_marker_ordinal"] >= request["first"] for node in delete_graph["elements"])
    if editor_execute:
        root, parent = _execute_parent(hcp, hcp_raw, target)
        fb = target.suffix.lower() == ".fb"
        native = layout.execute_insert_document(original, fb=fb)
        require(not fb or native["program_name"] == program, "Native LD FB identity differs from HCP.")
        locations = layout.execute_locations(native)
        litest_registration.verify_execute_rows(root, parent.get("id"), locations, program_type="7" if fb else "1")
        row, _, shift = layout.execute_insert_geometry(native, request["network"])
        candidate = None
        network = dict(operation="insert_execute", ordinal=request["network"], row_raw=row, column_raw=1,
                       shifted_rows=shift, parent_registration_id=parent.get("id"),
                       mirror_sha256=files.get(hcp.with_suffix(".hcpp").name))
        require(network["mirror_sha256"] is not None, "Missing native project registration mirror.")
    elif profile in PAIRED_PROFILES:
        candidate, registration_candidate, network = _prepare_execute(hcp, hcp_raw, target, original, request)
        network["hcp_candidate_sha256"] = storage.sha256(registration_candidate)
    elif execute_delete:
        candidate, registration_candidate, network = _prepare_execute_delete(
            hcp, hcp_raw, target, original, delete_graph, request)
        if editor is not None:
            network["mirror_sha256"] = files.get(hcp.with_suffix(".hcpp").name)
            require(network["mirror_sha256"] is not None, "Missing native project registration mirror.")
    elif profile in RELOCATABLE_RUNG_PROFILES | {layout.PARALLEL_CONTACTS_PROFILE, layout.SERIES_CONTACT_DELETE_PROFILE}:
        original_graph = _native_edit_graph(original, target)
        fb = target.suffix.lower() == ".fb"
        require(not fb or original_graph["program_name"] == program, "Native LD FB identity differs from HCP.")
        require(not fb or editor is None or original.endswith(st.ARCHIVE_62_TRAILER + bytes(4)),
                "The LD FB editor requires an observed 6.2 native archive.")
        if profile == layout.PARALLEL_CONTACTS_PROFILE:
            prepare_rung = _prepare_parallel_edit
        elif profile == layout.SERIES_CONTACT_DELETE_PROFILE:
            prepare_rung = _prepare_series_delete
        else:
            prepare_rung = _prepare_relocatable_rung
        candidate, registration_candidate, network = prepare_rung(
            hcp, hcp_raw, target, original, original_graph, request)
        if editor is not None and registration_candidate is not None:
            network["mirror_sha256"] = files.get(hcp.with_suffix(".hcpp").name)
            require(network["mirror_sha256"] is not None, "Missing native project registration mirror.")
            if profile == layout.COMPARISON_PROFILE:
                # Paired insert uses only selected cells and a saved native graph.
                # Goto can materialize intervening EXECUTEs between plan and apply.
                editor.allow_materialized_embedded = True
            network["editor_binding"] = {
                **TIMER_INSERT_BINDINGS,
                **WORD_BINDINGS,
                layout.COMPARISON_PROFILE: "selected_comparison",
                layout.SERIES_COMPARISON_PROFILE: "selected_series_comparison",
                layout.PARALLEL_CONTACTS_PROFILE: "selected_parallel_expand",
            }[profile]
        elif editor is not None and "compile_execute_relocation" in network:
            network["editor_binding"] = ("selected_series_comparison_delete"
                                         if profile == layout.SERIES_CONTACT_DELETE_PROFILE
                                         else "selected_parallel_remove")
    elif profile in (layout.INSERT_NETWORK_PROFILE, layout.NETWORK_REUSE_PROFILE):
        original_graph = _native_edit_graph(original, target)
        candidate, registration_candidate, network = _prepare_header_or_reuse(
            hcp, hcp_raw, target, original, original_graph, request, files=files, external=external)
        if editor is not None and registration_candidate is not None:
            network["mirror_sha256"] = files.get(hcp.with_suffix(".hcpp").name)
            require(network["mirror_sha256"] is not None, "Missing native project registration mirror.")
        if editor is not None and profile == layout.INSERT_NETWORK_PROFILE:
            has_embedded = "parent_registration_id" in network or "execute_registration" in network
            if network["successor_title"] is not None:
                if has_embedded or original_graph["program_name"] is not None:
                    network["editor_binding"] = "selected_insert"
            elif has_embedded or original_graph["program_name"] is not None or any(
                    node["network_marker_ordinal"] == network["anchor_ordinal"] and node["kind_raw"] in (6, 15)
                    for node in original_graph["elements"]):
                network["editor_binding"] = "selected_tail"
    elif profile == RESTORE_PROFILE:
        candidate, registration_candidate, network = _restore_candidate(hcp, hcp_raw, target, original, request)
    elif profile in STANDALONE_EDITS:
        if profile == layout.MC_RUNG_PROFILE:
            require(editor is None and target.suffix.lower() == ".ld", "MC insertion requires closed LD file mode.")
        interface = None
        host = (target, original) if target.suffix.lower() == ".fb" else None
        if profile == layout.PROJECT_CALL_PROFILE:
            interface, dependencies = _project_call_dependencies(hcp, hcp_raw, request, files, host=host)
            require(len(interface) != 29 or editor is None, "The 21/8 LiteST call requires closed file mode.")
        if target.suffix.lower() == ".fb":
            native = _native_edit_graph(original, target)
            require(native["program_name"] == program, "Native LD FB identity differs from HCP.")
            require(editor is None or profile == layout.EMBEDDED_PROFILE or original.endswith(st.ARCHIVE_62_TRAILER + b"\0" * 4),
                    "The LD FB editor requires an observed 6.2 native archive.")
            if editor is not None and profile in DEVICE_REPLACEMENT_PROFILES:
                node, where = layout._anchored_node(native, request)
                require(node["prefix_fields_raw"][9] == 0,
                        "The LD FB editor resets a protected native flag at " + where + ". Use closed file mode.")
        candidate, network = _build_edit(profile, original, target, request, interface)
        if profile == layout.PROJECT_CALL_PROFILE:
            network["dependencies"] = dependencies
            network["interface"] = [list(pin) for pin in interface]
        elif profile in (layout.PROJECT_PIN_PROFILE, layout.PROJECT_PIN_NAMES_PROFILE, layout.PROJECT_INPUT_PROFILE):
            _verify_project_call_interface(hcp, hcp_raw, request, files, network, host=host)
        if callee is not None:
            network["callee"] = callee
    else:
        document = inspect_bytes(original)
        require(document["program_name"] == program, "Native LD FB identity differs from HCP.")
        candidate, after = layout.append(original, request)
        network = layout.verify_delta(document, after, request)
    if profile == layout.EMBEDDED_PROFILE and (editor is not None or target.suffix.lower() == ".fb"):
        embedded_native = _native_edit_graph(original, target)
        root, parent = _execute_parent(hcp, hcp_raw, target)
        role = "7" if target.suffix.lower() == ".fb" else "1"
        require(parent.findtext("ProgType") == role,
                "Embedded source editing requires an ordinary LD subprogram or LD FB registration.")
        locations = layout.execute_locations(embedded_native)
        litest_registration.verify_execute_rows(root, parent.get("id"), locations, program_type=role)
        network["parent_registration_id"] = parent.get("id")
    if editor is not None and profile in MIXED_SELECTED_PROFILES | {layout.NETWORK_TITLE_PROFILE}:
        original_graph = _native_edit_graph(original, target)
        blocks = layout.execute_locations(original_graph)
        if blocks and "execute_registration" not in network:
            root, parent = _execute_parent(hcp, hcp_raw, target)
            role = parent.findtext("ProgType")
            require(role in ("0", "1", "7"), "Unsupported LD EXECUTE parent registration.")
            litest_registration.verify_execute_rows(root, parent.get("id"), blocks, program_type=role)
            binding = {layout.NETWORK_TITLE_PROFILE: "selected_title",
                       layout.COMPARISON_OPERAND_PROFILE: "selected_comparison_operand",
                       **TIMER_INSERT_BINDINGS, **TIMER_PIN_BINDINGS, **WORD_BINDINGS}[profile]
            network.update(editor_binding=binding, parent_registration_id=parent.get("id"))
        elif profile in WORD_BINDINGS:
            network["editor_binding"] = WORD_BINDINGS[profile]
        elif profile in TIMER_INSERT_BINDINGS and network.get("shifted_rows"):
            network["editor_binding"] = TIMER_INSERT_BINDINGS[profile]
        if blocks and profile in MIXED_SELECTED_PROFILES:
            # These paths use the bound network, native hash and named controls instead of copying a live graph.
            editor.allow_materialized_embedded = True
    series = network.get("series", {})
    if "parallel_branch_ids" in series or "branch_inlets" in series:
        original_graph = _native_edit_graph(original, target)
        locations = layout.execute_locations(original_graph)
        if locations:
            root, parent = _execute_parent(hcp, hcp_raw, target)
            role = parent.findtext("ProgType")
            require(role in ("0", "1", "7"), "Unsupported LD EXECUTE parent registration.")
            litest_registration.verify_execute_rows(root, parent.get("id"), locations, program_type=role)
            network["parent_registration_id"] = parent.get("id")
        if editor is not None:
            editor.allow_materialized_embedded = bool(locations)
            network["editor_binding"] = ("selected_parallel_leg_contact" if "branch_inlets" in series
                                         else "selected_parallel_common_contact")
    if editor_execute:
        _, state = editor.deletion_view(dirty=False)
        editor.select_network_for_deletion(native["networks"][request["network"] - 1], files, state)
    elif editor is not None and profile == layout.EMBEDDED_PROFILE:
        block, _ = layout._anchored_node(embedded_native, request)
        reveal = block["row_raw"]
        bound_network = None
        binding = "unique_registered_execute"
        if len(locations) > 1:
            bound_network = request["network"]
            reveal = embedded_native["networks"][bound_network - 1]["row_raw"]
            require((block["row_raw"], block["column_raw"]) == (reveal + 1, 1),
                    "With multiple EXECUTEs, editor source replacement requires a first-rung EXECUTE in column one.")
            binding = "selected_network_execute"
        _, state = editor.read_body(dirty=False, network=bound_network, reveal_row=reveal,
                                    native_sha256=storage.sha256(original))
        require(state["source_sha256"] == request["expected_source_sha256"],
                "Live EXECUTE source differs from the reviewed native source.")
        network = dict(network, row_raw=block["row_raw"], column_raw=block["column_raw"],
                       editor_binding=binding)
    elif network.get("editor_binding") in ("selected_tail", "selected_title", "selected_insert"):
        _, state = editor.deletion_view(dirty=False)
        ordinal = network["anchor_ordinal"] if network["editor_binding"] == "selected_tail" else network["ordinal"]
        editor.select_network_for_deletion(original_graph["networks"][ordinal - 1], files, state)
    elif network.get("editor_binding") in SELECTED_TIMER_BINDINGS | SELECTED_WORD_BINDINGS | {
        "selected_parallel_expand", "selected_parallel_remove", "selected_comparison", "selected_series_comparison",
        "selected_series_comparison_delete", "selected_parallel_common_contact", "selected_parallel_leg_contact",
        "selected_comparison_operand",
    }:
        _, state = editor.deletion_view(dirty=False)
        editor.select_network_for_deletion(original_graph["networks"][network["ordinal"] - 1], files, state)
    elif editor is not None and profile == layout.DELETE_PROFILE and (execute_delete or request.get("include_logic")):
        _, state = editor.deletion_view(dirty=False)
        editor.select_network_for_deletion(delete_graph["networks"][request["last"] - 1], files, state)
    elif editor is not None and profile == layout.NETWORK_REUSE_PROFILE:
        _, state = editor.deletion_view(dirty=False)
        native = _native_edit_graph(original, target)
        if "source_object" not in network:
            editor.select_network_for_deletion(native["networks"][request["network"] - 1], files, state)
        if "copied_execute" in network:
            number = network["ordinal"] if network["successor_title"] is not None else network["anchor_ordinal"]
            editor.select_network_for_deletion(native["networks"][number - 1], files, state)
        else:
            steps = _editor_reuse_binding(original, target, request, network, candidate)
            first = steps["iterations"][0] if "iterations" in steps else steps
            editor.select_network_for_deletion(first["anchor"], files, state)
            parallel = network.get("parallel_rung", first.get("parallel_rung", {}))
            three = len(parallel.get("parallel_contacts", ())) == 3
            require(not (three and request["op"] == "move_network" and layout.execute_locations(native)),
                    "Moving a three-branch rung with EXECUTE requires closed file mode for whole-graph verification.")
            if "project_call" in network or three or "mixed_parallel_branches" in first:
                editor.check_rung_clipboard()
            network["editor_steps"] = steps
    elif editor is not None:
        live, state = editor.read(dirty=False)
        if profile in STANDALONE_EDITOR_PROFILES:
            layout.verify_standalone_editor_graph(_native_edit_graph(original, target), live)
            if profile == layout.CONTACT_PROFILE:
                require(len(request["operand"]) <= 48 and layout.SYMBOL.fullmatch(request["operand"]),
                        "Editor contact switch requires a single symbol or structure member operand.")
        else:
            require(all(len(live[key]) == len(document[key]) for key in ("networks", "elements", "connections")),
                    "The clean editor graph and native file have different record counts.")
            layout.verify_protected(document, live, normalize_loaded=True)
            network = dict(network, row_raw=layout.tail_row(live))
    else:
        state = None
    require(_snapshot(hcp, held, ignored=ignored) == files,
            "Project files changed during preflight.")
    return dict(schema=1, profile=profile, mode=mode, project=str(hcp), program=program,
                target=str(target), request=request, files=files,
                candidate_sha256=storage.sha256(candidate) if candidate is not None else None,
                network=network, registration=registration, editor=state), (
                    (candidate, registration_candidate) if mode == "file" and registration_candidate is not None else candidate)


def plan(project, program, changes_file, output, mode, registration=None, pid=None):
    hcp = _project(project)
    output = _outside(output, hcp.parent)
    profile, request = _request(storage.read_json(changes_file))
    require(profile in EDITOR_PROFILES or mode == "file", "This ladder operation requires closed file mode.")
    with _hold_external_copy_source(hcp, request, output) as external:
        if mode == "file":
            require(registration is None and pid is None, "File mode uses the closed HCP, without editor options.")
            with exclusive_hcp(hcp) as hcp_raw:
                value, _ = _prepare(hcp, hcp_raw, program, request, mode=mode, external=external)
        else:
            require(registration is not None and pid is not None,
                    "Editor preflight requires --registration-baseline and --pid.")
            receipt = registration_baseline.load(registration)
            editor = _editor(hcp, program, pid, receipt, profile)
            editor._state(False)
            with editor.scope.entered():
                value, _ = _prepare(hcp, editor.scope.raw, program, request, mode=mode,
                                    registration=receipt, editor=editor, external=external)
    storage.write_json_new(output, value)
    return dict(status="ladder_network_prepared", mode=mode, target=value["target"],
                plan=str(output), plan_sha256=storage.sha256(output.read_bytes()),
                native_sha256=value["files"][Path(value["target"]).relative_to(hcp.parent).as_posix()],
                candidate_sha256=value["candidate_sha256"] if mode == "file" else None,
                network=value["network"], read_only=True)


def _validate_plan(value):
    require(set(value) == PLAN_FIELDS and value["schema"] == 1
            and value["mode"] in ("file", "editor") and type(value["program"]) is str
            and type(value["target"]) is str and type(value["project"]) is str
            and type(value["files"]) is dict and type(value["network"]) is dict, "Invalid ladder network plan.")
    profile, _ = _request(value["request"])
    require(profile == value["profile"] and (profile in EDITOR_PROFILES or value["mode"] == "file"),
            "Plan does not match the ladder network operation or mode.")
    return _project(value["project"])


def _progress(value, hcp):
    target = Path(value["target"])
    require(hcp.parent in target.parents, "Plan target is outside the project.")
    name = target.relative_to(hcp.parent).as_posix()
    require(name in value["files"], "Missing plan target baseline.")
    return dict(mode=value["mode"], phase="preflight", target=str(target), backup=None,
                baseline_sha256=value["files"][name], observed_native_sha256=None,
                disk_content_changed=False, buffer_changed=False, save_dispatched=False,
                non_target_files_verified=False)


def _failure(exc, result):
    try:
        actual = storage.sha256(_read_target(Path(result["target"])))
        result.update(observed_native_sha256=actual, disk_content_changed=actual != result["baseline_sha256"])
    except (BridgeError, OSError) as read_error:
        result.update(disk_content_changed=None, disk_observation_error=str(read_error))
    partial = (result["buffer_changed"] or result.get("buffer_dispatch_attempted") or result["save_dispatched"]
               or result["phase"] in ("replace", "readback")
               or (result["mode"] == "editor" and result["disk_content_changed"] is True))
    result.update(status="partial" if partial else "stopped", error=str(exc))
    if getattr(exc, "code", None):
        result["error_code"] = exc.code
    if getattr(exc, "requires_close_entire_project", False):
        result["requires_close_entire_project"] = True
    return result


def _apply_execute_pair(hcp, value, backup_root, result, *, external=None):
    with exclusive_project_file(hcp, writable=True) as hcp_handle:
        raw = read_locked(hcp_handle)
        target = _device_target(hcp, raw, value["program"], program_roles=("1",))
        with exclusive_project_file(target, writable=True) as ld_handle:
            original = read_locked(ld_handle)
            current, pair = _prepare(hcp, raw, value["program"], value["request"], mode="file",
                                     locked_target=(target, original), external=external)
            require(current == value, "Project or EXECUTE candidate changed since preflight.")
            native, hcp_candidate = pair
            if pair == (original, raw):
                return dict(result, status="ladder_network_file_unchanged", phase="complete", network=current["network"],
                            observed_native_sha256=result["baseline_sha256"], non_target_files_verified=True,
                            pair_verified=True)
            run = backup_root / ("ld-execute-" + uuid.uuid4().hex)
            run.mkdir(parents=True)
            result.update(phase="backup", backup=str(run), pair_verified=False)
            targets = [("native", target, ld_handle, original, native), ("hcp", hcp, hcp_handle, raw, hcp_candidate)]
            restoring = value["profile"] in (RESTORE_EXECUTE_PROFILE, RESTORE_PROFILE)
            reason = PAIRED_EDIT_BACKUPS.get(value["profile"], value["profile"])
            restore_operation = value["network"].get("restore_operation", value["request"]["op"])
            if restore_operation == "restore_execute_series_comparison":
                reason = PAIRED_EDIT_BACKUPS[layout.SERIES_COMPARISON_PROFILE]
            elif value["profile"] == RESTORE_PROFILE or restore_operation == "restore_execute_parallel_contacts":
                reason = PARALLEL_RESTORE_BACKUP
            elif restore_operation == "restore_execute_comparison":
                reason = PAIRED_EDIT_BACKUPS[layout.COMPARISON_PROFILE]
            elif restore_operation == "restore_execute_tonr":
                reason = PAIRED_EDIT_BACKUPS[layout.TONR_PROFILE]
            elif restore_operation == "restore_execute_timer":
                reason = PAIRED_EDIT_BACKUPS[layout.TIMER_PROFILE]
            elif restore_operation == "restore_execute_word":
                reason = PAIRED_EDIT_BACKUPS[layout.WORD_RUNG_PROFILE]
            backups = {kind: storage.create_backup(path, prior, run, reason, storage.sha256(after)).name
                       for kind, path, _, prior, after in targets}
            intent = dict(schema=1, operation=value["request"]["op"], project=str(hcp), target=str(target), backups=backups,
                          before={kind: storage.sha256(prior) for kind, _, _, prior, _ in targets},
                          after={kind: storage.sha256(after) for kind, _, _, _, after in targets})
            storage.write_json_new(run / "intent.json", intent)
            storage.write_json_new(run / "plan.json", value)
            relative = target.relative_to(hcp.parent).as_posix()
            require(_snapshot(hcp, {hcp.name: read_locked(hcp_handle), relative: read_locked(ld_handle)}) == value["files"],
                    "Project files changed before the paired EXECUTE write.")
            attempted = []
            try:
                result["phase"] = "replace"
                for kind, _, handle, prior, after in targets:
                    if prior == after:
                        continue
                    attempted.append((kind, handle, prior))
                    _write_existing(handle, after)
                result["phase"] = "readback"
                observed = {hcp.name: read_locked(hcp_handle), relative: read_locked(ld_handle)}
                require(observed == {hcp.name: hcp_candidate, relative: native}, "Paired EXECUTE readback differs.")
                expected = {**value["files"], hcp.name: intent["after"]["hcp"], relative: intent["after"]["native"]}
                require(_snapshot(hcp, observed) == expected, "Non-target files changed after the paired EXECUTE write.")
                result.update(status="ladder_network_file_restored" if restoring
                              else "ladder_network_file_verified", phase="complete", network=current["network"],
                              observed_native_sha256=intent["after"]["native"], disk_content_changed=True,
                              non_target_files_verified=True, pair_verified=True)
            except (BridgeError, OSError) as exc:
                rollback_errors = {}
                for kind, handle, prior in reversed(attempted):
                    try:
                        _write_existing(handle, prior)
                    except (BridgeError, OSError) as rollback:
                        rollback_errors[kind] = str(rollback)
                result.update(error=str(exc), rollback_errors=rollback_errors)
            landed = {}
            for kind, _, handle, prior, after in targets:
                try:
                    data = read_locked(handle)
                    state = "original" if data == prior else "candidate" if data == after else "other"
                    landed[kind] = dict(state=state, sha256=storage.sha256(data))
                except (BridgeError, OSError) as exc:
                    landed[kind] = dict(state="unreadable", error=str(exc))
            result["landed"] = landed
            if not result["pair_verified"]:
                result.update(status="stopped" if all(row["state"] == "original" for row in landed.values()) else "partial",
                              observed_native_sha256=landed["native"].get("sha256"),
                              disk_content_changed=(landed["native"]["state"] != "original"
                                                    if landed["native"]["state"] != "unreadable" else None))
            try:
                storage.write_json_new(run / "receipt.json", result)
            except (BridgeError, OSError) as exc:
                result.update(status="partial", receipt_error=str(exc))
            return result


def apply(plan_file, expected_plan_sha256, backup_root, experimental, save=False, buffer_receipt=None):
    require(experimental, "Ladder network apply requires --experimental.")
    value = _approved(plan_file, expected_plan_sha256)
    hcp = _validate_plan(value)
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    result = _progress(value, hcp)
    try:
        with _hold_external_copy_source(hcp, value["request"], plan_file, backup_root, buffer_receipt) as external:
            applied = _apply_reviewed(hcp, value, backup_root, result, save, buffer_receipt, external)
        if external is not None:
            applied["source_files_verified"] = True
        return applied
    except (BridgeError, OSError, ValueError) as exc:
        if "source_project" in value["request"]:
            result["source_files_verified"] = False
            result["non_target_files_verified"] = False
        return _failure(exc, result)


def _apply_reviewed(hcp, value, backup_root, result, save, buffer_receipt, external):
    if value["mode"] == "editor":
        require(save or buffer_receipt is not None, "Choose --save or a new --buffer-receipt path.")
        if buffer_receipt is not None:
            buffer_receipt = _outside(buffer_receipt, hcp.parent)
            require(not buffer_receipt.exists() and buffer_receipt.parent.is_dir(),
                    "A new buffer receipt path in an existing external directory is required.")
        return apply_editor(hcp, value, backup_root, result, save=save, buffer_receipt=buffer_receipt, external=external)
    require(not save and buffer_receipt is None, "Save/receipt flags apply only to editor mode.")
    if value["profile"] in PAIRED_PROFILES or "execute_registration" in value["network"]:
        return _apply_execute_pair(hcp, value, backup_root, result, external=external)
    with exclusive_hcp(hcp) as raw:
        current, candidate = _prepare(hcp, raw, value["program"], value["request"], mode="file", external=external)
        require(current == value, "Project, native hash or recomputed ladder candidate changed since preflight.")
        target = Path(current["target"])
        baseline = result["baseline_sha256"]
        restoring = current["profile"] == RESTORE_PROFILE
        if restoring and current["candidate_sha256"] == baseline:
            result.update(status="ladder_network_file_unchanged", phase="complete", network=current["network"],
                          observed_native_sha256=baseline, non_target_files_verified=True)
            return result
        result["phase"] = "backup"
        backup = storage.create_backup(target, storage.assert_hash(target, baseline), backup_root,
                                       current["profile"], current["candidate_sha256"])
        result["backup"] = str(backup)
        require(_snapshot(hcp, {hcp.name: raw}) == current["files"],
                "Project files changed before native replacement.")
        result["phase"] = "replace"
        _replace(target, baseline, candidate, allow_ld=current["profile"] in FILE_PROGRAM_PROFILES)
        result["phase"] = "readback"
        after = _read_target(target)
        require(after == candidate, "Native bytes differ from the exact reviewed candidate.")
        original = (backup / "original.native").read_bytes()
        if restoring:
            network = _restoration_summary(_native_edit_graph(original, target), _native_edit_graph(after, target),
                                           current["network"]["source_backup"], target)
        elif "compile_execute_relocation" in current["network"]:
            prepare_removal = (_prepare_series_delete if current["profile"] == layout.SERIES_CONTACT_DELETE_PROFILE
                               else _prepare_parallel_edit)
            rebuilt, registration, network = prepare_removal(
                hcp, raw, target, original, _native_edit_graph(original, target), current["request"])
            require(registration is None and rebuilt == after and network == current["network"],
                    "Saved branch removal or its expected compiler relocation differs from preflight.")
        elif "source_object" in current["network"] or "project_call" in current["network"]:
            network = current["network"]
        elif current["profile"] in STANDALONE_EDITS:
            _, verify = STANDALONE_EDITS[current["profile"]]
            details = []
            if current["profile"] == layout.PROJECT_CALL_PROFILE:
                details.append(current["network"]["interface"])
            network = verify(_native_edit_graph(original, target),
                             _native_edit_graph(after, target), current["request"], *details)
            for name in ("callee", "dependencies", "interface", "parent_registration_id"):
                if name in current["network"]:
                    network[name] = current["network"][name]
        else:
            network = layout.verify_delta(inspect_bytes(original), inspect_bytes(after), current["request"])
        expected = dict(current["files"])
        expected[target.relative_to(hcp.parent).as_posix()] = storage.sha256(after)
        require(_snapshot(hcp, {hcp.name: raw}) == expected, "Non-target files changed after replacement.")
        result.update(status="ladder_network_file_restored" if restoring else "ladder_network_file_verified",
                      phase="complete", network=network,
                      observed_native_sha256=storage.sha256(after), disk_content_changed=True,
                      non_target_files_verified=True)
        return result


def save_editor(receipt_file, expected_receipt_sha256, experimental):
    require(experimental, "Ladder network editor save requires --experimental.")
    receipt = _approved(receipt_file, expected_receipt_sha256)
    require(set(receipt) == {"schema", "plan", "backup", "buffer"} and receipt["schema"] == 1,
            "Invalid ladder network buffer receipt.")
    value = receipt["plan"]
    require(type(value) is dict and value.get("mode") == "editor", "Expected an editor buffer receipt.")
    hcp = _validate_plan(value)
    require(value["profile"] != layout.INSERT_EXECUTE_PROFILE,
            "Editor EXECUTE insertion saves with --save and requires a separate closed HCP confirmation.")
    _outside(receipt_file, hcp.parent)
    result = _progress(value, hcp)
    try:
        return save_editor_buffer(hcp, receipt, result)
    except (BridgeError, OSError, ValueError) as exc:
        return _failure(exc, result)


def confirm_execute(receipt_file, expected_receipt_sha256):
    receipt = _approved(receipt_file, expected_receipt_sha256)
    require(set(receipt) == {"schema", "plan", "backups", "files", "reference"} and receipt["schema"] == 1,
            "Invalid editor EXECUTE registration receipt.")
    value = receipt["plan"]
    require(type(value) is dict and value.get("mode") == "editor"
            and value.get("profile") in (layout.INSERT_EXECUTE_PROFILE, *PAIRED_EDIT_BACKUPS),
            "Expected a saved editor EXECUTE registration receipt.")
    hcp = _validate_plan(value)
    copying = value["profile"] == layout.NETWORK_REUSE_PROFILE and "copied_execute" in value["network"]
    relocating = not copying and value["profile"] in PAIRED_EDIT_BACKUPS
    require(not relocating or (receipt["reference"] is None and "execute_registration" in value["network"]),
            "Expected a paired editor EXECUTE relocation receipt.")
    require(not copying or type(receipt["reference"]) is str, "Expected the added EXECUTE reference in the copy receipt.")
    directory = _outside(receipt_file, hcp.parent).parent
    result = _progress(value, hcp)
    result.update(phase="closed_execute_registration_readback", backup=str(directory), pair_verified=False)

    def backed_up(path, digest):
        name = receipt["backups"].get(path.name)
        require(type(name) is str and name not in (".", "..") and Path(name).name == name and not Path(name).drive,
                "Invalid EXECUTE backup location.")
        backup = directory / name
        _no_links(backup / "backup.json")
        meta = storage.read_json(storage.regular_file(backup / "backup.json"))
        saved = _read_target(backup / "original.native")
        require(meta.get("target_path") == str(path) and meta.get("sha256") == digest == storage.sha256(saved),
                "The EXECUTE backup identity or content differs from the approved baseline.")
        return saved

    try:
        require(type(receipt["backups"]) is dict and type(receipt["files"]) is dict,
                "Invalid EXECUTE registration files or backups.")
        with _hold_external_copy_source(hcp, value["request"], receipt_file) as external, exclusive_hcp(hcp) as raw:
            target = _device_target(hcp, raw, value["program"], program_roles=("1",), writable=False)
            require(str(target) == value["target"], "Direct HCP resolves to a different native LD file.")
            name = target.relative_to(hcp.parent).as_posix()
            previous = backed_up(hcp, value["files"][hcp.name])
            original = backed_up(target, value["files"][name])
            observed = _snapshot(hcp, {hcp.name: raw})
            result["observed_hcp_sha256"] = observed[hcp.name]
            result["observed_native_sha256"] = observed.get(name)
            require(observed == {**receipt["files"], hcp.name: observed[hcp.name]},
                    "The native LD or another project file changed after the saved EXECUTE receipt.")
            native = storage.assert_hash(target, observed[name])
            fb = target.suffix.lower() == ".fb"
            role = "7" if fb else "1"
            original_graph = _native_edit_graph(original, target)
            prior_locations = layout.execute_locations(original_graph)
            network = value["network"]
            if relocating:
                if value["profile"] == layout.DELETE_PROFILE:
                    candidate, _, predicted = _prepare_execute_delete(hcp, previous, target, original, original_graph, value["request"])
                elif value["profile"] == layout.PARALLEL_CONTACTS_PROFILE:
                    candidate, _, predicted = _prepare_parallel_edit(hcp, previous, target, original, original_graph,
                                                                     value["request"])
                elif value["profile"] in RELOCATABLE_RUNG_PROFILES:
                    candidate, _, predicted = _prepare_relocatable_rung(hcp, previous, target, original, original_graph,
                                                                       value["request"])
                else:
                    candidate, _, predicted = _prepare_header_or_reuse(hcp, previous, target, original, original_graph,
                                                                       value["request"], files=value["files"],
                                                                       external=external)
                retired = 1 if value["profile"] == layout.PARALLEL_CONTACTS_PROFILE else len(predicted.get("removed_connections", ()))
                numbering = dict(retired=retired)
                if value["profile"] == layout.SERIES_COMPARISON_PROFILE:
                    numbering["series_insert"] = True
                if value["profile"] == layout.NETWORK_REUSE_PROFILE:
                    steps = _editor_reuse_binding(original, target, value["request"], predicted, candidate)
                    numbering = _editor_reuse_numbering(steps)
                    predicted["editor_steps"] = steps
                require(predicted == {k: v for k, v in network.items() if k not in ("mirror_sha256", "editor_binding")}
                        and storage.sha256(candidate) == value["candidate_sha256"],
                        "The saved network edit differs from the reviewed candidate.")
                result.update(_verify_saved_selected_network(candidate, native, function_block=fb, **numbering))
                registration = litest_registration.verify_deleted_editor_execute(
                    previous, raw, predicted["execute_registration"]["parent_id"], prior_locations,
                    layout.execute_locations(_native_edit_graph(native, target)), program_type=role)
            else:
                request = value["request"]
                if copying:
                    frozen = (_network_copy_source(hcp, previous, target, request, value["files"], external)
                              if "source_program" in request else None)
                    candidate, _, predicted = _prepare_execute_network_copy(hcp, previous, target, original, original_graph,
                                                                           request, source=frozen, external=external)
                    require(predicted == {k: v for k, v in network.items() if k != "mirror_sha256"}
                            and storage.sha256(candidate) == value["candidate_sha256"],
                            "The saved EXECUTE copy differs from the reviewed candidate.")
                    header, request, _ = _execute_copy_intents(original, original_graph, request, frozen)
                    source, _ = layout.insert_network(original, header, fb=fb)
                    parent_id = predicted["execute_registration"]["parent_id"]
                else:
                    source = original
                    parent_id = network["parent_registration_id"]
                graph = layout.verify_editor_execute_insert(source, native, request, fb=fb)
                require(graph["reference"] == receipt["reference"], "The direct LD EXECUTE reference differs from the receipt.")
                registration = litest_registration.verify_added_editor_execute(
                    previous, raw, parent_id, graph["execute_locations"], graph["reference"],
                    prior_locations=prior_locations, program_type=role)
                network = dict(network, reference=graph["reference"], source_sha256=graph["source_sha256"])
            require(_snapshot(hcp, {hcp.name: raw}) == observed, "Project files changed during closed EXECUTE readback.")
        result.update(status="ladder_network_editor_registration_verified", phase="complete", pair_verified=True,
                      non_target_files_verified=True, native_graph_verified=True, read_only=True,
                      disk_content_changed=observed[name] != result["baseline_sha256"], registration=registration,
                      network=network)
        if external is not None:
            result["source_files_verified"] = True
        return result
    except (BridgeError, OSError, ValueError) as exc:
        failed = _failure(exc, result)
        if failed.get("requires_close_entire_project"):
            failed["status"] = "stopped"
        return failed


def _editor(hcp, program, pid, receipt, profile):
    from autoshop_bridge.windows.ladder_network import Editor, EmbeddedEditor, ExecuteInsertionEditor, StandaloneEditor

    raw = registration_baseline._raw(receipt)
    if profile == layout.EMBEDDED_PROFILE:
        target = _device_target(hcp, raw, program, program_roles=("1",))
        return EmbeddedEditor(hcp, program, pid, receipt, target)
    if profile == layout.INSERT_EXECUTE_PROFILE:
        target = _device_target(hcp, raw, program, program_roles=("1",))
        return ExecuteInsertionEditor(hcp, program, pid, receipt, target)
    if profile in (layout.DELETE_PROFILE, layout.INSERT_NETWORK_PROFILE, layout.NETWORK_TITLE_PROFILE,
                   layout.NETWORK_REUSE_PROFILE):
        target = _device_target(hcp, raw, program)
        return ExecuteInsertionEditor(hcp, program, pid, receipt, target)
    if profile in STANDALONE_EDITOR_PROFILES:
        if (profile in EXISTING_ELEMENT_PROFILES | PROJECT_EDITOR_PROFILES | TIMER_PROFILES | WORD_BINDINGS.keys()
            | COMPARISON_PROFILES | SERIES_INSERT_PROFILES
                or profile in {layout.COIL_PROFILE, layout.PARALLEL_CONTACTS_PROFILE}):
            target = _device_target(hcp, raw, program)
        else:
            role = "0" if profile in CALL_PROFILES else "1"
            target = storage.writable_target(_ld_program(hcp, raw, program, role), allow_ld=True)
        return StandaloneEditor(hcp, program, pid, receipt, target)
    target = _target(hcp, raw, program)
    return Editor(hcp, program, pid, receipt, target)


def _session(hcp, value):
    receipt = value["registration"]
    require(type(receipt) is dict and type(value["editor"]) is dict,
            "Missing approved editor registration and clean graph evidence.")
    return _editor(hcp, value["program"], value["editor"]["identity"]["pid"],
                   registration_baseline.load(receipt), value["profile"])


def _embedded_source_delta(native, items):
    """Compare source contents as a multiset without assigning controls to grid positions."""
    from collections import defaultdict
    from autoshop_bridge.workflows.project_diff import _source_delta

    saved, live = defaultdict(list), defaultdict(list)
    for node in native["elements"]:
        body = node.get("embedded_st")
        if body is not None:
            saved[body["source"]].append(dict(network=node["network_marker_ordinal"], element_id=node["id"],
                                             row_raw=node["row_raw"], column_raw=node["column_raw"],
                                             reference=body["reference"]))
    for item in items:
        live[item["source_text"]].append(dict(editor=item["editor"], modified=item["modified"]))

    def excess(left, right, key):
        return [dict(source_sha256=storage.sha256(source.encode("utf-8")), source_text=source,
                     difference_count=len(rows) - len(right.get(source, ())), **{key: rows})
                for source, rows in left.items() if len(rows) > len(right.get(source, ()))]

    missing = excess(saved, live, "saved_blocks")
    different = excess(live, saved, "live_editors")
    changes = []
    if (len(missing) == len(different) == 1
            and len(missing[0]["saved_blocks"]) == len(different[0]["live_editors"]) == 1):
        old, new = missing[0], different[0]
        changes.append(dict(kind="embedded_source_candidate", native_binding_verified=False,
                            saved_block=old["saved_blocks"][0], live_editor=new["live_editors"][0],
                            source=_source_delta(old["source_text"].encode("utf-8"), new["source_text"].encode("utf-8"))))
    return dict(saved_count=sum(map(len, saved.values())), materialized_count=len(items),
                materialized_sha256=_digest(items), saved_excess=missing, live_excess=different,
                source_multiset_equal=not (missing or different), native_binding_verified=False,
                all_blocks_covered=False, clipboard_used=False), changes


def capture_active_draft(scope, target, program, *, allow_unsupported=False, disk_sha256=None,
                         expected_graph=None, include_graph=False):
    from autoshop_bridge.windows.ladder_controls import read_graph
    from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow, WinClipboard
    from tools.diagnostics.ladder_clipboard_snapshot import UnsupportedClipboardFormat, check_hglobal_formats

    hcp = scope.hcp
    name = target.relative_to(hcp.parent).as_posix()
    digest = disk_sha256 if disk_sha256 is not None else scope.receipt["native_hashes"][name]
    raw = storage.assert_hash(target, digest)
    is_fb = target.suffix.lower() == ".fb"
    require(raw.endswith(st.ARCHIVE_62_TRAILER + bytes(4)) if is_fb else st.is_archive_62(raw),
            "Ladder draft comparison requires an observed 6.2 archive.")
    native = _native_edit_graph(raw, target)
    require(not is_fb or native["program_name"] == program, "Native LD FB identity differs from HCP.")
    state = scope._session()
    require(state["title"].startswith("AutoShop V4.12.0.3  "), "Exact AutoShop version required.")
    try:
        window = LadderWindow(hcp.parent, program, pid=state["identity"]["pid"], whole=True)
    except BridgeError as exc:
        if ("Expected one open diagram window" in str(exc)
                or "Requested document must be the active tab" in str(exc)):
            raise FormatRejection(str(exc), code="ladder_editor_location_failed") from exc
        raise
    identity = scope.draft_identity(window, target)
    controls = tuple(sorted(window.embedded_source_controls()))
    base = dict(status="ladder_editor_diff_observed", project=str(hcp), target=str(target), program=program,
                read_only=True, dirty=any(window.program_title_matches(entry["document"]) for entry in state["dirty"]),
                identity=state["identity"], document=identity["document"], canvas=identity["editor"],
                native_sha256=digest, native_network_count=len(native["networks"]))
    if controls or any("embedded_st" in node for node in native["elements"]):
        require(expected_graph is None, "A whole-graph buffer receipt cannot use partial EXECUTE reads.")
        items = window.read_embedded_sources(limit=100)["items"] if controls else []
        require(tuple(item["editor"] for item in items) == controls
                and tuple(sorted(window.embedded_source_controls())) == controls
                and scope.draft_identity(window, target) == identity and scope._session() == state,
                "AutoShop embedded editors changed during the ladder draft read.")
        storage.assert_hash(target, digest)
        embedded, changes = _embedded_source_delta(native, items)
        return dict(base, scope="materialized_embedded_sources", coverage="partial",
                    reason="Live graph and editor-to-EXECUTE bindings are unavailable for mixed ladder diagrams.",
                    embedded_st=embedded, change_count=len(changes), changes=changes)
    if allow_unsupported:
        clipboard = WinClipboard()
        try:
            check_hglobal_formats(clipboard)
        except UnsupportedClipboardFormat as exc:
            return dict(scope="observed_ladder_graph", coverage="unsupported", reason=str(exc))
        finally:
            clipboard.close()
    live, _ = read_graph(window, standalone_62=True)
    if expected_graph is not None:
        layout.verify_standalone_editor_graph(expected_graph, live)
    require(scope.draft_identity(window, target) == identity and scope._session() == state,
            "AutoShop session changed during graph read.")
    storage.assert_hash(target, digest)
    changes = layout.editor_graph_differences(native, live)
    result = dict(base, scope="observed_ladder_graph", buffer_graph_sha256=_digest(live),
                  buffer_network_count=len(live["networks"]), change_count=len(changes), changes=changes)
    if include_graph:
        result["buffer_graph"] = live
    return result


def editor_diff(project, program, pid, registration, offset=0, limit=50, output=None):
    """Inspect an active document without committing any of its draft edits."""
    from autoshop_bridge.windows.project_registration import ProjectRegistrationScope

    hcp = _project(project)
    receipt = registration_baseline.load(_outside(registration, hcp.parent))
    require(0 <= offset and 1 <= limit <= 200, "Expected a nonnegative offset and a limit from 1 to 200.")
    if output is not None:
        output = _outside(output, hcp.parent)
        require(not output.exists() and output.parent.is_dir(), "Expected a new report path outside the project.")
    target = _device_target(hcp, registration_baseline._raw(receipt), program, program_roles=("0", "1", "2"))
    try:
        scope = ProjectRegistrationScope(receipt, hcp, pid, allowed_targets=(target.relative_to(hcp.parent).as_posix(),))
    except BridgeError as exc:
        if "Expected one AutoShop project window" in str(exc):
            raise FormatRejection(str(exc), code="ladder_editor_window_not_found") from exc
        raise
    with scope.entered(allow_draft=True):
        result = capture_active_draft(scope, target, program)
    storage.assert_hash(target, result["native_sha256"])
    if output is not None:
        storage.write_json_new(output, result)
        result["output"] = str(output)
    return dict(result, offset=offset, limit=limit, changes=result["changes"][offset:offset + limit])


def _insert_coil_buffer(editor, value, result, state, candidate):
    network = value["network"]
    expected = _native_edit_graph(candidate, editor.target)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    if "parallel_contacts" in network:
        payload = layout.parallel_coil_clipboard(candidate, expected, network)
        result["phase"] = "editor_parallel_coil_paste"
        result["clipboard_restoration"] = editor.paste_rung(
            network["row_raw"], payload, value["files"], state, dispatching)
        graph, token = editor.read(dirty=True)
        layout.verify_standalone_editor_graph(expected, graph)
        result["buffer_changed"] = True
        return layout.coil_readback(graph, network, live=True), token

    contacts = network["contacts"] if "contacts" in network else [network["contact"]]
    token = state
    for column, contact in enumerate(contacts):
        result["phase"] = "editor_contact_insert"
        opcode = layout.CONTACT_SPECS[contact["type"]][1]
        editor.insert_inline(network["row_raw"], column, opcode + " " + contact["operand"], value["files"], token,
                             dirty=column != 0, on_dispatch=dispatching if column == 0 else None)
        graph, token = editor.read(dirty=True)
        layout.verify_standalone_editor_graph(layout.coil_contact_stage(expected, network, column + 1), graph)
        result.update(buffer_changed=True, last_verified_buffer_stage="contact")
        if "contacts" in network:
            result["inserted_contacts_verified"] = column + 1
    result["phase"] = "editor_coil_insert"
    coil = network["coil"]
    opcode = layout.COIL_SPECS[coil["type"]][1]
    editor.insert_inline(network["row_raw"], len(contacts), opcode + " " + coil["operand"], value["files"], token)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    return layout.coil_readback(graph, network), token


def _insert_call_buffer(editor, value, result, state, candidate):
    request, network = value["request"], value["network"]
    row = network["row_raw"]
    expected = inspect_program_bytes(candidate, read_only_archive_62=True)
    result["phase"] = "editor_network_locate"
    editor._guard(value["files"], state, dirty=False)
    appending = request["op"] == "append_call"

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    token = state
    if appending:
        def dispatching_header():
            result["phase"] = "editor_network_insert"
            dispatching()

        editor.insert_call_header(row, request["title"], value["files"], state, dispatching_header)
        graph, token = editor.read(dirty=True)
        layout.verify_standalone_editor_graph(layout.call_editor_stage(expected, network, contact_inserted=False), graph)
        result.update(buffer_changed=True, last_verified_buffer_stage="header")
    result["phase"] = "editor_contact_insert"
    editor.insert_inline(row + 1, 0, "LD " + request["execute"], value["files"], token,
                         dirty=appending, on_dispatch=None if appending else dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(layout.call_editor_stage(expected, network, contact_inserted=True), graph)
    result.update(buffer_changed=True, last_verified_buffer_stage="contact", phase="editor_call_insert")
    editor.insert_inline(row + 1, 1, "CALL " + request["subprogram"], value["files"], token)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    return layout.call_readback(graph, network), token


def _set_call_buffer(editor, value, result, state, candidate):
    request, network = value["request"], value["network"]
    call = network["call"]
    expected = inspect_program_bytes(candidate, read_only_archive_62=True)
    result["phase"] = "editor_call_target"
    editor._guard(value["files"], state, dirty=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    editor.set_call_target(call["row_raw"], call["column_raw"], request["expected"], request["subprogram"],
                           value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.call_readback(graph, network), token


def _insert_network_buffer(editor, value, result, state, candidate):
    network = value["network"]
    expected = inspect_program_bytes(candidate, read_only_archive_62=True)
    result["phase"] = "editor_network_locate"
    editor._guard(value["files"], state, dirty=False)

    def dispatching():
        result.update(phase="editor_network_insert", buffer_changed=None, buffer_dispatch_attempted=True)

    editor.insert_network_header(network, value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return network, token


def _set_network_title_buffer(editor, value, result, state, candidate):
    network = value["network"]
    result["phase"] = "editor_network_locate"

    def dispatching():
        result.update(phase="editor_network_title", buffer_changed=None, buffer_dispatch_attempted=True)

    editor.set_network_title(network, value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(_native_edit_graph(candidate, editor.target), graph)
    result["buffer_changed"] = True
    return network, token


def _delete_network_buffer(editor, value, result, state, raw, candidate, *, selected=False):
    request = value["request"]
    function_block = editor.target.suffix.lower() == ".fb"
    before = _native_edit_graph(raw, editor.target)
    token = state
    if selected:
        require(not layout.execute_locations(before), "Buffered logic deletion requires a diagram without EXECUTE.")
        graph, token = editor.read(dirty=False)
        require({k: v for k, v in token.items() if k != "graph_sha256"} == state,
                "The original ladder canvas identity changed before buffered deletion.")
        layout.verify_standalone_editor_graph(before, graph)
    result["deleted_networks_verified"] = []
    for number in range(request["last"], request["first"] - 1, -1):
        partial_request = dict(request, first=number)
        expected = candidate if number == request["first"] else layout.delete(raw, partial_request, fb=function_block)[0]
        expected_graph = _native_edit_graph(expected, editor.target)
        result["phase"] = "editor_network_delete_locate"
        network = before["networks"][number - 1]

        def dispatching():
            result.update(phase="editor_network_delete", buffer_changed=None, buffer_dispatch_attempted=True,
                          attempted_original_network=number)

        if selected:
            position_state = {k: v for k, v in token.items() if k != "graph_sha256"}
            window = editor.select_network_for_deletion(network, value["files"], position_state)
            dispatching()
            window.window_message(window.main, 0x111, 33071, 0)
        else:
            editor.delete_network_header(network, value["files"], token, dispatching)
        graph, token = editor.read(dirty=True)
        layout.verify_standalone_editor_graph(expected_graph, graph)
        result["deleted_networks_verified"].append(number)
        result.update(buffer_changed=True, last_verified_buffer_stage="delete")
    return value["network"], token


def _replace_device_buffer(editor, value, result, state, candidate):
    network = value["network"]
    expected = _native_edit_graph(candidate, editor.target)
    switch_kind = value["profile"] == layout.CONTACT_PROFILE
    result["phase"] = "editor_contact_kind" if switch_kind else "editor_operand"
    editor._guard(value["files"], state, dirty=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    action = editor.switch_contact if switch_kind else editor.set_operand
    action(network, value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return network, token


def _replace_project_pin_buffer(editor, value, result, state, candidate):
    network = value["network"]
    result["phase"] = "editor_project_pin"
    editor._guard(value["files"], state, dirty=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    editor.set_project_pin(network, value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(_native_edit_graph(candidate, editor.target), graph)
    result["buffer_changed"] = True
    return layout.project_call_result(graph, network), token


def _set_parallel_contacts_buffer(editor, value, result, state, raw, candidate):
    report, files = value["network"], value["files"]
    if min(len(report["previous_contacts"]), len(report["parallel_contacts"])) == 1:
        return _first_parallel_branch_buffer(editor, value, result, state, raw, candidate)
    expected = _native_edit_graph(candidate, editor.target)
    adding = len(report["parallel_contacts"]) == 3
    three = expected if adding else _native_edit_graph(raw, editor.target)
    staged = layout.detached_parallel_contact_stage(three, report)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    result["phase"] = "editor_parallel_contact_insert" if adding else "editor_parallel_branch_split"
    if adding:
        if report.get("shifted_rows"):
            before = _native_edit_graph(raw, editor.target)
            _, expanded = layout.expand_third_parallel_branch(
                raw, before, value["request"], fb=editor.target.suffix.lower() == ".fb")
            result["phase"] = "editor_parallel_expand_network"
            editor.expand_parallel_network(report["row_successor"], files, state, dispatching)
            graph, state = editor.read(dirty=True)
            layout.verify_standalone_editor_graph(expanded, graph)
            result.update(phase="editor_parallel_contact_insert", buffer_changed=True,
                          last_verified_buffer_stage="expanded_network")
        contact = report["parallel_contacts"][-1]
        opcode = layout.CONTACT_SPECS[contact["type"]][1]
        editor.insert_inline(report["row_raw"]+4, 0, opcode + " " + contact["operand"], files, state,
                             dirty=state["dirty"], on_dispatch=dispatching)
    else:
        editor.parallel_branch_command(report, "split", files, state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(staged, graph)
    result.update(buffer_changed=True, last_verified_buffer_stage="detached_contact")
    result["phase"] = "editor_parallel_branch_join" if adding else "editor_parallel_contact_delete"
    editor.parallel_branch_command(report, "join" if adding else "delete_contact", files, token, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.coil_readback(graph, report, live=True), token


def _first_parallel_branch_buffer(editor, value, result, state, raw, candidate):
    report, files, request = value["network"], value["files"], value["request"]
    fb = editor.target.suffix.lower() == ".fb"
    detached = layout.first_parallel_editor_stage(raw, request, fb=fb, stage="detached")
    expected = _native_edit_graph(candidate, editor.target)
    token = state

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    adding = len(report["parallel_contacts"]) == 2
    if adding:
        if report["shifted_rows"]:
            expanded = layout.first_parallel_editor_stage(raw, request, fb=fb, stage="expanded")
            result["phase"] = "editor_parallel_expand_network"
            editor.expand_parallel_network(report["row_successor"], files, token, dispatching)
            graph, token = editor.read(dirty=True)
            layout.verify_standalone_editor_graph(expanded, graph)
            result.update(buffer_changed=True, last_verified_buffer_stage="expanded_network")
        contact = report["parallel_contacts"][1]
        command = layout.CONTACT_SPECS[contact["type"]][1] + " " + contact["operand"]
        result["phase"] = "editor_parallel_contact_insert"
        editor.insert_inline(report["row_raw"]+2, 0, command, files, token,
                             dirty=token["dirty"], on_dispatch=dispatching)
    else:
        result["phase"] = "editor_parallel_branch_split"
        editor.split_first_parallel_branch(report, files, token, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(detached, graph)
    result.update(buffer_changed=True, last_verified_buffer_stage="detached_contact")
    if adding:
        result["phase"] = "editor_parallel_branch_join"
        editor.join_parallel_coil(report["row_raw"], report["coil"]["operand"], files, token, dispatching)
    else:
        result["phase"] = "editor_parallel_contact_delete"
        editor.delete_first_parallel_contact(report, files, token, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.coil_readback(graph, report, live=True), token


def _timer_buffer(editor, value, result, state, candidate):
    request, network, files = value["request"], value["network"], value["files"]
    expected = _native_edit_graph(candidate, editor.target)
    stage = "tonr" if value["profile"] in (layout.TONR_PROFILE, layout.TONR_PIN_PROFILE) else "timer"

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    if value["profile"] in TIMER_PIN_BINDINGS:
        result["phase"] = f"editor_{stage}_pin"
        editor.set_timer_pin(network, files, state, dispatching)
    else:
        result["phase"] = f"editor_{stage}_contact"
        row = network["row_raw"]
        editor.insert_inline(row, 0, "LD " + request["contact"], files, state,
                             dirty=False, on_dispatch=dispatching)
        graph, token = editor.read(dirty=True)
        contact_stage = layout._standalone_editor_stage(expected, network["ordinal"], {network["timer"]["id"]})
        layout.verify_standalone_editor_graph(contact_stage, graph)
        result.update(phase=f"editor_{stage}_insert", buffer_changed=True, last_verified_buffer_stage="contact")
        command = layout.timer_command(request["pins"], request.get("instruction", "TONR"))
        editor.insert_inline(row, 1, command, files, token, on_dispatch=dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.timer_readback(graph, network, live=True), token


def _comparison_buffer(editor, value, result, state, candidate):
    network, files = value["network"], value["files"]
    expected = _native_edit_graph(candidate, editor.target)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    if value["profile"] == layout.COMPARISON_OPERAND_PROFILE:
        result["phase"] = "editor_comparison_operand"
        editor.set_comparison_operand(network, files, state, dispatching)
    else:
        result["phase"] = "editor_comparison_insert"
        row = network["row_raw"]
        editor.insert_inline(row, 0, layout.comparison_command(network["comparison"]), files, state,
                             dirty=False, on_dispatch=dispatching)
        graph, token = editor.read(dirty=True)
        staged = layout._standalone_editor_stage(expected, network["ordinal"], {network["coil"]["id"]})
        layout.verify_standalone_editor_graph(staged, graph)
        result.update(phase="editor_comparison_coil", buffer_changed=True, last_verified_buffer_stage="comparison")
        editor.insert_inline(row, 1, "OUT " + network["coil"]["operand"], files, token, on_dispatch=dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.comparison_readback(graph, network, live=True), token


def _series_insertion_buffer(editor, value, result, state, raw, candidate):
    network, files, request = value["network"], value["files"], value["request"]
    stage = layout.series_insertion_wire_stage(raw, request, fb=editor.target.suffix.lower() == ".fb")
    expected = _native_edit_graph(candidate, editor.target)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    comparison = value["profile"] == layout.SERIES_COMPARISON_PROFILE
    result["phase"] = "editor_series_comparison_column" if comparison else "editor_series_contact_column"
    editor.edit_series_column(network, request["expected"], files, state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(stage, graph)
    result.update(phase="editor_series_comparison_insert" if comparison else "editor_series_contact_insert",
                  buffer_changed=True, last_verified_buffer_stage="wire")
    if comparison:
        command = "AND" + layout.comparison_command(network["comparison"])[2:]
        readback = layout.comparison_readback
    else:
        command = layout.CONTACT_SPECS[request["type"]][1] + " " + request["operand"]
        readback = layout.series_contact_insert_readback
    editor.insert_inline(network["row_raw"], network["series"]["cursor_steps"], command,
                         files, token, on_dispatch=dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return readback(graph, network, live=True), token


def _delete_series_contact_buffer(editor, value, result, state, candidate):
    network = value["network"]
    result["phase"] = "editor_series_contact_delete"
    expected = _native_edit_graph(candidate, editor.target)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    editor.edit_series_column(network, value["request"]["expected"], value["files"], state, dispatching, delete=True)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.series_contact_delete_readback(graph, network), token


def _insert_project_call_buffer(editor, value, result, state, candidate):
    network = value["network"]
    expected = _native_edit_graph(candidate, editor.target)
    payload = layout.project_call_clipboard(candidate, expected, network)
    result["phase"] = "editor_project_call_paste"

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    result["clipboard_restoration"] = editor.paste_rung(
        network["row_raw"], payload, value["files"], state, dispatching)
    graph, token = editor.read(dirty=True)
    layout.verify_standalone_editor_graph(expected, graph)
    result["buffer_changed"] = True
    return layout.project_call_result(graph, network), token


def _insert_fb_buffer(editor, value, result, before, state):
    request, row = value["request"], value["network"]["row_raw"]
    result["phase"] = "editor_network_locate"
    editor._guard(value["files"], state, dirty=False)

    def dispatching_header():
        result.update(phase="editor_network_insert", buffer_changed=None, buffer_dispatch_attempted=True)

    editor.insert_header(row, request["title"], value["files"], state, dispatching_header)
    graph, token = editor.read(dirty=True)
    layout.verify_delta(before, graph, request, stage="header")
    result.update(buffer_changed=True, last_verified_buffer_stage="header", phase="editor_contact_insert")
    editor.insert_inline(row + 1, 0, "LD " + request["execute"], value["files"], token)
    graph, token = editor.read(dirty=True)
    layout.verify_delta(before, graph, request, stage="contact")
    result.update(last_verified_buffer_stage="contact", phase="editor_block_insert")
    editor.insert_inline(row + 1, 1, layout.command_text(request), value["files"], token)
    graph, token = editor.read(dirty=True)
    return layout.verify_delta(before, graph, request), token


def apply_editor(hcp, value, backup_root, result, *, save, buffer_receipt, external=None):
    profile = value["profile"]
    binding = value["network"].get("editor_binding")
    selected_header = ((profile == layout.INSERT_NETWORK_PROFILE and binding in ("selected_tail", "selected_insert"))
                       or (profile == layout.NETWORK_TITLE_PROFILE and binding == "selected_title"))
    paired_delete = profile == layout.DELETE_PROFILE and "execute_registration" in value["network"]
    paired_insert = profile == layout.INSERT_NETWORK_PROFILE and "execute_registration" in value["network"]
    paired_parallel = profile == layout.PARALLEL_CONTACTS_PROFILE and binding == "selected_parallel_expand"
    paired_comparison = profile == layout.COMPARISON_PROFILE and binding == "selected_comparison"
    selected_operand = (binding in ("selected_comparison_operand", "selected_word_operand")
                        or binding in TIMER_PIN_BINDINGS.values())
    selected_block = binding == "selected_word" or binding in TIMER_INSERT_BINDINGS.values()
    selected_series = binding in ("selected_series_comparison", "selected_series_comparison_delete",
                                  "selected_parallel_common_contact", "selected_parallel_leg_contact")
    selected_parallel_remove = profile == layout.PARALLEL_CONTACTS_PROFILE and binding == "selected_parallel_remove"
    selection_delete = profile == layout.DELETE_PROFILE and (paired_delete or value["request"].get("include_logic"))
    buffered_delete = selection_delete and not paired_delete and not save and buffer_receipt is not None
    selection_reuse = profile == layout.NETWORK_REUSE_PROFILE
    insert_execute = profile == layout.INSERT_EXECUTE_PROFILE
    if selection_delete and not buffered_delete:
        require(save and buffer_receipt is None,
                "Expanded network deletion requires explicit --save or a whole-graph buffer receipt without EXECUTE.")
    if selection_reuse:
        require(save and buffer_receipt is None, "Editor network reuse requires explicit --save and native readback.")
    if insert_execute:
        require(save and buffer_receipt is None, "Editor EXECUTE insertion requires explicit --save and project registration save.")
    if selected_header:
        require(save and buffer_receipt is None,
                "The selected editor header operation requires explicit --save and complete native readback.")
    if paired_parallel:
        require(save and buffer_receipt is None,
                "Editor branch expansion before EXECUTE requires explicit --save and project registration confirmation.")
    if paired_comparison:
        require(save and buffer_receipt is None,
                "Editor comparison insertion before EXECUTE requires explicit --save and project registration confirmation.")
    if binding == "selected_comparison_operand":
        require(save and buffer_receipt is None,
                "A comparison operand edit with EXECUTE requires explicit --save and native readback.")
    if binding in SELECTED_TIMER_BINDINGS:
        require(save and buffer_receipt is None,
                "The selected timer edit requires explicit --save and native readback.")
    if binding in SELECTED_WORD_BINDINGS:
        require(save and buffer_receipt is None,
                "The selected word instruction edit requires explicit --save and native readback.")
    if selected_series:
        require(save and buffer_receipt is None,
                "The selected serial contact or comparison edit requires explicit --save and native readback.")
    if selected_parallel_remove:
        require(save and buffer_receipt is None,
                "Editor branch removal before EXECUTE requires explicit --save and native readback.")
    editor = _session(hcp, value)
    require(str(editor.target) == value["target"], "Approved LD path changed.")
    with storage.target_lock(editor.target), editor.scope.entered():
        current, candidate = _prepare(hcp, editor.scope.raw, value["program"], value["request"],
                              mode="editor", registration=value["registration"], editor=editor,
                              ignored=(editor.lock,), external=external)
        require(current == value, "Editor, native or protected project baseline changed after preflight.")
        if (selection_delete or selection_reuse or insert_execute or selected_header or paired_parallel
                or selected_parallel_remove or paired_comparison or selected_series
                or selected_operand or selected_block):
            _, state = editor.deletion_view(dirty=False)
        elif profile == layout.EMBEDDED_PROFILE:
            _, state = editor.read_body(dirty=False, network=value["editor"].get("network"))
        else:
            before, state = editor.read(dirty=False)
        require(state == value["editor"], "The clean LD graph changed after preflight.")
        raw = storage.assert_hash(editor.target, result["baseline_sha256"])
        if insert_execute or "copied_execute" in value["network"]:
            return _insert_and_save_execute(editor, value, result, state, raw, backup_root, external=external)
        if paired_delete:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _delete_and_save_selected(editor, value, result, state, raw, candidate, paired_backup=paired_backup)
        if paired_insert:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _edit_and_save_selected_header(editor, value, result, state, raw, candidate, paired_backup=paired_backup)
        if paired_parallel:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _expand_and_save_selected_parallel(editor, value, result, state, raw, candidate, paired_backup)
        if paired_comparison:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _insert_and_save_selected_comparison(editor, value, result, state, raw, candidate, paired_backup)
        if selected_block and "execute_registration" in value["network"]:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _insert_and_save_selected_block(editor, value, result, state, raw, candidate, paired_backup)
        if selected_series and profile == layout.SERIES_COMPARISON_PROFILE:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _edit_and_save_selected_series(editor, value, result, state, raw, candidate, paired_backup)
        if selection_reuse and "execute_registration" in value["network"]:
            paired_backup = _backup_editor_execute(editor, value, result, raw, backup_root)
            return _reuse_and_save_selected(editor, value, result, state, raw, candidate, paired_backup=paired_backup)
        result["phase"] = "backup"
        backup = storage.create_backup(editor.target, raw, backup_root, value["profile"])
        result["backup"] = str(backup)
        if selected_operand:
            return _edit_and_save_selected_operand(editor, value, result, state, raw, candidate)
        if selected_block:
            return _insert_and_save_selected_block(editor, value, result, state, raw, candidate)
        if selected_series:
            return _edit_and_save_selected_series(editor, value, result, state, raw, candidate)
        if selected_parallel_remove:
            return _remove_and_save_selected_parallel(editor, value, result, state, raw, candidate)
        if selected_header:
            return _edit_and_save_selected_header(editor, value, result, state, raw, candidate)
        if selection_delete and not buffered_delete:
            return _delete_and_save_selected(editor, value, result, state, raw, candidate)
        if selection_reuse:
            return _reuse_and_save_selected(editor, value, result, state, raw, candidate)
        if profile == layout.EMBEDDED_PROFILE:
            result["phase"] = "editor_embedded_source_dispatch"
            editor.write_body(value["request"], value["files"], state,
                              lambda: result.update(buffer_dispatch_attempted=True))
            _, token = editor.read_body(dirty=True, network=state.get("network"))
            require(token == dict(state, dirty=True, source_sha256=value["network"]["source_sha256"]),
                    "Written embedded source or editor identity differs from the reviewed candidate.")
            result.update(buffer_changed=True, buffer_dirty=True)
            network = value["network"]
        elif profile in DEVICE_REPLACEMENT_PROFILES:
            network, token = _replace_device_buffer(editor, value, result, state, candidate)
        elif profile == layout.PROJECT_PIN_PROFILE:
            network, token = _replace_project_pin_buffer(editor, value, result, state, candidate)
        elif profile == layout.PROJECT_CALL_PROFILE:
            network, token = _insert_project_call_buffer(editor, value, result, state, candidate)
        elif profile == layout.SET_CALL_TARGET_PROFILE:
            network, token = _set_call_buffer(editor, value, result, state, candidate)
        elif profile in CALL_PROFILES:
            network, token = _insert_call_buffer(editor, value, result, state, candidate)
        elif profile == layout.INSERT_NETWORK_PROFILE:
            network, token = _insert_network_buffer(editor, value, result, state, candidate)
        elif profile == layout.NETWORK_TITLE_PROFILE:
            network, token = _set_network_title_buffer(editor, value, result, state, candidate)
        elif profile == layout.DELETE_PROFILE:
            network, token = _delete_network_buffer(editor, value, result, state, raw, candidate,
                                                    selected=buffered_delete)
        elif profile == layout.COIL_PROFILE:
            network, token = _insert_coil_buffer(editor, value, result, state, candidate)
        elif profile == layout.PARALLEL_CONTACTS_PROFILE:
            network, token = _set_parallel_contacts_buffer(editor, value, result, state, raw, candidate)
        elif profile in TIMER_PROFILES:
            network, token = _timer_buffer(editor, value, result, state, candidate)
        elif profile in SERIES_INSERT_PROFILES:
            network, token = _series_insertion_buffer(editor, value, result, state, raw, candidate)
        elif profile in COMPARISON_PROFILES:
            network, token = _comparison_buffer(editor, value, result, state, candidate)
        elif profile == layout.SERIES_CONTACT_DELETE_PROFILE:
            network, token = _delete_series_contact_buffer(editor, value, result, state, candidate)
        else:
            network, token = _insert_fb_buffer(editor, value, result, before, state)
        require(editor.files(locked=True) == value["files"], "Disk changed while editing the buffer.")
        result.update(last_verified_buffer_stage=_editor_final_stage(profile), network=network,
                      observed_native_sha256=result["baseline_sha256"], non_target_files_verified=True)
        receipt = dict(schema=1, plan=value, backup=str(backup), buffer=token)
        if buffer_receipt is not None:
            result["phase"] = "buffer_receipt"
            storage.write_json_new(buffer_receipt, receipt)
            result.update(buffer_receipt=str(buffer_receipt),
                          buffer_receipt_sha256=storage.sha256(buffer_receipt.read_bytes()))
        if save:
            return _save(editor, receipt, result, raw)
        result.update(status="ladder_network_buffer_verified", phase="buffer_verified")
    return result


def _execute_saved_files(editor, files):
    generated = {"steps.dat", "Compile/" + editor.target.stem + ".compile"}

    def stable_snapshot():
        try:
            return editor.files(locked=True)
        except BridgeError as error:
            if not any(name in files and str(error) == "Unexpected project entry: " + str(editor.scope.hcp.parent / name)
                       and not (editor.scope.hcp.parent / name).exists() for name in generated):
                raise
            return None

    return editor._wait(stable_snapshot, "stable saved EXECUTE project snapshot")


def _backup_editor_execute(editor, value, result, raw, backup_root):
    network = value["network"]
    hcp = editor.scope.hcp
    mirror = hcp.with_suffix(".hcpp")
    result.update(phase="backup", network=network, pair_verified=False)
    run = backup_root / ("ld-editor-execute-" + uuid.uuid4().hex)
    run.mkdir(parents=True)
    result["backup"] = str(run)
    reason = PAIRED_EDIT_BACKUPS.get(value["profile"], value["profile"])
    backups = {
        path.name: storage.create_backup(path, data, run, reason).name
        for path, data in ((editor.target, raw), (hcp, editor.scope.raw),
                           (mirror, storage.assert_hash(mirror, network["mirror_sha256"])))
    }
    storage.write_json_new(run / "intent.json", dict(plan=value, backups=backups))
    result["backups"] = backups
    return run, backups


def _insert_and_save_execute(editor, value, result, state, raw, backup_root, *, external=None):
    files, request, network = value["files"], value["request"], value["network"]
    run, backups = _backup_editor_execute(editor, value, result, raw, backup_root)
    result["phase"] = "editor_execute_locate"
    native = _native_edit_graph(raw, editor.target)

    def dispatching(phase):
        result.update(phase=phase, buffer_dispatch_attempted=True, buffer_changed=None)

    fb = editor.target.suffix.lower() == ".fb"
    insertion_base = raw
    position = network
    current = state
    if "copied_execute" in network:
        frozen = (_network_copy_source(editor.scope.hcp, editor.scope.raw, editor.target, request, files, external)
                  if "source_program" in request else None)
        header, request, _ = _execute_copy_intents(raw, native, request, frozen)
        insertion_base, _ = layout.insert_network(raw, header, fb=fb)
        position = network["copied_execute"]
        require(storage.sha256(insertion_base) == position["intermediate_sha256"], "EXECUTE copy header changed after preflight.")
        append = network["successor_title"] is None
        anchor = network["anchor_ordinal"] if append else network["ordinal"]
        window = editor.select_network_for_deletion(native["networks"][anchor - 1], files, state)

        def inserting_header():
            dispatching("editor_execute_copy_header")

        editor.insert_network_header(network, files, state, inserting_header, selected_window=window)
        _, current = editor.deletion_view(dirty=True)
        require(current == dict(state, dirty=True), "The diagram changed after copying the EXECUTE header.")
        result.update(buffer_changed=True, buffer_dirty=True)
        editor.select_network_for_deletion(dict(row_raw=network["row_raw"], marker_ordinal=network["ordinal"]), files, current)
    else:
        editor.select_network_for_deletion(native["networks"][request["network"] - 1], files, state)

    row, contact = position["row_raw"], "LD " + request["contact"]
    editor.insert_inline(row, 0, contact, files, current, dirty=current["dirty"],
                         on_dispatch=lambda: dispatching("editor_execute_contact"))
    _, dirty = editor.deletion_view(dirty=True)
    require(dirty == dict(state, dirty=True), "The diagram changed after the EXECUTE contact was inserted.")
    editor.verify_network_cell(row, 0, contact, files, dirty)
    token = editor.insert_execute(row, request["source"], files, dirty, dispatching)
    result.update(buffer_changed=True, buffer_dirty=True, buffer_source_verified=True, buffer_graph_verified=False,
                  phase="editor_execute_document_save")
    editor.save_execute(files, token, lambda: result.update(save_dispatched=True))
    result["phase"] = "editor_execute_document_readback"
    after = _execute_saved_files(editor, files)
    _, clean = editor.deletion_view(dirty=False)
    require(clean == state, "The saved EXECUTE document no longer matches the reviewed diagram.")
    written = storage.assert_hash(editor.target, after[editor.name])
    observed = storage.sha256(written)
    result.update(buffer_dirty=False, observed_native_sha256=observed, disk_content_changed=observed != files[editor.name])
    saved = layout.verify_editor_execute_insert(insertion_base, written, request, fb=fb)
    require(token["source_sha256"] == saved["source_sha256"], "Saved EXECUTE differs from the verified editor buffer.")
    _verify_editor_saved_files({**files, editor.name: observed}, after, editor.target, result, standalone=True)
    result.update(network={**network, "reference": saved["reference"],
                  "source_sha256": saved["source_sha256"]}, native_graph_verified=True,
                  buffer_changed=False)
    return _save_editor_execute_registration(editor, value, result, clean, after, run, backups, saved["reference"])


def _save_editor_execute_registration(editor, value, result, clean, after, run, backups, reference=None):
    mirror = editor.scope.hcp.with_suffix(".hcpp")
    result["phase"] = "editor_execute_project_save"
    editor.scope.observe()
    editor.scope._protected_files()
    editor._guard(after, clean, dirty=False)
    driver = editor.scope.driver
    active = driver.snapshot()
    result["project_save_dispatched"] = True
    driver.a.window_message(driver.a.main, 0x111, 32861)
    driver.verify_responsive(active)
    result.update(project_save_returned=True, requires_close_entire_project=True)
    result["phase"] = "editor_execute_project_readback"
    registered = _execute_saved_files(editor, after)
    require(mirror.name in registered and {k: v for k, v in registered.items() if k != mirror.name}
            == {k: v for k, v in after.items() if k != mirror.name},
            "Files other than the registration mirror changed during project save.")
    editor._guard(registered, clean, dirty=False)
    receipt = run / "registration-receipt.json"
    storage.write_json_new(receipt, dict(schema=1, plan=value, backups=backups, files=registered, reference=reference))
    result.update(status="ladder_network_editor_registration_pending", phase="awaiting_closed_hcp",
                  non_target_files_verified=True, registration_receipt=str(receipt),
                  registration_mirror=dict(before=value["files"][mirror.name], after=registered[mirror.name]),
                  registration_receipt_sha256=storage.sha256(receipt.read_bytes()))
    return result


def _delete_and_save_selected(editor, value, result, state, raw, candidate, *, paired_backup=None):
    request, files, network = value["request"], value["files"], value["network"]
    original = _native_edit_graph(raw, editor.target)
    numbers = list(range(request["last"], request["first"] - 1, -1))
    result.update(buffer_graph_verified=False, selected_original_networks=[], network=network)
    token = state
    for number in numbers:
        result["phase"] = "editor_network_delete_locate"
        window = editor.select_network_for_deletion(original["networks"][number - 1], files, token)
        result["selected_original_networks"].append(number)
        result.update(phase="editor_network_delete", buffer_changed=None, buffer_dispatch_attempted=True,
                      attempted_original_network=number)
        window.window_message(window.main, 0x111, 33071, 0)
        _, observed = editor.deletion_view(dirty=True)
        require(observed == dict(token, dirty=True), "The ladder document changed after delete dispatch.")
        token = observed
        result.update(buffer_changed=True, buffer_dirty=True)
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate,
                                        retired=len(network["removed_connections"]), settle=paired_backup is not None)
    saved["deleted_networks_verified"] = numbers
    if paired_backup is None:
        return saved
    return _complete_paired_editor_save(editor, value, saved, token, paired_backup)


def _complete_paired_editor_save(editor, value, saved, token, paired_backup):
    files = value["files"]
    saved["native_graph_verified"] = True
    after = {**files, editor.name: saved["observed_native_sha256"]}
    for removed in saved["native_generated_file_invalidations"]:
        del after[removed]
    return _save_editor_execute_registration(editor, value, saved, dict(token, dirty=False), after, *paired_backup)


def _insert_and_save_selected_comparison(editor, value, result, state, raw, candidate, paired_backup):
    files, network = value["files"], value["network"]
    before = _native_edit_graph(raw, editor.target)
    number = network["ordinal"]
    successor = before["networks"][number]
    editor.select_network_for_deletion(before["networks"][number - 1], files, state)
    result.update(phase="editor_comparison_insert", network=network, buffer_graph_verified=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    row = network["row_raw"]
    editor.insert_inline(row, 0, layout.comparison_command(network["comparison"]), files, state,
                         dirty=False, on_dispatch=dispatching)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed after inserting the comparison.")
    editor.select_network_for_deletion(dict(successor, row_raw=successor["row_raw"]+network["shifted_rows"]), files, token)
    result.update(phase="editor_comparison_coil", buffer_changed=True, buffer_dirty=True,
                  last_verified_buffer_stage="shifted_successor")
    coil = "OUT " + network["coil"]["operand"]
    editor.insert_inline(row, 1, coil, files, token, on_dispatch=dispatching)
    editor.verify_network_cell(row, 1, coil, files, token)
    result.update(buffer_changed=True, last_verified_buffer_stage="new_comparison_coil")
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=0, settle=True)
    return _complete_paired_editor_save(editor, value, saved, token, paired_backup)


def _insert_and_save_selected_block(editor, value, result, state, raw, candidate, paired_backup=None):
    files, network = value["files"], value["network"]
    number, row = network["ordinal"], network["row_raw"]
    original = _native_edit_graph(raw, editor.target)
    editor.select_network_for_deletion(original["networks"][number - 1], files, state)
    stage = _editor_final_stage(value["profile"])
    result.update(phase=f"editor_{stage}_contact", network=network, buffer_graph_verified=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    source = network["contact"]
    contact = layout.CONTACT_SPECS[source.get("type", "normally_open")][1] + " " + source["operand"]
    editor.insert_inline(row, 0, contact, files, state, dirty=False, on_dispatch=dispatching)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed after inserting the contact.")
    editor.verify_network_cell(row, 0, contact, files, token)
    result.update(phase=f"editor_{stage}_insert", buffer_dirty=True, buffer_changed=True,
                  last_verified_buffer_stage="contact")
    word_rung = value["profile"] == layout.WORD_RUNG_PROFILE
    block = network["word"] if word_rung else network["timer"]
    comparison = network.get("comparison")
    if comparison is not None:
        result["phase"] = "editor_word_comparison"
        editor.insert_inline(row, 1, "AND" + layout.comparison_command(comparison)[2:], files, token,
                             on_dispatch=dispatching)
        editor.verify_selected_comparison_inputs(comparison, files, token)
        result.update(phase="editor_word_insert", last_verified_buffer_stage="comparison_pins",
                      buffer_comparison_verified=True)
    command = (layout.word_command(block) if word_rung
               else layout.timer_command(block["pins"], block.get("instruction", "TONR")))
    editor.insert_inline(row, block.get("cursor_steps", 1), command, files, token, on_dispatch=dispatching)
    if network.get("shifted_rows"):
        successor = original["networks"][number]
        shifted = dict(successor, row_raw=successor["row_raw"] + network["shifted_rows"])
        editor.select_network_for_deletion(shifted, files, token)
        result["last_verified_buffer_stage"] = "shifted_successor"
    editor.verify_selected_block_operands(block, files, token)
    result.update(buffer_changed=True, last_verified_buffer_stage=f"{stage}_pins")
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=0, settle=True,
                                        readback=layout.word_readback if word_rung else layout.timer_readback)
    if paired_backup is not None:
        return _complete_paired_editor_save(editor, value, saved, token, paired_backup)
    return dict(saved, native_graph_verified=True)


def _edit_and_save_selected_series(editor, value, result, state, raw, candidate, paired_backup=None):
    files, network, request = value["files"], value["network"], value["request"]
    delete = value["profile"] == layout.SERIES_CONTACT_DELETE_PROFILE
    before = _native_edit_graph(raw, editor.target)
    number = network["ordinal"]
    editor.select_network_for_deletion(before["networks"][number - 1], files, state)
    node, _ = layout._anchored_node(before, request)
    common = "parallel_branch_ids" in network["series"]
    branch = "branch_inlets" in network["series"]
    result.update(phase=("editor_parallel_leg_contact" if branch else "editor_parallel_common_column" if common else
                        "editor_series_comparison_delete" if delete else "editor_series_comparison_column"),
                  network=network, buffer_graph_verified=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    if branch and delete:
        editor.replace_series_contact_with_wire(network, request["expected"], files, state, dispatching)
    else:
        editor.edit_series_column(network, request["expected"], files, state, dispatching, delete=delete, native_node=node)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed during the series column edit.")
    result.update(buffer_changed=True, buffer_dirty=True, last_verified_buffer_stage="series_column")
    readback = None
    if branch:
        row, steps = network["row_raw"], network["series"]["cursor_steps"]
        if delete:
            command = ""
            readback = layout.series_contact_delete_readback
        else:
            editor.verify_network_cell(row, steps + 1, "LD " + request["expected"], files, token)
            contact = network["contact"]
            command = layout.CONTACT_SPECS[contact["type"]][1] + " " + contact["operand"]
            result["phase"] = "editor_parallel_leg_insert"
            editor.insert_inline(row, steps, command, files, token, on_dispatch=dispatching)
            readback = layout.series_contact_insert_readback
        editor.verify_network_cell(row, steps, command, files, token)
        result.update(buffer_changed=True, last_verified_buffer_stage="parallel_leg_contact")
    elif common:
        row, steps = network["row_raw"], network["series"]["cursor_steps"]
        if delete:
            command = "OUT " + network["series"]["following_text"]
            readback = layout.series_contact_delete_readback
        else:
            contact = network["contact"]
            command = layout.CONTACT_SPECS[contact["type"]][1] + " " + contact["operand"]
            result["phase"] = "editor_parallel_common_insert"
            editor.insert_inline(row, steps, command, files, token, on_dispatch=dispatching)
            readback = layout.series_contact_insert_readback
        editor.verify_network_cell(row, steps, command, files, token)
        result.update(buffer_changed=True, last_verified_buffer_stage="parallel_common_contact")
    elif not delete:
        result["phase"] = "editor_series_comparison_insert"
        command = "AND" + layout.comparison_command(network["comparison"])[2:]
        editor.insert_inline(network["row_raw"], network["series"]["cursor_steps"], command,
                             files, token, on_dispatch=dispatching)
        successor = before["networks"][number]
        shifted = dict(successor, row_raw=successor["row_raw"]+network["shifted_rows"])
        editor.select_network_for_deletion(shifted, files, token)
        result.update(buffer_changed=True, last_verified_buffer_stage="shifted_successor")
    common_allocation = (before["next_connection_raw"], network["row_raw"], delete) if common else None
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=0, settle=True,
                                        series_insert=not delete and not (common or branch), readback=readback,
                                        common_allocation=common_allocation)
    if paired_backup is not None:
        return _complete_paired_editor_save(editor, value, saved, token, paired_backup)
    return dict(saved, native_graph_verified=True)


def _edit_and_save_selected_operand(editor, value, result, state, raw, candidate):
    files, request, network = value["files"], value["request"], value["network"]
    before = _native_edit_graph(raw, editor.target)
    editor.select_network_for_deletion(before["networks"][network["ordinal"] - 1], files, state)
    original_node, _ = layout._anchored_node(before, request)
    timer_pin = value["profile"] in TIMER_PIN_BINDINGS
    word_operand = value["profile"] == layout.WORD_OPERAND_PROFILE
    stage = _editor_final_stage(value["profile"])
    result.update(phase=f"editor_{stage}", network=network, buffer_graph_verified=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    if word_operand:
        editor.set_instruction_operand(network, network["word"], files, state, dispatching, native_node=original_node)
    else:
        edit = editor.set_timer_pin if timer_pin else editor.set_comparison_operand
        edit(network, files, state, dispatching, native_node=original_node)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed during the operand edit.")
    result.update(buffer_dirty=True, buffer_changed=True)
    if timer_pin or word_operand:
        editor.verify_selected_block_operands(network["timer" if timer_pin else "word"], files, token)
        result["last_verified_buffer_stage"] = stage + "s"
    else:
        changed_node, _ = layout._anchored_node(_native_edit_graph(candidate, editor.target), request)
        editor.verify_selected_comparison_inputs(changed_node, files, token)
        result["last_verified_buffer_stage"] = "comparison_inputs"
    readback = layout.word_readback if word_operand else layout.timer_readback if timer_pin else None
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=0, settle=True,
                                        readback=readback)
    return dict(saved, native_graph_verified=True)


def _remove_and_save_selected_parallel(editor, value, result, state, raw, candidate):
    files, network = value["files"], value["network"]
    before = _native_edit_graph(raw, editor.target)
    editor.select_network_for_deletion(before["networks"][network["ordinal"]-1], files, state)
    result.update(network=network, buffer_graph_verified=False, phase="editor_parallel_branch_split")

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    three = len(network["previous_contacts"]) == 3
    if three:
        editor.parallel_branch_command(network, "split", files, state, dispatching)
    else:
        editor.split_first_parallel_branch(network, files, state, dispatching)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed after splitting the branch.")
    result.update(buffer_changed=True, buffer_dirty=True, phase="editor_parallel_contact_delete")
    if three:
        editor.parallel_branch_command(network, "delete_contact", files, token, dispatching)
    else:
        editor.delete_first_parallel_contact(network, files, token, dispatching)
    row = network["row_raw"]
    editor.verify_network_cell(row + (4 if three else 2), 0, "", files, token)
    editor.verify_network_cell(row, 1, "OUT " + network["coil"]["operand"], files, token)
    result.update(buffer_changed=True, last_verified_buffer_stage="removed_branch_cell")
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=1, settle=True)
    return dict(saved, native_graph_verified=True)


def _expand_and_save_selected_parallel(editor, value, result, state, raw, candidate, paired_backup):
    files, network = value["files"], value["network"]
    successor = network["row_successor"]
    require(network["shifted_rows"] == 2 and successor is not None, "Expected an approved two-row expansion.")
    result.update(phase="editor_parallel_expand_network", network=network, buffer_graph_verified=False)

    def dispatching():
        result.update(buffer_changed=None, buffer_dispatch_attempted=True)

    editor.expand_parallel_network(successor, files, state, dispatching)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The selected ladder document changed after expanding its drawing rows.")
    editor.select_network_for_deletion(dict(successor, row_raw=successor["row_raw"]+2), files, token)
    result.update(phase="editor_parallel_contact_insert", buffer_changed=True, buffer_dirty=True,
                  last_verified_buffer_stage="expanded_selection")
    contact = network["parallel_contacts"][-1]
    row = contact["id"] // 100
    command = layout.CONTACT_SPECS[contact["type"]][1] + " " + contact["operand"]
    editor.insert_inline(row, 0, command, files, token, on_dispatch=dispatching)
    editor.verify_network_cell(row, 0, command, files, token)
    result.update(phase="editor_parallel_branch_join", buffer_changed=True,
                  last_verified_buffer_stage="new_contact_operand")
    if len(network["previous_contacts"]) == 1:
        editor.join_parallel_coil(network["row_raw"], network["coil"]["operand"], files, token, dispatching)
    else:
        editor.parallel_branch_command(network, "join", files, token, dispatching)
    require(editor.deletion_view(dirty=True)[1] == token, "The selected ladder document changed after the branch join.")
    result["buffer_changed"] = True
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=1, settle=True)
    return _complete_paired_editor_save(editor, value, saved, token, paired_backup)


def _edit_and_save_selected_header(editor, value, result, state, raw, candidate, *, paired_backup=None):
    files, network = value["files"], value["network"]
    original = _native_edit_graph(raw, editor.target)
    result.update(phase="editor_network_locate", network=network, buffer_graph_verified=False)
    binding = network["editor_binding"]
    ordinal = network["anchor_ordinal"] if binding == "selected_tail" else network["ordinal"]
    window = editor.select_network_for_deletion(original["networks"][ordinal - 1], files, state)
    rename = binding == "selected_title"

    def dispatching():
        result.update(phase="editor_network_title" if rename else "editor_network_insert",
                      buffer_changed=None, buffer_dispatch_attempted=True)

    if rename:
        editor.set_network_title(network, files, state, dispatching, selected_window=window)
    elif binding == "selected_insert":
        editor.insert_network_header(network, files, state, dispatching, selected_window=window)
    else:
        editor.insert_call_header(network["row_raw"], network["title"], files, state, dispatching)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The ladder document changed after editing the selected network header.")
    result.update(buffer_changed=True, buffer_dirty=True)
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate, retired=0, settle=True)
    if paired_backup is not None:
        return _complete_paired_editor_save(editor, value, saved, token, paired_backup)
    return dict(saved, native_graph_verified=True)


def _three_branch_reuse_paste(raw, target, steps):
    expected = _native_edit_graph(raw, target)
    number = steps["inserted_ordinal"]
    row = steps["inserted_row"] + 1
    rung = layout.parallel_network_intent(expected, number, allow_three=True)
    require(rung is not None and len(rung["parallel_contacts"]) == 3,
            "The intermediate candidate lacks the planned three-branch rung.")
    report = dict(ordinal=number, row_raw=row, coil=dict(id=row * 100 + 1, operand=rung["coil"], type="ordinary"),
                  parallel_contacts=[dict(contact, id=(row + index * 2) * 100)
                                     for index, contact in enumerate(rung["parallel_contacts"])])
    return report, expected, layout.parallel_coil_clipboard(raw, expected, report)


def _mixed_parallel_reuse_paste(raw, target, steps):
    expected = _native_edit_graph(raw, target)
    number, row = steps["inserted_ordinal"], steps["inserted_row"] + 1
    mixed = layout.mixed_parallel_members(expected, number)
    require(mixed is not None and mixed[0] == steps["mixed_parallel_branches"],
            "The intermediate candidate lacks the planned mixed parallel network.")
    branches, members = mixed
    # A horizontal wire has no operand control. Its connectivity is checked
    # by the native paste payload and the complete saved diagram.
    cells = [dict(row=node["row_raw"], column=node["column_raw"], operand=node["text"])
             for node in members if node["kind_raw"] not in (7, 8)]
    report = dict(ordinal=number, row_raw=row, mixed_parallel_branches=branches, cells=cells)
    return report, expected, layout.mixed_parallel_clipboard(raw, expected, number)


def _reuse_and_save_selected(editor, value, result, state, raw, candidate, *, paired_backup=None):
    files, network = value["files"], value["network"]
    steps = network["editor_steps"]
    result.update(buffer_graph_verified=False, executed_cells=[], verified_cells=[], network=network,
                  phase="editor_network_reuse_locate")
    token = state
    if "iterations" in steps:
        result["completed_editor_moves"] = []
        for item in steps["iterations"]:
            editor.select_network_for_deletion(item["source"], files, token)
            token = _reuse_selected_step(editor, files, result, token, item)
            editor.select_network_for_deletion(item["execute_after"], files, token)
            result["completed_editor_moves"].append(item["execute_after"]["marker_ordinal"])
    elif "project_call" in network:
        copied = network["project_call"]
        expected = _native_edit_graph(candidate, editor.target)
        payload = layout.project_call_clipboard(candidate, expected, copied)
        token = _reuse_selected_step(editor, files, result, token, steps, project_call=(copied, expected, payload))
    else:
        parallel = network.get("parallel_rung", steps.get("parallel_rung", {}))
        paste = None
        mixed = "mixed_parallel_branches" in steps
        if mixed or len(parallel.get("parallel_contacts", ())) == 3:
            inserted = candidate
            if "remove_after_insert" in steps:
                insert_only = dict(value["request"], op="copy_network")
                inserted, _ = layout.reuse_network(raw, insert_only, fb=editor.target.suffix.lower() == ".fb",
                                                    allow_execute=True)
            prepare_paste = _mixed_parallel_reuse_paste if mixed else _three_branch_reuse_paste
            paste = prepare_paste(inserted, editor.target, steps)
        token = _reuse_selected_step(editor, files, result, token, steps, parallel=parallel, parallel_paste=paste)
        if paste is not None and "remove_after_insert" in steps and not layout.execute_locations(paste[1]):
            result["phase"] = "editor_parallel_move_buffer_readback"
            live, observed = editor.read(dirty=True)
            require({k: v for k, v in observed.items() if k != "graph_sha256"} == token,
                    "The ladder canvas changed while reading the moved rung.")
            layout.verify_standalone_editor_graph(_native_edit_graph(candidate, editor.target), live)
            result["buffer_graph_verified"] = True
    saved = _save_selected_network_edit(editor, files, result, token, raw, candidate,
                                        settle=paired_backup is not None, **_editor_reuse_numbering(steps))
    if paired_backup is None:
        return dict(saved, native_graph_verified=True)
    return _complete_paired_editor_save(editor, value, saved, token, paired_backup)


def _reuse_selected_step(editor, files, result, state, steps, *, parallel=None, project_call=None, parallel_paste=None):
    parallel = parallel or steps.get("parallel_rung")
    require(parallel is None or len(parallel["parallel_contacts"]) == 2 or parallel_paste is not None,
            "The editor has no verified payload for the planned three-branch reconstruction.")
    window = editor.select_network_for_deletion(steps["anchor"], files, state)

    def dispatching_header():
        result.update(phase="editor_network_reuse_insert", buffer_changed=None, buffer_dispatch_attempted=True)

    row = steps["inserted_row"]
    if steps["append"]:
        editor.insert_call_header(row, steps["title"], files, state, dispatching_header)
    else:
        editor._insert_header(window, steps["title"], files, state, dispatching_header)
    _, token = editor.deletion_view(dirty=True)
    require(token == dict(state, dirty=True), "The ladder document changed after network insertion.")
    inserted = dict(row_raw=row, marker_ordinal=steps["inserted_ordinal"])
    editor.select_network_for_deletion(inserted, files, token)
    result.update(buffer_changed=True, buffer_dirty=True, phase="editor_network_reuse_rung")
    if project_call is not None:
        report, expected, payload = project_call
        if not steps["append"]:
            def dispatching_row():
                result["phase"] = "editor_project_call_insert_rows"
                result["drawing_rows_dispatched"] = result.get("drawing_rows_dispatched", 0) + 1

            height = steps["call_height"]
            for _ in range(height // 2 - 1):
                editor.insert_drawing_row(report["row_raw"], files, token, dispatching_row)
            editor.select_network_for_deletion(dict(row_raw=row + height + 1,
                                                     marker_ordinal=inserted["marker_ordinal"] + 1), files, token)
            editor.select_network_for_deletion(inserted, files, token)
            result["expanded_network_verified"] = inserted["marker_ordinal"]

        def dispatching_call():
            result.update(phase="editor_project_call_paste", call_paste_dispatched=True)

        result["clipboard_restoration"] = editor.paste_rung(report["row_raw"], payload, files, token, dispatching_call)
        result["phase"] = "editor_project_call_buffer_readback"
        editor.verify_copied_project_call(report, expected, files, token)
        result["buffer_call_verified"] = True
    if parallel_paste is not None:
        report, expected, payload = parallel_paste
        mixed = "mixed_parallel_branches" in report
        if not steps["append"]:
            def dispatching_row():
                result["phase"] = "editor_parallel_insert_row"
                result["drawing_rows_dispatched"] = result.get("drawing_rows_dispatched", 0) + 1

            for expected_span in range(5, 2 * report.get("mixed_parallel_branches", 3) + 2, 2):
                editor.insert_drawing_row(report["row_raw"], files, token, dispatching_row)
                editor.select_network_for_deletion(dict(row_raw=row + expected_span,
                                                         marker_ordinal=inserted["marker_ordinal"] + 1), files, token)
                editor.select_network_for_deletion(inserted, files, token)
            result["expanded_network_verified"] = inserted["marker_ordinal"]

        def dispatching_parallel():
            result.update(phase="editor_mixed_parallel_paste" if mixed else "editor_three_branch_paste",
                          parallel_paste_dispatched=True)

        result["clipboard_restoration"] = editor.paste_rung(report["row_raw"], payload, files, token, dispatching_parallel)
        result["phase"] = "editor_parallel_buffer_readback" if mixed else "editor_three_branch_buffer_readback"
        if layout.execute_locations(expected):
            if mixed:
                for cell in report["cells"]:
                    result["attempted_cell"] = cell
                    editor.verify_network_cell(cell["row"], cell["column"], "LD " + cell["operand"], files, token)
                    result["verified_cells"].append(cell)
            else:
                editor.verify_copied_parallel_operands(report, files, token)
            result["buffer_parallel_operands_verified"] = True
        else:
            live, observed = editor.read(dirty=True)
            require({k: v for k, v in observed.items() if k != "graph_sha256"} == token,
                    "The ladder canvas changed while reading the inserted parallel rung.")
            layout.verify_standalone_editor_graph(expected, live)
            result["buffer_graph_verified"] = "remove_after_insert" not in steps
            result["buffer_parallel_rung_verified"] = True
    elif parallel is not None:
        if not steps["append"]:
            def dispatching_row():
                result.update(phase="editor_parallel_insert_row", row_insert_dispatch_attempted=True)

            editor.insert_drawing_row(parallel["row_raw"], files, token, dispatching_row)
            # Empty drawing rows cannot be located by selected network number.
            # Rebind to both visible headers before adding the branch.
            editor.select_network_for_deletion(dict(row_raw=row + 5, marker_ordinal=inserted["marker_ordinal"] + 1),
                                               files, token)
            editor.select_network_for_deletion(inserted, files, token)
            result["expanded_network_verified"] = inserted["marker_ordinal"]
        row = parallel["row_raw"]
        upper, bottom = parallel["parallel_contacts"]
        for offset, column, contact, opcode in (
                (0, 0, upper, layout.CONTACT_SPECS[upper["type"]][1]),
                (0, 1, parallel["coil"], "OUT"),
                (2, 0, bottom, layout.CONTACT_SPECS[bottom["type"]][1])):
            command = opcode + " " + contact["operand"]
            cell = dict(row=row + offset, column=column, command=command)
            editor.insert_inline(row + offset, column, command, files, token,
                                 on_dispatch=lambda: result.update(attempted_cell=cell))
            result["executed_cells"].append(cell)
            editor.verify_network_cell(row + offset, column, command, files, token)
            result["verified_cells"].append(cell)
        result["phase"] = "editor_parallel_join"
        editor.join_parallel_coil(row, parallel["coil"]["operand"], files, token,
                                  lambda: result.update(join_dispatch_attempted=True))
    for cursor_steps, cell in enumerate(steps["commands"]):
        def dispatching_cell():
            result["attempted_cell"] = cell

        # AutoShop's Right key advances past the full width of each inserted
        # element. The number of key presses is the cell index in this rung.
        editor.insert_inline(row + 1, cursor_steps, cell["command"], files, token, on_dispatch=dispatching_cell)
        result["executed_cells"].append(cell)
        editor.verify_network_cell(row + 1, cursor_steps, cell["command"], files, token)
        result["verified_cells"].append(cell)
    if "remove_after_insert" in steps:
        result["phase"] = "editor_network_reuse_source_locate"
        source = steps["remove_after_insert"]
        window = editor.select_network_for_deletion(source, files, token)
        result.update(phase="editor_network_reuse_source_delete", attempted_source_network=source["marker_ordinal"])
        window.window_message(window.main, 0x111, 33071, 0)
        _, observed = editor.deletion_view(dirty=True)
        require(observed == token, "The ladder document changed after deleting the original network.")
    return token


def _verify_saved_selected_network(candidate, saved, *, function_block, retired, parallel_move=False,
                                   range_delete=False, series_insert=False, common_allocation=None, mixed_move=False):
    if layout.same_archive_records(candidate, saved, function_block=function_block):
        return {}
    changes = layout.compile_connection_changes(candidate, saved, function_block=function_block,
                                                retired_connections=retired, editor_parallel_move=parallel_move,
                                                editor_range_delete=range_delete, editor_series_insert=series_insert,
                                                editor_common_contact=common_allocation, editor_mixed_move=mixed_move)
    require(changes is not None and not changes["added_active_rows"],
            "Saved network edit changed unexpected native fields beyond connection numbering.")
    result = dict(native_connection_renumbering=changes["connections"])
    if "connection_cursor" in changes:
        result["native_connection_cursor"] = changes["connection_cursor"]
    return result


def _save_selected_network_edit(editor, files, result, token, raw, candidate, *, retired, settle=False,
                                parallel_move=False, series_insert=False, readback=None, common_allocation=None,
                                mixed_move=False):
    editor.scope.observe()
    editor.scope._protected_files()
    editor.mutation_guard = lambda: editor._guard(files, token, dirty=True)
    result["phase"] = "editor_save_dispatch"
    editor.save(on_dispatch=lambda: result.update(save_dispatched=True))
    result["phase"] = "editor_saved_readback"

    def saved_bytes():
        data = _read_target(editor.target)
        return data if data != raw else None

    after = editor._wait(saved_bytes, "saved network edit")
    observed = storage.sha256(after)
    _, clean = editor.deletion_view(dirty=False)
    require(clean == dict(token, dirty=False), "Saved ladder canvas no longer matches the selected document.")
    result.update(buffer_dirty=False, observed_native_sha256=observed)
    function_block = editor.target.suffix.lower() == ".fb"
    result.update(_verify_saved_selected_network(candidate, after, function_block=function_block, retired=retired,
                                                 parallel_move=parallel_move, series_insert=series_insert,
                                                 common_allocation=common_allocation, mixed_move=mixed_move))
    if readback is not None:
        result["network"] = readback(_native_edit_graph(after, editor.target), result["network"])
    actual = _execute_saved_files(editor, files) if settle else editor.files(locked=True)
    _verify_editor_saved_files({**files, editor.name: observed}, actual, editor.target,
                               result, standalone=True)
    editor.scope.observe()
    editor.scope._protected_files()
    result.update(status="ladder_network_editor_saved_verified", phase="complete", observed_native_sha256=observed,
                  disk_content_changed=True, buffer_changed=False, buffer_dirty=False, non_target_files_verified=True)
    return result


def _editor_final_stage(profile):
    if profile in CALL_PROFILES or profile == layout.PROJECT_CALL_PROFILE:
        return "call"
    return {layout.INSERT_NETWORK_PROFILE: "header", layout.NETWORK_TITLE_PROFILE: "title",
            layout.DELETE_PROFILE: "delete", layout.COIL_PROFILE: "coil", layout.PARALLEL_CONTACTS_PROFILE: "parallel_contact",
            layout.TONR_PROFILE: "tonr", layout.TONR_PIN_PROFILE: "tonr_pin",
            layout.TIMER_PROFILE: "timer", layout.TIMER_PIN_PROFILE: "timer_pin",
            layout.WORD_RUNG_PROFILE: "word", layout.WORD_OPERAND_PROFILE: "word_operand",
            layout.COMPARISON_PROFILE: "comparison_coil", layout.COMPARISON_OPERAND_PROFILE: "comparison_operand",
            layout.SERIES_COMPARISON_PROFILE: "series_comparison",
            layout.SERIES_CONTACT_INSERT_PROFILE: "series_contact_insert",
            layout.SERIES_CONTACT_DELETE_PROFILE: "series_contact_delete",
            layout.CONTACT_PROFILE: "contact", layout.OPERAND_PROFILE: "operand",
            layout.PROJECT_PIN_PROFILE: "pin", layout.EMBEDDED_PROFILE: "embedded_source"}.get(profile, "block")


def _save(editor, receipt, result, raw):
    value = receipt["plan"]
    profile = value["profile"]
    if profile == layout.EMBEDDED_PROFILE:
        return _save_embedded(editor, receipt, result, raw)
    standalone = profile in STANDALONE_EDITOR_PROFILES
    result["phase"] = "editor_save_preflight"
    graph, token = editor.read(dirty=True)
    require(token == receipt["buffer"], "The verified buffer or editor session changed before save.")
    result.update(buffer_dirty=True, last_verified_buffer_stage=_editor_final_stage(profile))
    if standalone:
        original = _native_edit_graph(raw, editor.target)
        interface = value["network"]["interface"] if profile == layout.PROJECT_CALL_PROFILE else None
        candidate, _ = _build_edit(profile, raw, editor.target, value["request"], interface)
        require(storage.sha256(candidate) == value["candidate_sha256"], "Reviewed standalone ladder candidate changed.")
        network = value["network"]
        expected_native = _native_edit_graph(candidate, editor.target)
        layout.verify_standalone_editor_graph(expected_native, graph)
    else:
        original = inspect_bytes(raw)
        layout.verify_delta(original, graph, value["request"], normalize_loaded=True)
    editor.scope.observe()
    editor.scope._protected_files()
    editor.mutation_guard = lambda: editor._guard(value["files"], token, dirty=True)
    editor.mutation_guard()
    result["phase"] = "editor_save_dispatch"
    editor.save(on_dispatch=lambda: result.update(save_dispatched=True))
    result["phase"] = "editor_saved_readback"
    after = _read_target(editor.target)
    saved = _native_edit_graph(after, editor.target) if standalone else inspect_bytes(after)
    old_start, _, _, _ = layout.frames(raw, original)
    new_start, _, _, _ = layout.frames(after, saved)
    require(raw[:old_start] == after[:new_start] and raw[-4:] == after[-4:]
            and original["row_extent_raw"] == saved["row_extent_raw"],
            "Native LD envelope or row capacity changed during save.")
    if standalone:
        trailer = st.ARCHIVE_62_TRAILER + (b"\0" * 4 if editor.target.suffix.lower() == ".fb" else b"")
        require(after.endswith(trailer) and saved.get("pre_mapping_rows_raw") == expected_native.get("pre_mapping_rows_raw"),
                "Saved LD archive trailer or auxiliary rows changed.")
        layout.verify_standalone_editor_graph(expected_native, saved)
        if profile in ({layout.NETWORK_TITLE_PROFILE, layout.DELETE_PROFILE, layout.PARALLEL_CONTACTS_PROFILE,
                        layout.SERIES_CONTACT_DELETE_PROFILE}
                       | TIMER_PROFILES | COMPARISON_PROFILES | SERIES_INSERT_PROFILES):
            function_block = editor.target.suffix.lower() == ".fb"
            retired = 1 if profile == layout.PARALLEL_CONTACTS_PROFILE else len(network.get("removed_connections", ()))
            result.update(_verify_saved_selected_network(candidate, after, function_block=function_block,
                                                         retired=retired, series_insert=profile in SERIES_INSERT_PROFILES))
        if profile in CALL_PROFILES:
            network = layout.call_readback(saved, network)
        elif profile in {layout.COIL_PROFILE, layout.PARALLEL_CONTACTS_PROFILE}:
            network = layout.coil_readback(saved, network)
        elif profile in TIMER_PROFILES:
            network = layout.timer_readback(saved, network)
        elif profile in COMPARISON_PROFILES:
            network = layout.comparison_readback(saved, network)
        elif profile == layout.SERIES_CONTACT_INSERT_PROFILE:
            network = layout.series_contact_insert_readback(saved, network)
        elif profile == layout.SERIES_CONTACT_DELETE_PROFILE:
            network = layout.series_contact_delete_readback(saved, network)
        elif profile in PROJECT_EDITOR_PROFILES:
            network = layout.project_call_result(saved, network)
    else:
        network = layout.verify_delta(original, saved, value["request"], normalize_loaded=True)
    live, _ = editor.read(dirty=False)
    if standalone:
        layout.verify_standalone_editor_graph(saved, live)
    else:
        layout.verify_protected(graph, saved)
        layout.verify_protected(graph, live)
    require(len(saved["networks"]) == len(live["networks"]) == len(graph["networks"]),
            "Saved native or live readback has a different number of networks.")
    observed = storage.sha256(after)
    expected = dict(value["files"], **{editor.name: observed})
    result.update(buffer_dirty=False, observed_native_sha256=observed)
    _verify_editor_saved_files(expected, editor.files(locked=True), editor.target, result, standalone=standalone)
    editor.scope.observe()
    editor.scope._protected_files()
    result.update(status="ladder_network_editor_saved_verified", phase="complete", network=network,
                  observed_native_sha256=observed, disk_content_changed=True, buffer_changed=False,
                  buffer_dirty=False, non_target_files_verified=True, original_layout_rows_normalized=True)
    return result


def verify_saved_embedded(candidate, saved, *, function_block):
    if candidate == saved or layout.same_archive_records(candidate, saved, function_block=function_block):
        return {}
    numbering = layout.compile_connection_changes(candidate, saved, function_block=function_block,
                                                   allow_fb_archive_upgrade=function_block)
    require(numbering is not None and not numbering["added_active_rows"],
            "The native embedded save changed protected records or network connections.")
    result = dict(native_connection_renumbering=numbering["connections"])
    if numbering.get("inner_archive_upgrade"):
        result["native_inner_archive_upgrade"] = numbering["inner_archive_upgrade"]
    return result


def _save_embedded(editor, receipt, result, raw):
    value, token = receipt["plan"], receipt["buffer"]
    result["phase"] = "editor_save_preflight"
    function_block = editor.target.suffix.lower() == ".fb"
    candidate, network = layout.replace_embedded_st(raw, value["request"], fb=function_block)
    require(storage.sha256(candidate) == value["candidate_sha256"]
            and token == dict(value["editor"], dirty=True, source_sha256=network["source_sha256"]),
            "Reviewed embedded source candidate or buffer identity changed.")
    selected = token.get("network")
    _, live = editor.read_body(dirty=True, network=selected)
    require(live == token, "The verified embedded source buffer changed before save.")
    result.update(buffer_dirty=True, last_verified_buffer_stage="embedded_source")
    editor.scope.observe()
    editor.scope._protected_files()
    result["phase"] = "editor_save_dispatch"
    editor.save_body(value["files"], token, lambda: result.update(save_dispatched=True))
    result["phase"] = "editor_saved_readback"

    def read_changed_target():
        data = _read_target(editor.target)
        return data if data != raw else None

    after = editor._wait(read_changed_target, "embedded source native save")
    result.update(verify_saved_embedded(candidate, after, function_block=function_block))
    observed = storage.sha256(after)
    options = {"network": selected, "reveal_row": value["network"]["row_raw"] - 1, "native_sha256": observed} if selected else {}
    _, live = editor.read_body(dirty=False, **options)
    expected = dict(token, dirty=False)
    if selected is not None:
        # The clean viewport can rematerialize a control after the native save.
        expected["editor"] = live["editor"]
    require(live == expected, "Saved native and live embedded source differ.")
    _verify_editor_saved_files({**value["files"], editor.name: observed}, _execute_saved_files(editor, value["files"]),
                               editor.target, result, standalone=True)
    editor.scope.observe()
    editor.scope._protected_files()
    result.update(status="ladder_network_editor_saved_verified", phase="complete", network=value["network"],
                  observed_native_sha256=observed, disk_content_changed=True, buffer_changed=False,
                  buffer_dirty=False, non_target_files_verified=True)
    return result


def _verify_editor_saved_files(expected, actual, target, result, *, standalone):
    differences = {name: dict(before=expected.get(name), after=actual.get(name))
                   for name in sorted(expected.keys() | actual.keys()) if actual.get(name) != expected.get(name)}
    if standalone:
        generated = ("Compile/" + target.stem + ".compile", "steps.dat")
        result["native_generated_file_invalidations"] = {
            name: differences.pop(name) for name in generated if name in differences and name not in actual
        }
    if differences:
        result["non_target_file_deltas"] = differences
        raise BridgeError("Non-target project files changed during editor save.")


def save_editor_buffer(hcp, receipt, result):
    value = receipt["plan"]
    editor = _session(hcp, value)
    require(str(editor.target) == value["target"], "Approved LD path changed.")
    require(type(receipt["backup"]) is str and type(receipt["buffer"]) is dict,
            "Invalid buffer receipt backup or session metadata.")
    backup = _outside(receipt["backup"], hcp.parent)
    result.update(phase="editor_save_preflight", backup=str(backup))
    meta = storage.read_json(backup / "backup.json")
    raw = _read_target(backup / "original.native")
    require(meta.get("target_path") == str(editor.target) and meta.get("reason") == value["profile"]
            and meta.get("sha256") == result["baseline_sha256"] == storage.sha256(raw),
            "The retained backup does not match this approved buffer and original native hash.")
    with storage.target_lock(editor.target):
        if value["profile"] == layout.EMBEDDED_PROFILE:
            with editor.scope.entered(allow_draft=True):
                return _save(editor, receipt, result, raw)
        return _save(editor, receipt, result, raw)
