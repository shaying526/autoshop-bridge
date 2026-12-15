"""Native layout checks and transformations for supported ladder networks."""

from collections import Counter, defaultdict
import hashlib
import re
import struct

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import fb as fb_native
from autoshop_bridge.formats.offline_source import relocate_fold_rows
from autoshop_bridge.formats.st import (
    ARCHIVE_62_TRAILER, ARCHIVE_62_VERSION, ARCHIVE_VERSION_OFFSET, MAX_NATIVE_SIZE, PROGRAM_ARCHIVE_62_PREFIX,
    is_archive_62, lexical_spans, validate_program_edit,
)
from tools.diagnostics import inspect_autoshop_ladder as ladder


PROFILE = "ld-fb-reset-following-error-v1"
DELETE_PROFILE = "ld-fb-comment-network-delete-v1"
CALL_PROFILE = "ld-main-62-subprogram-call-v1"
INSERT_NETWORK_PROFILE = "ld-62-insert-empty-network-v1"
NETWORK_TITLE_PROFILE = "ld-62-set-network-title-v1"
INSERT_CALL_PROFILE = "ld-main-62-insert-call-v1"
SET_CALL_TARGET_PROFILE = "ld-main-62-set-call-target-v1"
CONTACT_PROFILE = "ld-62-set-contact-kind-v1"
OPERAND_PROFILE = "ld-62-set-device-operand-v1"
EMBEDDED_PROFILE = "ld-62-replace-embedded-st-v1"
INSERT_EXECUTE_PROFILE = "ld-62-insert-execute-v1"
COIL_PROFILE = "ld-62-insert-coil-rung-v1"
TONR_PROFILE = "ld-62-insert-tonr-rung-v1"
TONR_PIN_PROFILE = "ld-62-set-tonr-pin-v1"
TIMER_PROFILE = "ld-62-insert-timer-rung-v1"
TIMER_PIN_PROFILE = "ld-62-set-timer-pin-v1"
WORD_RUNG_PROFILE = "ld-62-insert-word-rung-v1"
WORD_OPERAND_PROFILE = "ld-62-set-word-operand-v1"
COMPARISON_PROFILE = "ld-62-insert-comparison-rung-v1"
COMPARISON_OPERAND_PROFILE = "ld-62-set-comparison-operand-v1"
SERIES_COMPARISON_PROFILE = "ld-62-insert-series-comparison-v1"
SERIES_CONTACT_INSERT_PROFILE = "ld-62-insert-series-contact-v1"
SERIES_CONTACT_DELETE_PROFILE = "ld-62-delete-series-contact-v1"
PARALLEL_CONTACTS_PROFILE = "ld-62-set-parallel-contacts-v1"
PROJECT_CALL_PROFILE = "ld-62-insert-project-call-v1"
PROJECT_PIN_PROFILE = "ld-62-set-project-call-pin-v1"
PROJECT_PIN_NAMES_PROFILE = "ld-62-rename-project-call-pins-v1"
PROJECT_INPUT_PROFILE = "ld-62-add-project-call-input-v1"
NETWORK_REUSE_PROFILE = "ld-62-move-copy-network-v1"
CONTACT_SPECS = {"normally_open": (0, "LD"), "normally_closed": (1, "LDI"),
                 "rising_edge": (2, "LDP"), "falling_edge": (3, "LDF")}
CONTACT_KINDS = {name: spec[0] for name, spec in CONTACT_SPECS.items()}
EDGE_CONTACT_KINDS = {CONTACT_KINDS["rising_edge"], CONTACT_KINDS["falling_edge"]}
TIMER_INSTRUCTIONS = frozenset(("TPR", "TONR", "TOFR", "TACR"))
TIMER_PINS = (("PT", 0), ("R", 0), ("Q", 1), ("ET", 1))
TIMER_OPERANDS = {"PT": re.compile(r"K[0-9]{1,10}|D[0-9]{1,5}"),
                 "R": re.compile(r"M[0-9]{1,5}"), "Q": re.compile(r"M[0-9]{1,5}"),
                 "ET": re.compile(r"D[0-9]{1,5}")}
COMPARISON_OPERAND = re.compile(r"D[0-9]{1,5}|K-?[0-9]{1,10}")
COIL_SPECS = {"ordinary": (6, "OUT"), "set": (5, "SET"), "reset": (5, "RST")}
OPERAND_KINDS = {**CONTACT_KINDS, **{name + "_coil": spec[0] for name, spec in COIL_SPECS.items()}}
INSTRUCTION = "MC_ResetFollowingError"
PINS = ("Axis", "BufferMode", "Done", "Busy", "CommandAborted", "Error", "ErrorID")
UNASSIGNED = 0xffffffff
SYMBOL = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)?")
# A load of the observed FB raises these instruction heights by two rows.
# Preserve and verify all other record fields, including for these blocks.
LOAD_HEIGHTS = {
    ("MC_Power", 8): 10, ("MC_Reset", 8): 10, ("MC_SetPosition", 8): 10,
    ("MC_TouchProbe", 14): 16, ("MC_Stop", 8): 10,
}


def require(condition, message):
    if not condition:
        raise BridgeError(message)


def intent(value):
    require(type(value) is dict and set(value) == {"title", "instruction", "execute", "pins"},
            "Expected title, instruction, execute and pins.")
    require(value["instruction"] == INSTRUCTION, "Unsupported ladder network instruction.")
    title = value["title"]
    require(type(title) is str and 0 < len(title.encode("utf-8", errors="surrogatepass")) <= 120
            and not any(ord(char) < 32 or ord(char) == 127 or 0xd800 <= ord(char) <= 0xdfff
                        for char in title),
            "Expected a bounded single-line network title.")
    pins = value["pins"]
    require(type(pins) is dict and set(pins) == set(PINS), "Supply all seven named block pins.")
    require(type(pins["BufferMode"]) is int and pins["BufferMode"] == 0,
            "The observed BufferMode is integer 0, encoded by AutoShop as K0.")
    execute = value["execute"]
    require(type(execute) is str and len(execute) <= 48 and "." in execute
            and SYMBOL.fullmatch(execute), "Expected a structure member for the normally open contact.")
    for name in PINS:
        if name == "BufferMode":
            continue
        actual = pins[name]
        require(type(actual) is str and len(actual) <= 48 and SYMBOL.fullmatch(actual),
                "Expected a single symbol or structure member for " + name + ".")
    return value


def deletion_intent(value):
    require(type(value) is dict and {"op", "first"} <= set(value) <= {"op", "first", "last", "include_logic"}
            and value["op"] == "delete" and ("include_logic" not in value or value["include_logic"] is True),
            "Expected delete with first, optional last and optional include_logic: true.")
    first, last = value["first"], value.get("last", value["first"])
    require(type(first) is int and type(last) is int and 1 <= first <= last <= ladder.MAX_RECORDS,
            "Expected a valid inclusive network range using original network numbers.")
    request = dict(op="delete", first=first, last=last)
    if value.get("include_logic"):
        request["include_logic"] = True
    return request


def call_intent(value):
    require(type(value) is dict and set(value) == {"op", "title", "subprogram", "execute"}
            and value["op"] == "append_call", "Expected append_call, title, subprogram and execute.")
    _network_title(value["title"])
    _call_operands(value)
    return value


def _network_title(title):
    require(type(title) is str and 0 < len(title.encode("utf-8", errors="surrogatepass")) <= 120
            and all(ord(c) >= 32 and ord(c) != 127 and not 0xd800 <= ord(c) <= 0xdfff for c in title),
            "Expected a bounded single-line network title.")


def insert_network_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "position", "expected_title", "title"}
            and value["op"] == "insert_network", "Expected insert_network, network, position, expected_title and title.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    require(value["position"] in ("before", "after"), "Expected a before or after position.")
    require(type(value["expected_title"]) is str, "Expected the exact saved anchor title.")
    _network_title(value["title"])
    return value


def network_title_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "expected_title", "title"}
            and value["op"] == "set_network_title", "Expected set_network_title, network, expected_title and title.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    require(type(value["expected_title"]) is str and value["expected_title"] != value["title"],
            "Expected the current title and a different replacement.")
    _network_title(value["title"])
    return value


def insert_call_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "subprogram", "execute"}
            and value["op"] == "insert_call", "Expected insert_call, network, subprogram and execute.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    _call_operands(value)
    return value


def _call_operands(value):
    target, execute = value["subprogram"], value["execute"]
    _call_target_name(target)
    require(type(execute) is str and 0 < len(execute) <= 48 and SYMBOL.fullmatch(execute),
            "Expected one normally open contact operand.")


def _call_target_name(name):
    require(type(name) is str and 0 < len(name) <= 64 and name.isidentifier(),
            "Expected one subprogram name without parameters.")


def set_call_target_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "element_id", "expected", "subprogram"}
            and value["op"] == "set_call_target", "Expected set_call_target, network, element_id, expected and subprogram.")
    _validate_anchor(value)
    _call_target_name(value["expected"])
    _call_target_name(value["subprogram"])
    require(value["expected"] != value["subprogram"], "Requested CALL target has no change.")
    return value


def contact_intent(value):
    required = {"op", "network", "element_id", "operand", "expected", "value"}
    require(type(value) is dict and set(value) in (required, required | {"expected_calls"})
            and value["op"] == "set_contact", "Expected a set_contact request with exact network and element_id.")
    _validate_anchor(value)
    operand = value["operand"]
    require(type(operand) is str and 0 < len(operand) <= 128 and operand == operand.strip()
            and operand.isprintable(), "Expected the exact saved contact operand.")
    expected, desired = value["expected"], value["value"]
    require(type(expected) is str and type(desired) is str and expected in CONTACT_KINDS
            and desired in CONTACT_KINDS and expected != desired,
            "Expected different contact kinds: normally_open, normally_closed, rising_edge or falling_edge.")
    _validate_expected_calls(value)
    return value


def _validate_expected_calls(value):
    if "expected_calls" not in value:
        return
    calls = value["expected_calls"]
    require(type(calls) is list and len(calls) <= ladder.MAX_RECORDS
            and all(type(name) is str and name.isidentifier() for name in calls),
            "expected_calls must be a list of exact downstream subprogram names.")


def operand_intent(value):
    fields = {"op", "network", "element_id", "kind", "expected", "value"}
    require(type(value) is dict and set(value) in (fields, fields | {"expected_calls"}) and value["op"] == "set_operand",
            "Expected set_operand with network, element_id, kind, expected and value.")
    _validate_anchor(value)
    require(type(value["kind"]) is str and value["kind"] in OPERAND_KINDS, "Unsupported contact or coil kind.")
    for key in ("expected", "value"):
        operand = value[key]
        require(type(operand) is str and len(operand) <= 48 and SYMBOL.fullmatch(operand),
                "Expected a single device, symbol or structure member in " + key + ".")
    require(value["expected"] != value["value"], "Requested operand has no change.")
    _validate_expected_calls(value)
    return value


def coil_intent(value):
    fields = {"op", "network", "coil"}
    require(type(value) is dict and set(value) - {"coil_type"} in (
                fields | {"contact"}, fields | {"contacts"}, fields | {"parallel_contacts"})
            and value["op"] == "insert_coil_rung",
            "Expected network, coil and one of contact, contacts or parallel_contacts for insert_coil_rung.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    coil_type = value.get("coil_type", "ordinary")
    require(type(coil_type) is str and coil_type in COIL_SPECS,
            "Expected ordinary, set or reset for coil_type.")
    if coil_type != "ordinary":
        require("parallel_contacts" not in value, "SET/RST insertion requires a single or series contact rung.")
    if "contacts" in value or "parallel_contacts" in value:
        parallel = "parallel_contacts" in value
        contacts = value["parallel_contacts"] if parallel else value["contacts"]
        require(type(contacts) is list and (2 <= len(contacts) <= 3 if parallel else 1 <= len(contacts) <= 3)
                and all(type(item) is dict and set(item) == {"type", "operand"}
                        and type(item["type"]) is str and item["type"] in CONTACT_KINDS
                        and type(item["operand"]) is str and len(item["operand"]) <= 13
                        and SYMBOL.fullmatch(item["operand"]) for item in contacts),
                "Expected two or three short contacts in parallel, of type normally_open, normally_closed, rising_edge or falling_edge."
                if parallel else "Expected one to three short contacts in series, of type normally_open, normally_closed, rising_edge or falling_edge.")
        max_width = 13
    else:
        require(type(value["contact"]) is str and len(value["contact"]) <= 48 and SYMBOL.fullmatch(value["contact"]),
                "Expected a single symbol or structure member for the contact.")
        max_width = 48
    coil_width = max_width if coil_type == "ordinary" else 13
    require(type(value["coil"]) is str and len(value["coil"]) <= coil_width and SYMBOL.fullmatch(value["coil"]),
            "Expected a supported symbol or structure member for the coil.")
    return value


def _project_symbol(value):
    parts = value.split(".")
    return len(parts) <= 2 and all(part.isidentifier() for part in parts)


def project_call_intent(value):
    fields = {"op", "network", "block", "instance", "execute", "pins"}
    require(type(value) is dict and set(value) == fields and value["op"] == "insert_project_call",
            "Expected network, block, instance, execute and pins for insert_project_call.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    for field, limit in (("block", 22), ("instance", 22), ("execute", 13)):
        operand = value[field]
        require(type(operand) is str and len(operand) <= limit and _project_symbol(operand)
                and (field == "execute" or "." not in operand),
                "Unsupported project FB " + field + " operand.")
    require(type(value["pins"]) is dict and all(
        type(name) is str and name.isidentifier() and _project_actual(actual)
        for name, actual in value["pins"].items()), "Expected named project FB pins with simple operands.")
    return value


def _project_actual(value):
    return (type(value) is str and len(value) <= 22
            and (_project_symbol(value) or re.fullmatch(r"K-?[0-9]+", value)))


def _project_destination(value):
    return _project_symbol(value) and not re.fullmatch(r"K[0-9]+", value)


def project_pin_intent(value):
    fields = {"op", "network", "element_id", "block", "instance", "pin", "expected", "value"}
    require(type(value) is dict and set(value) == fields and value["op"] == "set_project_call_pin",
            "Expected network, element_id, block, instance, pin, expected and value.")
    _validate_anchor(value)
    for field in ("block", "instance", "pin"):
        name = value[field]
        require(type(name) is str and len(name) <= 22 and name.isidentifier(),
                "Unsupported project FB " + field + " identifier.")
    require(_project_actual(value["expected"]) and _project_actual(value["value"])
            and value["expected"] != value["value"], "Expected distinct, simple pin operands.")
    return value


def project_call_interface(variables, pins, *, language="LD", allow_unassigned=False):
    require(len({var["name"].casefold() for var in variables}) == len(variables),
            "The FB definition has duplicate declaration names.")
    parameters = [var for var in variables if var["category"] != "VAR"]
    inputs = [var for var in parameters if var["category"] == "IN"]
    outputs = [var for var in parameters if var["category"] == "OUT"]
    supported = {"LD": ((2, 3),), "LiteST": ((1, 1), (2, 1), (21, 8))}
    require((len(inputs), len(outputs)) in supported.get(language, ())
            and len(parameters) == len(inputs) + len(outputs),
            "Unsupported " + language + " project FB interface. Expected two inputs and three outputs for LD, "
            "or 1/1, 2/1 or 21/8 LiteST IN/OUT, without INOUT.")
    ordered = inputs + outputs
    scalar_types = {"BOOL": 1} if language == "LiteST" else {"BOOL": 1, "INT": 4}
    if (len(inputs), len(outputs)) == (21, 8):
        scalar_types = {"BOOL": 1, "INT": 4, "DINT": 16, "REAL": 32}
    for var in ordered:
        name = var["name"]
        require(len(name) <= 22 and name.isidentifier()
                and var["data_type"] in scalar_types and var["type_code"] == scalar_types[var["data_type"]]
                and var["type_text_raw"] in ("", var["data_type"]),
                "Unsupported project FB pin declaration: " + name)
    require(set(pins) == {var["name"] for var in ordered},
            "Pin names must match all exact declarations: " + ", ".join(var["name"] for var in ordered))
    for var in outputs:
        actual = pins[var["name"]]
        if allow_unassigned and actual == "-":
            continue
        require(_project_destination(actual),
                "Output pin requires a destination operand: " + var["name"])
    return [(var["name"], int(var["category"] == "OUT")) for var in ordered]


def insert_execute_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "contact", "source"}
            and value["op"] == "insert_execute", "Expected insert_execute, network, contact and source.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected an existing network ordinal.")
    _execute_source(value["contact"], value["source"])
    return value


def _validate_anchor(value):
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS
            and type(value["element_id"]) is int and 0 <= value["element_id"] <= UNASSIGNED,
            "Invalid network ordinal or element ID.")


def _anchored_node(document, request):
    identity, ordinal = request["element_id"], request["network"]
    node = next((item for item in document["elements"] if item["id"] == identity), None)
    anchor = "network {}, element ID {}".format(ordinal, identity)
    require(node is not None and node["network_marker_ordinal"] == ordinal,
            "No exact saved ladder element at " + anchor + ".")
    return node, anchor


def _contact_before(document, request):
    node, anchor = _anchored_node(document, request)
    require(node["text"] == request["operand"], "Existing contact operand differs at " + anchor + ".")
    kind = CONTACT_KINDS[request["expected"]]
    require(node["kind_raw"] == kind, "Existing contact kind differs at " + anchor + ".")
    require(node["layout_u16_raw"] in _device_widths(document)
            and node["tail_fields_raw"] == [kind, 2, UNASSIGNED, 0, 9999],
            "Unsupported contact layout at " + anchor + ".")
    if kind in EDGE_CONTACT_KINDS or CONTACT_KINDS[request["value"]] in EDGE_CONTACT_KINDS:
        require(node["layout_u16_raw"] == 1 and len(node["text"]) <= 13 and SYMBOL.fullmatch(node["text"]),
                "Edge contact changes require an observed single-column operand at " + anchor + ".")
    return node, _downstream_calls(document, request, node, anchor)


def _downstream_calls(document, request, node, anchor):
    calls = [call for call in ladder.subprogram_calls(document)
             if any(parent["id"] == node["id"] for parent in call["upstream_elements"])]
    if "expected_calls" in request:
        require(all(call["network"] == request["network"] for call in calls)
                and sorted(call["target"] for call in calls) == sorted(request["expected_calls"]),
                "Downstream CALL targets differ at " + anchor + ".")
    return calls


def contact_readback(before, after, request):
    node, calls = _contact_before(before, request)
    desired = CONTACT_KINDS[request["value"]]
    prefix, tail = list(node["prefix_fields_raw"]), list(node["tail_fields_raw"])
    prefix[1] = tail[0] = desired
    changed = dict(node, kind_raw=desired, prefix_fields_raw=prefix, tail_fields_raw=tail)
    _verify_element_replacement(before, after, node, changed)
    return dict(operation="set_contact", ordinal=request["network"], element_id=node["id"],
                row_raw=node["row_raw"], column_raw=node["column_raw"], operand=node["text"],
                previous=request["expected"], current=request["value"],
                downstream_calls=[call["target"] for call in calls])


def _device_document(raw, *, fb):
    if fb:
        return ladder.inspect_bytes(raw, allow_archive_62=True)
    return ladder.inspect_program_bytes(raw, read_only_archive_62=True)


def _device_widths(document):
    return (1, 2) if document["program_name"] is not None else (1,)


def set_contact(raw, request, *, fb=False):
    request = contact_intent(request)
    require(fb or is_archive_62(raw), "Contact write requires an observed LD FB or standalone LD 6.2 archive.")
    before = _device_document(raw, fb=fb)
    node, _ = _contact_before(before, request)
    candidate = bytearray(raw)
    kind = CONTACT_KINDS[request["value"]]
    struct.pack_into("<I", candidate, node["record_offset"] + 4, kind)
    struct.pack_into("<I", candidate, node["record_end"] - 20, kind)
    candidate = bytes(candidate)
    return candidate, contact_readback(before, _device_document(candidate, fb=fb), request)


def _operand_before(document, request):
    node, anchor = _anchored_node(document, request)
    kind = request["kind"]
    require(node["kind_raw"] == OPERAND_KINDS[kind] and node["text"] == operand_text(kind, request["expected"]),
            "Existing operand or kind differs at " + anchor + ".")
    if kind in ("set_coil", "reset_coil"):
        require(node["layout_u16_raw"] == 2 and node["tail_fields_raw"] == [5, 2, UNASSIGNED, 0, 9999]
                and node["mapping_value_raw"] == UNASSIGNED
                and max(len(request["expected"]), len(request["value"])) <= 13,
                "Unsupported SET/RST coil record or drawing width at " + anchor + ".")
    else:
        _validate_operand_record(document, node, request["value"], anchor)
    return node, _downstream_calls(document, request, node, anchor)


def operand_text(kind, operand):
    if kind in ("set_coil", "reset_coil"):
        return COIL_SPECS[kind.removesuffix("_coil")][1] + " " + operand
    return operand


def _validate_operand_record(document, node, value, anchor):
    kind = node["kind_raw"]
    require(node["layout_u16_raw"] in _device_widths(document) and node["tail_fields_raw"] == [kind, 2, UNASSIGNED, 0, 9999]
            and node["mapping_value_raw"] == UNASSIGNED, "Unsupported contact or coil record at " + anchor + ".")
    if kind in EDGE_CONTACT_KINDS:
        require(node["layout_u16_raw"] == 1 and max(len(node["text"]), len(value)) <= 13,
                "Edge contact changes require an observed single-column operand at " + anchor + ".")
    if document["program_name"] is not None:
        # Retain the saved width within the same observed length range. Older
        # FBs may have a wider saved drawing than the current editor allocates.
        previous, replacement = len(node["text"]), len(value)
        require(max(previous, replacement) <= 30 and (previous <= 13) == (replacement <= 13),
                "LD FB operand does not fit the same observed drawing width at " + anchor + ".")


def operand_readback(before, after, request):
    node, calls = _operand_before(before, request)
    _verify_element_replacement(before, after, node, dict(node, text=operand_text(request["kind"], request["value"])))
    return dict(operation="set_operand", ordinal=request["network"], element_id=node["id"],
                row_raw=node["row_raw"], column_raw=node["column_raw"], kind=request["kind"],
                previous=request["expected"], current=request["value"], downstream_calls=[call["target"] for call in calls])


def set_operand(raw, request, *, fb=False):
    request = operand_intent(request)
    require(fb or is_archive_62(raw), "Operand write requires an observed LD FB or standalone LD 6.2 archive.")
    before = _device_document(raw, fb=fb)
    node, _ = _operand_before(before, request)
    start = node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2
    end = node["record_end"] - 20
    require(raw[start:end] == _string(node["text"]), "Operand storage differs from the observed native text layout.")
    candidate = raw[:start] + _string(operand_text(request["kind"], request["value"])) + raw[end:]
    return candidate, operand_readback(before, _device_document(candidate, fb=fb), request)


def rename_fb_operands(raw, old, new):
    """Replace supported operand roots in a qualified FB, preserving the saved graph."""
    before = _device_document(raw, fb=True)
    supported = {*CONTACT_KINDS.values(), OPERAND_KINDS["ordinary_coil"]}
    token = re.compile(r"(?<!\w)" + re.escape(old) + r"(?!\w)", re.IGNORECASE)
    spans, updates, elements = [], [], []
    for node in before["elements"]:
        text = node["text"]
        changed = node
        if node["kind_raw"] not in (8, 11):
            source = node.get("embedded_st", {}).get("source", "")
            lexical = list(lexical_spans(source))
            mentions = any(not any(start <= occurrence.start() < end for _, start, end, _ in lexical)
                           for occurrence in token.finditer(source))
            simple = SYMBOL.fullmatch(text)
            root, dot, member = text.partition(".")
            whole_operand = bool(simple and root.casefold() == old.casefold())
            if (mentions or (token.search(text) and (not simple or whole_operand))) and not (
                whole_operand and node["kind_raw"] in supported and not mentions
            ):
                raise FormatRejection("LD FB declaration has a reference outside the observed ordinary operand layout.",
                                      code="ld_fb_rename_reference_unobserved",
                                      context=dict(name=old, network=node["network_marker_ordinal"],
                                                   element_id=node["id"], kind=node["kind_raw"]))
            if whole_operand and node["kind_raw"] in supported:
                value = new + dot + member
                anchor = "network {}, element ID {}".format(node["network_marker_ordinal"], node["id"])
                require(SYMBOL.fullmatch(value), "LD FB operand is not a supported symbol at " + anchor + ".")
                _validate_operand_record(before, node, value, anchor)
                start = node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2
                end = node["record_end"] - 20
                require(raw[start:end] == _string(text), "Unsupported LD FB operand string at " + anchor + ".")
                spans.append((start, end, _string(value)))
                changed = dict(node, text=value)
                updates.append(dict(network=node["network_marker_ordinal"], element_id=node["id"],
                                    before=text, after=value))
        elements.append(changed)
    if not spans:
        return raw, updates
    candidate = _replace_strings(raw, spans)
    require(_diagram_fields(_device_document(candidate, fb=True)) == _diagram_fields(dict(before, elements=elements)),
            "LD FB rename failed full diagram and connection readback.")
    return candidate, updates


def _replace_strings(raw, spans):
    pieces, cursor = [], 0
    for start, end, replacement in sorted(spans):
        pieces.extend((raw[cursor:start], replacement))
        cursor = end
    return b"".join([*pieces, raw[cursor:]])


def _title_edit(document, request):
    request = network_title_intent(request)
    networks = document["networks"]
    ordinal = request["network"]
    require(ordinal <= len(networks) and networks[ordinal - 1]["title"] == request["expected_title"],
            "Saved network ordinal or title differs from the request.")
    network = networks[ordinal - 1]
    row = network["row_raw"]
    headers = [node for node in document["elements"] if node["kind_raw"] == 11 and node["row_raw"] == row]
    require(len(headers) == 1 and headers[0]["text"] == request["expected_title"]
            and headers[0]["column_raw"] == 0 and headers[0]["id"] == row * 100
            and headers[0]["network_marker_ordinal"] == ordinal,
            "Expected one exact native header for the requested network.")
    return network, headers[0]


def network_title_readback(before, after, request):
    network, header = _title_edit(before, request)
    title = request["title"]
    expected = dict(before, networks=[dict(item, title=title) if item is network else item
                                      for item in before["networks"]])
    _verify_element_replacement(expected, after, header, dict(header, text=title))
    return dict(operation="set_network_title", ordinal=request["network"], row_raw=network["row_raw"],
                element_id=header["id"], previous=request["expected_title"], title=title)


def set_network_title(raw, request, *, fb=False):
    require(raw.endswith(ARCHIVE_62_TRAILER + b"\0" * 4) if fb else is_archive_62(raw),
            "Network title write requires an observed 6.2 LD archive.")
    before = _device_document(raw, fb=fb)
    _, header = _title_edit(before, request)
    start = header["record_offset"] + ladder.ELEMENT_FIELDS.size + 2
    end = header["record_end"] - 20
    require(raw[start:end] == _string(header["text"]), "Network title text differs from the native header framing.")
    candidate = raw[:start] + _string(request["title"]) + raw[end:]
    require(len(candidate) <= MAX_NATIVE_SIZE, "Network title write exceeds the native archive size limit.")
    return candidate, network_title_readback(before, _device_document(candidate, fb=fb), request)


def embedded_intent(value):
    require(type(value) is dict and set(value) == {
        "op", "network", "element_id", "reference", "expected_source_sha256", "source"
    } and value["op"] == "replace_embedded_st",
        "Expected replace_embedded_st with the exact network, element ID, reference and old source SHA-256.")
    _validate_anchor(value)
    ref, digest, source = value["reference"], value["expected_source_sha256"], value["source"]
    require(type(ref) is str and re.fullmatch(r"_STB(?:-1|[0-9]+)", ref),
            "Invalid embedded EXECUTE reference.")
    require(type(digest) is str and re.fullmatch("[0-9a-f]{64}", digest), "Expected a source SHA-256.")
    require(type(source) is str and len(source) < 65534, "Expected a bounded UTF-8 source string.")
    try:
        encoded = source.encode("utf-8")
    except UnicodeError as exc:
        raise BridgeError("Embedded source must be strict UTF-8.") from exc
    require(len(encoded) < 65534, "Embedded source exceeds the observed UTF-8 CString length.")
    validate_program_edit(encoded)
    require(hashlib.sha256(encoded).hexdigest() != digest, "Requested embedded body has no change.")
    return value


def _embedded_edit(document, request):
    node, anchor = _anchored_node(document, request)
    embedded = node.get("embedded_st")
    require(embedded is not None and embedded["reference"] == request["reference"],
            "Existing EXECUTE reference differs at " + anchor + ".")
    require(embedded["source_sha256"] == request["expected_source_sha256"],
            "Existing EXECUTE source hash differs at " + anchor + ".")
    require(embedded["layout_fields_raw"] == [0x40800000, 0x40800000],
            "Unsupported EXECUTE layout fields at " + anchor + ".")
    old_rows = []
    for index, depth, header, expanded in embedded["line_table_rows_raw"]:
        require(depth <= 0xBFF and header in (0, 1) and expanded in (0, header),
                "Unsupported EXECUTE fold cache at {}, source line {}: {}.".format(
                    anchor, index + 1, (depth, header, expanded)))
        old_rows.append((depth, header, expanded))
    source = request["source"].encode("utf-8")
    rows = [[i, *row] for i, row in enumerate(relocate_fold_rows(
        embedded["source"].encode("utf-8"), source, old_rows))]
    return node, dict(embedded, source=request["source"], source_sha256=hashlib.sha256(source).hexdigest(),
                      source_line_count=len(rows), line_table_count=len(rows), line_table_rows_raw=rows)


def _verify_element_replacement(before, after, original, changed):
    expected = dict(before, elements=[changed if node is original else node for node in before["elements"]])
    require(_diagram_fields(after) == _diagram_fields(expected)
            and before.get("pre_mapping_rows_raw") == after.get("pre_mapping_rows_raw"),
            "In-place LD write failed full diagram and connection readback.")


def embedded_readback(before, after, request):
    node, embedded = _embedded_edit(before, request)
    _verify_element_replacement(before, after, node, dict(node, embedded_st=embedded))
    return dict(operation="replace_embedded_st", ordinal=request["network"], element_id=node["id"],
                reference=embedded["reference"], source_sha256=embedded["source_sha256"],
                source_line_count=embedded["source_line_count"])


def replace_embedded_st(raw, request, *, fb=False):
    request = embedded_intent(request)
    if fb:
        region, _ = ladder.inspect_fb_archive(raw, allow_archive_62=True)
        offset = region.inner_offset + ARCHIVE_VERSION_OFFSET
        require(raw[offset:offset + 4] in (b"6.1\0", ARCHIVE_62_VERSION),
                "Embedded source write requires an observed LD FB 6.1 or 6.2 archive.")
    else:
        require(is_archive_62(raw), "Embedded source write requires the observed standalone LD 6.2 archive.")
    before = _device_document(raw, fb=fb)
    node, embedded = _embedded_edit(before, request)
    # Frame from the already validated element record. Keep its prefix, reference,
    # graph and remaining archive verbatim, including noncanonical strings elsewhere.
    reader = ladder.Reader(raw, node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2, node["record_end"])
    require(reader.string() == node["text"], "EXECUTE display reference differs from its native record.")
    reader.take(28)
    require(reader.string() == embedded["reference"], "EXECUTE extension reference differs from its native record.")
    source_start = reader.pos
    lines = embedded["line_table_rows_raw"]
    candidate = (raw[:source_start] + _string(embedded["source"]) + struct.pack("<I", len(lines))
                 + b"".join(struct.pack("<4I", *row) for row in lines) + raw[node["record_end"]:])
    require(len(candidate) <= MAX_NATIVE_SIZE, "Embedded source write exceeds the native archive size limit.")
    return candidate, embedded_readback(before, _device_document(candidate, fb=fb), request)


def rebind_fb_execute(raw, references):
    return rebind_execute(raw, references, function_block=True)


def rebind_execute(raw, references, *, function_block):
    """Change both native EXECUTE references, preserving the body and graph."""
    require(function_block or is_archive_62(raw), "EXECUTE rebinding requires the observed standalone LD 6.2 archive.")
    original = _device_document(raw, fb=function_block)
    embedded = [node for node in original["elements"] if "embedded_st" in node]
    old = [node["embedded_st"]["reference"] for node in embedded]
    require(len(old) == len(references) and set(old) == references.keys()
            and len(set(references.values())) == len(references)
            and all(re.fullmatch(r"_STB[1-9][0-9]{0,9}", name) for name in references.values()),
            "Expected an exact, unique reference for every saved EXECUTE.")
    updates, replacements = {}, []
    for node in embedded:
        execution = node["embedded_st"]
        replacement = references[execution["reference"]]
        if replacement == execution["reference"]:
            continue
        text = "EXECUTE " + replacement
        start = node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2
        reader = ladder.Reader(raw, start, node["record_end"])
        require(reader.string() == node["text"], "EXECUTE display reference differs from its native record.")
        between = reader.take(28)  # Fixed element tail followed by the saved EXECUTE layout.
        require(reader.string() == execution["reference"], "EXECUTE extension reference differs from its native record.")
        replacements.append((start, reader.pos, _string(text) + between + _string(replacement)))
        updates[node["id"]] = dict(node, text=text, embedded_st=dict(execution, reference=replacement))
    candidate = raw
    for start, stop, payload in reversed(replacements):
        candidate = candidate[:start] + payload + candidate[stop:]
    require(len(candidate) <= MAX_NATIVE_SIZE, "Rebound ladder archive exceeds the archive size limit.")
    expected = dict(original, elements=[updates.get(node["id"], node) for node in original["elements"]])
    observed = _device_document(candidate, fb=function_block)
    require(_diagram_fields(observed) == _diagram_fields(expected),
            "Rebound EXECUTE failed full declaration, source and connection readback.")
    return candidate


def block_fields(request):
    return [
        dict(name=name, actual="K0" if name == "BufferMode" else request["pins"][name],
             direction_code=int(i >= 2), descriptor_raw=f"{name}|1|{int(i >= 2)}")
        for i, name in enumerate(PINS)
    ]


def command_text(request):
    return " ".join([INSTRUCTION] + [p["actual"] for p in block_fields(request)])


def frames(raw, document):
    nodes = document["elements"]
    groups = document["connections"]
    start = nodes[0]["record_offset"] - 2
    graph = nodes[-1]["record_end"]
    # Each verified group is id, two counted uint32 arrays and a uint16 flag.
    trailer = graph + 4 + sum(14 + 4 * (len(g["left_elements"]) + len(g["right_elements"])) for g in groups)
    mappings = trailer + 18 + 2 * (len(document["networks"]) + len(document.get("pre_mapping_rows_raw", ())))
    suffixes = ((ARCHIVE_62_TRAILER,) if "pre_mapping_rows_raw" in document
                else (b"\0" * 4, ARCHIVE_62_TRAILER + b"\0" * 4))
    require(raw[mappings + 4 + 8 * len(nodes):] in suffixes,
            "Unsupported native network trailer or mapping framing.")
    return start, graph, trailer, mappings


def same_archive_records(before, after, *, function_block):
    """Compare complete 6.2 archives except their keyed element and mapping record order."""
    suffix = ARCHIVE_62_TRAILER + (bytes(4) if function_block else b"")
    if (len(before) != len(after) or not before.endswith(suffix) or not after.endswith(suffix)
            or (not function_block and not (is_archive_62(before) and is_archive_62(after)))):
        return False

    def parts(raw):
        document = (ladder.inspect_bytes(raw, allow_archive_62=True) if function_block
                    else ladder.inspect_program_bytes(raw, read_only_archive_62=True))
        start, graph, _, mapping = frames(raw, document)
        nodes = document["elements"]
        mapping_end = mapping + 4 + 8 * len(nodes)
        return (raw[:start + 2], sorted(raw[node["record_offset"]:node["record_end"]] for node in nodes),
                raw[graph:mapping + 4], sorted(raw[i:i + 8] for i in range(mapping + 4, mapping_end, 8)),
                raw[mapping_end:])

    return parts(before) == parts(after)


def _parallel_move_retired_ids(allocated, cursor, *, three_branches=False):
    if not allocated or cursor != allocated[-1] + 3:
        return []
    start = cursor - len(allocated) - 4
    if not 0 < start <= allocated[0]:
        return []
    internal = sorted(set(range(start, allocated[-1])) - set(allocated))
    consecutive = len(internal) == 2 and allocated[0] == start and internal[1] == internal[0] + 1
    # The ordinary LD three-branch move can retire the first and third
    # allocations, where the displaced original's join and end are separated.
    if not (consecutive or three_branches and internal == [start, start + 2]):
        return []
    return [*internal, cursor - 2, cursor - 1]


def _common_move_retired_ids(document, allocated, cursor):
    # Two adjacent two-way rungs with a shared series contact. The save
    # retires one internal ID, a consecutive pair and the last ID.
    if not allocated or allocated[0] <= 0 or cursor - allocated[0] != len(allocated) + 4:
        return []
    common = {node["network_marker_ordinal"] for node, _, branches in _parallel_common_rungs(document)
              if len(branches) == 2}
    if not any(number + 1 in common for number in common):
        return []
    gaps = sorted(set(range(allocated[0], cursor)) - set(allocated))
    if (len(gaps) != 4 or gaps[0] != allocated[0] + 3 or gaps[1] <= gaps[0] + 1
            or gaps[2] != gaps[1] + 1 or gaps[2] >= cursor - 2 or gaps[3] != cursor - 1):
        return []
    return gaps


def _mixed_move_retired_ids(allocated, cursor, retired):
    if not allocated or retired not in (5, 6, 7):
        return []
    start = cursor - len(allocated) - retired
    if start <= 0 or allocated[0] != start or allocated[-1] != cursor - 3:
        return []
    return sorted(set(range(start, cursor)) - set(allocated))


def compile_connection_changes(before, after, *, function_block=False, allow_active_row_rebuild=False,
                               retired_connections=0, allow_fb_archive_upgrade=False, editor_parallel_move=False,
                               editor_range_delete=False, editor_series_insert=False, _compacted_branch=False,
                               allow_execute_relocation=False, editor_common_contact=None, editor_mixed_move=False):
    """Verify native connection renumbering and the observed compiler row cache."""
    suffix = ARCHIVE_62_TRAILER + (bytes(4) if function_block else b"")
    upgraded = False
    if function_block and allow_fb_archive_upgrade and not before.endswith(suffix) and after.endswith(suffix):
        region, _ = ladder.inspect_fb_archive(before, allow_archive_62=True)
        offset = region.inner_offset + ARCHIVE_VERSION_OFFSET
        if before[offset:offset + 4] == b"6.1\0":
            before = before[:offset] + ARCHIVE_62_VERSION + before[offset + 4:-4] + suffix
            upgraded = True
    if not all(raw.endswith(suffix) and (function_block or ladder.is_archive_62(raw)) for raw in (before, after)):
        return None

    def parts(raw):
        document = _device_document(raw, fb=function_block)
        start, _, trailer, mapping = frames(raw, document)
        nodes = document['elements']
        prefix = ladder.ELEMENT_FIELDS.size
        records = {}
        for node in nodes:
            record = raw[node['record_offset']:node['record_end']]
            records[node['id']] = record[:prefix - 8] + record[prefix:]
        groups = {}
        for group in document['connections']:
            if group['id'] in document.get('drawing_connection_ids', ()):
                continue
            key = (group['id'] == 0, tuple(sorted(group['left_elements'])),
                   tuple(sorted(group['right_elements'])), group['flag_raw'])
            if key in groups:
                raise BridgeError('Ambiguous connection groups in compiled LD.')
            groups[key] = group['id']
        mapping_end = mapping + 4 + 8 * len(nodes)
        network_end = trailer + 14 + 2 * len(document['networks'])
        preserved = (raw[:start + 2], records, raw[trailer:trailer + 6], raw[trailer + 10:network_end],
                     sorted(raw[i:i + 8] for i in range(mapping + 4, mapping_end, 8)), raw[mapping_end:])
        return document, groups, preserved

    old, prior_groups, original = parts(before)
    new, current_groups, persisted = parts(after)
    if original != persisted or prior_groups.keys() != current_groups.keys():
        if allow_active_row_rebuild and not upgraded:
            branches = _compiler_parallel_leg_layout(before, old, new)
            if branches is not None:
                normalized, proof = branches
                if same_archive_records(normalized, after, function_block=function_block):
                    return dict(connections=[], added_active_rows=[], compiler_parallel_leg_normalization=proof)
                changes = compile_connection_changes(normalized, after, function_block=function_block,
                                                     allow_active_row_rebuild=True)
                if changes is not None:
                    return dict(changes, compiler_parallel_leg_normalization=proof)
            compacted = _compiler_network_compaction(before, old, new,
                                                       allow_execute_relocation=allow_execute_relocation)
            if compacted is not None:
                normalized, proof = compacted
                if same_archive_records(normalized, after, function_block=function_block):
                    return dict(connections=[], added_active_rows=[], compiler_network_compaction=proof)
                changes = compile_connection_changes(normalized, after, function_block=function_block,
                                                     allow_active_row_rebuild=True,
                                                     _compacted_branch=proof["row_span_before"] == 5)
                if changes is not None:
                    return dict(changes, compiler_network_compaction=proof)
        return None
    if not prior_groups:
        return None
    cursor_before, cursor_after = (document["next_connection_raw"] for document in (old, new))
    old_rows, new_rows = (set(doc.get('pre_mapping_rows_raw', ())) for doc in (old, new))
    active_rows = {node['row_raw'] for node in new['elements'] if node['kind_raw'] not in (8, 11)}
    recognized_cursors = all(_observed_connection_cursor(document) for document in (old, new))
    rebuilt_after_deletion = False
    parallel_retired = []
    prior_retired = []
    range_retired = []
    series_retired = []
    if not recognized_cursors or editor_common_contact is not None:
        allocated = sorted(connection for connection in current_groups.values() if connection)
        observed_fresh_run = (cursor_before > max(prior_groups.values())
                              and allocated == list(range(cursor_before, cursor_before + len(allocated)))
                              and cursor_after == cursor_before + len(allocated) + retired_connections)
        # Easy522 F7 can replace the stale ordinary LD row cache after removing
        # the two highest connection IDs. Its final contiguous allocation
        # starts two group-counts above the retained precompile cursor.
        prior_ids = sorted(connection for connection in prior_groups.values() if connection)
        count = len(allocated)
        # Saving an editor range deletion can renumber the whole prior ID
        # window, preserving the deleted positions and one trailing unused ID.
        if (editor_range_delete and not function_block and retired_connections > 0 and prior_ids
                and cursor_before == prior_ids[-1] + 1
                and cursor_before - prior_ids[0] == count + retired_connections
                and cursor_after == cursor_before + count + retired_connections + 1 and old_rows == new_rows):
            offset = cursor_before - prior_ids[0]
            if all(current_groups[key] == (prior + offset if prior else 0) for key, prior in prior_groups.items()):
                range_retired = sorted(set(range(cursor_before, cursor_after - 1)) - set(allocated))
        end = cursor_before + 3 * count
        if (allow_active_row_rebuild and not function_block and count > 0
                and cursor_after == end and allocated == list(range(end - count, end))
                and old_rows != new_rows):
            branch_rows = _parallel_auxiliary_rows(new, include_three=True)
            complete_or_parallel_rows = (new_rows == active_rows
                                         or bool(branch_rows) and new_rows == active_rows - branch_rows)
            if cursor_before == prior_ids[-1] + 3:
                three_branches = next(_three_parallel_networks(old), None) is not None
                prior_retired = _parallel_move_retired_ids(prior_ids, cursor_before, three_branches=three_branches)
                if prior_retired:
                    rebuilt_after_deletion = bool(branch_rows) and new_rows == active_rows - branch_rows
                else:
                    rebuilt_after_deletion = (prior_ids == list(range(prior_ids[0], prior_ids[0] + count))
                                              and complete_or_parallel_rows)
            # After the observed two-network editor deletion, F7 compacts
            # four internal holes and the one unused terminal allocation.
            elif (cursor_before == prior_ids[-1] + 2 and cursor_before - prior_ids[0] == count + 5
                  and branch_rows and new_rows == active_rows - branch_rows and new_rows < old_rows):
                holes = sorted(set(range(prior_ids[0], prior_ids[-1])) - set(prior_ids))
                prior_in_order = sorted((key for key in prior_groups if prior_groups[key]), key=prior_groups.get)
                if (len(holes) == 4 and holes == list(range(holes[0], holes[0] + 4))
                        and [current_groups[key] for key in prior_in_order] == allocated):
                    prior_retired = [*holes, cursor_before - 1]
                    rebuilt_after_deletion = True
            elif (_one_retired_connection(old) and branch_rows and new_rows == active_rows - branch_rows):
                # MAIN can keep one retired ID and refresh the coil or the
                # entire cache suffix when adding the third contact.
                coil_rows = {coil//100 for coil, _ in _three_parallel_networks(new)}
                adds_coil_row = old_rows < new_rows and len(new_rows - old_rows) == 1 and new_rows - old_rows <= coil_rows
                if adds_coil_row or _third_branch_shifted_cache(new, coil_rows, old_rows, new_rows):
                    prior_retired = [cursor_before - 1]
                    rebuilt_after_deletion = True
        if (allow_active_row_rebuild and not function_block and count > 0 and _one_retired_connection(old)
                and cursor_after == cursor_before + 2 * count
                and allocated == list(range(cursor_after-count, cursor_after)) and old_rows == new_rows):
            # Removing the third contact keeps the coil's cached row. The
            # next F7 retires one complete window before the final allocation.
            branch_rows = _parallel_auxiliary_rows(new)
            if branch_rows and new_rows == active_rows - branch_rows:
                prior_retired = [cursor_before - 1]
                rebuilt_after_deletion = True
        if allow_active_row_rebuild and function_block and count > 0 and not (old_rows or new_rows):
            fb_end = cursor_before + 2 * count
            if cursor_after == fb_end and allocated == list(range(fb_end - count, fb_end)):
                prior_retired = _parallel_move_retired_ids(prior_ids, cursor_before)
                rebuilt_after_deletion = bool(prior_retired) and bool(_parallel_auxiliary_rows(new, include_three=True))
        # Editor reconstruction joins a fresh branch before removing the old
        # one. The observed save retains two holes and two unused terminal
        # IDs in the same fresh allocation window.
        if (editor_parallel_move and retired_connections == 4 and count > 0
                and cursor_before > max(prior_groups.values()) and cursor_after == cursor_before + count + 4):
            three_branches = not function_block and next(_three_parallel_networks(new), None) is not None
            parallel_retired = _parallel_move_retired_ids(allocated, cursor_after, three_branches=three_branches)
        if (editor_mixed_move and cursor_before > max(prior_groups.values())
                and cursor_after == cursor_before + count + retired_connections
                and old_rows == new_rows and next(_mixed_parallel_networks(new), None) is not None):
            # Paste and delete retire the source branch's groups and leave
            # two unused terminal slots. The full archive comparison above
            # already binds each surviving group to the same endpoints.
            if not function_block and retired_connections == 4:
                parallel_retired = _common_move_retired_ids(new, allocated, cursor_after)
            else:
                parallel_retired = _mixed_move_retired_ids(allocated, cursor_after, retired_connections)
        if editor_series_insert and old_rows == new_rows:
            # One closed-file connection was allocated in the model. The
            # editor starts its fresh allocation at the original cursor.
            series_retired = _series_expansion_retired_ids(new, start=cursor_before - 1)
        if editor_common_contact is not None:
            start, row, delete = editor_common_contact
            if delete:
                if (allocated and allocated[0] == start and cursor_after == start + count + 3
                        and allocated[-1] == cursor_after - 1 and old_rows == new_rows):
                    holes = sorted(set(range(start, cursor_after)) - set(allocated))
                    terminal = next(node for node in new["connections"] if node["id"] == allocated[-1])
                    if (len(holes) == 3 and holes[1] == holes[0] + 1 and holes[2] == cursor_after - 2
                            and terminal["right_elements"] == [row * 100 + 1]
                            and row * 100 + 1 in _parallel_coil_ids(new)):
                        series_retired = holes
            elif old_rows == new_rows:
                series_retired = _common_contact_retired_ids(new, start=start, row=row)
            if not series_retired:
                return None
        if allow_active_row_rebuild and count > 0:
            serial_before = _series_expansion_retired_ids(old) or _common_contact_retired_ids(old)
            epochs = 2 if function_block or old_rows == new_rows else 3
            end = cursor_before + epochs * count
            if serial_before and cursor_after == end and allocated == list(range(end - count, end)):
                prior_retired = serial_before
                rebuilt_after_deletion = True
            elif (_one_retired_connection(old) and (_compacted_branch or next(_parallel_networks(old), None) is not None)
                  and cursor_after == end and allocated == list(range(end - count, end))):
                expected_rows = set() if function_block else active_rows - _parallel_auxiliary_rows(new, include_three=True)
                if new_rows == expected_rows:
                    prior_retired = [cursor_before - 1]
                    rebuilt_after_deletion = True
            elif (not function_block and old_rows == new_rows and cursor_after == end
                  and allocated == list(range(end - count, end)) and prior_ids
                  and cursor_before - prior_ids[0] == count + 4):
                prior_retired = _common_move_retired_ids(old, prior_ids, cursor_before)
                rebuilt_after_deletion = bool(prior_retired)
            elif (function_block and not (old_rows or new_rows) and cursor_after == end
                    and allocated == list(range(end - count, end)) and prior_ids
                    and next(_mixed_parallel_networks(old), None) is not None):
                holes = cursor_before - prior_ids[0] - len(prior_ids)
                prior_retired = _mixed_move_retired_ids(prior_ids, cursor_before, holes)
                rebuilt_after_deletion = bool(prior_retired)
        if not (parallel_retired or range_retired or series_retired or rebuilt_after_deletion
                or observed_fresh_run and (allow_active_row_rebuild or retired_connections)):
            return None
    added_rows, removed_rows = new_rows - old_rows, old_rows - new_rows
    if added_rows or removed_rows:
        if removed_rows and not allow_active_row_rebuild:
            return None
        if new_rows != active_rows:
            # F7 records the coil row and omits the isolated lower contact.
            # Compiler allocation can separate the join and terminal IDs.
            branch_rows = _parallel_auxiliary_rows(new, include_three=not function_block)
            if not allow_active_row_rebuild or new_rows != active_rows - branch_rows:
                return None
    changed = [{'before': prior, 'after': current_groups[key]} for key, prior in prior_groups.items()
               if prior != current_groups[key]]
    if not (changed or upgraded or (allow_active_row_rebuild and (added_rows or removed_rows))):
        return None
    result = dict(connections=changed, added_active_rows=sorted(added_rows))
    if not recognized_cursors or editor_common_contact is not None:
        result["connection_cursor"] = dict(before=cursor_before, after=cursor_after,
                                           allocated=len(allocated), retired=retired_connections)
        if rebuilt_after_deletion:
            result["connection_cursor"]["allocation_start"] = allocated[0]
            if prior_retired:
                result["connection_cursor"]["prior_retired_ids"] = prior_retired
        if parallel_retired:
            result["connection_cursor"]["retired_ids"] = parallel_retired
        if range_retired:
            result["connection_cursor"]["retired_ids"] = range_retired
            result["connection_cursor"]["trailing_unused_id"] = cursor_after - 1
        if series_retired:
            result["connection_cursor"]["retired"] = len(series_retired)
            result["connection_cursor"]["retired_ids"] = series_retired
    if removed_rows:
        result['removed_active_rows'] = sorted(removed_rows)
    if new.get("drawing_connection_ids") != old.get("drawing_connection_ids"):
        result["drawing_connection_ids"] = new.get("drawing_connection_ids", [])
    if upgraded:
        result["inner_archive_upgrade"] = dict(before="6.1", after="6.2")
    return result


def _string(value):
    raw = value.encode("utf-8")
    size = len(raw)
    return (bytes([size]) if size < 255 else b"\xff" + struct.pack("<H", size)) + raw


def _element(kind, row, column, width, height, text, left=0, right=0, ordinal=0, *,
             extension_flag=0, vertical=False, instruction_kind=None):
    identity = row * 100 + column
    return (
        ladder.ELEMENT_FIELDS.pack(identity, kind, 0, column, row, ordinal, identity,
                                   0, int(vertical), 0, left, right)
        + struct.pack("<H", width) + _string(text)
        + struct.pack("<5I", kind if instruction_kind is None else instruction_kind,
                      height, UNASSIGNED, extension_flag, kind if kind in (14, 15, 17) else 9999)
    )


def _group(group):
    parts = [struct.pack("<I", group["id"])]
    for side in ("left_elements", "right_elements"):
        ids = group[side]
        parts.append(struct.pack("<" + "I" * (1 + len(ids)), len(ids), *ids))
    return b"".join(parts) + struct.pack("<H", group["flag_raw"])


_DEFAULT_NETWORK_ROWS = tuple(range(0, 45, 3))
_EMPTY_BUS = dict(id=0, left_elements=[], right_elements=[], flag_raw=0)
FIRST_EXECUTE_POSITION = (1, 1)


def inspect_empty_subprogram(raw):
    """Validate the normal V4.12 LD subprogram defaults regardless of record order."""
    require(raw.startswith(PROGRAM_ARCHIVE_62_PREFIX), "Unknown empty LD subprogram header.")
    document = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    require([n["row_raw"] for n in document["networks"]] == list(_DEFAULT_NETWORK_ROWS)
            and document["connections"] == [_EMPTY_BUS]
            and document["row_extent_raw"] == 255 and document["next_connection_raw"] == 1
            and not document["pre_mapping_rows_raw"], "Unknown empty LD subprogram layout.")
    for ordinal, network in enumerate(document["networks"], 1):
        require(network["title"] == "网络注释", "Unknown empty LD subprogram default header.")
        _header_only(document, ordinal)
    return document


def inspect_empty_fb(raw, name):
    envelope = fb_native.empty_interface_archive(name, b"", archive_62=True)
    suffix = ARCHIVE_62_TRAILER + bytes(4)
    require(raw.startswith(envelope[:-len(suffix)]) and raw.endswith(suffix), "Unknown empty LD FB archive.")
    document = ladder.inspect_bytes(raw, allow_archive_62=True)
    require(document["program_name"] == name and not document["variables"]
            and [n["row_raw"] for n in document["networks"]] == list(_DEFAULT_NETWORK_ROWS)
            and document["connections"] == [_EMPTY_BUS]
            and document["row_extent_raw"] == 255 and document["next_connection_raw"] == 1,
            "Unknown empty LD FB defaults.")
    nodes = {n["row_raw"]: n for n in document["elements"]}
    for ordinal, network in enumerate(document["networks"], 1):
        row = network["row_raw"]
        node = nodes.get(row)
        require(network["element_count"] == 1 and node is not None and node["mapping_value_raw"] == UNASSIGNED
                and raw[node["record_offset"]:node["record_end"]] == _element(11, row, 0, 12, 1, "网络注释", ordinal=ordinal),
                "Unknown default LD network header.")
    return document


def _new_diagram(rows, elements, connections, auxiliary):
    headers = [_element(11, row, 0, 12, 1, "网络注释", ordinal=index)
               for index, row in enumerate(rows, 1)]
    records = headers + elements
    mappings = [record[:4] + struct.pack("<I", UNASSIGNED) for record in records]
    return b"".join((struct.pack("<H", len(records)), *records,
                     struct.pack("<I", len(connections)), *map(_group, connections),
                     struct.pack("<H3I", 0, 255, len(connections), len(rows)),
                     struct.pack("<" + "H" * len(rows), *rows), struct.pack("<I", len(auxiliary)),
                     struct.pack("<" + "H" * len(auxiliary), *auxiliary), struct.pack("<I", len(records)),
                     *mappings))


def _new_subprogram(rows, elements, connections, auxiliary):
    return PROGRAM_ARCHIVE_62_PREFIX + _new_diagram(rows, elements, connections, auxiliary) + ARCHIVE_62_TRAILER


def new_subprogram():
    """Construct the observed default 15-network standalone LD archive."""
    raw = _new_subprogram(_DEFAULT_NETWORK_ROWS, [], [_EMPTY_BUS], [])
    inspect_empty_subprogram(raw)
    return raw


def new_fb(name):
    raw = fb_native.empty_interface_archive(name, _new_diagram(_DEFAULT_NETWORK_ROWS, [], [_EMPTY_BUS], []),
                                            archive_62=True)
    inspect_empty_fb(raw, name)
    return raw


def _execute_source(contact, source):
    require(isinstance(contact, str) and len(contact) <= 48 and SYMBOL.fullmatch(contact),
            "Expected one normally open contact operand.")
    require(isinstance(source, str), "Expected an EXECUTE source string.")
    try:
        encoded = source.encode("utf-8")
    except UnicodeError as exc:
        raise BridgeError("EXECUTE source must be UTF-8.") from exc
    require(0 < len(encoded) < 65534, "Initial EXECUTE source requires 1..65533 UTF-8 bytes.")
    validate_program_edit(encoded)
    return encoded.count(b"\n") + 1


def _execute_records(row, contact, source, reference, cursor):
    require(isinstance(reference, str) and re.fullmatch(r"_STB[1-9][0-9]{0,9}", reference),
            "Expected an assigned EXECUTE reference.")
    lines = _execute_source(contact, source)
    return [
        _element(0, row, 0, 1, 2, contact, right=cursor),
        _element(17, row, 1, 5, 6, "EXECUTE " + reference, cursor, cursor + 1)
        + struct.pack("<2I", 0x40800000, 0x40800000) + _string(reference) + _string(source)
        + struct.pack("<I", lines) + b"".join(struct.pack("<4I", i, 0, 0, 0) for i in range(lines)),
    ]


def new_subprogram_with_execute(contact, source, reference):
    """Construct the observed single normally open contact and first EXECUTE."""
    row, column = FIRST_EXECUTE_POSITION
    height = 6
    contact_id, execute_id = row * 100, row * 100 + column
    records = _execute_records(row, contact, source, reference, 1)
    connections = [dict(_EMPTY_BUS, left_elements=[contact_id]),
                   dict(id=1, left_elements=[execute_id], right_elements=[contact_id], flag_raw=0),
                   dict(id=2, left_elements=[], right_elements=[execute_id], flag_raw=0)]
    rows = (0, *(marker + (row + height - _DEFAULT_NETWORK_ROWS[1]) for marker in _DEFAULT_NETWORK_ROWS[1:]))
    raw = _new_subprogram(rows, records, connections, [row])
    graph = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    inserted = sorted((n for n in graph["elements"] if n["id"] in (contact_id, execute_id)), key=lambda n: n["id"])
    require(_matches_element_records(inserted, records) and graph["connections"] == connections
            and graph["pre_mapping_rows_raw"] == [row] and graph["row_extent_raw"] == 255
            and graph["next_connection_raw"] == 3 and [n["row_raw"] for n in graph["networks"]] == list(rows)
            and graph["networks"][0]["non_comment_element_count"] == 2
            and all(n["only_comment_records"] and n["title"] == "网络注释" for n in graph["networks"][1:]),
            "Initial EXECUTE network failed complete LD readback.")
    execution = inserted[1]["embedded_st"]
    require(execution["reference"] == reference and execution["source"] == source
            and execution["line_table_rows_raw"] == [[i, 0, 0, 0] for i in range(source.count("\n") + 1)],
            "Initial EXECUTE body or line metadata differs after readback.")
    return raw, dict(network=1, row=row, col=column, reference=reference, contact=contact,
                     source_sha256=execution["source_sha256"], source_line_count=execution["source_line_count"])


def tail_row(document):
    require(all(n["kind_raw"] != 17 for n in document["elements"]),
            "Embedded ST is outside the observed LD FB tail profile.")
    tail = document["networks"][-1]
    require(tail["only_comment_records"] and tail["title"] == "网络注释",
            "Expected a final empty network with the AutoShop default title.")
    ordinal = len(document["networks"])
    header, = (n for n in document["elements"] if n["network_marker_ordinal"] == ordinal)
    identity = tail["row_raw"] * 100
    require(header["id"] == identity and header["layout_u16_raw"] == 12
            and header["prefix_fields_raw"] == [identity, 11, 0, 0, tail["row_raw"], ordinal, identity,
                                                 0, 0, 0, 0, 0]
            and header["tail_fields_raw"] == [11, 1, UNASSIGNED, 0, 9999]
            and header.get("mapping_value_raw", UNASSIGNED) == UNASSIGNED
            and all(identity not in g["left_elements"] and identity not in g["right_elements"]
                    for g in document["connections"]),
            "Final empty network header is outside the observed layout.")
    row = tail["row_raw"] + 3
    require(row <= 65523 and len(document["elements"]) <= ladder.MAX_RECORDS - 3,
            "LD FB tail exceeds observed row or element limits.")
    return row


def append(raw, request):
    """Build a candidate without relocating or rewriting original element records."""
    original = ladder.inspect_bytes(raw)
    row = tail_row(original)
    require(row + 11 < original["row_extent_raw"], "Insufficient observed tail row capacity.")
    groups = original["connections"]
    next_id = original["next_connection_raw"]
    require(groups[0]["id"] == 0 and next_id == max(g["id"] for g in groups) + 1
            and next_id <= UNASSIGNED - 2, "Unknown connection allocation baseline.")
    start, graph, trailer, mappings = frames(raw, original)
    count = len(original["elements"])
    ordinal = len(original["networks"]) + 1
    contact_id, block_id = (row + 1) * 100, (row + 1) * 100 + 2
    pin_fields = block_fields(request)
    records = [
        _element(11, row, 0, 12, 1, request["title"], ordinal=ordinal),
        _element(0, row + 1, 0, 2, 2, request["execute"], right=next_id),
        _element(14, row + 1, 2, 7, 10, command_text(request), next_id, next_id + 1)
        + _string("0.02") + _string("Execute") + struct.pack("<3H", 2, 5, 15)
        + b"".join(_string(s) for s in [INSTRUCTION] + [p["actual"] for p in pin_fields]
                   + [p["descriptor_raw"] for p in pin_fields]),
    ]
    bus = groups[0]
    connections = [
        dict(bus, left_elements=bus["left_elements"] + [contact_id]), *groups[1:],
        dict(id=next_id, left_elements=[block_id], right_elements=[contact_id], flag_raw=0),
        dict(id=next_id + 1, left_elements=[], right_elements=[block_id], flag_raw=0),
    ]
    candidate = b"".join((
        raw[:start], struct.pack("<H", count + 3), raw[start + 2:graph], *records,
        struct.pack("<I", len(connections)), *map(_group, connections), raw[trailer:trailer + 6],
        struct.pack("<2I", next_id + 2, ordinal), raw[trailer + 14:mappings - 4],
        struct.pack("<HI", row, 0), struct.pack("<I", count + 3), raw[mappings + 4:-4],
        b"".join(struct.pack("<2I", i, UNASSIGNED) for i in (row * 100, contact_id, block_id)),
        raw[-4:],
    ))
    after = ladder.inspect_bytes(candidate)
    verify_delta(original, after, request)
    return candidate, after


def _call_records(row, ordinal, title, execute, target, connection):
    return (_element(11, row, 0, 12, 1, title, ordinal=ordinal),
            *_call_rung_records(row + 1, execute, target, connection))


def _call_rung_records(row, execute, target, connection):
    text = "CALL " + target
    return (
        _element(0, row, 0, 1, 2, execute, right=connection),
        _element(5, row, 1, _call_width(text), 2, text, connection, connection + 1),
    )


def _call_width(text):
    # The saved display width counts GB18030 units, while the archive string stays UTF-8.
    return 2 if len(text.encode("gb18030")) <= 18 else 3


def ordinary_call_target(node):
    target = node["text"][5:]
    require(node["kind_raw"] == 5 and node["text"].startswith("CALL ") and target.isidentifier(),
            "Expected an ordinary no-argument CALL.")
    prefix = node["prefix_fields_raw"]
    require(prefix[2] == prefix[5] == prefix[7] == prefix[9] == 0 and prefix[8] in (0, 1)
            and node["id"] == 100 * node["row_raw"] + node["column_raw"]
            and node["tail_fields_raw"] == [5, 2, UNASSIGNED, 0, 9999]
            and node["mapping_value_raw"] == UNASSIGNED and node["layout_u16_raw"] == _call_width(node["text"]),
            "Unsupported ordinary CALL record at element {}.".format(node["id"]))
    return target


def _call_target_change(document, request):
    node, anchor = _anchored_node(document, request)
    require(node["kind_raw"] == 5 and node["text"] == "CALL " + request["expected"],
            "Existing no-argument CALL target differs at " + anchor + ".")
    ordinary_call_target(node)
    text = "CALL " + request["subprogram"]
    width = _call_width(text)
    row, column = node["row_raw"], node["column_raw"]
    if width > node["layout_u16_raw"]:
        added_column = column + node["layout_u16_raw"]
        require(column + width <= 12 and not any(
            item["kind_raw"] != 11 and item["id"] != node["id"]
            and item["column_raw"] <= added_column < item["column_raw"] + item["layout_u16_raw"]
            and item["row_raw"] < row + 2 and row < item["row_raw"] + item["tail_fields_raw"][1]
            for item in document["elements"]), "Wider CALL intersects the drawing or exceeds its columns at " + anchor + ".")
    return node, dict(node, text=text, layout_u16_raw=width)


def verify_call_target(before, after, request):
    node, changed = _call_target_change(before, request)
    _verify_element_replacement(before, after, node, changed)
    old = next(item for item in ladder.subprogram_calls(before) if item["id"] == node["id"])
    expected = dict(old, target=request["subprogram"])
    return call_readback(after, dict(operation="set_call_target", ordinal=request["network"],
                                   previous=request["expected"], call=expected))


def set_call_target(raw, request):
    request = set_call_target_intent(request)
    require(is_archive_62(raw), "CALL target write requires the observed standalone LD 6.2 archive.")
    before = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    node, changed = _call_target_change(before, request)
    start = node["record_offset"] + ladder.ELEMENT_FIELDS.size
    end = node["record_end"] - 20
    old = struct.pack("<H", node["layout_u16_raw"]) + _string(node["text"])
    require(raw[start:end] == old, "CALL text storage differs from the observed encoding.")
    candidate = raw[:start] + struct.pack("<H", changed["layout_u16_raw"]) + _string(changed["text"]) + raw[end:]
    after = ladder.inspect_program_bytes(candidate, read_only_archive_62=True)
    return candidate, verify_call_target(before, after, request)


def _matches_element_records(nodes, records, *, verify_mapping=True):
    observed = [ladder.element_record(ladder.Reader(raw, 0, len(raw)), standalone_62=True) for raw in records]
    keys = ("prefix_fields_raw", "tail_fields_raw", "layout_u16_raw", "text", "block")
    return ([tuple(n.get(key) for key in keys) for n in nodes] == [tuple(n.get(key) for key in keys) for n in observed]
            and (not verify_mapping or all(n["mapping_value_raw"] == UNASSIGNED for n in nodes)))


def _call_tail_row(document, *, allow_embedded=False):
    tail = document["networks"][-1]
    if tail["only_comment_records"]:
        return tail_row(document)
    row = tail["row_raw"] + 3
    ordinal = len(document["networks"])
    all_nodes = document["elements"]
    members = sorted((n for n in all_nodes if n["network_marker_ordinal"] == ordinal),
                     key=lambda n: (n["row_raw"], n["column_raw"]))
    require([n["kind_raw"] for n in members] == [11, 0, 5]
            and not any((not allow_embedded and n["kind_raw"] == 17) or n["row_raw"] >= row for n in all_nodes)
            and row <= 65523 and len(all_nodes) <= ladder.MAX_RECORDS - 3,
            "Expected an observed final empty network or one normally open contact and CALL.")
    header, contact, call = members
    instruction, _, target = call["text"].partition(" ")
    connection = contact["right_connection"]
    require(instruction == "CALL" and target.isidentifier() and SYMBOL.fullmatch(contact["text"])
            and 0 < connection < UNASSIGNED
            and _matches_element_records(members, _call_records(row - 3, ordinal, header["text"],
                                                           contact["text"], target, connection)),
            "Final MAIN.LD CALL records are outside the observed single-rung layout.")
    groups = {group["id"]: group for group in document["connections"]}
    require(contact["id"] in groups.get(0, {}).get("left_elements", ())
            and groups.get(connection) == dict(id=connection, left_elements=[call["id"]],
                                               right_elements=[contact["id"]], flag_raw=0)
            and groups.get(connection + 1) == dict(id=connection + 1, left_elements=[],
                                                   right_elements=[call["id"]], flag_raw=0),
            "Final MAIN.LD CALL connections are outside the observed single-rung layout.")
    return row


def _call_delta(document, request):
    row = _call_tail_row(document)
    count = len(document["networks"])
    next_id = document["next_connection_raw"]
    groups = document["connections"]
    require(row + 2 < document["row_extent_raw"] and groups and groups[0]["id"] == 0
            and next_id == max(group["id"] for group in groups) + 1 and next_id <= UNASSIGNED - 2,
            "Unknown MAIN.LD tail capacity or connection cursor.")
    header, contact, call = row * 100, (row + 1) * 100, (row + 1) * 100 + 1
    records = _call_records(row, count + 1, request["title"], request["execute"], request["subprogram"], next_id)
    connections = [dict(groups[0], left_elements=groups[0]["left_elements"] + [contact]), *groups[1:],
                   dict(id=next_id, left_elements=[call], right_elements=[contact], flag_raw=0),
                   dict(id=next_id + 1, left_elements=[], right_elements=[call], flag_raw=0)]
    return row, (header, contact, call), records, connections


def verify_call(before, after, request):
    row, ids, records, groups = _call_delta(before, request)
    count = len(before["networks"])
    require(len(after["networks"]) == count + 1 and before["networks"] == after["networks"][:-1]
            and after["connections"] == groups and after["row_extent_raw"] == before["row_extent_raw"]
            and after["pre_mapping_rows_raw"] == before["pre_mapping_rows_raw"]
            and after["next_connection_raw"] == before["next_connection_raw"] + 2,
            "MAIN.LD network, connection or auxiliary partition readback differs.")
    verify_protected(before, after)
    added = [n for n in after["elements"] if n["network_marker_ordinal"] == count + 1]
    require(_matches_element_records(added, records), "MAIN.LD appended call records differ.")
    call = next(item for item in ladder.subprogram_calls(after) if item["id"] == ids[2])
    return dict(operation="append_call", ordinal=count + 1, row_raw=row, call=call)


def call_readback(document, report):
    calls = [call for call in ladder.subprogram_calls(document)
             if call["id"] == report["call"]["id"] and call["network"] == report["ordinal"]]
    require(len(calls) == 1 and calls[0]["target"] == report["call"]["target"],
            "Expected one exact CALL at the verified network location.")
    return dict(report, call=calls[0])


def append_call(raw, request):
    require(ladder.is_archive_62(raw) and raw.endswith(ARCHIVE_62_TRAILER),
            "This MAIN.LD write profile requires the observed standalone 6.2 archive.")
    before = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    row, ids, records, groups = _call_delta(before, request)
    start, graph, trailer, mapping = frames(raw, before)
    count = len(before["elements"])
    network_count = len(before["networks"])
    auxiliary = trailer + 14 + 2 * network_count
    end = len(raw) - len(ARCHIVE_62_TRAILER)
    candidate = b"".join((raw[:start], struct.pack("<H", count + 3), raw[start + 2:graph], *records,
                         struct.pack("<I", len(groups)), *map(_group, groups), raw[trailer:trailer + 6],
                         struct.pack("<2I", before["next_connection_raw"] + 2, network_count + 1),
                         raw[trailer + 14:auxiliary], struct.pack("<H", row), raw[auxiliary:mapping],
                         struct.pack("<I", count + 3), raw[mapping + 4:end],
                         *(struct.pack("<2I", i, UNASSIGNED) for i in ids), raw[end:]))
    after = ladder.inspect_program_bytes(candidate, read_only_archive_62=True)
    return candidate, verify_call(before, after, request)


def _header_only(document, ordinal):
    network = document["networks"][ordinal - 1]
    members = [n for n in document["elements"] if n["network_marker_ordinal"] == ordinal]
    require(len(members) == 1 and network["only_comment_records"],
            "Network {} contains execution logic or extra drawing records.".format(ordinal))
    return _network_header(network, members)


def _network_header(network, members):
    ordinal = network["marker_ordinal"]
    row = network["row_raw"]
    headers = [node for node in members if node["kind_raw"] == 11 and node["row_raw"] == row]
    require(len(headers) == 1, "Network {} has no unique native header.".format(ordinal))
    header, = headers
    identity = row * 100
    require(header["kind_raw"] == 11 and header["layout_u16_raw"] == 12
            and header["prefix_fields_raw"] == [identity, 11, 0, 0, row, ordinal, identity, 0, 0, 0, 0, 0]
            and header["tail_fields_raw"] == [11, 1, UNASSIGNED, 0, 9999]
            and header.get("mapping_value_raw") == UNASSIGNED,
            "Network {} header is outside the observed native layout.".format(ordinal))
    return header


def _insert_network_tail_row(document):
    tail = document["networks"][-1]
    ordinal, row = tail["marker_ordinal"], tail["row_raw"]
    if tail["only_comment_records"]:
        return _header_only(document, ordinal)["row_raw"] + 3
    members = sorted((node for node in document["elements"] if node["network_marker_ordinal"] == ordinal),
                     key=lambda node: (node["row_raw"], node["column_raw"]))
    if len(members) in (4, 6):
        parallel = parallel_network_intent(document, ordinal, allow_three=True)
        if parallel is not None:
            return row + 2 * len(parallel["parallel_contacts"]) + 1
    if [node["kind_raw"] for node in members] == [11, 0, 5] and document["program_name"] is None:
        return _call_tail_row(document, allow_embedded=True)
    mc = (len(members) == 3 and members[2]["kind_raw"] == 14 and document["program_name"] is None
          and members[2].get("block", {}).get("name") in MC_LAYOUTS)
    require(len(members) == 3 and ((mc and members[1]["kind_raw"] in CONTACT_KINDS.values())
            or (members[1]["kind_raw"] == 0 and members[2]["kind_raw"] in (6, 15, 17))),
            "Expected a final empty network or an observed single-contact coil, MC, CALL or EXECUTE network.")
    _network_header(tail, members)
    _, contact, terminal = members
    contact_width = contact["layout_u16_raw"]
    middle, end = contact["right_connection"], terminal["right_connection"]
    kind = terminal["kind_raw"]
    layout_width, height = terminal["layout_u16_raw"], terminal["tail_fields_raw"][1]
    if mc:
        block = terminal["block"]
        name = block["name"]
        expected_dimensions = MC_LAYOUTS[name][:2]
        pins = {pin["name"]: pin["actual"] for pin in block["pins"]}
        require(pins.keys() == set(MC_LAYOUTS[name][3] + MC_LAYOUTS[name][4])
                and _matches_element_records([terminal], [_mc_record(name, pins, row + 1, 1, middle, end)]),
                "Unsupported final MC block layout.")
    elif kind == 15:
        block = terminal.get("block", {})
        expected_dimensions = ladder.PROJECT_CALL_LAYOUTS_62.get((block.get("input_count"), block.get("output_count")))
    elif kind == 6:
        expected_dimensions = (layout_width, 2) if layout_width in _device_widths(document) else None
    else:
        expected_dimensions = (5, 6)
    require(contact_width in _device_widths(document) and (kind == 6 or contact_width == 1)
            and (layout_width, height) == expected_dimensions
            and 0 < middle < UNASSIGNED and 0 < end < UNASSIGNED and middle != end,
            "The final LD network has unsupported drawing dimensions or connections.")
    rung_row = row + 1
    identity = rung_row * 100 + contact_width
    expected = _element(contact["kind_raw"], rung_row, 0, contact_width, 2, contact["text"], right=middle)
    require(_matches_element_records((contact,), (expected,))
            and terminal["prefix_fields_raw"] == [identity, kind, 0, contact_width, rung_row, 0, identity,
                                                   0, 0, 0, middle, end]
            and terminal["tail_fields_raw"] == [kind, height, UNASSIGNED, int(kind == 15),
                                                 kind if kind in (14, 15, 17) else 9999]
            and terminal["mapping_value_raw"] == UNASSIGNED,
            "The final LD network differs from the observed contact and terminal records.")
    groups = {group["id"]: group for group in document["connections"]}
    require(contact["id"] in groups.get(0, {}).get("left_elements", ()) and not groups[0]["right_elements"]
            and groups.get(middle) == dict(id=middle, left_elements=[terminal["id"]], right_elements=[contact["id"]], flag_raw=0)
            and groups.get(end) == dict(id=end, left_elements=[], right_elements=[terminal["id"]], flag_raw=0),
            "The final LD network does not have the observed serial connections.")
    return rung_row + height


def _insert_network_model(document, request, *, span=3):
    request = insert_network_intent(request)
    networks, nodes = document["networks"], document["elements"]
    anchor = request["network"]
    require(anchor <= len(networks) and networks[anchor - 1]["title"] == request["expected_title"],
            "The saved LD anchor ordinal or title differs.")
    require(len(nodes) < ladder.MAX_RECORDS, "Empty network insertion exceeds native record capacity.")
    ordinal = anchor + (request["position"] == "after")
    suffix = ordinal <= len(networks)
    if suffix:
        row = networks[ordinal - 1]["row_raw"]
    else:
        row = _insert_network_tail_row(document)
    extent = document["row_extent_raw"]
    require(row + span <= extent, "The new LD network exceeds the native row extent.")
    require(not any(node["row_raw"] < row < node["row_raw"] + node["tail_fields_raw"][1] for node in nodes),
            "An earlier LD element crosses the insertion row.")
    identities, changes = {}, {}
    vertical_coils = _parallel_coil_ids(document) if suffix else set()
    for node in nodes:
        identity = node["id"]
        if node["row_raw"] < row or not suffix:
            identities[identity] = identity
            continue
        old_row, col = node["row_raw"], node["column_raw"]
        order = node["network_marker_ordinal"]
        prefix = list(node["prefix_fields_raw"])
        tail = node["tail_fields_raw"]
        header = node["kind_raw"] == 11
        require(col < 100 and identity == old_row * 100 + col and prefix[6] == identity
                and prefix[2] == 0 and prefix[7:10] == [0, int(identity in vertical_coils), 0]
                and (prefix[5] == order if header else prefix[5] == 0)
                and tail[2] == UNASSIGNED and (node["kind_raw"] != 15 or tail[3] == 1)
                and node["mapping_value_raw"] == UNASSIGNED,
                "Cannot move unqualified LD element {} at row {}.".format(identity, old_row))
        new_row = old_row + span
        require(new_row < extent and new_row + tail[1] <= extent, "A moved LD element exceeds the native row extent.")
        relocated = new_row * 100 + col
        prefix[0], prefix[4], prefix[6] = relocated, new_row, relocated
        if header:
            prefix[5] += 1
        identities[identity] = relocated
        changes[identity] = dict(node, id=relocated, row_raw=new_row, prefix_fields_raw=prefix,
                                 network_marker_ordinal=order + 1)
    header_id = row * 100
    require(len(set(identities.values())) == len(nodes) and header_id not in identities.values(),
            "Inserted or moved ladder element IDs collide.")
    connections = [dict(group, left_elements=[identities[n] for n in group["left_elements"]],
                        right_elements=[identities[n] for n in group["right_elements"]])
                   for group in document["connections"]]
    new_network = dict(marker_ordinal=ordinal, row_raw=row, title=request["title"], element_count=1,
                       non_comment_element_count=0, only_comment_records=True)
    new_networks = [*networks[:ordinal - 1], new_network,
                    *(dict(n, marker_ordinal=n["marker_ordinal"] + 1, row_raw=n["row_raw"] + span)
                      for n in networks[ordinal - 1:])]
    report = dict(operation="insert_network", ordinal=ordinal, row_raw=row, title=request["title"],
                  position=request["position"], anchor_ordinal=anchor,
                  anchor_row_raw=networks[anchor - 1]["row_raw"], anchor_title=request["expected_title"],
                  successor_title=networks[ordinal - 1]["title"] if suffix else None,
                  moved_networks=len(networks) - ordinal + 1, moved_elements=len(changes))
    return identities, changes, connections, new_networks, report


def verify_insert_network(before, after, request, *, span=3):
    _, changes, connections, networks, report = _insert_network_model(before, request, span=span)
    new_id = report["row_raw"] * 100
    original_nodes = (changes.get(node["id"], node) for node in before["elements"])
    expected = {node["id"]: _element_content(node) for node in original_nodes}
    inserted = [node for node in after["elements"] if node["id"] == new_id]
    preserved = {node["id"]: _element_content(node) for node in after["elements"] if node["id"] != new_id}
    header = _element(11, report["row_raw"], 0, 12, 1, report["title"], ordinal=report["ordinal"])
    require(preserved == expected and _matches_element_records(inserted, [header])
            and after["connections"] == connections and after["networks"] == networks
            and all(after.get(key) == before.get(key) for key in ("row_extent_raw", "next_connection_raw",
                    "pre_mapping_rows_raw", "variables", "program_name")),
            "Inserted LD network, protected elements or connections failed complete readback.")
    return report


def insert_network(raw, request, *, fb=False, span=3):
    require(fb or is_archive_62(raw), "Empty network insertion requires the observed LD 6.2 archive.")
    before = execute_insert_document(raw, fb=fb)
    identities, changes, connections, networks, report = _insert_network_model(before, request, span=span)
    nodes = before["elements"]
    records = []
    for node in nodes:
        start, end = node["record_offset"], node["record_end"]
        changed = changes.get(node["id"])
        records.append(raw[start:end] if changed is None else
                       ladder.ELEMENT_FIELDS.pack(*changed["prefix_fields_raw"])
                       + raw[start + ladder.ELEMENT_FIELDS.size:end])
    new_id = report["row_raw"] * 100
    records.append(_element(11, report["row_raw"], 0, 12, 1, report["title"], ordinal=report["ordinal"]))
    start, _, trailer, mapping = frames(raw, before)
    mappings_end = mapping + 4 + 8 * len(nodes)
    mappings = struct.iter_unpack("<II", raw[mapping + 4:mappings_end])
    # AutoShop Save retains the previous compile's auxiliary row cache after inserting a network.
    aux = trailer + 14 + 2 * len(before["networks"])
    rows = [network["row_raw"] for network in networks]
    candidate = b"".join((raw[:start], struct.pack("<H", len(records)), *records,
                          struct.pack("<I", len(connections)), *map(_group, connections),
                          raw[trailer:trailer + 10], struct.pack("<I", len(rows)),
                          struct.pack("<" + "H" * len(rows), *rows), raw[aux:mapping],
                          struct.pack("<I", len(records)),
                          *(struct.pack("<II", identities[identity], value) for identity, value in mappings),
                          struct.pack("<II", new_id, UNASSIGNED), raw[mappings_end:]))
    after = execute_insert_document(candidate, fb=fb)
    return candidate, verify_insert_network(before, after, request, span=span)


def _rung_position(document, number, *, count, height):
    networks, nodes = (document[key] for key in ("networks", "elements"))
    require(number <= len(networks), "Selected LD network does not exist.")
    header = _header_only(document, number)
    row = header["row_raw"] + 1
    limit = networks[number]["row_raw"] if number < len(networks) else document["row_extent_raw"]
    require(row + height <= limit and len(nodes) <= ladder.MAX_RECORDS - count,
            "Selected LD network has insufficient drawing rows or record capacity.")
    require(not any(node["row_raw"] < row and node["kind_raw"] in (5, 10, 14, 15, 17)
                    and node["row_raw"] + node["tail_fields_raw"][1] > row for node in nodes),
            "An earlier ladder block intersects the selected drawing row.")
    return row


def _rung_cursor(document, count):
    groups, cursor = document["connections"], document["next_connection_raw"]
    require(groups and groups[0]["id"] == 0 and not groups[0]["right_elements"] and groups[0]["flag_raw"] == 0
            and cursor <= UNASSIGNED - count,
            "Unsupported left rail or connection allocation for the selected LD program.")
    require(_observed_connection_cursor(document) or _series_expansion_retired_ids(document)
            or _common_contact_retired_ids(document),
            "Unsupported left rail or connection allocation for the selected LD program.")
    return groups, cursor


def _observed_connection_cursor(document):
    terminal = max(document["connections"], key=lambda group: group["id"])
    highest = terminal["id"]
    cursor = document["next_connection_raw"]
    if cursor == highest + 1:
        return True
    if cursor != highest + 2:
        return False
    if _parallel_terminal_branch_row(document, highest) is not None:
        return True
    # After editing an existing branch, AutoShop can save an ordered allocation
    # window with one retired ID and place the join before other rung groups.
    return (len(terminal["right_elements"]) == 1 and _one_retired_connection(document)
            and terminal["right_elements"][0] in _parallel_coil_ids(document))


def _series_expansion_retired_ids(document, *, start=None):
    """Recognize AutoShop's fresh allocation after expanding an inserted column."""
    cursor = document["next_connection_raw"]
    groups = {group["id"]: group for group in document["connections"]}
    allocated = groups.keys() - {0}
    if not allocated or max(allocated) != cursor - 2:
        return []
    nodes = {node["id"]: node for node in document["elements"]}
    for node in nodes.values():
        comparison = ((node.get("block") or {}).get("name") in ladder.COMPARISON_CONTACTS
                      and node["left_connection"] != 0 and node["column_raw"] > 0)
        wide_contact = (document["program_name"] is not None and node["kind_raw"] in (0, 1)
                        and node["layout_u16_raw"] == 2 and node["tail_fields_raw"] == [node["kind_raw"], 2, UNASSIGNED, 0, 9999]
                        and 13 < len(node["text"]) <= 30 and SYMBOL.fullmatch(node["text"]))
        if not (comparison or wide_contact):
            continue
        tail = [node["right_connection"]]
        current = node
        while (0 < current["layout_u16_raw"] < 12 - current["column_raw"]
               and current["right_connection"] in groups):
            group = groups[current["right_connection"]]
            if group["right_elements"] != [current["id"]] or len(group["left_elements"]) != 1:
                break
            following = nodes[group["left_elements"][0]]
            if (following["row_raw"] != current["row_raw"]
                    or following["column_raw"] != current["column_raw"] + current["layout_u16_raw"]):
                break
            tail.append(following["right_connection"])
            current = following
            if current["kind_raw"] == 6:
                break
            if (current["kind_raw"] not in CONTACT_KINDS.values()
                    and (current.get("block") or {}).get("name") not in ladder.COMPARISON_CONTACTS):
                break
        terminal = groups.get(tail[-1])
        if (current["kind_raw"] != 6 or terminal is None or terminal["left_elements"]
                or terminal["right_elements"] != [current["id"]]):
            continue
        count = len(tail)
        epoch = cursor - len(allocated) - 2 * count
        if epoch < 1 or (start is not None and epoch != start) or min(allocated) < epoch:
            continue
        final = cursor - count - 1
        if (set(tail) == set(range(final, cursor - 1))
                and not allocated.intersection(range(final - count, final))):
            return sorted(set(range(epoch, cursor)) - allocated)
    return []


def _one_retired_connection(document):
    cursor = document["next_connection_raw"]
    allocated = sorted(group["id"] for group in document["connections"] if group["id"])
    return bool(allocated) and allocated == list(range(cursor-len(allocated)-1, cursor-1))


def _parallel_terminal_branch_row(document, terminal):
    groups = {group["id"]: group for group in document["connections"]}
    nodes = {node["id"]: node for node in document["elements"]}
    end = groups[terminal]
    if len(end["right_elements"]) != 1:
        return None
    coil = nodes[end["right_elements"][0]]
    if coil["left_connection"] != terminal - 1:
        return None
    return _parallel_branch_row(coil, nodes, groups)


def _parallel_branch_row(coil, nodes, groups):
    row = coil["row_raw"]
    left, right = coil["left_connection"], coil["right_connection"]
    top, bottom = nodes.get(row * 100), nodes.get((row + 2) * 100)
    rail = groups.get(0)
    if (coil["kind_raw"] != 6 or not left or not right or left == right or rail is None
            or top is None or bottom is None or top["kind_raw"] not in CONTACT_KINDS.values()
            or bottom["kind_raw"] not in CONTACT_KINDS.values()
            or not (top["network_marker_ordinal"] == bottom["network_marker_ordinal"]
                    == coil["network_marker_ordinal"])
            or top["id"] not in rail["left_elements"] or bottom["id"] not in rail["left_elements"]
            or rail["right_elements"] or rail["flag_raw"] != 0):
        return None
    join = groups.get(left)
    end = groups.get(right)
    if (join is not None and join["left_elements"] == [coil["id"]] and join["flag_raw"] == 0
            and end == dict(id=right, left_elements=[], right_elements=[coil["id"]], flag_raw=0)
            and _contacts_feed((top, bottom), join)
            and _matches_element_records((top, coil, bottom), (
                _element(top["kind_raw"], row, 0, 1, 2, top["text"], right=left),
                _element(6, row, 1, 1, 2, coil["text"], left, right, vertical=True),
                _element(bottom["kind_raw"], row + 2, 0, 1, 2, bottom["text"], right=left)))):
        return row + 2
    return None


def _parallel_networks(document):
    nodes = {node["id"]: node for node in document["elements"]}
    groups = {group["id"]: group for group in document["connections"]}
    for coil in nodes.values():
        if coil["kind_raw"] == 6 and coil["prefix_fields_raw"][8] == 1:
            row = _parallel_branch_row(coil, nodes, groups)
            if row is not None:
                yield coil["id"], row


def _three_parallel_networks(document):
    """Identify the observed three-contact topology and its lower drawing rows."""
    nodes = {node["id"]: node for node in document["elements"]}
    groups = {group["id"]: group for group in document["connections"]}
    rail = groups.get(0)
    if rail is None or rail["flag_raw"] or rail["right_elements"]:
        return
    for network in document["networks"]:
        row = network["row_raw"] + 1
        contacts = [nodes.get((row + offset) * 100) for offset in (0, 2, 4)]
        coil = nodes.get(row * 100 + 1)
        continuation = nodes.get((row + 2) * 100 + 1)
        if coil is None or coil["kind_raw"] != 6 or continuation is None:
            continue
        left, right = coil["left_connection"], coil["right_connection"]
        join = groups.get(left)
        if (not left or not right or left == right or join is None or join["flag_raw"]
                or join["left_elements"] != [coil["id"]]
                or not _contacts_feed(contacts, join)
                or groups.get(right) != dict(id=right, left_elements=[], right_elements=[coil["id"]], flag_raw=0)):
            continue
        members = [*contacts, coil, continuation]
        if (any(node["network_marker_ordinal"] != network["marker_ordinal"] for node in members)
                or network["non_comment_element_count"] != len(members)
                or any(node["id"] not in rail["left_elements"] for node in contacts)):
            continue
        records = _three_parallel_coil_records(row, [(node["kind_raw"], node["text"]) for node in contacts],
                                               coil["text"], left, right)
        if _matches_element_records((contacts[0], coil, contacts[1], continuation, contacts[2]), records):
            yield coil["id"], (row + 2, row + 4)


def _parallel_coil_ids(document):
    return {coil for coil, _ in _parallel_networks(document)} | {coil for coil, _ in _three_parallel_networks(document)}


def _parallel_common_rungs(document):
    """Recognize a two- or three-contact merge feeding one common contact and a coil."""
    nodes = {node["id"]: node for node in document["elements"]}
    groups = {group["id"]: group for group in document["connections"]}
    rail = groups.get(0)
    if not rail or rail["flag_raw"] or rail["right_elements"]:
        return
    for network in document["networks"]:
        count = network["non_comment_element_count"]
        if count not in (4, 6):
            continue
        row, number = network["row_raw"] + 1, network["marker_ordinal"]
        common, coil = (nodes.get(row * 100 + column) for column in (1, 2))
        if common is None or coil is None or common["kind_raw"] not in (0, 1) or coil["kind_raw"] != 6:
            continue
        join, serial, end = common["left_connection"], common["right_connection"], coil["right_connection"]
        if (not all((join, serial, end)) or len({join, serial, end}) != 3
                or join not in groups or groups[join]["left_elements"] != [common["id"]] or groups[join]["flag_raw"]
                or groups.get(serial) != dict(id=serial, left_elements=[coil["id"]],
                                               right_elements=[common["id"]], flag_raw=0)
                or groups.get(end) != dict(id=end, left_elements=[], right_elements=[coil["id"]], flag_raw=0)):
            continue
        contacts = [nodes.get((row + offset) * 100) for offset in ((0, 2) if count == 4 else (0, 2, 4))]
        if not _contacts_feed(contacts, groups[join]) or any(node["id"] not in rail["left_elements"] for node in contacts):
            continue
        members = [*contacts, common, coil]
        records = [_element(node["kind_raw"], node["row_raw"], 0, 1, 2, node["text"], right=join)
                   for node in contacts]
        if count == 6:
            continuation = nodes.get((row + 2) * 100 + 1)
            if continuation is None:
                continue
            members.append(continuation)
        records.extend((_element(common["kind_raw"], row, 1, 1, 2, common["text"], join, serial, vertical=True),
                        _element(6, row, 2, 1, 2, coil["text"], serial, end)))
        if count == 6:
            records.append(_element(8, row + 2, 1, 1, 2, ""))
        if (all(node["network_marker_ordinal"] == number for node in members)
                and len(common["text"]) <= 13 and SYMBOL.fullmatch(common["text"])
                and _matches_element_records(members, records)):
            yield common, coil, contacts


def _common_contact_retired_ids(document, *, start=None, row=None):
    cursor = document["next_connection_raw"]
    allocated = {group["id"] for group in document["connections"]} - {0}
    if not allocated or max(allocated) != cursor - 2:
        return []
    epoch = cursor - len(allocated) - 3
    if epoch <= 0 or min(allocated) != epoch or (start is not None and start != epoch):
        return []
    holes = sorted(set(range(epoch, cursor)) - allocated)
    if len(holes) != 3 or holes[1:] != [cursor - 4, cursor - 1]:
        return []
    if any((row is None or common["row_raw"] == row)
           and common["right_connection"] == cursor - 3 and coil["right_connection"] == cursor - 2
           for common, coil, _ in _parallel_common_rungs(document)):
        return holes
    return []


def _parallel_leg_networks(document):
    """Identify the two-cell branches of an observed ordinary coil rung."""
    nodes = {node["id"]: node for node in document["elements"]}
    groups = {group["id"]: group for group in document["connections"]}
    rail = groups.get(0)
    if not rail or rail["flag_raw"] or rail["right_elements"]:
        return
    for network in document["networks"]:
        count = network["non_comment_element_count"]
        if count not in (5, 8):
            continue
        row, number = network["row_raw"] + 1, network["marker_ordinal"]
        coil = nodes.get(row * 100 + 2)
        if coil is None or coil["kind_raw"] != 6 or coil["network_marker_ordinal"] != number:
            continue
        join, terminal = coil["left_connection"], coil["right_connection"]
        if (not join or not terminal or join == terminal or join not in groups
                or groups.get(terminal) != dict(id=terminal, left_elements=[], right_elements=[coil["id"]], flag_raw=0)
                or not _matches_element_records([coil], [_element(6, row, 2, 1, 2, coil["text"], join, terminal,
                                                                 vertical=True)])):
            continue
        branches = []
        for offset in ((0, 2) if count == 5 else (0, 2, 4)):
            first, second = (nodes.get((row + offset) * 100 + column) for column in (0, 1))
            if first is None or second is None:
                break
            link = first["right_connection"]
            pair = (first, second)
            if (not link or link in (join, terminal) or first["id"] not in rail["left_elements"]
                    or groups.get(link) != dict(id=link, left_elements=[second["id"]],
                                                right_elements=[first["id"]], flag_raw=0)
                    or any(node["network_marker_ordinal"] != number
                           or node["kind_raw"] not in (*CONTACT_KINDS.values(), 7)
                           or (node["text"] != "" if node["kind_raw"] == 7 else
                               len(node["text"]) > 13 or not SYMBOL.fullmatch(node["text"])) for node in pair)
                    or sum(node["kind_raw"] == 7 for node in pair) > 1
                    or not _matches_element_records(pair, (_element(first["kind_raw"], row + offset, 0, 1, 2,
                                                                    first["text"], right=link),
                                                           _element(second["kind_raw"], row + offset, 1, 1, 2,
                                                                    second["text"], link, join)))):
                break
            branches.append(pair)
        else:
            if (groups[join]["left_elements"] != [coil["id"]] or groups[join]["flag_raw"]
                    or sorted(groups[join]["right_elements"]) != [pair[1]["id"] for pair in branches]
                    or sum(all(node["kind_raw"] != 7 for node in pair) for pair in branches) > 1):
                continue
            if count == 8:
                continuation = nodes.get((row + 2) * 100 + 2)
                if (continuation is None or continuation["network_marker_ordinal"] != number
                        or not _matches_element_records([continuation], [_element(8, row + 2, 2, 1, 2, "")])):
                    continue
            yield coil, branches


def _parallel_auxiliary_rows(document, *, include_three=False):
    row_counts = defaultdict(int)
    for node in document["elements"]:
        row_counts[node["row_raw"]] += 1
    rows = {row for _, row in _parallel_networks(document) if row_counts[row] == 1}
    if include_three:
        rows.update(row for _, branches in _three_parallel_networks(document) for row in branches)
    rows.update(node["row_raw"] for _, _, contacts in _parallel_common_rungs(document) for node in contacts[1:])
    rows.update(pair[0]["row_raw"] for _, branches in _parallel_leg_networks(document) for pair in branches[1:])
    return rows


def _mixed_parallel_networks(document):
    for common, _, contacts in _parallel_common_rungs(document):
        yield common["network_marker_ordinal"], len(contacts)
    for coil, branches in _parallel_leg_networks(document):
        yield coil["network_marker_ordinal"], len(branches)


def mixed_parallel_members(document, number):
    branches = dict(_mixed_parallel_networks(document)).get(number)
    if branches is None:
        return None
    members = sorted((node for node in document["elements"]
                      if node["network_marker_ordinal"] == number and node["kind_raw"] != 11),
                     key=lambda node: node["id"])
    return branches, members


def _third_branch_shifted_cache(document, coil_rows, before, after):
    markers = {network["row_raw"] for network in document["networks"]}
    return before != after and any(
        before == {row - 2 if row >= cut else row for row in after}
        for cut in (row + 6 for row in coil_rows) if cut in markers
    )


def _contacts_feed(contacts, group):
    return (all(node is not None and node["kind_raw"] in CONTACT_KINDS.values()
                and node["layout_u16_raw"] == 1 and node["left_connection"] == 0
                and node["right_connection"] == group["id"] for node in contacts)
            and sorted(group["right_elements"]) == sorted(node["id"] for node in contacts))


def _empty_rung(document, number, *, columns=(0, 1), height=2):
    count = len(columns)
    row = _rung_position(document, number, count=count, height=height)
    groups, cursor = _rung_cursor(document, count)
    ids = tuple(row * 100 + col for col in columns)
    connections = [dict(groups[0], left_elements=groups[0]["left_elements"] + [ids[0]]), *groups[1:],
                   *(dict(id=cursor + i, left_elements=list(ids[i + 1:i + 2]),
                          right_elements=[node], flag_raw=0) for i, node in enumerate(ids))]
    return row, ids, connections


def _serial_rung_shape(document, request):
    contacts = request["contacts"] if "contacts" in request else [
        dict(operand=request["contact"], type="normally_open")]
    coil_type = request.get("coil_type", "ordinary")
    kinds = [CONTACT_KINDS[item["type"]] for item in contacts] + [COIL_SPECS[coil_type][0]]
    operands = [item["operand"] for item in contacts] + [request["coil"]]
    widths = [1] * len(operands)
    if document["program_name"] is not None:
        require(max(map(len, operands)) <= 30, "LD FB rung operands exceed the observed drawing width.")
        widths = [1 if len(operand) <= 13 else 2 for operand in operands]
    if coil_type != "ordinary":
        widths[-1] = 2
        operands[-1] = operand_text(coil_type + "_coil", operands[-1])
    columns = tuple(sum(widths[:i]) for i in range(len(widths)))
    return kinds, operands, widths, columns


def _coil_delta(document, request):
    kinds, operands, widths, columns = _serial_rung_shape(document, request)
    row, ids, groups = _empty_rung(document, request["network"], columns=columns)
    cursor = document["next_connection_raw"]
    records = tuple(_element(kind, row, col, width, 2, operand, 0 if i == 0 else cursor + i - 1, cursor + i)
                    for i, (kind, col, width, operand) in enumerate(zip(kinds, columns, widths, operands)))
    return row, ids, records, groups


def _timer_actual(instruction, pin, value):
    require(pin in TIMER_OPERANDS and type(value) is str and TIMER_OPERANDS[pin].fullmatch(value),
            f"Unsupported {instruction} operand for {pin}. PT accepts K or D, R and Q accept M, and ET accepts D.")


def _timer_request(value, fields, legacy, general):
    op = value.get("op") if type(value) is dict else None
    if op == legacy and set(value) == fields:
        return "TONR"
    require(op == general and set(value) == fields | {"instruction"},
            f"Invalid fields for {legacy} or {general}. The latter requires an explicit instruction.")
    instruction = value["instruction"]
    require(type(instruction) is str and instruction in TIMER_INSTRUCTIONS,
            "Expected a supported timer instruction: TPR, TONR, TOFR or TACR.")
    return instruction


def timer_insert_intent(value):
    instruction = _timer_request(value, {"op", "network", "contact", "pins"}, "insert_tonr_rung", "insert_timer_rung")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected one existing network ordinal.")
    require(type(value["contact"]) is str and TIMER_OPERANDS["R"].fullmatch(value["contact"]),
            f"{instruction} requires an M contact operand.")
    pins = value["pins"]
    require(type(pins) is dict and pins.keys() == TIMER_OPERANDS.keys(), "Supply PT, R, Q and ET explicitly.")
    for pin, _ in TIMER_PINS:
        _timer_actual(instruction, pin, pins[pin])
    return value


def timer_command(pins, instruction="TONR"):
    return instruction + " " + " ".join(pins[pin] for pin, _ in TIMER_PINS)


tonr_command = timer_command


def _timer_record(row, column, pins, left, right, instruction="TONR"):
    actuals = [pins[pin] for pin, _ in TIMER_PINS]
    descriptors = [f"{pin}|1|{direction}" for pin, direction in TIMER_PINS]
    return (_element(14, row, column, 4, 6, timer_command(pins, instruction), left, right)
            + _string("0.02") + _string("IN") + struct.pack("<3H", 2, 2, 9)
            + b"".join(map(_string, [instruction, *actuals, *descriptors])))


_tonr_record = _timer_record


def _timer_rung(document, request):
    row, ids, groups = _empty_rung(document, request["network"], height=6)
    records = _timer_rung_records(row, request, document["next_connection_raw"])
    return row, ids, records, groups


def _timer_rung_records(row, request, join):
    return (_element(0, row, 0, 1, 2, request["contact"], right=join),
            _timer_record(row, 1, request["pins"], join, join + 1, request.get("instruction", "TONR")))


def timer_readback(document, report, *, live=False):
    timer = report["timer"]
    instruction = timer.get("instruction", "TONR")
    node = next((node for node in document["elements"] if node["id"] == timer["id"]
                 and node["network_marker_ordinal"] == report["ordinal"]), None)
    require(node is not None, f"The planned {instruction} cell is missing from readback.")
    record = _timer_record(timer["row_raw"], timer["column_raw"], timer["pins"],
                           node["left_connection"], node["right_connection"], instruction)
    require(_matches_element_records([node], [record], verify_mapping=not live),
            f"The {instruction} position, instruction record or operands differ from the approved values.")
    result = dict(report, timer=dict(timer, block=node["block"]))
    if "contact" in report:
        source = report["contact"]
        contact = next((node for node in document["elements"] if node["id"] == source["id"]), None)
        require(contact is not None and contact["network_marker_ordinal"] == report["ordinal"]
                and contact["text"] == source["operand"] and contact["kind_raw"] == 0
                and contact["left_connection"] == 0 and contact["right_connection"] == node["left_connection"] != 0,
                f"The selected contact does not drive the {instruction} input.")
        result["connection"] = node["left_connection"]
    return result


tonr_readback = timer_readback


def verify_insert_timer(before, after, request):
    number = request["network"]
    geometry = execute_insert_geometry(before, number)
    if geometry[2]:
        model = _expanded_timer_model(before, request, geometry, allow_execute_relocation=True)
        return _verify_rung_insertion(before, after, model)
    row, ids, records, groups = _timer_rung(before, request)
    _verify_rung(before, after, number, ids, records, groups)
    return timer_readback(after, _timer_rung_report(before, request, row, ids))


verify_insert_tonr = verify_insert_timer


def _timer_entry(request, row, column, identity, pins):
    timer = dict(id=identity, row_raw=row, column_raw=column, pins=pins)
    if "instruction" in request:
        timer["instruction"] = request["instruction"]
    return timer


def _timer_rung_report(before, request, row, ids):
    number = request["network"]
    return dict(operation=request["op"], ordinal=number, row_raw=row, title=before["networks"][number - 1]["title"],
                contact=dict(id=ids[0], operand=request["contact"]),
                timer=_timer_entry(request, row, 1, ids[1], request["pins"]))


def insert_timer_rung(raw, request, *, fb=False, allow_execute_relocation=False):
    request = timer_insert_intent(request)
    if not fb:
        require(is_archive_62(raw), "Timer insertion requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    geometry = execute_insert_geometry(before, request["network"])
    if geometry[2]:
        model = _expanded_timer_model(before, request, geometry, allow_execute_relocation=allow_execute_relocation)
        nodes, identities, inserted, connections, networks, auxiliary, _ = model
        candidate = _write_relocated_rung(raw, before, nodes, identities, inserted, connections, networks, auxiliary)
    else:
        _, ids, records, groups = _timer_rung(before, request)
        candidate = _write_rung(raw, before, ids, records, groups)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Timer candidate exceeds the native archive size limit.")
    return candidate, verify_insert_timer(before, execute_insert_document(candidate, fb=fb), request)


insert_tonr_rung = insert_timer_rung


def timer_pin_intent(value):
    instruction = _timer_request(value, {"op", "network", "element_id", "pin", "expected", "value"},
                                 "set_tonr_pin", "set_timer_pin")
    _validate_anchor(value)
    pin = value["pin"]
    require(type(pin) is str and pin in TIMER_OPERANDS, "Expected a named timer pin.")
    for field in ("expected", "value"):
        _timer_actual(instruction, pin, value[field])
    require(value["expected"] != value["value"], "Timer pin change requires a different operand.")
    return value


def _timer_pin_before(document, request):
    node, anchor = _anchored_node(document, request)
    block = node.get("block", {})
    instruction = request.get("instruction", "TONR")
    require(node["kind_raw"] == 14 and block.get("name") == instruction,
            f"Expected one {instruction} block at {anchor}.")
    pins = {pin["name"]:pin["actual"] for pin in block["pins"]}
    require(pins.keys() == TIMER_OPERANDS.keys(), f"The selected {instruction} does not have the observed pin set.")
    for pin, actual in pins.items():
        _timer_actual(instruction, pin, actual)
    record = _timer_record(node["row_raw"], node["column_raw"], pins, node["left_connection"],
                           node["right_connection"], instruction)
    require(_matches_element_records([node], [record]), f"Unobserved {instruction} block layout or mapping at {anchor}.")
    require(pins[request["pin"]] == request["expected"], f"Original {instruction} pin operand differs at {anchor}.")
    index = next(i for i, (name, _) in enumerate(TIMER_PINS) if name == request["pin"])
    changed_pins = dict(pins, **{request["pin"]:request["value"]})
    return node, index, changed_pins


def verify_timer_pin(before, after, request):
    node, index, pins = _timer_pin_before(before, request)
    definitions = list(node["block"]["pins"])
    definitions[index] = dict(definitions[index], actual=request["value"])
    changed = dict(node, text=timer_command(pins, request.get("instruction", "TONR")),
                   block=dict(node["block"], pins=definitions))
    _verify_element_replacement(before, after, node, changed)
    return timer_readback(after, dict(operation=request["op"], ordinal=request["network"], pin=request["pin"],
                                    pin_index=index, previous=request["expected"], current=request["value"],
                                    pin_values_before=[pin["actual"] for pin in node["block"]["pins"]],
                                    timer=_timer_entry(request, node["row_raw"], node["column_raw"], node["id"], pins)))


verify_tonr_pin = verify_timer_pin


def set_timer_pin(raw, request, *, fb=False):
    request = timer_pin_intent(request)
    if not fb:
        require(is_archive_62(raw), "Timer pin edit requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    node, index, pins = _timer_pin_before(before, request)
    command = timer_command(pins, request.get("instruction", "TONR"))
    candidate = _replace_block_pin_storage(raw, node, index, command, request, instance=False)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Timer candidate exceeds the native archive size limit.")
    return candidate, verify_timer_pin(before, execute_insert_document(candidate, fb=fb), request)


set_tonr_pin = set_timer_pin


def _word_operand_names(instruction):
    require(type(instruction) is str and instruction in ladder.WORD_INSTRUCTION_LAYOUTS_62,
            "Expected a supported word instruction: " + ", ".join(ladder.WORD_INSTRUCTION_LAYOUTS_62) + ".")
    _, _, counts, _ = ladder.WORD_INSTRUCTION_LAYOUTS_62[instruction]
    return {(1, 1): ("source", "destination"), (1, 0): ("target",),
            (2, 1): ("left", "right", "destination")}[counts]


def _word_value(name, value):
    require(type(value) is str and (COMPARISON_OPERAND.fullmatch(value) if name in ("source", "left", "right")
                                    else TIMER_OPERANDS["ET"].fullmatch(value)),
            f"Unsupported word operand for {name}. Use a D register, or a K constant for an input.")


def word_rung_intent(value):
    fields = {"op", "network", "instruction", "contact", "operands"}
    require(type(value) is dict and fields <= value.keys() <= fields | {"contact_type", "comparison"}
            and value["op"] == "insert_word_rung",
            "Expected an instruction, network, contact and named operands for insert_word_rung.")
    names = _word_operand_names(value["instruction"])
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected one existing network ordinal.")
    require(type(value["contact"]) is str and TIMER_OPERANDS["R"].fullmatch(value["contact"]),
            "A word rung requires an M contact operand.")
    contact_type = value.get("contact_type", "normally_open")
    require(type(contact_type) is str and contact_type in CONTACT_KINDS, "Expected a known word-rung contact type.")
    if "comparison" in value:
        comparison = value["comparison"]
        require(type(comparison) is dict and comparison.keys() == {"instruction", "left", "right"}
                and type(comparison["instruction"]) is str and comparison["instruction"] in ladder.COMPARISON_CONTACTS,
                "Expected a comparison with an LD or LDD instruction and two operands.")
        _comparison_values((comparison["left"], comparison["right"]))
    operands = value["operands"]
    require(type(operands) is dict and operands.keys() == set(names),
            "Expected word operands named " + ", ".join(names) + ".")
    for name in names:
        _word_value(name, operands[name])
    return value


def word_operand_intent(value):
    fields = {"op", "network", "element_id", "instruction", "operand", "expected", "value"}
    require(type(value) is dict and set(value) == fields and value["op"] == "set_word_operand",
            "Expected an anchored word instruction, operand and exact old and new values.")
    _validate_anchor(value)
    name = value["operand"]
    require(name in _word_operand_names(value["instruction"]), "Unknown named operand for the word instruction.")
    for field in ("expected", "value"):
        _word_value(name, value[field])
    require(value["expected"] != value["value"], "Word operand change requires a different value.")
    return value


# Ordinary LD 6.2 library records have no project FB instance field.
MC_RUNG_PROFILE = "ld-62-insert-mc-rung-v1"
MC_LAYOUTS = {
    "MC_Power": (5, 10, "Enable", ("Axis",), ("Status", "Busy", "Error", "ErrorID")),
    "MC_ReadActualPosition": (6, 10, "Enable", ("Axis",), ("Valid", "Busy", "Position", "Error", "ErrorID")),
    "MC_MoveAbsolute": (5, 14, "Execute",
                        ("Axis", "Position", "Velocity", "Acceleration", "Deceleration", "CurveType", "Direction"),
                        ("Done", "Busy", "CommandAborted", "Error", "ErrorID")),
}


def mc_rung_intent(value):
    required = {"op", "network", "instruction", "contact", "pins"}
    require(type(value) is dict and required <= value.keys() <= required | {"contact_type"}
            and value["op"] == "insert_mc_rung" and type(value["instruction"]) is str
            and value["instruction"] in MC_LAYOUTS, "Expected insert_mc_rung with a supported MC instruction.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected one existing network ordinal.")
    contact_type = value.get("contact_type", "normally_open")
    require(type(contact_type) is str and contact_type in CONTACT_KINDS, "Unknown MC contact type.")
    _, _, _, inputs, outputs = MC_LAYOUTS[value["instruction"]]
    pins = value["pins"]
    require(type(pins) is dict and pins.keys() == set(inputs + outputs),
            "Expected explicit MC pins named " + ", ".join(inputs + outputs) + ".")
    identifier = r"[^\W\d]\w*(?:\.[^\W\d]\w*)*"
    for name, operand in [("contact", value["contact"]), *pins.items()]:
        require(type(operand) is str and len(operand) <= 127
                and (re.fullmatch(identifier, operand) or ((name in outputs or name == "Direction") and operand == "-")
                     or (name in inputs[1:] and re.fullmatch(r"[EK]-?[0-9]+(?:\.[0-9]+)?", operand))),
                "Invalid MC operand for " + name + ".")
    return value


def _mc_record(instruction, pins, row, column, left, right, *, vertical=False):
    width, height, label, inputs, outputs = MC_LAYOUTS[instruction]
    display = [instruction, *(pins[name] for name in inputs + outputs)]
    fields = display + [f"{name}|1|{direction}" for direction, group in enumerate((inputs, outputs)) for name in group]
    return (_element(14, row, column, width, height, " ".join(display), left, right, vertical=vertical)
            + _string("0.02") + _string(label) + struct.pack("<3H", len(inputs), len(outputs), len(fields))
            + b"".join(map(_string, fields)))


def _mc_rung_model(before, request):
    mc_rung_intent(request)
    name, number = request["instruction"], request["network"]
    row, cut, shift = execute_insert_geometry(before, number, height=MC_LAYOUTS[name][1])
    require(not shift or not any(pos[0] >= cut for pos in execute_locations(before).values()),
            "MC insertion would move an EXECUTE registration. Select a later empty network.")
    _, cursor = _rung_cursor(before, 2)
    contact = dict(id=row * 100, operand=request["contact"], type=request.get("contact_type", "normally_open"))
    inserted = {
        contact["id"]: _element(CONTACT_KINDS[contact["type"]], row, 0, 1, 2, contact["operand"], right=cursor),
        contact["id"] + 1: _mc_record(name, request["pins"], row, 1, cursor, cursor + 1),
    }
    report = dict(operation=request["op"], ordinal=number, title=before["networks"][number - 1]["title"],
                  row_raw=row, contact=contact, instruction=name, pins=request["pins"])
    return _relocated_serial_rung(before, cut, shift, cursor, inserted, report)


def verify_mc_rung(before, after, request):
    return _verify_rung_insertion(before, after, _mc_rung_model(before, request))


def insert_mc_rung(raw, request):
    before = _project_call_graph(raw, False)
    model = _mc_rung_model(before, request)
    candidate = _write_relocated_rung(raw, before, *model[:-1])
    require(len(candidate) <= MAX_NATIVE_SIZE, "MC candidate exceeds the native archive size limit.")
    return candidate, _verify_rung_insertion(before, _project_call_graph(candidate, False), model)


def word_command(word):
    instruction = word["instruction"]
    return " ".join([instruction, *(word["operands"][name] for name in _word_operand_names(instruction))])


def _word_record(word, left, right):
    instruction = word["instruction"]
    names = _word_operand_names(instruction)
    width, height, counts, descriptors = ladder.WORD_INSTRUCTION_LAYOUTS_62[instruction]
    fields = [instruction, *(word["operands"][name] for name in names), *descriptors]
    kind, _, _, extension, _ = ladder.word_instruction_tail_62(height)
    return (_element(14, word["row_raw"], word["column_raw"], width, height, word_command(word), left, right,
                     extension_flag=extension, instruction_kind=kind)
            + _string("0.02") + _string("En") + struct.pack("<3H", *counts, len(fields))
            + b"".join(map(_string, fields)))


def word_readback(document, report):
    word = report["word"]
    node = next((node for node in document["elements"] if node["id"] == word["id"]
                 and node["network_marker_ordinal"] == report["ordinal"]), None)
    require(node is not None, "The planned word instruction is missing from readback.")
    record = _word_record(word, node["left_connection"], node["right_connection"])
    require(_matches_element_records([node], [record]), "The word instruction differs from the approved record.")
    contact_output = node["left_connection"]
    result = dict(report)
    if "comparison" in report:
        result = comparison_readback(document, report)
        guard, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=report["comparison"]["id"]))
        require(guard["right_connection"] == node["left_connection"] != 0,
                "The comparison does not drive the approved word instruction.")
        contact_output = guard["left_connection"]
    result["word"] = dict(word, block=node["block"])
    if "contact" in report:
        source = report["contact"]
        contact = next((node for node in document["elements"] if node["id"] == source["id"]), None)
        require(contact is not None and contact["network_marker_ordinal"] == report["ordinal"]
                and contact["text"] == source["operand"]
                and contact["kind_raw"] == CONTACT_KINDS[source.get("type", "normally_open")]
                and contact["left_connection"] == 0 and contact["right_connection"] == contact_output != 0,
                "The selected contact does not drive the approved word rung.")
        result["connection"] = node["left_connection"]
    return result


def _word_rung_model(before, request, *, allow_execute_relocation=False):
    number = request["network"]
    _, height, _, _ = ladder.WORD_INSTRUCTION_LAYOUTS_62[request["instruction"]]
    guarded = "comparison" in request
    if guarded:
        height = max(height, 6)
        require(len(before["elements"]) < ladder.MAX_RECORDS - 2, "No record capacity for the comparison guard.")
    row, cut, shift = execute_insert_geometry(before, number, height=height)
    require(not shift or allow_execute_relocation
            or not any(position[0] >= cut for position in execute_locations(before).values()),
            "Word instruction insertion would move an EXECUTE block that requires paired HCP relocation.")
    _, cursor = _rung_cursor(before, 3 if guarded else 2)
    contact = dict(id=row * 100, operand=request["contact"])
    if "contact_type" in request:
        contact["type"] = request["contact_type"]
    column = 5 if guarded else 1
    word = dict(id=row * 100 + column, row_raw=row, column_raw=column, instruction=request["instruction"],
                operands=request["operands"])
    kind = CONTACT_KINDS[contact.get("type", "normally_open")]
    inserted = {contact["id"]: _element(kind, row, 0, 1, 2, contact["operand"], right=cursor)}
    report = dict(operation=request["op"], ordinal=number, row_raw=row, title=before["networks"][number - 1]["title"],
                  contact=contact, word=word)
    if guarded:
        comparison = dict(request["comparison"], id=row * 100 + 1, row_raw=row, column_raw=1)
        report["comparison"] = comparison
        inserted[comparison["id"]] = _comparison_record(comparison, cursor, cursor + 1)
        word["cursor_steps"] = 2
    incoming = cursor + int(guarded)
    inserted[word["id"]] = _word_record(word, incoming, incoming + 1)
    return _relocated_serial_rung(before, cut, shift, cursor, inserted, report)


def verify_word_rung(before, after, request):
    model = _word_rung_model(before, request, allow_execute_relocation=True)
    return _verify_rung_insertion(before, after, model)


def insert_word_rung(raw, request, *, fb=False, allow_execute_relocation=False):
    request = word_rung_intent(request)
    require(fb or is_archive_62(raw), "Word rung insertion requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    model = _word_rung_model(before, request, allow_execute_relocation=allow_execute_relocation)
    nodes, identities, inserted, connections, networks, auxiliary, _ = model
    candidate = _write_relocated_rung(raw, before, nodes, identities, inserted, connections, networks, auxiliary)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Word rung candidate exceeds the native archive size limit.")
    return candidate, _verify_rung_insertion(before, execute_insert_document(candidate, fb=fb), model)


def _word_edit_before(document, request):
    node, anchor = _anchored_node(document, request)
    instruction = request["instruction"]
    block = node.get("block", {})
    require(node["kind_raw"] == 14 and block.get("name") == instruction,
            f"Expected one {instruction} instruction at {anchor}.")
    names = _word_operand_names(instruction)
    pins = [pin["actual"] for pin in block["pins"]]
    operands = dict(zip(names, pins))
    original = dict(id=node["id"], row_raw=node["row_raw"], column_raw=node["column_raw"],
                    instruction=instruction, operands=operands)
    if node["column_raw"] == 5:
        preceding = sorted((candidate for candidate in document["elements"] if candidate["row_raw"] == node["row_raw"]
                            and candidate["column_raw"] < node["column_raw"]), key=lambda item: item["column_raw"])
        if (len(preceding) == 2 and [item["column_raw"] for item in preceding] == [0, 1]
                and preceding[0]["kind_raw"] in CONTACT_KINDS.values()
                and preceding[0]["right_connection"] == preceding[1]["left_connection"] != 0
                and (preceding[1].get("block") or {}).get("name") in ladder.COMPARISON_CONTACTS
                and preceding[1]["right_connection"] == node["left_connection"] != 0):
            original["cursor_steps"] = 2
    record = _word_record(original, node["left_connection"], node["right_connection"])
    require(_matches_element_records([node], [record]), f"Unobserved {instruction} layout at {anchor}.")
    name = request["operand"]
    require(operands[name] == request["expected"], f"Original {instruction} operand differs at {anchor}.")
    word = dict(original, operands={**operands, name: request["value"]})
    return node, names.index(name), word


def verify_word_operand(before, after, request):
    node, index, word = _word_edit_before(before, request)
    pins = list(node["block"]["pins"])
    pins[index] = dict(pins[index], actual=request["value"])
    changed = dict(node, text=word_command(word), block=dict(node["block"], pins=pins))
    _verify_element_replacement(before, after, node, changed)
    report = dict(operation=request["op"], ordinal=request["network"], operand=request["operand"],
                  pin_index=index, previous=request["expected"], current=request["value"],
                  pin_values_before=[pin["actual"] for pin in node["block"]["pins"]], word=word)
    return word_readback(after, report)


def set_word_operand(raw, request, *, fb=False):
    request = word_operand_intent(request)
    require(fb or is_archive_62(raw), "Word operand editing requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    node, index, word = _word_edit_before(before, request)
    candidate = _replace_block_pin_storage(raw, node, index, word_command(word), request, instance=False)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Word operand candidate exceeds the native archive size limit.")
    return candidate, verify_word_operand(before, execute_insert_document(candidate, fb=fb), request)


def _comparison_values(values):
    require(all(type(value) is str and COMPARISON_OPERAND.fullmatch(value) for value in values),
            "Comparison operands must be D word starts or signed decimal K constants.")


def comparison_intent(value):
    require(type(value) is dict and value.keys() == {"op", "network", "instruction", "left", "right", "coil"}
            and value["op"] == "insert_comparison_rung",
            "Expected network, instruction, left, right and coil for insert_comparison_rung.")
    require(type(value["network"]) is int and 1 <= value["network"] <= ladder.MAX_RECORDS,
            "Expected one existing network ordinal.")
    require(type(value["instruction"]) is str and value["instruction"] in ladder.COMPARISON_CONTACTS,
            "Expected a supported LD or LDD comparison instruction.")
    _comparison_values((value["left"], value["right"]))
    require(type(value["coil"]) is str and TIMER_OPERANDS["Q"].fullmatch(value["coil"]),
            "Comparison rung requires an ordinary M coil.")
    return value


def comparison_operand_intent(value):
    require(type(value) is dict and value.keys() == {"op", "network", "element_id", "operand", "expected", "value"}
            and value["op"] == "set_comparison_operand",
            "Expected network, element_id, operand, expected and value for set_comparison_operand.")
    _validate_anchor(value)
    require(value["operand"] in ("left", "right"), "Expected the left or right comparison operand.")
    _comparison_values((value["expected"], value["value"]))
    require(value["expected"] != value["value"], "Comparison operand change requires a different value.")
    return value


def series_comparison_intent(value):
    fields = {"op", "network", "element_id", "expected", "instruction", "left", "right"}
    require(type(value) is dict and value.keys() == fields and value["op"] == "insert_series_comparison",
            "Expected network, element_id, expected, instruction, left and right for insert_series_comparison.")
    _validate_anchor(value)
    require(type(value["expected"]) is str and value["expected"],
            "Expected the exact current display text of the right-hand element.")
    require(type(value["instruction"]) is str and value["instruction"] in ladder.COMPARISON_CONTACTS,
            "Expected a supported LD or LDD comparison instruction.")
    _comparison_values((value["left"], value["right"]))
    return value


def series_contact_insert_intent(value):
    fields = {"op", "network", "element_id", "expected", "type", "operand"}
    require(type(value) is dict and value.keys() == fields and value["op"] == "insert_series_contact",
            "Expected network, element_id, expected, type and operand for insert_series_contact.")
    _validate_anchor(value)
    require(type(value["expected"]) is str and value["expected"],
            "Expected the exact current display text of the right-hand element.")
    require(type(value["type"]) is str and value["type"] in CONTACT_KINDS, "Expected a known contact type.")
    operand = value["operand"]
    limit = 13 if value["type"] in ("rising_edge", "falling_edge") else 30
    require(type(operand) is str and len(operand) <= limit and SYMBOL.fullmatch(operand),
            "Expected one device, symbol or structure member within the supported contact width.")
    return value


def series_contact_delete_intent(value):
    require(type(value) is dict and value.keys() == {"op", "network", "element_id", "expected"}
            and value["op"] == "delete_series_contact",
            "Expected network, element_id and exact saved display text for delete_series_contact.")
    _validate_anchor(value)
    require(type(value["expected"]) is str and value["expected"], "Expected the current display text of the contact.")
    return value


def comparison_command(comparison):
    return " ".join(comparison[key] for key in ("instruction", "left", "right"))


def _comparison_record(comparison, left, right):
    row, column = comparison["row_raw"], comparison["column_raw"]
    return (_element(14, row, column, 4, 6, comparison_command(comparison), left, right,
                     extension_flag=1, instruction_kind=10)
            + _string("0.02") + _string("En") + struct.pack("<3H", 2, 0, 5)
            + b"".join(map(_string, [comparison["instruction"], comparison["left"], comparison["right"],
                                    *ladder.COMPARISON_DESCRIPTORS])))


def comparison_readback(document, report, *, live=False):
    comparison = report["comparison"]
    node, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=comparison["id"]))
    record = _comparison_record(comparison, node["left_connection"], node["right_connection"])
    require(_matches_element_records([node], [record], verify_mapping=not live),
            "The selected comparison contact differs from the approved native record.")
    result = dict(report, comparison=dict(comparison, block=node["block"]))
    if "coil" in report:
        coil = report["coil"]
        terminal, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=coil["id"]))
        expected = _element(6, node["row_raw"], 4, 1, 2, coil["operand"], node["right_connection"],
                            terminal["right_connection"])
        require(node["left_connection"] == 0 and node["right_connection"] != 0
                and _matches_element_records([terminal], [expected], verify_mapping=not live),
                "The selected comparison contact does not drive the approved M coil.")
        result["connection"] = node["right_connection"]
    if "series" in report:
        result["series"] = _series_insertion_connections(document, report, node)
    return result


def _series_insertion_connections(document, report, node):
    details = report["series"]
    nodes = {item["id"]: item for item in document["elements"]
             if item["network_marker_ordinal"] == report["ordinal"]}
    following = nodes.get(details["following_id"])
    require(following is not None and node["right_connection"] == following["left_connection"] != 0,
            "The inserted contact does not drive the planned downstream element.")
    if "parallel_branch_ids" in details:
        _verify_parallel_series_merge(document, details, node)
    elif details["previous_id"] is None:
        require(node["left_connection"] == 0, "The inserted first contact is not connected to the left rail.")
    else:
        previous = nodes.get(details["previous_id"])
        require(previous is not None and previous["right_connection"] == node["left_connection"] != 0,
                "The inserted contact does not receive the planned upstream connection.")
    return dict(details, left_connection=node["left_connection"], right_connection=node["right_connection"])


def _verify_parallel_series_merge(document, series, target):
    group = next((part for part in document["connections"] if part["id"] == target["left_connection"]), None)
    require(target["prefix_fields_raw"][8] == 1 and group is not None and group["id"] != 0
            and group["flag_raw"] == 0 and group["left_elements"] == [target["id"]]
            and sorted(group["right_elements"]) == series["parallel_branch_ids"],
            "The original parallel branches do not all feed the planned common connection.")


def series_contact_insert_readback(document, report, *, live=False):
    contact = report["contact"]
    node, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=contact["id"]))
    record = _element(CONTACT_KINDS[contact["type"]], report["row_raw"], contact["column_raw"],
                      contact["width"], 2, contact["operand"], node["left_connection"], node["right_connection"],
                      vertical="parallel_branch_ids" in report["series"])
    require(_matches_element_records([node], [record], verify_mapping=not live),
            "The inserted contact differs from the reviewed device record.")
    return dict(report, series=_series_insertion_connections(document, report, node))


def _comparison_operand_delta(document, request):
    node, anchor = _anchored_node(document, request)
    block = node.get("block")
    require(block and block["name"] in ladder.COMPARISON_CONTACTS,
            "Expected one comparison contact at " + anchor + ".")
    pins = [pin["actual"] for pin in block["pins"]]
    _comparison_values(pins)
    index = ("left", "right").index(request["operand"])
    require(pins[index] == request["expected"], "Original comparison operand differs at " + anchor + ".")
    comparison = dict(id=node["id"], row_raw=node["row_raw"], column_raw=node["column_raw"],
                      instruction=block["name"], left=pins[0], right=pins[1])
    record = _comparison_record(comparison, node["left_connection"], node["right_connection"])
    require(_matches_element_records([node], [record]), "Unobserved comparison contact layout at " + anchor + ".")
    comparison[request["operand"]] = request["value"]
    report = dict(operation=request["op"], ordinal=request["network"], comparison=comparison,
                  operand=request["operand"], pin_index=index, previous=request["expected"], current=request["value"],
                  pin_values_before=pins)
    return node, report


def verify_comparison_operand(before, after, request):
    node, report = _comparison_operand_delta(before, request)
    pins = list(node["block"]["pins"])
    index = report["pin_index"]
    pins[index] = dict(pins[index], actual=request["value"])
    changed = dict(node, text=comparison_command(report["comparison"]), block=dict(node["block"], pins=pins))
    _verify_element_replacement(before, after, node, changed)
    return comparison_readback(after, report)


def set_comparison_operand(raw, request, *, fb=False):
    request = comparison_operand_intent(request)
    require(fb or is_archive_62(raw), "Comparison operand edit requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    node, report = _comparison_operand_delta(before, request)
    candidate = _replace_block_pin_storage(raw, node, report["pin_index"], comparison_command(report["comparison"]),
                                           request, instance=False)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Comparison candidate exceeds the native archive size limit.")
    return candidate, verify_comparison_operand(before, execute_insert_document(candidate, fb=fb), request)


def _verify_rung(before, after, number, ids, records, groups, *, retired=0):
    networks = list(before["networks"])
    selected = networks[number - 1]
    networks[number - 1] = dict(selected, element_count=len(ids) + 1, non_comment_element_count=len(ids),
                                only_comment_records=False)
    inserted = sorted((node for node in after["elements"] if node["id"] in ids), key=lambda node: node["id"])
    remaining = {node["id"]: _element_content(node) for node in after["elements"] if node["id"] not in ids}
    require(_matches_element_records(inserted, records)
            and remaining == {node["id"]: _element_content(node) for node in before["elements"]}
            and after["networks"] == networks and after["connections"] == groups
            and all(after[key] == before[key] for key in ("program_name", "variables", "row_extent_raw"))
            and after.get("pre_mapping_rows_raw") == before.get("pre_mapping_rows_raw")
            and after["next_connection_raw"] == (
                before["next_connection_raw"] + len(groups) - len(before["connections"]) + retired),
            "Inserted LD rung or protected network failed full readback.")


def verify_coil_rung(before, after, request):
    number = request["network"]
    if "parallel_contacts" in request:
        row, ids, records, groups = _parallel_coil_delta(before, request)
        _verify_rung(before, after, number, ids, records, groups, retired=int(len(ids) == 3))
        return dict(operation="insert_coil_rung", ordinal=number, row_raw=row,
                    title=before["networks"][number - 1]["title"],
                    coil=dict(id=ids[1], operand=request["coil"], type="ordinary"),
                    parallel_contacts=[dict(item, id=identity)
                                       for item, identity in zip(request["parallel_contacts"], ids[::2])],
                    join_connection=before["next_connection_raw"])
    row, ids, records, groups = _coil_delta(before, request)
    _verify_rung(before, after, number, ids, records, groups)
    selected = before["networks"][number - 1]
    result = dict(operation="insert_coil_rung", ordinal=number, row_raw=row, title=selected["title"],
                  coil=dict(id=ids[-1], operand=request["coil"], type=request.get("coil_type", "ordinary")))
    connection = before["next_connection_raw"]
    if "contacts" in request:
        result["contacts"] = [dict(item, id=identity) for item, identity in zip(request["contacts"], ids)]
        result["connections"] = list(range(connection, connection + len(ids) - 1))
    else:
        result["contact"] = dict(id=ids[0], operand=request["contact"], type="normally_open")
        result["connection"] = connection
    return result


def coil_readback(document, report, *, live=False):
    parallel = "parallel_contacts" in report
    contacts = report.get("parallel_contacts") or report.get("contacts") or [report["contact"]]
    coil = report["coil"]
    ids = [item["id"] for item in contacts] + [coil["id"]]
    nodes = {node["id"]: node for node in document["elements"]
             if node["network_marker_ordinal"] == report["ordinal"] and node["id"] in ids}
    require(len(nodes) == len(ids), "Expected the verified contacts and coil at their network positions.")
    require(all(nodes[item["id"]]["kind_raw"] == CONTACT_KINDS[item["type"]]
                and nodes[item["id"]]["text"] == item["operand"] for item in contacts),
            "Verified contact kind or operand differs at the requested network position.")
    coil_kind = coil["type"] + "_coil"
    terminal = nodes[coil["id"]]
    require(terminal["kind_raw"] == OPERAND_KINDS[coil_kind]
            and terminal["text"] == operand_text(coil_kind, coil["operand"]),
            "Verified coil kind or operand differs at the requested network position.")
    if parallel and len(contacts) > 1:
        linked = terminal["left_connection"]
        groups = {group["id"]: group for group in document["connections"]}
        require(terminal["prefix_fields_raw"][8] == 1 and linked != 0 and linked in groups
                and groups[linked]["left_elements"] == [coil["id"]]
                and _contacts_feed(tuple(nodes[item["id"]] for item in contacts), groups[linked]),
                "The verified parallel contacts do not all drive the selected coil.")
        if len(contacts) == 3:
            if live:
                row = terminal["row_raw"] + 2
                continuation = next((node for node in document["elements"]
                                     if node["id"] == row * 100 + 1
                                     and node["network_marker_ordinal"] == report["ordinal"]), None)
                verified = continuation is not None and _matches_element_records(
                    [continuation], [_element(8, row, 1, 1, 2, "")], verify_mapping=False)
            else:
                verified = any(identity == terminal["id"] for identity, _ in _three_parallel_networks(document))
            require(verified,
                    "The three-contact network lacks the expected native vertical continuation.")
        return dict(report, join_connection=linked)
    linked = [nodes[identity]["right_connection"] for identity in ids[:-1]]
    require(all(linked) and linked == [nodes[identity]["left_connection"] for identity in ids[1:]],
            "Verified contacts do not drive the selected coil in series in the readback.")
    if parallel:
        require(terminal["prefix_fields_raw"][8] == 0 and nodes[ids[0]]["left_connection"] == 0,
                "The remaining contact and coil do not form the reviewed single serial rung.")
        return dict(report, join_connection=linked[0])
    return dict(report, connections=linked) if "contacts" in report else dict(report, connection=linked[0])


def _write_rung(raw, before, ids, records, connections, *, retired=0):
    start, graph, trailer, mapping = frames(raw, before)
    count = len(before["elements"])
    size = count + len(ids)
    cursor = before["next_connection_raw"] + len(connections) - len(before["connections"]) + retired
    end = mapping + 4 + 8 * count
    return b"".join((raw[:start], struct.pack("<H", size), raw[start + 2:graph], *records,
                         struct.pack("<I", len(connections)), *map(_group, connections), raw[trailer:trailer + 6],
                         struct.pack("<I", cursor), raw[trailer + 10:mapping],
                         struct.pack("<I", size), raw[mapping + 4:end],
                         *(struct.pack("<2I", identity, UNASSIGNED) for identity in ids), raw[end:]))


def _three_parallel_coil_records(row, contacts, operand, join, terminal):
    top, middle, bottom = (_element(kind, row + offset * 2, 0, 1, 2, actual, right=join)
                           for offset, (kind, actual) in enumerate(contacts))
    return (top, _element(6, row, 1, 1, 2, operand, join, terminal, vertical=True), middle,
            _element(8, row + 2, 1, 1, 2, ""), bottom)


def _parallel_coil_delta(document, request):
    if len(request["parallel_contacts"]) == 3:
        row = _rung_position(document, request["network"], count=5, height=6)
        groups, cursor = _rung_cursor(document, 2)
        first, middle, last = ((row + offset) * 100 for offset in (0, 2, 4))
        coil = first + 1
        rail = [first, middle, last]
        records = _three_parallel_coil_records(row, [(CONTACT_KINDS[item["type"]], item["operand"])
                                                    for item in request["parallel_contacts"]],
                                               request["coil"], cursor, cursor + 1)
        connections = [dict(groups[0], left_elements=groups[0]["left_elements"] + rail), *groups[1:],
                       dict(id=cursor, left_elements=[coil], right_elements=rail, flag_raw=0),
                       dict(id=cursor + 1, left_elements=[], right_elements=[coil], flag_raw=0)]
        return row, (first, coil, middle, middle + 1, last), records, connections
    row = _rung_position(document, request["network"], count=3, height=4)
    groups, cursor = _rung_cursor(document, 3)
    upper, coil, lower = row * 100, row * 100 + 1, (row + 2) * 100
    top, bottom = request["parallel_contacts"]
    records = (
        _element(CONTACT_KINDS[top["type"]], row, 0, 1, 2, top["operand"], right=cursor),
        _element(6, row, 1, 1, 2, request["coil"], cursor, cursor + 1, vertical=True),
        _element(CONTACT_KINDS[bottom["type"]], row + 2, 0, 1, 2, bottom["operand"], right=cursor),
    )
    connections = [dict(groups[0], left_elements=groups[0]["left_elements"] + [upper, lower]), *groups[1:],
                   dict(id=cursor, left_elements=[coil], right_elements=[upper, lower], flag_raw=0),
                   dict(id=cursor + 1, left_elements=[], right_elements=[coil], flag_raw=0)]
    return row, (upper, coil, lower), records, connections


def insert_coil_rung(raw, request, *, fb=False):
    if not fb:
        require(raw.startswith(PROGRAM_ARCHIVE_62_PREFIX) and raw.endswith(ARCHIVE_62_TRAILER),
                "Coil rung insertion requires the observed standalone LD 6.2 archive.")

    def inspect(data):
        if fb:
            return ladder.inspect_bytes(data, allow_archive_62=True, require_archive_62=True)
        return ladder.inspect_program_bytes(data, read_only_archive_62=True)

    before = inspect(raw)
    parallel = "parallel_contacts" in request
    _, ids, records, groups = (_parallel_coil_delta(before, request) if parallel else _coil_delta(before, request))
    candidate = _write_rung(raw, before, ids, records, groups, retired=int(parallel and len(ids) == 3))
    after = inspect(candidate)
    return candidate, verify_coil_rung(before, after, request)


def insert_mixed_parallel_rung(raw, before, source, source_number, number, bindings, *, fb):
    mixed = mixed_parallel_members(source, source_number)
    require(mixed is not None, "Expected a verified source network with a parallel merge and a serial contact.")
    branches, members = mixed
    row = _rung_position(before, number, count=len(members), height=branches * 2)
    offset = row - source["networks"][source_number - 1]["row_raw"] - 1
    identities = {node["id"]: node["id"] + offset * 100 for node in members}
    source_groups = [group for group in source["connections"] if group["id"]
                     and identities.keys() & set(group["left_elements"] + group["right_elements"])]
    groups, cursor = _rung_cursor(before, len(source_groups))
    links = {0: 0, **{group["id"]: cursor + index for index, group in enumerate(source_groups)}}
    records = []
    for node in members:
        text = bindings.get(node["text"], node["text"])
        require(not text or len(text) <= 13 and SYMBOL.fullmatch(text),
                "Mixed parallel network operands must fit the observed single-column layout.")
        records.append(_element(node["kind_raw"], node["row_raw"] + offset, node["column_raw"], 1, 2, text,
                                links[node["left_connection"]], links[node["right_connection"]],
                                vertical=node["prefix_fields_raw"][8] == 1))
    rail = [identities[identity] for identity in source["connections"][0]["left_elements"] if identity in identities]
    shifted = [dict(group, id=links[group["id"]]) for group in _relocated_groups(source_groups, identities)]
    connections = [dict(groups[0], left_elements=groups[0]["left_elements"] + rail), *groups[1:], *shifted]
    ids = tuple(identities.values())
    candidate = _write_rung(raw, before, ids, records, connections)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Copied mixed network exceeds the native archive size limit.")
    _verify_rung(before, execute_insert_document(candidate, fb=fb), number, ids, records, connections)
    return candidate


def verify_insert_call(before, after, request):
    number = request["network"]
    row, ids, groups = _empty_rung(before, number)
    records = _call_rung_records(row, request["execute"], request["subprogram"], before["next_connection_raw"])
    _verify_rung(before, after, number, ids, records, groups)
    call = next((item for item in ladder.subprogram_calls(after) if item["id"] == ids[1]), None)
    require(call is not None and call["network"] == number and call["target"] == request["subprogram"],
            "Inserted MAIN CALL does not match the selected network and target.")
    return dict(operation="insert_call", ordinal=number, row_raw=row - 1, call=call)


def insert_call(raw, request):
    request = insert_call_intent(request)
    require(ladder.is_archive_62(raw) and raw.endswith(ARCHIVE_62_TRAILER),
            "MAIN CALL insertion requires the observed standalone LD 6.2 archive.")
    before = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    row, ids, groups = _empty_rung(before, request["network"])
    records = _call_rung_records(row, request["execute"], request["subprogram"], before["next_connection_raw"])
    candidate = _write_rung(raw, before, ids, records, groups)
    after = ladder.inspect_program_bytes(candidate, read_only_archive_62=True)
    return candidate, verify_insert_call(before, after, request)


def _project_call_delta(before, request, interface):
    inputs = sum(direction == 0 for _, direction in interface)
    outputs = len(interface) - inputs
    dimensions = ladder.PROJECT_CALL_LAYOUTS_62.get((inputs, outputs))
    require(dimensions is not None, "Unsupported project FB call dimensions.")
    row, ids, groups = _empty_rung(before, request["network"], height=dimensions[1])
    connection = before["next_connection_raw"]
    records = _project_call_records(row, request, interface, dimensions, connection, connection + 1)
    return row, ids, records, groups


def _project_call_records(row, request, interface, dimensions, connection, terminal):
    width, height = dimensions
    inputs = sum(direction == 0 for _, direction in interface)
    outputs = len(interface) - inputs
    name, instance = request["block"], request["instance"]
    actuals = [request["pins"][pin] for pin, _ in interface]
    descriptors = [f"{pin}|1|{direction}" for pin, direction in interface]
    text = " ".join(["CALL_FB", name, instance, *actuals])
    call = (_element(15, row, 1, width, height, text, connection, terminal, extension_flag=1)
            + _string("0.01") + _string("???") + _string(instance)
            + struct.pack("<3H", inputs, outputs, 1 + 2 * len(interface))
            + b"".join(map(_string, [name, *actuals, *descriptors])))
    contact = _element(0, row, 0, 1, 2, request["execute"], right=connection)
    return contact, call


def project_call_network_intent(document, ordinal):
    """Recognize a standalone normally open contact and one fully bound project call."""
    network = document["networks"][ordinal - 1]
    members = [node for node in document["elements"] if node["network_marker_ordinal"] == ordinal]
    header = _network_header(network, members)
    rung = sorted((node for node in members if node is not header), key=lambda node: node["column_raw"])
    require(len(rung) == 2 and [node["kind_raw"] for node in rung] == [0, 15],
            "Project call copying requires one normally open contact and one configured FB call.")
    contact, call = rung
    row = header["row_raw"] + 1
    height = call["tail_fields_raw"][1]
    block = call["block"]
    pins = block["pins"]
    interface = [(pin["name"], pin["direction_code"]) for pin in pins]
    request = project_call_intent(dict(op="insert_project_call", network=ordinal, block=block["name"],
                                       instance=block["instance_name"], execute=contact["text"],
                                       pins={pin["name"]: pin["actual"] for pin in pins}))
    dimensions = ladder.PROJECT_CALL_LAYOUTS_62.get((block["input_count"], block["output_count"]))
    groups = {group["id"]: group for group in document["connections"]}
    middle, end = call["left_connection"], call["right_connection"]
    rail = groups.get(0)
    require(dimensions == (call["layout_u16_raw"], height) and len(request["pins"]) == len(pins)
            and rail is not None and contact["id"] in rail["left_elements"]
            and not rail["right_elements"] and rail["flag_raw"] == 0 and middle and end and middle != end
            and groups.get(middle) == dict(id=middle, left_elements=[call["id"]], right_elements=[contact["id"]], flag_raw=0)
            and groups.get(end) == dict(id=end, left_elements=[], right_elements=[call["id"]], flag_raw=0)
            and _matches_element_records(rung, _project_call_records(row, request, interface, dimensions, middle, end)),
            "The source project call native fields or connections are outside the observed layout.")
    limit = (document["networks"][ordinal]["row_raw"] if ordinal < len(document["networks"])
             else document["row_extent_raw"])
    require(row + height <= limit, "The source project call exceeds its network drawing space.")
    return request, interface, height


def _wide_call_model(before, request, interface):
    ordinal = request["network"]
    dimensions = ladder.PROJECT_CALL_LAYOUTS_62[(21, 8)]
    row, cut, shift = execute_insert_geometry(before, ordinal, height=dimensions[1])
    require(not shift or not any(position[0] >= cut for position in execute_locations(before).values()),
            "The large FB call would move an EXECUTE registration. Select a later empty network.")
    _, cursor = _rung_cursor(before, 2)
    contact, block = _project_call_records(row, request, interface, dimensions, cursor, cursor + 1)
    return _relocated_serial_rung(before, cut, shift, cursor, {row*100: contact, row*100+1: block},
                                  dict(operation="insert_project_call", ordinal=ordinal, row_raw=row,
                                       title=before["networks"][ordinal-1]["title"]))


def verify_project_call(before, after, request, interface):
    if len(interface) == 29:
        return _verify_rung_insertion(before, after, _wide_call_model(before, request, interface))
    number = request["network"]
    row, ids, records, groups = _project_call_delta(before, request, interface)
    _verify_rung(before, after, number, ids, records, groups)
    call = next(call for call in ladder.project_fb_calls(after) if call["id"] == ids[1])
    return dict(operation="insert_project_call", ordinal=number, row_raw=row,
                title=before["networks"][number - 1]["title"], call=call)


def _project_call_graph(raw, fb):
    if fb:
        return ladder.inspect_bytes(raw, allow_archive_62=True, require_archive_62=True)
    require(is_archive_62(raw) and raw.endswith(ARCHIVE_62_TRAILER),
            "Project FB call changes require an observed standalone LD 6.2 archive.")
    return ladder.inspect_program_bytes(raw, read_only_archive_62=True)


def insert_project_call(raw, request, interface, *, fb=False):
    if fb:
        require(tuple(direction for _, direction in interface) == (0, 1),
                "LD FB local call insertion requires the observed one-input, one-output layout.")
    before = _project_call_graph(raw, fb)
    if len(interface) == 29:
        model = _wide_call_model(before, request, interface)
        candidate = _write_relocated_rung(raw, before, *model[:-1])
        require(len(candidate) <= MAX_NATIVE_SIZE, "Large FB call exceeds the archive size limit.")
        return candidate, _verify_rung_insertion(before, _project_call_graph(candidate, False), model)
    _, ids, records, groups = _project_call_delta(before, request, interface)
    candidate = _write_rung(raw, before, ids, records, groups)
    after = _project_call_graph(candidate, fb)
    return candidate, verify_project_call(before, after, request, interface)


def _project_pin_change(document, request):
    node, anchor = _anchored_node(document, request)
    block = node.get("block", {})
    require(node["kind_raw"] == 15 and block.get("name") == request["block"]
            and block.get("instance_name") == request["instance"],
            "Existing project FB type or instance differs at " + anchor + ".")
    expected_layout = ladder.PROJECT_CALL_LAYOUTS_62.get((block["input_count"], block["output_count"]))
    require(expected_layout is not None and expected_layout == (node["layout_u16_raw"], node["tail_fields_raw"][1])
            and node["tail_fields_raw"][2:] == [UNASSIGNED, 1, 15] and node["mapping_value_raw"] == UNASSIGNED,
            "Unsupported project FB pin record at " + anchor + ".")
    old_pins = block["pins"]
    index = next((i for i, pin in enumerate(old_pins) if pin["name"] == request["pin"]), None)
    require(index is not None and old_pins[index]["actual"] == request["expected"],
            "Existing project FB pin name or operand differs at " + anchor + ".")
    require(old_pins[index]["direction_code"] == 0 or _project_destination(request["value"]),
            "Output pin requires a destination operand: " + request["pin"])
    new_pins = list(old_pins)
    new_pins[index] = dict(old_pins[index], actual=request["value"])
    text = " ".join(["CALL_FB", block["name"], block["instance_name"], *(pin["actual"] for pin in new_pins)])
    return node, index, dict(node, text=text, block=dict(block, pins=new_pins))


def project_pin_readback(before, after, request):
    node, index, changed = _project_pin_change(before, request)
    _verify_element_replacement(before, after, node, changed)
    call = next(call for call in ladder.project_fb_calls(after) if call["id"] == node["id"])
    return dict(operation="set_project_call_pin", ordinal=request["network"], call=call, pin_index=index,
                previous=request["expected"], current=request["value"],
                pin_values_before=[pin["actual"] for pin in node["block"]["pins"]])


def set_project_pin(raw, request, *, fb=False):
    request = project_pin_intent(request)
    before = _project_call_graph(raw, fb)
    node, index, changed = _project_pin_change(before, request)
    candidate = _replace_block_pin_storage(raw,node,index,changed["text"],request,instance=True)
    after = _project_call_graph(candidate, fb)
    return candidate, project_pin_readback(before, after, request)


def _replace_block_pin_storage(raw, node, index, new_text, request, *, instance):
    start = node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2
    reader = ladder.Reader(raw, start, node["record_end"])
    reader.string()
    display_end = reader.pos
    reader.take(20)
    reader.string()  # Version.
    reader.string()  # Enable label.
    if instance:
        reader.string()
    reader.take(6)
    reader.string()  # Block type.
    for _ in range(index):
        reader.string()
    actual_start = reader.pos
    reader.string()
    require(raw[start:display_end] == _string(node["text"])
            and raw[actual_start:reader.pos] == _string(request["expected"]),
            "Block operand strings do not use the observed native encoding.")
    return (raw[:start] + _string(new_text) + raw[display_end:actual_start]
            + _string(request["value"]) + raw[reader.pos:])


def project_input_intent(value):
    fields = {"op", "network", "element_id", "block", "instance", "pin", "value"}
    require(type(value) is dict and set(value) == fields and value["op"] == "add_project_call_input",
            "Expected an exact project FB call, a new input pin and its operand.")
    _validate_anchor(value)
    for field in ("block", "instance", "pin"):
        name = value[field]
        require(type(name) is str and len(name) <= 22 and name.isascii() and name.isidentifier(),
                "Unsupported project FB " + field + " identifier.")
    require(_project_actual(value["value"]), "Expected an explicit simple input operand.")
    return value


def _project_input_change(document, request):
    node, anchor = _anchored_node(document, request)
    block = node.get("block", {})
    require(node["kind_raw"] == 15 and block.get("name") == request["block"]
            and block.get("instance_name") == request["instance"],
            "Existing project FB type or instance differs at " + anchor + ".")
    call, interface, _ = project_call_network_intent(document, request["network"])
    require([direction for _, direction in interface] == [0, 1],
            "Adding an input requires the observed one-input, one-output project call.")
    pin, value = request["pin"], request["value"]
    require(pin.casefold() not in {name.casefold() for name, _ in interface}, "The new input already exists.")
    dimensions = ladder.PROJECT_CALL_LAYOUTS_62[(2, 1)]
    row = node["row_raw"]
    limit = (document["networks"][request["network"]]["row_raw"] if request["network"] < len(document["networks"])
             else document["row_extent_raw"])
    require(row + dimensions[1] <= limit, "The additional input does not fit before the next network.")
    _, record = _project_call_records(row, dict(call, pins={**call["pins"], pin: value}),
                                      [interface[0], (pin, 0), interface[1]], dimensions,
                                      node["left_connection"], node["right_connection"])
    pins = [block["pins"][0], dict(name=pin, actual=value, direction_code=0, descriptor_raw=pin + "|1|0"),
            block["pins"][1]]
    changed = dict(node, text=" ".join(["CALL_FB", block["name"], block["instance_name"],
                                        *(item["actual"] for item in pins)]),
                   tail_fields_raw=[15, dimensions[1], *node["tail_fields_raw"][2:]],
                   block=dict(block, input_count=2, pins=pins))
    return node, changed, record


def project_input_readback(before, after, request):
    node, changed, _ = _project_input_change(before, request)
    _verify_element_replacement(before, after, node, changed)
    call = next(call for call in ladder.project_fb_calls(after) if call["id"] == node["id"])
    return dict(operation=request["op"], ordinal=request["network"], call=call,
                previous_pins=node["block"]["pins"], added_input=request["pin"])


def add_project_input(raw, request):
    request = project_input_intent(request)
    before = _project_call_graph(raw, False)
    node, _, new_record = _project_input_change(before, request)
    start, end = node["record_offset"], node["record_end"]
    require(raw[start:start + ladder.ELEMENT_FIELDS.size] == new_record[:ladder.ELEMENT_FIELDS.size],
            "The additional input would alter protected project FB record fields.")
    result = raw[:start] + new_record + raw[end:]
    return result, project_input_readback(before, _project_call_graph(result, False), request)


def rename_project_call_pins(raw, renames, *, element_id=None):
    """Synchronize pin descriptors on identified standalone 6.2 CALL_FB records."""
    names = re.finditer(rb"CALL_FB ([^\x00\s]+) ", raw, re.IGNORECASE)
    if not any(match[1].decode("utf-8", errors="replace").casefold() in renames for match in names):
        return raw
    require(is_archive_62(raw) and raw.endswith(ARCHIVE_62_TRAILER),
            "Project FB pin rename requires an observed standalone LD 6.2 archive.")
    before = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    spans, items = [], []
    for node in before["elements"]:
        if element_id is not None and node["id"] != element_id:
            items.append(node)
            continue
        block = node.get("block") if node["kind_raw"] == 15 else None
        mapping = renames.get(block["name"].casefold()) if block else None
        if not mapping:
            items.append(node)
            continue
        layout = ladder.PROJECT_CALL_LAYOUTS_62.get((block["input_count"], block["output_count"]))
        if (layout != (node["layout_u16_raw"], node["tail_fields_raw"][1])
                or node["tail_fields_raw"][2:] != [UNASSIGNED, 1, 15]
                or node["mapping_value_raw"] != UNASSIGNED):
            raise FormatRejection("Unsupported project FB caller pin descriptor layout.",
                                  code="ld_project_pin_rename_unobserved",
                                  context=dict(network=node["network_marker_ordinal"], element_id=node["id"],
                                               block=block["name"]))
        reader = ladder.Reader(raw, node["record_offset"] + ladder.ELEMENT_FIELDS.size + 2, node["record_end"])
        reader.string()  # Display text consists of fixed type/instance and actual values.
        reader.take(20)
        for _ in range(3):
            reader.string()
        reader.take(6)
        for _ in range(1 + len(block["pins"])):
            reader.string()
        pins = []
        for pin in block["pins"]:
            start = reader.pos
            descriptor = reader.string()
            require(descriptor == pin["descriptor_raw"], "Project FB pin descriptor baseline differs.")
            name = mapping.get(pin["name"].casefold(), pin["name"])
            if name != pin["name"]:
                require(raw[start:reader.pos] == _string(descriptor), "Project FB pin uses an unknown string encoding.")
                replacement = name + descriptor[len(pin["name"]):]
                spans.append((start, reader.pos, _string(replacement)))
                pin = dict(pin, name=name, descriptor_raw=replacement)
            pins.append(pin)
        require(len({pin["name"].casefold() for pin in pins}) == len(pins),
                "Renamed project FB call has duplicate pin names.")
        items.append(dict(node, block=dict(block, pins=pins)))
    if not spans:
        return raw
    candidate = _replace_strings(raw, spans)
    after = ladder.inspect_program_bytes(candidate, read_only_archive_62=True)
    require(_diagram_fields(after) == _diagram_fields(dict(before, elements=items)),
            "Project FB pin rename failed complete diagram readback.")
    return candidate


def project_pin_names_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "element_id", "block", "instance", "names"}
            and value["op"] == "rename_project_call_pins", "Expected rename_project_call_pins and an exact LD caller.")
    _validate_anchor(value)
    for field in ("block", "instance"):
        require(type(value[field]) is str and value[field].isidentifier(), "Invalid project FB " + field + ".")
    names = value["names"]
    require(type(names) is dict and 1 <= len(names) <= 32
            and all(type(old) is str and type(new) is str and old != new and old.isidentifier() and new.isidentifier()
                    and len(new.encode("utf-8")) <= 63 for old, new in names.items())
            and len({old.casefold() for old in names}) == len(names), "Expected explicit old and new pin labels.")
    return value


def _pin_names_before(before, request):
    node, anchor = _anchored_node(before, request)
    block = node.get("block", {})
    require(node["kind_raw"] == 15 and block.get("name") == request["block"]
            and block.get("instance_name") == request["instance"], "Project FB type or instance differs at " + anchor + ".")
    require(request["names"].keys() <= {p["name"] for p in block["pins"]}, "Existing pin labels differ at " + anchor + ".")
    return node


def project_pin_names_readback(before, after, request):
    old = _pin_names_before(before, request)
    pins = []
    for pin in old["block"]["pins"]:
        name = request["names"].get(pin["name"], pin["name"])
        pins.append(dict(pin, name=name, descriptor_raw=name + pin["descriptor_raw"][len(pin["name"]):]))
    changed = dict(old, block=dict(old["block"], pins=pins))
    _verify_element_replacement(before, after, old, changed)
    call = next(call for call in ladder.project_fb_calls(after) if call["id"] == old["id"])
    return dict(operation="rename_project_call_pins", ordinal=request["network"], call=call, names=request["names"])


def set_project_pin_names(raw, request):
    request = project_pin_names_intent(request)
    before = ladder.inspect_program_bytes(raw, read_only_archive_62=True)
    old = _pin_names_before(before, request)
    mapping = {old.casefold(): new for old, new in request["names"].items()}
    candidate = rename_project_call_pins(raw, {request["block"].casefold(): mapping}, element_id=old["id"])
    after = ladder.inspect_program_bytes(candidate, read_only_archive_62=True)
    return candidate, project_pin_names_readback(before, after, request)


def project_call_result(document, report):
    call = next((call for call in ladder.project_fb_calls(document) if call["id"] == report["call"]["id"]), None)
    require(call is not None and call["pins"] == report["call"]["pins"], "Project FB pin readback differs.")
    return dict(report, call=call)


def _rung_clipboard(raw, nodes, row, bottom, right):
    from tools.diagnostics.ladder_clipboard import decode

    payload = struct.pack("<4IH", row, bottom, 0, right, len(nodes)) + b"".join(
        raw[node["record_offset"] + 4:node["record_end"]] for node in nodes)
    copied = decode(payload, standalone_62=True)
    require(copied["serialized_prefix_bytes"] == len(payload)
            and [node["id"] for node in copied["elements"]] == [node["id"] for node in nodes],
            "Prepared native clipboard records failed exact readback.")
    return payload


def project_call_clipboard(raw, document, report):
    """Copy exactly the reviewed rung's counted records, without its header."""
    row = report["row_raw"]
    nodes = sorted((node for node in document["elements"]
                    if node["network_marker_ordinal"] == report["ordinal"] and node["kind_raw"] != 11),
                   key=lambda node: node["column_raw"])
    require([(node["kind_raw"], node["column_raw"], node["row_raw"]) for node in nodes]
            == [(0, 0, row), (15, 1, row)] and nodes[1]["id"] == report["call"]["id"],
            "Expected exactly the planned contact and project FB call.")
    block = nodes[1]
    # The normal single-element copy includes the last occupied row and column.
    # The adjacent one-column contact shares the origin row of the taller block.
    bottom = row + block["tail_fields_raw"][1] - 1
    right = block["column_raw"] + block["layout_u16_raw"] - 1
    return _rung_clipboard(raw, nodes, row, bottom, right)


def parallel_coil_clipboard(raw, document, report):
    row = report["row_raw"]
    contacts = report["parallel_contacts"]
    positions = [(row + 2 * index, 0) for index in range(len(contacts))] + [(row, 1)]
    if len(contacts) == 3:
        positions.append((row + 2, 1))
    nodes = sorted((node for node in document["elements"]
                    if node["network_marker_ordinal"] == report["ordinal"] and node["kind_raw"] != 11),
                   key=lambda node: (node["row_raw"], node["column_raw"]))
    require(len(contacts) in (2, 3)
            and [(node["row_raw"], node["column_raw"]) for node in nodes] == sorted(positions),
            "Expected only the reviewed parallel contacts, coil and continuation for clipboard insertion.")
    coil_readback(document, report)
    return _rung_clipboard(raw, nodes, row, row + 2 * len(contacts) - 1, 1)


def mixed_parallel_clipboard(raw, document, number):
    mixed = mixed_parallel_members(document, number)
    require(mixed is not None, "Expected the planned mixed parallel network.")
    branches, nodes = mixed
    row = document["networks"][number - 1]["row_raw"] + 1
    return _rung_clipboard(raw, nodes, row, row + 2 * branches - 1, 2)


def execute_locations(graph):
    nodes = [node for node in graph["elements"] if "embedded_st" in node]
    locations = {node["embedded_st"]["reference"]: (node["row_raw"], node["column_raw"]) for node in nodes}
    require(len(locations) == len(nodes) and len(set(locations.values())) == len(nodes),
            "Duplicate EXECUTE reference or drawing position.")
    return locations


def _relocate_rung_suffix(before, cut, shift):
    nodes, identities = {}, {}
    vertical_coils = _parallel_coil_ids(before) if shift else set()
    for node in before["elements"]:
        old_id = node["id"]
        new_id = old_id
        if shift and node["row_raw"] >= cut:
            row, col = node["row_raw"], node["column_raw"]
            prefix = list(node["prefix_fields_raw"])
            tail = node["tail_fields_raw"]
            require(col < 100 and old_id == row * 100 + col
                    and prefix[2] == 0 and prefix[7:10] == [0, int(old_id in vertical_coils), 0]
                    and (node["kind_raw"] != 15 or (prefix[5:7] == [0, old_id] and tail[2:4] == [UNASSIGNED, 1]))
                    and node["mapping_value_raw"] == UNASSIGNED,
                    "Cannot move unqualified LD element {} at row {}.".format(old_id, row))
            row += shift
            require(row < before["row_extent_raw"], "Moved LD element exceeds the native row extent.")
            if node["kind_raw"] in (5, 10, 14, 15, 17):
                require(row + tail[1] <= before["row_extent_raw"],
                        "Moved LD block exceeds the native row extent.")
            new_id = row * 100 + col
            prefix[0], prefix[4], prefix[6] = new_id, row, new_id
            node = dict(node, id=new_id, row_raw=row, prefix_fields_raw=prefix)
        require(new_id not in nodes, "Relocated LD element IDs collide.")
        identities[old_id] = new_id
        nodes[new_id] = node
    return nodes, identities


def _write_relocated_rung(raw, before, nodes, identities, inserted, connections, networks, auxiliary, *,
                          next_connection=None):
    start, _, trailer, mapping = frames(raw, before)
    count = len(before["elements"])
    records = []
    for node in before["elements"]:
        if node["id"] not in identities:
            continue
        chunk = raw[node["record_offset"]:node["record_end"]]
        moved = nodes[identities[node["id"]]]
        if moved is not node:
            chunk = ladder.ELEMENT_FIELDS.pack(*moved["prefix_fields_raw"]) + chunk[ladder.ELEMENT_FIELDS.size:]
        records.append(chunk)
    mappings_end = mapping + 4 + 8 * count
    mappings = [struct.pack("<2I", identities[identity], value)
                for identity, value in struct.iter_unpack("<2I", raw[mapping + 4:mappings_end])
                if identity in identities]
    mappings.extend(struct.pack("<2I", identity, UNASSIGNED) for identity in inserted)
    count = len(mappings)
    if next_connection is None:
        next_connection = before["next_connection_raw"] + len(inserted)
    rows = [network["row_raw"] for network in networks]
    return b"".join((raw[:start], struct.pack("<H", count), *records, *inserted.values(),
                     struct.pack("<I", len(connections)), *map(_group, connections), raw[trailer:trailer + 6],
                     struct.pack("<2I", next_connection, len(rows)), struct.pack("<" + "H" * len(rows), *rows),
                     struct.pack("<I", len(auxiliary)), struct.pack("<" + "H" * len(auxiliary), *auxiliary),
                     struct.pack("<I", count), *mappings, raw[mappings_end:]))


def _relocated_groups(groups, identities):
    return [dict(group, left_elements=[identities[n] for n in group["left_elements"]],
                 right_elements=[identities[n] for n in group["right_elements"]]) for group in groups]


def _compiler_parallel_leg_layout(raw, before, after):
    """Replay observed F7 wire order and width normalization before byte comparison."""
    nodes = {node["id"]: node for node in before["elements"]}
    identities = {identity: identity for identity in nodes}
    links = dict(identities)
    destinations = {node["id"]: node for node in after["elements"]}
    removed_connections = set()
    proof = []

    def move(node, identity, column, left, right):
        prefix = list(node["prefix_fields_raw"])
        prefix[0], prefix[3], prefix[6] = identity, column, identity
        prefix[10:12] = [left, right]
        identities[node["id"]] = identity
        nodes[identity] = dict(node, id=identity, column_raw=column, left_connection=left, right_connection=right,
                               prefix_fields_raw=prefix)

    for coil, branches in _parallel_leg_networks(before):
        number = coil["network_marker_ordinal"]
        if number > len(after["networks"]) or after["networks"][number - 1]["row_raw"] != coil["row_raw"] - 1:
            continue
        coil_after = destinations.get(coil["id"] - 1)
        if (coil_after is not None and coil_after["kind_raw"] == 6 and coil_after["text"] == coil["text"]
                and all(any(node["kind_raw"] == 7 for node in pair) for pair in branches)):
            parallel = parallel_network_intent(after, number, allow_three=True)
            if parallel is None or len(parallel["parallel_contacts"]) != len(branches):
                continue
            for first, second in branches:
                contact, = [node for node in (first, second) if node["kind_raw"] != 7]
                wire = second if contact is first else first
                identities.pop(wire["id"])
                nodes.pop(second["id"])
                links[second["id"]] = first["id"]
                removed_connections.add(first["right_connection"])
                move(contact, first["id"], 0, 0, second["right_connection"])
            move(coil, coil_after["id"], 1, coil["left_connection"], coil["right_connection"])
            nodes.pop(coil["id"])
            links[coil["id"]] = coil_after["id"]
            if len(branches) == 3:
                continuation = nodes.pop(coil["id"] + 200)
                move(continuation, continuation["id"] - 1, 1, 0, 0)
            proof.append(dict(network=number, collapsed_horizontal_wires=len(branches)))
            continue
        moved = []
        for first, second in branches:
            target = destinations.get(first["id"])
            if (first["kind_raw"] == 7 and second["kind_raw"] != 7 and target is not None
                    and target["kind_raw"] == second["kind_raw"] and target["text"] == second["text"]):
                move(second, first["id"], 0, 0, first["right_connection"])
                move(first, second["id"], 1, first["right_connection"], second["right_connection"])
                moved.append(first["row_raw"])
        if moved:
            proof.append(dict(network=number, moved_horizontal_wires=moved))
    if not proof:
        return None
    groups = _relocated_groups([group for group in before["connections"] if group["id"] not in removed_connections], links)
    cursor = max(group["id"] for group in groups) + 1 if removed_connections else before["next_connection_raw"]
    normalized = _write_relocated_rung(raw, before, nodes, identities, {}, groups, before["networks"],
                                      before.get("pre_mapping_rows_raw", []), next_connection=cursor)
    return normalized, proof


def _compiler_network_compaction(raw, old, new, *, allow_execute_relocation=False):
    """Prove an observed shrink of one short serial or two-branch network."""
    prior = [n["row_raw"] for n in old["networks"]]
    current = [n["row_raw"] for n in new["networks"]]
    if len(prior) != len(current):
        return None
    index = next((i for i, (a, b) in enumerate(zip(prior, current)) if a != b), None)
    if index is None or index == 0:
        return None
    old_span, new_span = prior[index] - prior[index - 1], current[index] - current[index - 1]
    shift = new_span - old_span
    if (old_span, new_span) not in ((7, 3), (7, 5), (5, 3)) or current[index:] != [row + shift for row in prior[index:]]:
        return None
    try:
        if new_span == 3:
            _, _, chain, _ = _verified_serial_row(old, index)
            if any(node["tail_fields_raw"][1] != 2 for node in chain) or (old_span == 5 and len(chain) != 2):
                return None
        elif parallel_network_intent(old, index) is None:
            return None
        nodes, identities = _relocate_rung_suffix(old, prior[index], shift)
    except BridgeError:
        return None
    cut = prior[index]
    if not allow_execute_relocation and any(position[0] >= cut for position in execute_locations(old).values()):
        return None
    groups = _relocated_groups(old["connections"], identities)
    networks = [dict(net, row_raw=row) for net, row in zip(old["networks"], current)]
    normalized = _write_relocated_rung(raw, old, nodes, identities, {}, groups, networks,
                                       old.get("pre_mapping_rows_raw", []))
    return normalized, dict(network=index, row_span_before=old_span, row_span_after=new_span,
                            moved_elements=sum(old_id != new_id for old_id, new_id in identities.items()))


def _relocated_rung_networks(networks, number, cut, shift, count=2):
    moved = [dict(net, row_raw=net["row_raw"] + (shift if net["row_raw"] >= cut else 0)) for net in networks]
    moved[number - 1].update(element_count=count + 1, non_comment_element_count=count, only_comment_records=False)
    return moved


def execute_insert_geometry(before, number, *, height=6):
    networks = before["networks"]
    require(number <= len(networks), "Selected LD network does not exist.")
    header = _header_only(before, number)
    row = header["row_raw"] + 1
    extent = before["row_extent_raw"]
    cut = networks[number]["row_raw"] if number < len(networks) else extent
    shift = max(0, row + height - cut)
    require(row + height <= extent and len(before["elements"]) <= ladder.MAX_RECORDS - 2
            and not any(node["row_raw"] < row and node["kind_raw"] in (5, 10, 14, 15, 17)
                        and node["row_raw"] + node["tail_fields_raw"][1] > row for node in before["elements"]),
            "The selected LD network has insufficient room or intersects an earlier block.")
    require(networks[-1]["row_raw"] + shift < extent, "Shifted LD networks exceed the native row extent.")
    return row, cut, shift


def execute_insert_document(raw, *, fb):
    if fb:
        return ladder.inspect_bytes(raw, allow_archive_62=True, require_archive_62=True)
    return ladder.inspect_program_bytes(raw, read_only_archive_62=True)


def _comparison_rung_model(before, request, *, allow_execute_relocation=False):
    number = request["network"]
    row, cut, shift = execute_insert_geometry(before, number)
    require(not shift or allow_execute_relocation
            or not any(position[0] >= cut for position in execute_locations(before).values()),
            "The comparison would move an EXECUTE block that requires paired HCP relocation.")
    _, cursor = _rung_cursor(before, 2)
    comparison = dict(id=row * 100, row_raw=row, column_raw=0, instruction=request["instruction"],
                      left=request["left"], right=request["right"])
    coil_id = row * 100 + 4
    inserted = {comparison["id"]: _comparison_record(comparison, 0, cursor),
                coil_id: _element(6, row, 4, 1, 2, request["coil"], cursor, cursor + 1)}
    report = dict(operation=request["op"], ordinal=number, row_raw=row, title=before["networks"][number - 1]["title"],
                  comparison=comparison, coil=dict(id=coil_id, operand=request["coil"]))
    return _relocated_serial_rung(before, cut, shift, cursor, inserted, report)


def _expanded_timer_model(before, request, geometry, *, allow_execute_relocation):
    row, cut, shift = geometry
    require(allow_execute_relocation or not any(position[0] >= cut for position in execute_locations(before).values()),
            "Timer insertion would move an EXECUTE block that requires paired HCP relocation.")
    _, cursor = _rung_cursor(before, 2)
    ids = (row * 100, row * 100 + 1)
    inserted = dict(zip(ids, _timer_rung_records(row, request, cursor)))
    return _relocated_serial_rung(before, cut, shift, cursor, inserted, _timer_rung_report(before, request, row, ids))


def _relocated_serial_rung(before, cut, shift, cursor, inserted, report):
    nodes, identities = _relocate_rung_suffix(before, cut, shift)
    require(not inserted.keys() & nodes.keys(), "Inserted rung IDs already exist.")
    chain = list(inserted)
    connections = _relocated_groups(before["connections"], identities)
    connections[0]["left_elements"].append(chain[0])
    for offset, item in enumerate(chain):
        connections.append(dict(id=cursor + offset, left_elements=chain[offset + 1:offset + 2],
                                right_elements=[item], flag_raw=0))
    networks = _relocated_rung_networks(before["networks"], report["ordinal"], cut, shift, len(chain))
    # AutoShop preserves the compiled row cache on save and rebuilds it during F7.
    auxiliary = before.get("pre_mapping_rows_raw", [])
    report.update(shifted_rows=shift, moved_elements=sum(old != new for old, new in identities.items()))
    return nodes, identities, inserted, connections, networks, auxiliary, report


def verify_comparison_rung(before, after, request):
    model = _comparison_rung_model(before, request)
    return _verify_rung_insertion(before, after, model)


def _verify_rung_insertion(before, after, model):
    nodes, _, inserted, connections, networks, auxiliary, report = model
    new_nodes = sorted((node for node in after["elements"] if node["id"] in inserted), key=lambda n: n["id"])
    originals = {node["id"]: _element_content(node) for node in after["elements"] if node["id"] not in inserted}
    require(originals == {identity: _element_content(node) for identity, node in nodes.items()}
            and _matches_element_records(new_nodes, inserted.values())
            and after["networks"] == networks and after["connections"] == connections
            and after.get("pre_mapping_rows_raw", []) == auxiliary
            and after["next_connection_raw"] == before["next_connection_raw"] + len(inserted)
            and all(after[key] == before[key] for key in ("program_name", "variables", "row_extent_raw")),
            "Inserted contact or protected ladder diagram failed complete readback.")
    if report["operation"] == "insert_series_contact":
        return series_contact_insert_readback(after, report)
    if report["operation"] in ("insert_tonr_rung", "insert_timer_rung"):
        return timer_readback(after, report)
    if report["operation"] == "insert_project_call":
        call = next(c for c in ladder.project_fb_calls(after) if c["id"] == report["row_raw"] * 100 + 1)
        return dict(report, call=call)
    if report["operation"] == "insert_mc_rung":
        node = next(n for n in new_nodes if n["kind_raw"] == 14)
        require(node["network_marker_ordinal"] == report["ordinal"], "MC network ordinal changed.")
        return dict(report, block=node["block"], element_id=node["id"])
    if report["operation"] == "insert_word_rung":
        return word_readback(after, report)
    return comparison_readback(after, report)


def insert_comparison_rung(raw, request, *, fb=False, allow_execute_relocation=False):
    request = comparison_intent(request)
    require(fb or is_archive_62(raw), "Comparison insertion requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    model = _comparison_rung_model(before, request, allow_execute_relocation=allow_execute_relocation)
    nodes, identities, inserted, connections, networks, auxiliary, _ = model
    candidate = _write_relocated_rung(raw, before, nodes, identities, inserted, connections, networks, auxiliary)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Comparison candidate exceeds the native archive size limit.")
    return candidate, _verify_rung_insertion(before, execute_insert_document(candidate, fb=fb), model)


def _verified_serial_row(before, number):
    network = before["networks"][number - 1]
    row = network["row_raw"] + 1
    chain = sorted((node for node in before["elements"]
                    if node["network_marker_ordinal"] == number and node["kind_raw"] != 11),
                   key=lambda node: node["column_raw"])
    require(len(chain) >= 2 and chain[-1]["kind_raw"] == 6,
            "Expected a single serial row ending in an ordinary coil.")
    groups = {group["id"]: group for group in before["connections"]}
    require(0 in groups and not groups[0]["right_elements"], "The serial row has an unrecognized left rail.")
    column, left = 0, 0
    for index, node in enumerate(chain):
        kind, width, right = node["kind_raw"], node["layout_u16_raw"], node["right_connection"]
        is_comparison = kind == 14 and (node.get("block") or {}).get("name") in ladder.COMPARISON_CONTACTS
        if is_comparison:
            block = node["block"]
            operands = [pin["actual"] for pin in block["pins"]]
            comparison = dict(row_raw=row, column_raw=column, instruction=block["name"],
                              left=operands[0], right=operands[1])
            expected = _comparison_record(comparison, left, right)
        else:
            require((kind in CONTACT_KINDS.values() if index < len(chain) - 1 else kind == 6)
                    and width in _device_widths(before), "Unobserved device in the selected serial row.")
            expected = _element(kind, row, column, width, 2, node["text"], left, right)
        require(_matches_element_records([node], [expected]), "Unobserved geometry in the selected serial row.")
        target_ids = [chain[index + 1]["id"]] if index + 1 < len(chain) else []
        require(right != 0 and groups.get(right) == dict(id=right, left_elements=target_ids,
                                                        right_elements=[node["id"]], flag_raw=0),
                "The selected row has a branch or connection outside the reviewed serial chain.")
        if index == 0:
            require(node["id"] in groups[0]["left_elements"], "The serial row is not connected to the left rail.")
        left = right
        column += width
    return network, row, chain, column


def _series_insertion_model(before, request, *, wire=False, allow_execute_relocation=False):
    number = request["network"]
    following, anchor = _anchored_node(before, request)
    require(following["text"] == request["expected"], "Original right-hand element differs at " + anchor + ".")
    comparison = request["op"] == "insert_series_comparison"
    if not comparison and following["kind_raw"] in CONTACT_KINDS.values() and following["column_raw"] == 0:
        branches = parallel_network_intent(before, number, allow_three=True)
        if branches is not None:
            return _parallel_leg_insertion(before, request, following, branches, wire=wire)
    parallel = None
    if not comparison and following["kind_raw"] == 6 and following["prefix_fields_raw"][8] == 1:
        parallel = parallel_network_intent(before, number, allow_three=True)
    if parallel is not None:
        require(request["type"] in ("normally_open", "normally_closed") and len(request["operand"]) <= 13,
                "A common contact after the parallel merge uses an ordinary single-column contact.")
        network = before["networks"][number - 1]
        row = network["row_raw"] + 1
        top = next(node for node in before["elements"] if node["id"] == row * 100)
        chain, occupied_width = [top, following], 2
    else:
        network, row, chain, occupied_width = _verified_serial_row(before, number)
    require(following in chain, "Select an existing element of the serial row.")
    index = chain.index(following)
    require(not comparison or index > 0, "Select an element after the first contact of the serial row.")
    if comparison:
        width, height = (1, 2) if wire else (4, 6)
    else:
        wide = len(request["operand"]) > 13
        require(not wide or before["program_name"] is not None,
                "A double-column serial contact is supported only in a 6.2 LD FB.")
        width, height = (2 if wide and not wire else 1), 2
    extent = before["row_extent_raw"]
    cut = before["networks"][number]["row_raw"] if number < len(before["networks"]) else extent
    shift = max(0, row + height - cut)
    require(occupied_width + width <= 12 and row + height <= extent
            and len(before["elements"]) < ladder.MAX_RECORDS
            and before["networks"][-1]["row_raw"] + shift < extent,
            "The inserted contact and retained elements exceed the native drawing rows, columns or record limit.")
    require(not any(item["row_raw"] < row < item["row_raw"] + item["tail_fields_raw"][1]
                    for item in before["elements"]), "An earlier ladder element overlaps the insertion row.")
    require(not shift or allow_execute_relocation
            or not any(position[0] >= cut for position in execute_locations(before).values()),
            "The insertion would move an EXECUTE block that requires paired HCP relocation.")
    groups, cursor = _rung_cursor(before, 1)
    nodes, identities = _relocate_rung_suffix(before, cut, shift)
    removed = [nodes.pop(node["id"]) for node in chain[index:]]
    column = following["column_raw"]
    for old in removed:
        prefix = list(old["prefix_fields_raw"])
        new_column = old["column_raw"] + width
        identity = row * 100 + new_column
        prefix[0], prefix[3], prefix[6] = identity, new_column, identity
        if old["id"] == following["id"]:
            prefix[10] = cursor
            if parallel is not None:
                prefix[8] = 0
        require(identity not in nodes, "Shifted ladder element IDs collide.")
        identities[old["id"]] = identity
        nodes[identity] = dict(old, id=identity, column_raw=new_column, left_connection=prefix[10],
                               prefix_fields_raw=prefix)
    identity = row * 100 + column
    require(identity not in nodes, "Inserted ladder element ID collides.")
    left = following["left_connection"]
    following_id = identities[following["id"]]
    report = dict(operation=request["op"], ordinal=number, row_raw=row, title=network["title"],
                  shifted_rows=shift, moved_elements=sum(old != new for old, new in identities.items()),
                  series=dict(cursor_steps=index, original_right_id=following["id"],
                              previous_id=chain[index-1]["id"] if index else None, following_id=following_id))
    if parallel is not None:
        join = next(group for group in groups if group["id"] == left)
        report["series"]["parallel_branch_ids"] = sorted(join["right_elements"])
    if wire:
        record = _element(7, row, column, 1, 2, "", left, cursor, vertical=parallel is not None)
    elif comparison:
        report["comparison"] = dict(id=identity, row_raw=row, column_raw=column, instruction=request["instruction"],
                                     left=request["left"], right=request["right"])
        record = _comparison_record(report["comparison"], left, cursor)
    else:
        report["contact"] = dict(id=identity, column_raw=column, width=width, type=request["type"],
                                 operand=request["operand"])
        record = _element(CONTACT_KINDS[request["type"]], row, column, width, height, request["operand"], left, cursor,
                          vertical=parallel is not None)
    inserted = {identity: record}
    connections = _relocated_groups(groups, identities)
    group = next(group for group in connections if group["id"] == left)
    group["left_elements"] = [identity if member == following_id else member for member in group["left_elements"]]
    connections.append(dict(id=cursor, left_elements=[following_id], right_elements=[identity], flag_raw=0))
    networks = [dict(item, row_raw=item["row_raw"] + (shift if item["row_raw"] >= cut else 0))
                for item in before["networks"]]
    networks[number - 1].update(element_count=network["element_count"] + 1,
                                non_comment_element_count=network["non_comment_element_count"] + 1)
    return nodes, identities, inserted, connections, networks, before.get("pre_mapping_rows_raw", []), report


def _parallel_leg_insertion(before, request, following, branches, *, wire):
    number = request["network"]
    network = before["networks"][number - 1]
    top, selected = network["row_raw"] + 1, following["id"]
    count = len(branches["parallel_contacts"])
    branch_ids = [(top + 2 * index) * 100 for index in range(count)]
    require(selected in branch_ids and request["type"] in ("normally_open", "normally_closed")
            and len(request["operand"]) <= 13 and len(before["elements"]) + count <= ladder.MAX_RECORDS,
            "A selected parallel branch takes one ordinary single-column contact.")
    members = [node for node in before["elements"]
               if node["network_marker_ordinal"] == number and node["kind_raw"] != 11]
    groups, cursor = _rung_cursor(before, count)
    drawing = set(before.get("drawing_connection_ids", ()))
    member_ids = {node["id"] for node in members}
    retired_drawing = [group["id"] for group in groups if group["id"] in drawing
                       and member_ids.intersection(group["left_elements"] + group["right_elements"])]
    groups = [group for group in groups if group["id"] not in retired_drawing]
    links = {identity: cursor + index for index, identity in enumerate(branch_ids)}
    identities = {node["id"]: node["id"] for node in before["elements"]}
    identities.update({node["id"]: node["id"] + 1 for node in members})
    nodes = {node["id"]: node for node in before["elements"]
             if node["network_marker_ordinal"] != number or node["kind_raw"] == 11}
    for node in members:
        identity = identities[node["id"]]
        prefix = list(node["prefix_fields_raw"])
        prefix[0], prefix[3], prefix[6] = identity, node["column_raw"] + 1, identity
        prefix[10] = links.get(node["id"], node["left_connection"])
        require(identity not in nodes, "Shifted branch element IDs collide.")
        nodes[identity] = dict(node, id=identity, column_raw=prefix[3], left_connection=prefix[10],
                               prefix_fields_raw=prefix)
    require(not set(branch_ids).intersection(nodes), "Parallel branch inlet IDs collide.")
    inserted = {}
    for identity, link in links.items():
        activate = identity == selected and not wire
        kind = CONTACT_KINDS[request["type"]] if activate else 7
        text = request["operand"] if activate else ""
        inserted[identity] = _element(kind, identity // 100, 0, 1, 2, text, right=link)
    connections = _relocated_groups(groups, identities)
    old_inlets = {identities[identity]: identity for identity in branch_ids}
    connections[0]["left_elements"] = [old_inlets.get(identity, identity) for identity in connections[0]["left_elements"]]
    connections.extend(dict(id=link, left_elements=[identities[identity]], right_elements=[identity], flag_raw=0)
                       for identity, link in links.items())
    networks = list(before["networks"])
    networks[number - 1] = dict(network, element_count=network["element_count"] + count,
                                non_comment_element_count=network["non_comment_element_count"] + count)
    report = dict(operation=request["op"], ordinal=number, row_raw=following["row_raw"], title=network["title"],
                  shifted_rows=0, moved_elements=len(members),
                  series=dict(cursor_steps=0, original_right_id=selected, previous_id=None,
                              following_id=identities[selected], branch_inlets=branch_ids),
                  contact=dict(id=selected, column_raw=0, width=1, type=request["type"], operand=request["operand"]))
    if retired_drawing:
        report["removed_drawing_connection_ids"] = retired_drawing
    return nodes, identities, inserted, connections, networks, before.get("pre_mapping_rows_raw", []), report


def verify_series_comparison(before, after, request):
    return _verify_rung_insertion(before, after, _series_insertion_model(before, request))


def _write_series_insertion(raw, before, model):
    nodes, identities, inserted, connections, networks, auxiliary, _ = model
    candidate = _write_relocated_rung(raw, before, nodes, identities, inserted, connections, networks, auxiliary)
    require(len(candidate) <= MAX_NATIVE_SIZE, "Serial insertion candidate exceeds the native archive size limit.")
    return candidate


def insert_series_comparison(raw, request, *, fb=False, allow_execute_relocation=False):
    request = series_comparison_intent(request)
    return _insert_series_device(raw, request, fb=fb, allow_execute_relocation=allow_execute_relocation)


def verify_series_contact_insert(before, after, request):
    return _verify_rung_insertion(before, after, _series_insertion_model(before, request))


def insert_series_contact(raw, request, *, fb=False):
    request = series_contact_insert_intent(request)
    return _insert_series_device(raw, request, fb=fb)


def _insert_series_device(raw, request, *, fb, allow_execute_relocation=False):
    require(fb or is_archive_62(raw), "Serial insertion requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    model = _series_insertion_model(before, request, allow_execute_relocation=allow_execute_relocation)
    candidate = _write_series_insertion(raw, before, model)
    return candidate, _verify_rung_insertion(before, execute_insert_document(candidate, fb=fb), model)


def series_insertion_wire_stage(raw, request, *, fb=False):
    before = execute_insert_document(raw, fb=fb)
    model = _series_insertion_model(before, request, wire=True)
    return execute_insert_document(_write_series_insertion(raw, before, model), fb=fb)


def _serial_contact_removal_model(before, request, *, allow_execute_relocation=False):
    number = request["network"]
    selected, anchor = _anchored_node(before, request)
    require(selected["text"] == request["expected"], "Original contact text differs at " + anchor + ".")
    parallel = None
    if selected["kind_raw"] in (0, 1) and selected["prefix_fields_raw"][8] == 1:
        parallel = next(((coil, contacts) for common, coil, contacts in _parallel_common_rungs(before)
                         if common is selected), None)
    if parallel is not None:
        coil, contacts = parallel
        network, row = before["networks"][number - 1], selected["row_raw"]
        chain = [contacts[0], selected, coil]
    else:
        network, row, chain, _ = _verified_serial_row(before, number)
    require(selected in chain[:-1], "Select a contact in the serial row.")
    require(len(chain) >= 3, "Deleting the contact must leave at least one condition before the coil.")
    index = chain.index(selected)
    references = []
    if selected["kind_raw"] == 14 and not any(node["kind_raw"] == 14 for node in chain if node is not selected):
        cut = before["networks"][number]["row_raw"] if number < len(before["networks"]) else before["row_extent_raw"]
        references = sorted(ref for ref, position in execute_locations(before).items() if position[0] >= cut)
        require(not references or allow_execute_relocation,
                "Compiling the shorter rung could move an EXECUTE block that requires paired HCP relocation.")
        require(not references or cut - network["row_raw"] == 7,
                "EXECUTE comparison removal requires the observed seven drawing rows.")
    groups, _ = _rung_cursor(before, 0)
    suffix = chain[index + 1:]
    nodes = {node["id"]:node for node in before["elements"] if node is not selected and node not in suffix}
    identities = {identity:identity for identity in nodes}
    left, right = selected["left_connection"], selected["right_connection"]
    successor = suffix[0]
    for old in suffix:
        prefix = list(old["prefix_fields_raw"])
        column = old["column_raw"] - selected["layout_u16_raw"]
        identity = row * 100 + column
        require(identity not in nodes, "Shifted ladder element IDs collide.")
        prefix[0], prefix[3], prefix[6] = identity, column, identity
        if old is successor:
            prefix[10] = left
            if parallel is not None:
                prefix[8] = 1
        identities[old["id"]] = identity
        nodes[identity] = dict(old, id=identity, column_raw=column, left_connection=prefix[10],
                               prefix_fields_raw=prefix)
    groups = [dict(group, left_elements=[successor["id"] if member == selected["id"] else member
                                          for member in group["left_elements"]])
              if group["id"] == left else group for group in groups if group["id"] != right]
    groups = _relocated_groups(groups, identities)
    cursor = 1 + max(group["id"] for group in groups)
    networks = list(before["networks"])
    networks[number - 1] = dict(network, element_count=network["element_count"] - 1,
                                non_comment_element_count=network["non_comment_element_count"] - 1)
    report = dict(operation=request["op"], ordinal=number, row_raw=row, title=network["title"],
                  removed=dict(id=selected["id"], text=selected["text"], kind_raw=selected["kind_raw"],
                               column_raw=selected["column_raw"], width=selected["layout_u16_raw"]),
                  series=dict(cursor_steps=index, previous_id=chain[index - 1]["id"] if index else None,
                              following_id=identities[successor["id"]], following_text=successor["text"]))
    if parallel is not None:
        report["series"]["parallel_branch_ids"] = sorted(node["id"] for node in contacts)
    if references:
        report["compile_execute_relocation"] = dict(references=references, row_shift=-4)
    return nodes, identities, groups, networks, cursor, report


def series_contact_delete_readback(document, report):
    link = report["series"]
    if "branch_inlets" in link:
        wire, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=report["removed"]["id"]))
        require(wire["kind_raw"] == 7 and any(
            [pair[0]["id"] for pair in branches] == link["branch_inlets"]
            and any(wire in pair and any(n["text"] == link["retained_contact"] for n in pair) for pair in branches)
            for _, branches in _parallel_leg_networks(document)),
            "The horizontal wire or original parallel branch differs after removing the contact.")
        return dict(report, series=dict(link, left_connection=wire["left_connection"],
                                       right_connection=wire["right_connection"]))
    following, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=link["following_id"]))
    connection = following["left_connection"]
    require(following["text"] == link["following_text"]
            and following["column_raw"] == report["removed"]["column_raw"],
            "The retained downstream element differs from the planned serial deletion.")
    if "parallel_branch_ids" in link:
        _verify_parallel_series_merge(document, link, following)
    elif link["previous_id"] is None:
        require(connection == 0, "The retained first element is not connected to the left rail.")
    else:
        previous, _ = _anchored_node(document, dict(network=report["ordinal"], element_id=link["previous_id"]))
        require(previous["right_connection"] == connection != 0, "The retained serial connection is not joined.")
    return dict(report, series=dict(link, connection=connection))


def _verify_series_contact_deletion(before, after, model):
    nodes, _, groups, networks, cursor, report = model
    require({node["id"]: _element_content(node) for node in after["elements"]}
            == {identity: _element_content(node) for identity, node in nodes.items()}
            and after["networks"] == networks and after["connections"] == groups
            and after["next_connection_raw"] == cursor
            and all(after.get(key) == before.get(key) for key in ("program_name", "variables", "row_extent_raw",
                                                                 "pre_mapping_rows_raw")),
            "Serial contact deletion changed unexpected protected records or connections.")
    return series_contact_delete_readback(after, report)


def verify_series_contact_deletion(before, after, request):
    replacement = _parallel_leg_deletion(before, request)
    if replacement is not None:
        node, wire, report = replacement
        expected = ladder.element_record(ladder.Reader(wire, 0, len(wire)), standalone_62=True)
        _verify_element_replacement(before, after, node, dict(node, **expected))
        return series_contact_delete_readback(after, report)
    return _verify_series_contact_deletion(before, after, _serial_contact_removal_model(before, request))


def _parallel_leg_deletion(before, request):
    selected, anchor = _anchored_node(before, request)
    if selected["kind_raw"] not in (0, 1):
        return None
    for _, branches in _parallel_leg_networks(before):
        for pair in branches:
            if selected not in pair or any(node["kind_raw"] == 7 for node in pair):
                continue
            require(selected["text"] == request["expected"], "Original contact text differs at " + anchor + ".")
            number, row, column = request["network"], selected["row_raw"], selected["column_raw"]
            network = before["networks"][number - 1]
            wire = _element(7, row, column, 1, 2, "", selected["left_connection"], selected["right_connection"])
            other = pair[1 - column]
            report = dict(operation=request["op"], ordinal=number, row_raw=row, title=network["title"],
                          removed=dict(id=selected["id"], text=selected["text"], kind_raw=selected["kind_raw"],
                                       column_raw=column, width=1),
                          series=dict(cursor_steps=column, branch_inlets=[pair[0]["id"] for pair in branches],
                                      retained_contact=other["text"]))
            return selected, wire, report
    return None


def delete_series_contact(raw, request, *, fb=False, allow_execute_relocation=False):
    request = series_contact_delete_intent(request)
    require(fb or is_archive_62(raw), "Serial contact deletion requires a standalone 6.2 LD archive.")
    before = execute_insert_document(raw, fb=fb)
    replacement = _parallel_leg_deletion(before, request)
    if replacement is not None:
        node, wire, _ = replacement
        candidate = raw[:node["record_offset"]] + wire + raw[node["record_end"]:]
        return candidate, verify_series_contact_deletion(before, execute_insert_document(candidate, fb=fb), request)
    model = _serial_contact_removal_model(before, request, allow_execute_relocation=allow_execute_relocation)
    nodes, identities, groups, networks, cursor, _ = model
    candidate = _write_relocated_rung(raw, before, nodes, identities, {}, groups, networks,
                                      before.get("pre_mapping_rows_raw", []), next_connection=cursor)
    return candidate, _verify_series_contact_deletion(before, execute_insert_document(candidate, fb=fb), model)


def insert_execute_rung(raw, request, reference, *, fb=False, keep_row_cache=False):
    request = insert_execute_intent(request)
    require(fb or (raw.startswith(PROGRAM_ARCHIVE_62_PREFIX) and raw.endswith(ARCHIVE_62_TRAILER)),
            "EXECUTE insertion requires the observed standalone LD 6.2 archive.")
    before = execute_insert_document(raw, fb=fb)
    networks = before["networks"]
    number = request["network"]
    row, cut, shift = execute_insert_geometry(before, number)
    extent = before["row_extent_raw"]
    groups, cursor = _rung_cursor(before, 2)
    nodes, identities = _relocate_rung_suffix(before, cut, shift)
    aux = []
    if keep_row_cache:
        # A native save of the combined header and rung keeps the compiled row cache until F7.
        aux = before.get("pre_mapping_rows_raw", [])
    elif not fb:
        auxiliary = before["pre_mapping_rows_raw"]
        execution_rows = {position[0] for position in execute_locations(before).values()}
        require(not shift or all(mark < cut or mark in execution_rows for mark in auxiliary),
                "A moved LD auxiliary row has unknown ownership.")
        aux = sorted([*(mark + shift if mark >= cut else mark for mark in auxiliary), row])
        require(len(aux) == len(set(aux)) and aux[-1] < extent, "Inserted LD auxiliary row collides or exceeds the extent.")
    contact_id, execute_id = row * 100, row * 100 + 1
    require(not {contact_id, execute_id}.intersection(nodes), "Inserted LD element IDs already exist.")
    originals = _relocated_groups(groups, identities)
    originals[0]["left_elements"].append(contact_id)
    connections = [*originals, dict(id=cursor, left_elements=[execute_id], right_elements=[contact_id], flag_raw=0),
                   dict(id=cursor + 1, left_elements=[], right_elements=[execute_id], flag_raw=0)]
    new_records = _execute_records(row, request["contact"], request["source"], reference, cursor)
    expected_networks = _relocated_rung_networks(networks, number, cut, shift)
    candidate = _write_relocated_rung(raw, before, nodes, identities, dict(zip((contact_id, execute_id), new_records)),
                                      connections, expected_networks, aux)
    after = execute_insert_document(candidate, fb=fb)
    inserted = sorted((n for n in after["elements"] if n["id"] in (contact_id, execute_id)), key=lambda n: n["id"])
    preserved = {n["id"]: _element_content(n) for n in after["elements"] if n["id"] not in (contact_id, execute_id)}
    require(preserved == {identity: _element_content(node) for identity, node in nodes.items()}
            and after["networks"] == expected_networks and after["connections"] == connections
            and after.get("pre_mapping_rows_raw", []) == aux and after["next_connection_raw"] == cursor + 2
            and after["variables"] == before["variables"] and after["program_name"] == before["program_name"]
            and after["row_extent_raw"] == extent and _matches_element_records(inserted, new_records)
            and inserted[1]["embedded_st"]["source"] == request["source"],
            "Inserted EXECUTE or existing LD graph failed complete readback.")
    return candidate, dict(operation="insert_execute", ordinal=number, reference=reference, row_raw=row, column_raw=1,
                           shifted_rows=shift, moved_elements=sum(old != new for old, new in identities.items()),
                           source_sha256=inserted[1]["embedded_st"]["source_sha256"])


def verify_editor_execute_insert(raw, saved, request, *, fb=False):
    """Check AutoShop's saved rung and every existing record against the reviewed diagram."""
    before, after = (execute_insert_document(data, fb=fb) for data in (raw, saved))
    number = request["network"]
    row, cut, shift = execute_insert_geometry(before, number)
    expected_networks = [dict(net, row_raw=net["row_raw"] + (shift if net["row_raw"] >= cut else 0))
                         for net in before["networks"]]
    expected_networks[number - 1].update(element_count=3, non_comment_element_count=2, only_comment_records=False)
    require(after["networks"] == expected_networks and after.get("pre_mapping_rows_raw") == before.get("pre_mapping_rows_raw")
            and _observed_connection_cursor(after), "Saved EXECUTE changed unexpected network or auxiliary rows.")

    start, _, trailer, mapping = frames(raw, before)
    saved_start, _, saved_trailer, saved_mapping = frames(saved, after)
    require(raw[:start] == saved[:saved_start] and raw[trailer:trailer + 6] == saved[saved_trailer:saved_trailer + 6]
            and raw[mapping + 4 + 8 * len(before["elements"]):]
            == saved[saved_mapping + 4 + 8 * len(after["elements"]):],
            "Saved EXECUTE changed protected archive fields.")

    positions = {(node["row_raw"], node["column_raw"]): node for node in after["elements"]}
    require(len(positions) == len(after["elements"]) == len(before["elements"]) + 2,
            "Saved EXECUTE did not add exactly two uniquely positioned records.")
    contact, block = (positions.pop((row, column), None) for column in (0, 1))
    require(contact is not None and block is not None and "embedded_st" in block,
            "Saved EXECUTE or its contact is missing from the reviewed position.")
    reference = block["embedded_st"]["reference"]
    cursor = contact["right_connection"]
    for node, expected in zip((contact, block), _execute_records(row, request["contact"], request["source"], reference, cursor)):
        require(saved[node["record_offset"]:node["record_end"]] == expected and node["mapping_value_raw"] == UNASSIGNED,
                "Saved EXECUTE or contact differs from the reviewed source or native fields.")

    identities = {}
    prefix_size = ladder.ELEMENT_FIELDS.size
    for node in before["elements"]:
        expected_row = node["row_raw"] + (shift if node["row_raw"] >= cut else 0)
        persisted = positions.pop((expected_row, node["column_raw"]), None)
        require(persisted is not None, "An original LD element is missing after EXECUTE insertion.")
        expected = list(node["prefix_fields_raw"])
        if expected_row != node["row_raw"]:
            expected[0] = expected[6] = expected_row * 100 + node["column_raw"]
            expected[4] = expected_row
        original_tail = raw[node["record_offset"] + prefix_size:node["record_end"]]
        persisted_tail = saved[persisted["record_offset"] + prefix_size:persisted["record_end"]]
        require(expected[:-2] == persisted["prefix_fields_raw"][:-2] and original_tail == persisted_tail
                and node["mapping_value_raw"] == persisted["mapping_value_raw"],
                "A protected LD element changed after EXECUTE insertion at original row {}.".format(node["row_raw"]))
        identities[node["id"]] = persisted["id"]

    def group_key(rail, left, right, flag=0):
        return rail, tuple(sorted(left)), tuple(sorted(right)), flag

    expected_groups = Counter()
    for group in before["connections"]:
        rail = group["id"] == 0
        left = [identities[i] for i in group["left_elements"]]
        if rail:
            left.append(contact["id"])
        expected_groups[group_key(rail, left, [identities[i] for i in group["right_elements"]], group["flag_raw"])] += 1
    expected_groups[group_key(False, [block["id"]], [contact["id"]])] += 1
    expected_groups[group_key(False, [], [block["id"]])] += 1
    saved_groups = Counter(group_key(group["id"] == 0, group["left_elements"], group["right_elements"], group["flag_raw"])
                           for group in after["connections"])
    require(saved_groups == expected_groups, "An original or inserted LD connection differs after EXECUTE insertion.")
    return dict(reference=reference, source_sha256=block["embedded_st"]["source_sha256"],
                execute_locations=execute_locations(after))


def verify_standalone_editor_graph(expected, live):
    def networks(graph):
        return [(n["row_raw"], n["title"], n["only_comment_records"]) for n in graph["networks"]]

    require(networks(expected) == networks(live) and len(expected["elements"]) == len(live["elements"]),
            "The LD editor network positions, titles or complete element count differ.")
    require(not any("embedded_st" in node for graph in (expected, live) for node in graph["elements"]),
            "An LD editor diagram with embedded ST is outside the standalone insertion profiles.")
    verify_protected(expected, live)


def editor_graph_differences(native, buffer):
    """Compare the fields observable in both identified ladder archives and full editor copies."""
    require(not any("embedded_st" in node for graph in (native, buffer) for node in graph["elements"]),
            "Ladder draft comparison requires a diagram without embedded ST.")
    return archive_graph_differences(native, buffer)


def archive_graph_differences(native, other):
    """Compare decoded network geometry, operands, connectivity and embedded source."""

    def model(document):
        networks = {ordinal: dict(row_raw=node["row_raw"], title=node["title"],
                                  only_comment_records=node["only_comment_records"])
                    for ordinal, node in enumerate(document["networks"], 1)}
        _, elements, connections = _protected(document, len(networks), normalize_loaded=False, include_mapping=False)
        return networks, elements, connections

    before_networks, before_elements, before_connections = model(native)
    after_networks, after_elements, after_connections = model(other)
    changes = []
    for index in sorted(before_networks.keys() | after_networks.keys()):
        before, after = before_networks.get(index), after_networks.get(index)
        if before != after:
            changes.append(dict(kind="network", network=index, before=before, after=after))

    fields = ("kind_raw", "layout_u16_raw", "text", "block", "tail_fields_raw", "prefix_field_2", "prefix_field_5",
              "prefix_fields_7_9")
    for anchor in sorted(before_elements.keys() | after_elements.keys()):
        before, after = before_elements.get(anchor), after_elements.get(anchor)
        if before != after:
            changes.append(dict(kind="element", network=anchor[0], row_raw=anchor[1], column_raw=anchor[2],
                                before=dict(zip(fields, before)) if before is not None else None,
                                after=dict(zip(fields, after)) if after is not None else None))

    for partition in sorted(before_connections.keys() | after_connections.keys()):
        before, after = before_connections[partition], after_connections[partition]
        if before != after:
            left, right, flags, zero_bus = partition
            changes.append(dict(kind="connection", left_elements=list(left), right_elements=list(right),
                                flag_raw=flags, zero_bus=zero_bus, before_count=before, after_count=after))
    before_executions, after_executions = (
        {(node['network_marker_ordinal'], node['row_raw'], node['column_raw']): node['embedded_st']['source']
         for node in graph['elements'] if 'embedded_st' in node}
        for graph in (native, other)
    )
    for anchor in sorted(before_executions.keys() | after_executions.keys()):
        before, after = before_executions.get(anchor), after_executions.get(anchor)
        if before != after:
            changes.append(dict(kind='embedded_source', network=anchor[0], row_raw=anchor[1], column_raw=anchor[2],
                                before=before, after=after))
    return changes


def _standalone_editor_stage(candidate, number, removed):
    networks = list(candidate["networks"])
    network = networks[number - 1]
    count = network["non_comment_element_count"] - len(removed)
    networks[number - 1] = dict(network, element_count=count + 1,
                                non_comment_element_count=count, only_comment_records=count == 0)
    groups = [dict(group, left_elements=[node for node in group["left_elements"] if node not in removed],
                   right_elements=[node for node in group["right_elements"] if node not in removed])
              for group in candidate["connections"]]
    return dict(candidate, networks=networks, connections=groups,
                elements=[node for node in candidate["elements"] if node["id"] not in removed])


def coil_contact_stage(candidate, report, inserted_count=1):
    """Expected buffer after a verified prefix of contacts, before the coil."""
    removed = {report["coil"]["id"]}
    removed.update(item["id"] for item in report.get("contacts", ())[inserted_count:])
    return _standalone_editor_stage(candidate, report["ordinal"], removed)


def call_editor_stage(candidate, report, *, contact_inserted):
    """Expected buffer after the MAIN network header or its contact is placed."""
    call = report["call"]
    removed = {call["id"]}
    if not contact_inserted:
        entry, = call["upstream_elements"]
        removed.add(entry["id"])
    return _standalone_editor_stage(candidate, report["ordinal"], removed)


def _delete_model(document, request, *, allow_execute=False):
    request = deletion_intent(request)
    first, last = request["first"], request["last"]
    networks = document["networks"]
    include_logic = request.get("include_logic", False)
    if include_logic:
        require(last <= len(networks) and last - first + 1 < len(networks),
                "The delete range must be present and retain at least one network.")
    else:
        require(1 < first <= last < len(networks), "Observed deletion requires noninitial networks and a retained successor.")
    targets = networks[first - 1:last]
    count = len(targets)
    first_row = targets[0]["row_raw"]
    limits = [n["row_raw"] for n in networks[1:]] + [document["row_extent_raw"]]
    next_row = limits[last - 1]
    shift = next_row - first_row if last < len(networks) else 0
    nodes = document["elements"]
    if include_logic:
        members = defaultdict(list)
        for node in nodes:
            if first <= node["network_marker_ordinal"] <= last:
                members[node["network_marker_ordinal"]].append(node)
        for network in targets:
            index = network["marker_ordinal"]
            _network_header(network, members[index])
            require(all(node["tail_fields_raw"][1] > 0
                        and node["row_raw"] + node["tail_fields_raw"][1] <= limits[index - 1]
                        for node in members[index]), "A selected element crosses its network boundary.")
        removed = {node["id"] for group in members.values() for node in group}
    else:
        removed = {_header_only(document, n["marker_ordinal"])["id"] for n in targets}
        require([n["row_raw"] for n in targets] + [next_row] == list(range(first_row, first_row + 3 * (count + 1), 3)),
                "Only observed three-row comment networks qualify for deletion.")
    require(allow_execute or not any(n["kind_raw"] == 17 and n["network_marker_ordinal"] >= first
                    for n in nodes),
            "Embedded ST is outside the observed network deletion profile.")
    standalone = document["program_name"] is None
    records, translations = {}, {}
    for node in document["elements"]:
        index = node["network_marker_ordinal"]
        old_id = node["id"]
        if old_id in removed:
            continue
        if index < first:
            if include_logic or allow_execute or standalone or node["kind_raw"] in (14, 15, 17):
                require(node["row_raw"] + node["tail_fields_raw"][1] <= first_row,
                        "An earlier block intersects the selected rows.")
            records[old_id], translations[old_id] = node, old_id
            continue
        if include_logic or allow_execute:
            relocated = _reuse_network_element(node, (index - count, -shift), limits[index - 1], {},
                                               cloned=False, allow_execute=allow_execute)
            records[old_id], translations[old_id] = relocated, relocated["id"]
            continue
        prefix = list(node["prefix_fields_raw"])
        row, column = node["row_raw"], node["column_raw"]
        kind = node["kind_raw"]
        supported_kind = kind in (0, 11, 14) or standalone and kind in (1, 5, 6, 15)
        require(supported_kind and 0 <= column < 100 and old_id == row * 100 + column
                and prefix[2] == 0 and prefix[7:10] == [0, 0, 0]
                and prefix[5] == (index if kind == 11 else 0)
                and (not standalone or (prefix[6] == old_id and node["tail_fields_raw"][2] == UNASSIGNED
                                       and (kind != 15 or node["tail_fields_raw"][3] == 1)))
                and node["mapping_value_raw"] == UNASSIGNED,
                "Relocated element {} at row {} is outside the observed row-derived layout.".format(old_id, row))
        row -= 3 * count
        new_id = row * 100 + column
        prefix[0], prefix[4], prefix[6] = new_id, row, new_id
        if kind == 11:
            prefix[5] -= count
        translations[old_id] = new_id
        records[old_id] = dict(node, id=new_id, row_raw=row, prefix_fields_raw=prefix,
                               network_marker_ordinal=index - count)
    require(len(set(translations.values())) == len(translations), "Relocated element identities collide.")
    groups, retired = [], []
    for group in document["connections"]:
        linked = set(group["left_elements"] + group["right_elements"])
        if linked & removed:
            require(include_logic, "A selected header belongs to a connection partition.")
            if group["id"] != 0:
                require(linked <= removed, "A deleted network has a connection to retained execution logic.")
                retired.append(group["id"])
                continue
        groups.append(dict(group, left_elements=[translations[i] for i in group["left_elements"] if i not in removed],
                           right_elements=[translations[i] for i in group["right_elements"] if i not in removed]))
    retained_networks = networks[:first - 1] + [
        dict(n, marker_ordinal=n["marker_ordinal"] - count, row_raw=n["row_raw"] - shift)
        for n in networks[last:]
    ]
    result = dict(document, elements=list(records.values()), connections=groups, networks=retained_networks)
    report = dict(operation="delete", first=first, last=last, original_network_count=len(networks),
                  network_count=len(retained_networks), deleted_networks=[
                      dict(number=n["marker_ordinal"], title=n["title"], has_execution_logic=not n["only_comment_records"])
                      for n in targets])
    if include_logic:
        for entry in report["deleted_networks"]:
            entry["elements"] = [dict(id=node["id"], kind=node["kind_raw"], text=node["text"])
                                 for node in members[entry["number"]] if node["kind_raw"] != 11]
    if include_logic or allow_execute:
        report.update(removed_connections=retired, shifted_rows=shift)
    return records, translations, result, report


def _element_content(node):
    return {key: value for key, value in node.items() if key not in ("record_offset", "record_end")}


def network_reuse_intent(value):
    fields = {"op", "network", "anchor_network", "position", "expected_title", "expected_anchor_title"}
    require(type(value) is dict and fields <= value.keys() and value["op"] in ("move_network", "copy_network"),
        "Expected move_network or copy_network with source and anchor ordinals, positions and titles.")
    if "source_program" in value:
        require(value["op"] == "copy_network"
                and value.keys() <= fields | {"source_program", "source_project", "operand_map", "target_instance"}
                and type(value["source_program"]) is str and value["source_program"].strip() == value["source_program"]
                and value["source_program"], "Expected a registered source program for cross-object copy_network.")
        if "source_project" in value:
            project = value["source_project"]
            require(type(project) is str and bool(project) and project.strip() == project,
                    "Expected an absolute source project HCP path.")
    else:
        require(value.keys() == fields or value["op"] == "copy_network" and "target_instance" in value
                and value.keys() <= fields | {"target_instance", "operand_map"},
                "Unexpected network reuse fields.")
    mapping = value.get("operand_map", {})
    require(type(mapping) is dict and all(type(word) is str and SYMBOL.fullmatch(word) and len(word) <= 48
                                         for pair in mapping.items() for word in pair),
            "An operand mapping must contain exact source and target operands.")
    if "target_instance" in value:
        name = value["target_instance"]
        require(type(name) is str and len(name) <= 22 and name.isascii() and name.isidentifier(),
                "Expected an exact target FB instance name.")
    require(all(type(value[key]) is int and 1 <= value[key] <= ladder.MAX_RECORDS
                for key in ("network", "anchor_network")) and value["position"] in ("before", "after")
            and all(type(value[key]) is str for key in ("expected_title", "expected_anchor_title")),
            "Network ordinals, placement or expected titles are invalid.")
    return value


def execute_network_copy_intents(raw, document, request, *, target_document=None):
    request = network_reuse_intent(request)
    require(request["op"] == "copy_network", "Expected a network copy request.")
    source, anchor = request["network"], request["anchor_network"]
    networks = document["networks"]
    anchors = networks if target_document is None else target_document["networks"]
    require(source <= len(networks) and anchor <= len(anchors) and networks[source - 1]["title"] == request["expected_title"]
            and anchors[anchor - 1]["title"] == request["expected_anchor_title"],
            "The source or anchor network ordinal/title differs.")
    members = [node for node in document["elements"] if node["network_marker_ordinal"] == source]
    header = _network_header(networks[source - 1], members)
    rung = sorted((node for node in members if node is not header), key=lambda node: node["column_raw"])
    require(len(rung) == 2 and rung[0]["kind_raw"] == 0 and "embedded_st" in rung[1],
            "Copying an EXECUTE network requires one normally open contact and one first-rung EXECUTE.")
    contact, block = rung
    body = block["embedded_st"]
    row = header["row_raw"] + 1
    link = contact["right_connection"]
    groups = {item["id"]: item for item in document["connections"]}
    rail = groups.get(0)
    require(link and rail is not None and contact["id"] in rail["left_elements"]
            and not rail["right_elements"] and rail["flag_raw"] == 0
            and groups.get(link) == dict(id=link, left_elements=[block["id"]], right_elements=[contact["id"]], flag_raw=0)
            and groups.get(link + 1) == dict(id=link + 1, left_elements=[], right_elements=[block["id"]], flag_raw=0),
            "The EXECUTE source rung has an unrecognized connection layout.")
    records = _execute_records(row, contact["text"], body["source"], body["reference"], link)
    require(all(node["mapping_value_raw"] == UNASSIGNED and raw[node["record_offset"]:node["record_end"]] == record
                for node, record in zip(rung, records)), "The EXECUTE source rung has unrecognized native fields.")
    mapping = request.get("operand_map", {})
    require(mapping.keys() <= {contact["text"]}, "Operand mapping contains a name absent from the EXECUTE contact.")
    operand = mapping.get(contact["text"], contact["text"])
    if target_document is not None and target_document["program_name"] is not None:
        require(len(operand) <= 13, "The cross-object EXECUTE contact requires the observed single-column LD FB operand.")
    header_request = dict(op="insert_network", network=anchor, position=request["position"],
                          expected_title=request["expected_anchor_title"], title=request["expected_title"])
    ordinal = anchor + (request["position"] == "after")
    rung_request = dict(op="insert_execute", network=ordinal, contact=operand, source=body["source"])
    return header_request, rung_request, body["reference"]


def _network_placements(document, request):
    networks = document["networks"]
    source, anchor = request["network"], request["anchor_network"]
    require(max(source, anchor) <= len(networks) and networks[source - 1]["title"] == request["expected_title"]
            and networks[anchor - 1]["title"] == request["expected_anchor_title"],
            "The source or anchor network ordinal/title differs.")
    copying = request["op"] == "copy_network"
    order = [(n["marker_ordinal"], False) for n in networks]
    if not copying:
        require(source != anchor, "Moving a network requires a different anchor.")
        order.remove((source, False))
    order.insert(order.index((anchor, False)) + (request["position"] == "after"), (source, copying))
    require(copying or any(old != new for new, (old, _) in enumerate(order, 1)),
            "The network is already in the requested position.")

    rows = [n["row_raw"] for n in networks]
    terminal = max(rows[-1] + 3, *(n["row_raw"] + n["tail_fields_raw"][1] for n in document["elements"]))
    limits = [*rows[1:], terminal]
    output, positions, row = [], {}, 0
    for ordinal, (old, cloned) in enumerate(order, 1):
        original = networks[old - 1]
        positions[old, cloned] = (ordinal, row - original["row_raw"])
        output.append(dict(original, marker_ordinal=ordinal, row_raw=row))
        row += limits[old - 1] - rows[old - 1]
    require(row <= document["row_extent_raw"] and output[-1]["row_raw"] <= 65535,
            "The moved or copied network exceeds the native drawing row capacity.")
    return output, positions, limits


def _reuse_network_element(node, position, limit, connection_ids, *, cloned, allow_execute=False, mixed=False):
    ordinal, delta = position
    row, column = node["row_raw"], node["column_raw"]
    prefix, tail = list(node["prefix_fields_raw"]), node["tail_fields_raw"]
    kind, identity = node["kind_raw"], node["id"]
    supported = kind in (0, 1, 2, 3, 5, 6, 8, 11, 14, 15) or (allow_execute and kind == 17)
    simple = kind in (0, 1, 2, 3, 6, 8, 11) or kind == 5 and node["text"].split(" ", 1)[0] in ("SET", "RST")
    if mixed and kind == 7:
        supported = simple = True
    require(supported and (not cloned or simple) and 0 <= column < 100 and identity == row * 100 + column
            and prefix[2] == 0 and prefix[6] == identity and prefix[7] == prefix[9] == 0
            and (prefix[8] == 0 or prefix[8] == 1 and (kind == 6 or mixed and kind in (0, 1)))
            and prefix[5] == (node["network_marker_ordinal"] if kind == 11 else 0)
            and node["mapping_value_raw"] == UNASSIGNED and tail[1] > 0 and row + tail[1] <= limit
            and (kind == 15 or tail[2] == UNASSIGNED),
            "Network {} element {} cannot be safely {} at row {}.".format(
                node["network_marker_ordinal"], identity, "copied" if cloned else "moved", row))
    row += delta
    new_id = row * 100 + column
    prefix[0], prefix[4], prefix[6] = new_id, row, new_id
    if kind == 11:
        prefix[5] = ordinal
    if cloned:
        prefix[10], prefix[11] = (connection_ids[key] for key in prefix[10:12])
    return dict(node, id=new_id, row_raw=row, network_marker_ordinal=ordinal, prefix_fields_raw=prefix,
                left_connection=prefix[10], right_connection=prefix[11])


def _reuse_network_model(document, request, *, allow_execute=False):
    request = network_reuse_intent(request)
    require("source_program" not in request, "Cross-object copying requires two native diagrams.")
    networks, placements, limits = _network_placements(document, request)
    nodes, groups = document["elements"], document["connections"]
    by_id = {node["id"]: node["network_marker_ordinal"] for node in nodes}
    source = request["network"]
    cloning = request["op"] == "copy_network"
    affected = {old for (old, clone), (ordinal, delta) in placements.items() if clone or delta or old != ordinal}
    mixed = dict(_mixed_parallel_networks(document))
    cloned_groups = []
    for group in groups:
        members = {by_id[identity] for identity in group["left_elements"] + group["right_elements"]}
        if group["id"] and members & affected:
            require(len(members) == 1, "A connection crosses network boundaries in the affected range.")
            if cloning and source in members:
                cloned_groups.append(group)
    cursor = document["next_connection_raw"]
    if cloned_groups:
        _rung_cursor(document, len(cloned_groups))
    clone_connections = {0: 0, **{g["id"]: cursor + i for i, g in enumerate(cloned_groups)}}

    records, origins, moved, cloned = [], [], {}, {}
    for node in nodes:
        old = node["network_marker_ordinal"]
        position = placements[old, False]
        changed = (node if position == (old, 0) else
                   _reuse_network_element(node, position, limits[old - 1], {}, cloned=False,
                                          allow_execute=allow_execute, mixed=old in mixed))
        records.append(changed)
        origins.append(node)
        moved[node["id"]] = changed["id"]
    if cloning:
        for node in nodes:
            if node["network_marker_ordinal"] == source:
                duplicate = _reuse_network_element(node, placements[source, True], limits[source - 1],
                                                   clone_connections, cloned=True, mixed=source in mixed)
                records.append(duplicate)
                origins.append(node)
                cloned[node["id"]] = duplicate["id"]
    require(len(records) <= ladder.MAX_RECORDS and len({n["id"] for n in records}) == len(records),
            "Relocated ladder element identity or record capacity conflict.")

    connections = []
    for group in groups:
        translated = dict(group)
        for side in ("left_elements", "right_elements"):
            translated[side] = [moved[i] for i in group[side]]
            if not group["id"]:
                translated[side].extend(cloned[i] for i in group[side] if i in cloned)
        connections.append(translated)
    for group in cloned_groups:
        connections.append(dict(group, id=clone_connections[group["id"]],
                                left_elements=[cloned[i] for i in group["left_elements"]],
                                right_elements=[cloned[i] for i in group["right_elements"]]))

    order = [dict(before=old, after=ordinal, copied=clone,
                  title=networks[ordinal-1]["title"], row_raw=networks[ordinal-1]["row_raw"])
             for (old, clone), (ordinal, _) in placements.items()]
    detail = dict(operation=request["op"], source_ordinal=source, anchor_ordinal=request["anchor_network"],
                  ordinal=placements[source, cloning][0], network_count=len(networks), execution_order=order,
                  elements_copied=len(cloned), connections_allocated=len(cloned_groups))
    if source in mixed:
        detail["mixed_parallel_branches"] = mixed[source]
    return dict(document, elements=records, networks=networks, connections=connections,
                next_connection_raw=cursor + len(cloned_groups)), origins, detail


def verify_network_reuse(before, after, request, *, allow_execute=False):
    expected, _, detail = _reuse_network_model(before, request, allow_execute=allow_execute)
    require(_diagram_fields(after) == _diagram_fields(expected),
            "The moved or copied network failed complete graph, declaration or connection readback.")
    return detail


def parallel_network_intent(document, ordinal, *, allow_three=False):
    """Read an observed parallel network feeding an ordinary coil."""
    network = document["networks"][ordinal - 1]
    members = [node for node in document["elements"] if node["network_marker_ordinal"] == ordinal]
    three = len(members) == 6
    if len(members) != 4 and not (allow_three and three):
        return None
    row = network["row_raw"] + 1
    coils = [node for node in members if node["id"] == row * 100 + 1 and node["kind_raw"] == 6]
    if not coils or coils[0]["prefix_fields_raw"][8] != 1:
        return None
    coil, = coils
    _network_title(_network_header(network, members)["text"])
    limit = (document["networks"][ordinal]["row_raw"] if ordinal < len(document["networks"])
             else document["row_extent_raw"])
    nodes = {node["id"]: node for node in members}
    groups = {group["id"]: group for group in document["connections"]}
    if three:
        require(row + 6 <= limit and any(identity == coil["id"] for identity, _ in _three_parallel_networks(document)),
                "The three-branch source network has unsupported native records or connections.")
    else:
        require(row + 4 <= limit and _parallel_branch_row(coil, nodes, groups) == row + 2,
                "The two-branch source network has unsupported native records or connections.")
    contact_kinds = {value: key for key, value in CONTACT_KINDS.items()}
    contacts = [dict(type=contact_kinds[node["kind_raw"]], operand=node["text"])
                for node in (nodes[(row + offset) * 100] for offset in ((0, 2, 4) if three else (0, 2)))]
    return coil_intent(dict(op="insert_coil_rung", network=ordinal, coil=coil["text"],
                            parallel_contacts=contacts))


def parallel_contacts_intent(value):
    require(type(value) is dict and set(value) == {"op", "network", "coil", "expected", "value"}
            and value["op"] == "set_parallel_contacts",
            "Expected network, coil, expected and value for set_parallel_contacts.")
    for field in ("expected", "value"):
        coil_intent(dict(op="insert_coil_rung", network=value["network"], coil=value["coil"],
                         contacts=value[field]))
    before, after = value["expected"], value["value"]
    shared = min(len(before), len(after))
    require(abs(len(before) - len(after)) == 1 and before[:shared] == after[:shared],
            "Add or remove only the last branch of a one-, two- or three-contact rung.")
    return value


def _is_first_parallel_change(request):
    return min(len(request["expected"]), len(request["value"])) == 1


def _first_parallel_change(document, request, *, stage=None, allow_execute_relocation=False):
    number = request["network"]
    networks = document["networks"]
    require(number <= len(networks), "Expected one existing network.")
    network = networks[number - 1]
    row = network["row_raw"] + 1
    adding = len(request["value"]) == 2
    if adding:
        _, _, members, width = _verified_serial_row(document, number)
        upper, coil = members[0], members[-1]
        first = request["expected"][0]
        require(len(members) == 2 and width == 2 and upper["kind_raw"] == CONTACT_KINDS[first["type"]]
                and upper["text"] == first["operand"] and coil["text"] == request["coil"],
                "Existing coil or single contact differs from expected.")
    else:
        before = parallel_network_intent(document, number)
        require(before is not None and before["parallel_contacts"] == request["expected"]
                and before["coil"] == request["coil"], "Existing coil or ordered parallel contacts differ from expected.")
    extent = document["row_extent_raw"]
    successor = networks[number] if number < len(networks) else None
    cut = successor["row_raw"] if successor else extent
    shift = max(0, row + 4 - cut) if adding else 0
    require(not shift or (shift == 2 and successor is not None and networks[-1]["row_raw"] + shift < extent),
            "Expected two available drawing rows or a qualified following network to move.")
    require(row + 4 <= extent and (not adding or len(document["elements"]) < ladder.MAX_RECORDS),
            "The second branch exceeds native drawing rows or record capacity.")
    require(not (shift or not adding) or allow_execute_relocation
            or not any(pos[0] >= cut for pos in execute_locations(document).values()),
            "Moving following rows would affect an EXECUTE block that requires paired HCP relocation.")
    if _one_retired_connection(document):
        groups, cursor = document["connections"], document["next_connection_raw"]
        require(cursor <= UNASSIGNED - int(stage == "detached"), "The branch connection cursor exceeds native capacity.")
    else:
        groups, cursor = _rung_cursor(document, int(stage == "detached"))
    nodes, identities = _relocate_rung_suffix(document, cut, shift)
    networks = [dict(net, row_raw=net["row_raw"] + (shift if net["row_raw"] >= cut else 0)) for net in networks]
    connections = _relocated_groups(groups, identities)
    coil = nodes[row * 100 + 1]
    branch = (row + 2) * 100
    join = coil["left_connection"]
    inserted = {}
    if stage != "expanded":
        rail = next(group for group in connections if group["id"] == 0)
        feed = next(group for group in connections if group["id"] == join)
        connected = adding and stage is None
        prefix = list(coil["prefix_fields_raw"])
        prefix[8] = int(connected)
        nodes[coil["id"]] = dict(coil, prefix_fields_raw=prefix)
        if adding:
            require(branch not in nodes, "The new branch drawing row is already occupied.")
            contact = request["value"][1]
            inserted[branch] = _element(CONTACT_KINDS[contact["type"]], row+2, 0, 1, 2, contact["operand"],
                                         right=join if connected else cursor)
            rail["left_elements"].append(branch)
            if connected:
                feed["right_elements"].append(branch)
        else:
            feed["right_elements"].remove(branch)
            if stage == "detached":
                lower = nodes[branch]
                fields = list(lower["prefix_fields_raw"])
                fields[11] = cursor
                nodes[branch] = dict(lower, prefix_fields_raw=fields, right_connection=cursor)
            else:
                rail["left_elements"].remove(branch)
                del nodes[branch]
                del identities[branch]
        if stage == "detached":
            connections.append(dict(id=cursor, left_elements=[], right_elements=[branch], flag_raw=0))
            cursor += 1
        delta = 1 if adding else 0 if stage == "detached" else -1
        networks[number-1].update(element_count=network["element_count"] + delta,
                                  non_comment_element_count=network["non_comment_element_count"] + delta)
    report = dict(operation=request["op"], ordinal=number, row_raw=row, title=network["title"],
                  coil=dict(id=coil["id"], type="ordinary", operand=coil["text"]),
                  previous_contacts=request["expected"],
                  parallel_contacts=[dict(contact, id=(row + 2*i) * 100) for i, contact in enumerate(request["value"])],
                  join_connection=join, shifted_rows=shift,
                  row_successor=dict(row_raw=cut, marker_ordinal=number + 1) if shift else None)
    return nodes, identities, inserted, connections, networks, cursor, report


def _verify_first_parallel_change(before, after, model):
    nodes, _, inserted, groups, networks, cursor, report = model
    original = {node["id"]: _element_content(node) for node in after["elements"] if node["id"] not in inserted}
    added = [node for node in after["elements"] if node["id"] in inserted]
    require(original == {identity: _element_content(node) for identity, node in nodes.items()}
            and _matches_element_records(added, inserted.values())
            and after["networks"] == networks and after["connections"] == groups and after["next_connection_raw"] == cursor
            and all(after.get(key) == before.get(key) for key in ("program_name", "variables", "row_extent_raw",
                                                                 "pre_mapping_rows_raw")),
            "First parallel branch edit changed the protected diagram or connection endpoints.")
    return coil_readback(after, report)


def _write_first_parallel_change(raw, before, model):
    nodes, identities, inserted, groups, networks, cursor, _ = model
    result = _write_relocated_rung(raw, before, nodes, identities, inserted, groups, networks,
                                   before.get("pre_mapping_rows_raw", []), next_connection=cursor)
    require(len(result) <= MAX_NATIVE_SIZE, "First parallel branch edit exceeds the archive limit.")
    return result


def first_parallel_editor_stage(raw, request, *, fb=False, stage):
    require(stage in ("expanded", "detached"), "Unknown first parallel branch editor stage.")
    before = execute_insert_document(raw, fb=fb)
    model = _first_parallel_change(before, request, stage=stage)
    return execute_insert_document(_write_first_parallel_change(raw, before, model), fb=fb)


def _third_parallel_expansion(before, request, *, allow_execute_relocation=False):
    number = request["network"]
    networks = before["networks"]
    if len(request["value"]) != 3 or number >= len(networks):
        return None
    cut = networks[number]["row_raw"]
    shift = networks[number-1]["row_raw"] + 7 - cut
    if shift <= 0:
        return None
    require(shift == 2 and networks[-1]["row_raw"] + shift < before["row_extent_raw"],
            "Expected two available drawing rows or a qualified following network for a third branch.")
    require(allow_execute_relocation or not any(position[0] >= cut for position in execute_locations(before).values()),
            "Moving following rows would affect an EXECUTE block that requires paired HCP relocation.")
    nodes, identities = _relocate_rung_suffix(before, cut, shift)
    groups = _relocated_groups(before["connections"], identities)
    moved = [dict(net, row_raw=net["row_raw"] + (shift if net["row_raw"] >= cut else 0)) for net in networks]
    report = dict(shifted_rows=shift, row_successor=dict(row_raw=cut, marker_ordinal=number+1))
    return nodes, identities, groups, moved, report


def expand_third_parallel_branch(raw, before, request, *, fb, allow_execute_relocation=False):
    """Prepare the two drawing rows AutoShop inserts before the following network."""
    model = _third_parallel_expansion(before, request, allow_execute_relocation=allow_execute_relocation)
    if model is None:
        return raw, before
    nodes, identities, groups, moved, _ = model
    expanded = _write_relocated_rung(raw, before, nodes, identities, {}, groups, moved,
                                    before.get("pre_mapping_rows_raw", []))
    after = execute_insert_document(expanded, fb=fb)
    require({node["id"]: _element_content(node) for node in after["elements"]}
            == {identity: _element_content(node) for identity, node in nodes.items()}
            and after["networks"] == moved and after["connections"] == groups
            and all(after.get(field) == before.get(field) for field in ("program_name", "variables",
                     "row_extent_raw", "next_connection_raw", "pre_mapping_rows_raw")),
            "Expanding the parallel rung changed protected records or connection endpoints.")
    return expanded, after


def _parallel_contact_change(document, request):
    number = request["network"]
    require(1 <= number <= len(document["networks"]), "Expected one existing parallel network.")
    original = parallel_network_intent(document, number, allow_three=True)
    require(original is not None and original["coil"] == request["coil"]
            and original["parallel_contacts"] == request["expected"],
            "Existing coil or ordered parallel contacts differ from expected.")
    network = document["networks"][number-1]
    row = network["row_raw"] + 1
    branch, continuation = (row+4)*100, (row+2)*100+1
    nodes = {node["id"]: node for node in document["elements"]}
    groups = document["connections"]
    require(_observed_connection_cursor(document) or _one_retired_connection(document),
            "The parallel rung connection cursor has an unsupported layout.")
    coil = nodes[row*100+1]
    join = coil["left_connection"]
    adding = len(request["value"]) == 3
    changed_ids = {branch, continuation}
    if adding:
        limit = (document["networks"][number]["row_raw"] if number < len(document["networks"])
                 else document["row_extent_raw"])
        require(row+6 <= limit and changed_ids.isdisjoint(nodes),
                "The existing rung needs two free drawing rows for a third branch.")
        contact = request["value"][-1]
        records = (_element(8, row+2, 1, 1, 2, ""),
                   _element(CONTACT_KINDS[contact["type"]], row+4, 0, 1, 2, contact["operand"], right=join))
    else:
        require(all(branch not in group["right_elements"] or group["id"] == join for group in groups)
                and all(branch not in group["left_elements"] or group["id"] == 0 for group in groups)
                and all(continuation not in group["left_elements"] + group["right_elements"] for group in groups),
                "The last branch or its drawing is linked outside the selected parallel rung.")
        require(row+4 not in document.get("pre_mapping_rows_raw", ()),
                "The last branch has a compiled drawing-row entry that requires a separate native profile.")
        records = ()

    def members(ids):
        return [*ids, branch] if adding else [identity for identity in ids if identity != branch]

    connections = [dict(group, left_elements=members(group["left_elements"])) if group["id"] == 0 else
                   dict(group, right_elements=members(group["right_elements"])) if group["id"] == join else group
                   for group in groups]
    report = dict(operation=request["op"], ordinal=number, title=network["title"], row_raw=row,
                  coil=dict(id=coil["id"], type="ordinary", operand=coil["text"]),
                  previous_contacts=request["expected"],
                  parallel_contacts=[dict(contact, id=(row+2*i)*100) for i, contact in enumerate(request["value"])],
                  join_connection=join)
    return (continuation, branch), records, connections, report


def verify_parallel_contacts(before, after, request, *, allow_execute_relocation=False):
    if _is_first_parallel_change(request):
        return _verify_first_parallel_change(before, after, _first_parallel_change(
            before, request, allow_execute_relocation=allow_execute_relocation))
    expansion = _third_parallel_expansion(before, request, allow_execute_relocation=allow_execute_relocation)
    if expansion is not None:
        nodes, _, groups, networks, geometry = expansion
        before = dict(before, elements=list(nodes.values()), networks=networks, connections=groups)
    else:
        geometry = {}
    ids, records, groups, report = _parallel_contact_change(before, request)
    networks = list(before["networks"])
    ordinal = report["ordinal"] - 1
    network = networks[ordinal]
    delta = len(ids) if records else -len(ids)
    networks[ordinal] = dict(network, element_count=network["element_count"]+delta,
                             non_comment_element_count=network["non_comment_element_count"]+delta)
    retained, added = {}, {}
    for node in after["elements"]:
        if node["id"] in ids:
            added[node["id"]] = node
        else:
            retained[node["id"]] = _element_content(node)
    require(len(added) == len(records) and _matches_element_records([added[i] for i in ids if i in added], records)
            and retained == {node["id"]: _element_content(node) for node in before["elements"] if node["id"] not in ids}
            and after["networks"] == networks and after["connections"] == groups
            and all(after.get(key) == before.get(key) for key in ("program_name", "variables", "row_extent_raw",
                                                                 "next_connection_raw", "pre_mapping_rows_raw")),
            "Existing LD branch write failed the complete diagram and connection readback.")
    return coil_readback(after, dict(report, **geometry))


def set_parallel_contacts(raw, request, *, fb=False, allow_execute_relocation=False):
    request = parallel_contacts_intent(request)
    require(raw.endswith(ARCHIVE_62_TRAILER + bytes(4)) if fb else is_archive_62(raw),
            "Editing an existing parallel rung requires an observed 6.2 native ladder archive.")
    before = execute_insert_document(raw, fb=fb)
    if _is_first_parallel_change(request):
        model = _first_parallel_change(before, request, allow_execute_relocation=allow_execute_relocation)
        candidate = _write_first_parallel_change(raw, before, model)
        return candidate, _verify_first_parallel_change(before, execute_insert_document(candidate, fb=fb), model)
    original = before
    raw, before = expand_third_parallel_branch(raw, before, request, fb=fb,
                                               allow_execute_relocation=allow_execute_relocation)
    ids, added, groups, _ = _parallel_contact_change(before, request)
    start, _, trailer, mapping = frames(raw, before)
    nodes = before["elements"]
    records = [raw[node["record_offset"]:node["record_end"]] for node in nodes if node["id"] not in ids]
    end = mapping + 4 + 8*len(nodes)
    mappings = [struct.pack("<II", identity, value)
                for identity, value in struct.iter_unpack("<II", raw[mapping+4:end]) if identity not in ids]
    mappings.extend(struct.pack("<II", identity, UNASSIGNED) for identity in ids[:len(added)])
    count = len(records) + len(added)
    require(len(mappings) == count and count <= ladder.MAX_RECORDS, "Invalid parallel branch record or mapping count.")
    candidate = b"".join((raw[:start], struct.pack("<H", count), *records, *added,
                          struct.pack("<I", len(groups)), *map(_group, groups), raw[trailer:mapping],
                          struct.pack("<I", count), *mappings, raw[end:]))
    require(len(candidate) <= MAX_NATIVE_SIZE, "Existing branch edit exceeds the native archive size limit.")
    return candidate, verify_parallel_contacts(original, execute_insert_document(candidate, fb=fb), request,
                                                allow_execute_relocation=allow_execute_relocation)


def detached_parallel_contact_stage(three, report):
    """Expected live graph between inserting/removing the lower drawing and its vertical join."""
    row = report["row_raw"]
    terminal = (row+4)*100
    drawing = (row+2)*100+1
    unattached = max(group["id"] for group in three["connections"]) + 1
    join = next(node["right_connection"] for node in three["elements"] if node["id"] == terminal)
    elements = []
    for node in three["elements"]:
        if node["id"] == drawing:
            continue
        if node["id"] == terminal:
            prefix = list(node["prefix_fields_raw"])
            prefix[-1] = unattached
            node = dict(node, prefix_fields_raw=prefix, right_connection=unattached)
        elements.append(node)
    groups = [dict(group, right_elements=[identity for identity in group["right_elements"] if identity != terminal])
              if group["id"] == join else group for group in three["connections"]]
    groups.append(dict(id=unattached, left_elements=[], right_elements=[terminal], flag_raw=0))
    return dict(three, elements=elements, connections=groups)


def serial_network_intent(document, ordinal):
    """Read the exact supported empty or serial network as a reconstruction request."""
    networks = document["networks"]
    network = networks[ordinal - 1]
    members = [node for node in document["elements"] if node["network_marker_ordinal"] == ordinal]
    header = _network_header(network, members)
    _network_title(header["text"])
    row = network["row_raw"] + 1
    if ordinal < len(networks):
        require(networks[ordinal]["row_raw"] == row + 2, "Editor network reuse requires an observed three-row layout.")
    elements = sorted((node for node in members if node is not header), key=lambda n: n["column_raw"])
    if not elements:
        return None
    contact_kinds = {value: key for key, value in CONTACT_KINDS.items()}
    require(2 <= len(elements) <= 4 and all(n["kind_raw"] in contact_kinds for n in elements[:-1])
            and all(n["row_raw"] == row for n in elements),
            "Editor network reuse requires one to three series contacts and one coil.")
    coil = elements[-1]
    coil_type, operand = "ordinary", coil["text"]
    if coil["kind_raw"] == 5:
        name, _, operand = operand.partition(" ")
        coil_type = {"SET": "set", "RST": "reset"}.get(name)
    require(coil_type in COIL_SPECS and coil["kind_raw"] == COIL_SPECS[coil_type][0],
            "Editor network reuse requires an ordinary, SET or RST coil.")
    contacts = [dict(type=contact_kinds[n["kind_raw"]], operand=n["text"]) for n in elements[:-1]]
    request = dict(op="insert_coil_rung", network=ordinal, coil=operand, coil_type=coil_type)
    if len(contacts) == 1 and contacts[0]["type"] == "normally_open":
        request["contact"] = contacts[0]["operand"]
    else:
        request["contacts"] = contacts
    coil_intent(request)
    kinds, operands, widths, columns = _serial_rung_shape(document, request)
    records = [_element(kind, row, column, width, 2, operand, node["left_connection"], node["right_connection"])
               for kind, column, width, operand, node in zip(kinds, columns, widths, operands, elements)]
    require(_matches_element_records(elements, records), "Original rung has native fields the editor cannot recreate.")
    groups = {g["id"]: g for g in document["connections"]}
    first = elements[0]
    rail = groups.get(0)
    require(first["left_connection"] == 0 and rail is not None and first["id"] in rail["left_elements"]
            and not rail["right_elements"] and rail["flag_raw"] == 0,
            "The source rung does not start on the observed left rail.")
    for index, node in enumerate(elements):
        successor = elements[index + 1:index + 2]
        link = node["right_connection"]
        require(link != 0 and all(n["left_connection"] == link for n in successor)
                and groups.get(link) == dict(id=link, left_elements=[n["id"] for n in successor],
                                             right_elements=[node["id"]], flag_raw=0),
                "The source rung contains a branch or an unsupported connection.")
    return request


def serial_editor_commands(document, request):
    if request is None:
        return []
    _, _, _, columns = _serial_rung_shape(document, request)
    contacts = request.get("contacts", [dict(type="normally_open", operand=request.get("contact"))])
    opcodes = [CONTACT_SPECS[item["type"]][1] for item in contacts] + [COIL_SPECS[request["coil_type"]][1]]
    arguments = [item["operand"] for item in contacts] + [request["coil"]]
    return [dict(column=column, command=opcode + " " + operand)
            for column, opcode, operand in zip(columns, opcodes, arguments)]


def editor_network_rebuild(document, ordinal):
    return serial_editor_commands(document, serial_network_intent(document, ordinal))


def reuse_network(raw, request, *, fb=False, allow_execute=False):
    require(raw.endswith(ARCHIVE_62_TRAILER + b"\0" * 4) if fb else is_archive_62(raw),
            "Network move and copy require an observed 6.2 native ladder archive.")
    before = _device_document(raw, fb=fb)
    expected, origins, detail = _reuse_network_model(before, request, allow_execute=allow_execute)
    records, mappings = [], []
    for node, original in zip(expected["elements"], origins):
        start, end = original["record_offset"], original["record_end"]
        records.append(raw[start:end] if node is original else
                       ladder.ELEMENT_FIELDS.pack(*node["prefix_fields_raw"])
                       + raw[start + ladder.ELEMENT_FIELDS.size:end])
        mappings.append(struct.pack("<II", node["id"], node["mapping_value_raw"]))
    start, _, trailer, mapping = frames(raw, before)
    auxiliary = trailer + 14 + 2 * len(before["networks"])
    mapping_end = mapping + 4 + 8 * len(before["elements"])
    rows = [network["row_raw"] for network in expected["networks"]]
    groups = expected["connections"]
    candidate = b"".join((raw[:start], struct.pack("<H", len(records)), *records,
                          struct.pack("<I", len(groups)), *map(_group, groups), raw[trailer:trailer + 6],
                          struct.pack("<II", expected["next_connection_raw"], len(rows)),
                          struct.pack("<" + "H" * len(rows), *rows), raw[auxiliary:mapping],
                          struct.pack("<I", len(records)), *mappings, raw[mapping_end:]))
    require(len(candidate) <= MAX_NATIVE_SIZE, "Reused LD network exceeds the native archive size limit.")
    verify_network_reuse(before, _device_document(candidate, fb=fb), request, allow_execute=allow_execute)
    return candidate, detail


def _diagram_fields(document):
    nodes = [_element_content(node) for node in document["elements"]]
    return (nodes, document["connections"], document["networks"], document["row_extent_raw"],
            document["next_connection_raw"], document["program_name"], document["variables"],
            document.get("pre_mapping_rows_raw"))


def verify_deletion(before, after, request, *, allow_execute=False):
    _, _, expected, report = _delete_model(before, request, allow_execute=allow_execute)
    require(_diagram_fields(after) == _diagram_fields(expected),
            "LD deletion failed complete network, declaration and connection readback.")
    return report


def delete(raw, request, *, fb=True, allow_execute=False):
    """Remove an explicitly selected range from the original diagram."""
    require(fb or is_archive_62(raw), "Network deletion requires a recognized LD FB or standalone 6.2 LD archive.")
    if request.get("include_logic") and fb:
        require(raw.endswith(ARCHIVE_62_TRAILER + b"\0" * 4), "Expanded deletion requires an observed 6.2 LD FB.")
    original = execute_insert_document(raw, fb=fb) if allow_execute else _device_document(raw, fb=fb)
    records, translations, expected, report = _delete_model(original, request, allow_execute=allow_execute)
    start, _, trailer, mapping = frames(raw, original)
    count = len(records)
    chunks = []
    for node in original["elements"]:
        changed = records.get(node["id"])
        if changed is not None:
            offset, end = node["record_offset"], node["record_end"]
            if changed is node:
                chunks.append(raw[offset:end])
            else:
                chunks.append(ladder.ELEMENT_FIELDS.pack(*changed["prefix_fields_raw"])
                              + raw[offset + ladder.ELEMENT_FIELDS.size:end])
    end = mapping + 4 + 8 * len(original["elements"])
    mapped = [struct.pack("<2I", translations[identity], value)
              for identity, value in struct.iter_unpack("<2I", raw[mapping + 4:end])
              if identity in translations]
    require(len(mapped) == count, "Unexpected retained diagram mapping count.")
    groups = expected["connections"]
    rows = [n["row_raw"] for n in expected["networks"]]
    auxiliary = trailer + 14 + 2 * len(original["networks"])
    candidate = b"".join((raw[:start], struct.pack("<H", count), *chunks,
                         struct.pack("<I", len(groups)), *map(_group, groups), raw[trailer:trailer + 10],
                         struct.pack("<I", len(rows)), struct.pack("<" + "H" * len(rows), *rows),
                         raw[auxiliary:mapping], struct.pack("<I", count), *mapped, raw[end:]))
    return candidate, verify_deletion(original, _device_document(candidate, fb=fb), request, allow_execute=allow_execute)


def _protected(document, count, *, normalize_loaded, include_mapping):
    nodes = [n for n in document["elements"] if n["network_marker_ordinal"] <= count]
    titles = [n["title"] for n in document["networks"][:count]]
    rows = defaultdict(set)
    for node in nodes:
        rows[node["network_marker_ordinal"]].add(node["row_raw"])
    ranks = {ordinal: {row: i for i, row in enumerate(sorted(values))} for ordinal, values in rows.items()}
    keys, records = {}, {}
    for n in nodes:
        ordinal, row = n["network_marker_ordinal"], n["row_raw"]
        key = (ordinal, ranks[ordinal][row] if normalize_loaded else row, n["column_raw"])
        require(key not in records, "Overlapping ladder record anchors.")
        keys[n["id"]] = key
        prefix, tail = n["prefix_fields_raw"], list(n["tail_fields_raw"])
        block = n.get("block")
        if normalize_loaded and n["kind_raw"] == 14:
            tail[1] = LOAD_HEIGHTS.get((block["name"], tail[1]), tail[1])
        records[key] = (n["kind_raw"], n["layout_u16_raw"], n["text"], block, tail,
                        prefix[2], prefix[5], prefix[7:10],
                        n.get("mapping_value_raw") if include_mapping else None)
    partitions = Counter()
    for g in document["connections"]:
        if g["id"] in document.get("drawing_connection_ids", ()):
            continue
        left = tuple(sorted(keys[i] for i in g["left_elements"] if i in keys))
        right = tuple(sorted(keys[i] for i in g["right_elements"] if i in keys))
        if left or right:
            partitions[(left, right, g.get("flag_raw", 0), g["id"] == 0)] += 1
    return titles, records, partitions


def verify_protected(before, after, *, normalize_loaded=False):
    count = len(before["networks"])
    mapping = "variables" in before and "variables" in after
    if mapping:
        require(before["variables"] == after["variables"]
                and before["program_name"] == after["program_name"], "Original LD FB variables or identity changed.")
    require(_protected(before, count, normalize_loaded=normalize_loaded, include_mapping=mapping)
            == _protected(after, count, normalize_loaded=normalize_loaded, include_mapping=mapping),
            "Protected ladder network records or connectivity changed.")


def verify_delta(before, after, request, *, normalize_loaded=False, stage="block"):
    verify_protected(before, after, normalize_loaded=normalize_loaded)
    ordinal = len(before["networks"]) + 1
    require(len(after["networks"]) == ordinal, "Expected exactly one appended network.")
    tail = after["networks"][-1]
    row = tail["row_raw"]
    require(tail["title"] == request["title"]
            and row == after["networks"][-2]["row_raw"] + 3,
            "Appended network title or location differs.")
    nodes = {n["kind_raw"]: n for n in after["elements"] if n["network_marker_ordinal"] == ordinal}
    kinds = {"header": {11}, "contact": {11, 0}, "block": {11, 0, 14}}[stage]
    require(set(nodes) == kinds and len(after["elements"]) == len(before["elements"]) + len(kinds),
            "Unexpected new ladder element set.")
    groups = {g["id"]: g for g in after["connections"]}
    header = nodes[11]
    contact, block = nodes.get(0), nodes.get(14)
    expected_nodes = [(header, 11, row, 0, 12, 1, request["title"], 0, 0, ordinal)]
    if contact:
        expected_nodes.append((contact, 0, row + 1, 0, 2, 2, request["execute"], 0,
                               contact["right_connection"], 0))
        require(contact["id"] in groups[0]["left_elements"] and not groups[0]["right_elements"],
                "Normally open contact is not attached to the left rail.")
    if block:
        expected_nodes.append((block, 14, row + 1, 2, 7, 10, command_text(request),
                               contact["right_connection"], block["right_connection"], 0))
        require(block["block"] == dict(name=INSTRUCTION, version_raw="0.02", enable_label="Execute",
                                       input_count=2, output_count=5, pins=block_fields(request)),
                "Block pin descriptors or actuals differ.")
    for node, kind, anchor, column, width, height, text, left, right, order in expected_nodes:
        identity = anchor * 100 + column
        require(node["id"] == identity and node["layout_u16_raw"] == width and node["text"] == text
                and node["prefix_fields_raw"] == [identity, kind, 0, column, anchor, order, identity, 0, 0, 0, left, right]
                and node["tail_fields_raw"] == [kind, height, UNASSIGNED, 0, 14 if kind == 14 else 9999]
                and node.get("mapping_value_raw", UNASSIGNED) == UNASSIGNED,
                "New ladder record differs from the observed layout.")
    if contact:
        key = contact["right_connection"]
        require(key != 0 and groups[key]["left_elements"] == ([block["id"]] if block else [])
                and groups[key]["right_elements"] == [contact["id"]],
                "Execute is not the sole destination of the normally open contact.")
    if block:
        key = block["right_connection"]
        require(key not in (0, contact["right_connection"]) and groups[key]["left_elements"] == []
                and groups[key]["right_elements"] == [block["id"]],
                "Block right terminal has an unexpected connection.")
    require(len(groups) == len(before["connections"]) + len(kinds) - 1,
            "Unexpected additional connection partitions.")
    return {"ordinal": ordinal, "row_raw": row, "title": tail["title"], "instruction": INSTRUCTION,
            "execute": request["execute"], "pins": block["block"]["pins"] if block else []}
