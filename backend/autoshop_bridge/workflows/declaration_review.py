"""Review saved project declarations as CSV and qualify explicit row proposals."""

import csv
import io
import json
from collections import Counter, defaultdict
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.st import MAX_NATIVE_SIZE
from autoshop_bridge.workflows import declarations, offline


_KINDS = frozenset(("fb", "fc", "stru", "gvt", "fbi"))
_COLUMNS = (
    "workspace_sha256", "file", "file_sha256", "layout", "ordinal", "record_sha256",
    "name", "data_type", "category", "initial_value", "retention", "device_address",
    "allocated_address", "comment", "proposal",
)
_SET_FIELDS = {
    "name": "name", "data_type": "data_type", "category": "category",
    "initial_value": "initial_value_raw", "retention": "retention", "comment": "comment",
}


def _literal(value):
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    value = str(value)
    # Keep formula-like existing text literal in spreadsheet applications.
    if value.startswith(("'", "\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _unliteral(value):
    return value[1:] if value.startswith("'") and _literal(value[1:]) == value else value


def _paths(manifest):
    return {file for file, info in manifest["registered"].items()
            if info["state"] == "present" and Path(file).suffix.lower()[1:] in _KINDS}


def _template(digest, file, file_digest, layout):
    row = dict.fromkeys(_COLUMNS, "")
    row.update(workspace_sha256=digest, file=_literal(file), file_sha256=file_digest, layout=layout)
    return row


def _definition_row(template, ordinal, definition):
    metadata = definition.get("uninterpreted_metadata", {})
    allocation = metadata.get("address_raw")
    return dict(
        template, ordinal=str(ordinal), record_sha256=definition["record_sha256"],
        name=_literal(definition["name"]), data_type=_literal(definition["data_type"]),
        category=_literal(definition.get("category")), initial_value=_literal(definition.get("initial_value_raw")),
        retention=_literal(definition.get("retention")), device_address=_literal(metadata.get("device_address_text")),
        allocated_address="" if allocation in (None, 0xFFFFFFFF) else f"0x{allocation:08X}",
        comment=_literal(definition["comment"]),
    )


def export(*, workspace, output, files=()):
    _, manifest = offline._load(workspace)
    output = offline._outside(output, Path(manifest["project"]))
    registered = _paths(manifest)
    selected = list(files) if files else sorted(registered)
    if not selected or len(set(selected)) != len(selected) or set(selected) - registered:
        raise BridgeError("Select distinct exact registered FB, FC, STRU, GVT or FBI filenames.")
    blobs = offline._assert_baseline(manifest)
    digest = offline._digest(manifest)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, _COLUMNS)
    writer.writeheader()
    declarations_count, emitted, unavailable = 0, [], []
    for file in selected:
        try:
            layout, definitions = declarations.native_definitions(blobs[file], Path(file).suffix.lower()[1:])
        except BridgeError as exc:
            unavailable.append(dict(file=file, error=str(exc)))
            continue
        template = _template(digest, file, manifest["hashes"][file], layout)
        for ordinal, definition in enumerate(definitions, 1):
            writer.writerow(_definition_row(template, ordinal, definition))
        writer.writerow(template)
        declarations_count += len(definitions)
        emitted.append(file)
    if not emitted:
        return dict(status="blocked", unavailable=unavailable, declarations=0)
    content = stream.getvalue().encode("utf-8-sig")
    if len(content) > MAX_NATIVE_SIZE:
        raise BridgeError("Declaration review exceeds 16 MiB. Select fewer files.")
    offline._assert_baseline(manifest)
    storage.write_new(output, content)
    return dict(status="declarations_review_exported", output=str(output), files=emitted, unavailable=unavailable,
                declarations=declarations_count, add_templates=len(emitted), workspace_sha256=digest,
                csv_sha256=storage.sha256(content), read_only=True)


def _selected_rows(path):
    _, raw = declarations._bounded_regular_read(path)
    try:
        stream = io.StringIO(raw.decode("utf-8-sig"), newline="")
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != list(_COLUMNS):
            raise BridgeError("Declaration review CSV columns differ from the export.")
        for number, row in enumerate(reader, 2):
            if None in row or any(value is None for value in row.values()):
                raise BridgeError(f"Declaration review CSV record {number} has the wrong number of fields.")
            if row["proposal"].strip():
                yield number, row
    except (UnicodeError, csv.Error) as exc:
        raise BridgeError(f"Invalid declaration review CSV: {exc}") from exc


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate proposal key")
    return result


def _proposal(text):
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise BridgeError("Proposal must be a JSON object with unique keys.") from exc
    if (not isinstance(value, dict) or len(value) != 1 or not set(value) <= {"set", "add"}
            or not isinstance(next(iter(value.values())), dict) or not next(iter(value.values()))):
        raise BridgeError("Proposal requires exactly one nonempty set or add field map.")
    return next(iter(value.items()))


def _row_changes(row, template, records, name):
    action, values = _proposal(row["proposal"])
    preserved = {key: value for key, value in row.items() if key != "proposal"}
    found = records.get(name)
    if action == "add":
        if any(existing.casefold() == name.casefold() for existing in records):
            raise BridgeError("A declaration with this name already exists.")
        empty = dict(template, name=row["name"])
        del empty["proposal"]
        if preserved != empty or set(values) & {"op", "name"}:
            raise BridgeError("Use the blank addition template and put new fields in the add proposal.")
        return "new", [dict(values, op="add", name=name)]
    if found is None:
        return "missing", []
    ordinal, definition = found
    expected_row = _definition_row(template, ordinal, definition)
    del expected_row["proposal"]
    if preserved != expected_row:
        raise BridgeError("The exported declaration fields or record SHA-256 differ from the workspace.")
    if set(values) - set(_SET_FIELDS):
        raise BridgeError("Set proposal contains an unsupported declaration field.")
    operations = []
    for field in sorted(values, key=lambda field: field == "name"):
        expected, replacement = definition.get(_SET_FIELDS[field]), values[field]
        if expected is None or type(replacement) is not type(expected):
            raise BridgeError(f"No compatible saved value for {field}.")
        if expected != replacement:
            operations.append(dict(op="set", name=name, field=field, expected=expected, value=replacement))
    return ("updates" if operations else "unchanged"), operations


def check(*, workspace, csv_file, output):
    _, manifest = offline._load(workspace)
    output = offline._outside(output, Path(manifest["project"]))
    blobs = offline._assert_baseline(manifest)
    digest = offline._digest(manifest)
    supported = _paths(manifest)
    rows = list(_selected_rows(csv_file))
    counts = Counter((_unliteral(row["file"]).casefold(), _unliteral(row["name"]).casefold()) for _, row in rows)
    reports = {key: [] for key in ("new", "updates", "unchanged", "conflicts", "missing")}
    layouts, grouped = {}, defaultdict(list)
    for number, row in rows:
        file, name = _unliteral(row["file"]), _unliteral(row["name"])
        item = dict(csv_record=number, file=file, name=name)
        try:
            if row["workspace_sha256"] != digest:
                raise BridgeError("Review belongs to a different offline workspace.")
            if not name or counts[file.casefold(), name.casefold()] != 1:
                raise BridgeError("Selected rows require distinct exact file/name pairs.")
            if file not in supported:
                reports["missing"].append(dict(item, reason="no_exact_registered_file"))
                continue
            if file not in layouts:
                layout, definitions = declarations.native_definitions(blobs[file], Path(file).suffix.lower()[1:])
                layouts[file] = (_template(digest, file, manifest["hashes"][file], layout),
                                 {value["name"]: (index, value) for index, value in enumerate(definitions, 1)})
            outcome, operations = _row_changes(row, *layouts[file], name)
        except BridgeError as exc:
            reports["conflicts"].append(dict(item, error=str(exc)))
            continue
        reports[outcome].append(dict(item, operations=operations) if operations else item)
        if operations:
            grouped[file].extend(operations)
    result = dict(status="blocked", selected_rows=len(rows), workspace_sha256=digest, project_written=False, **reports)
    if reports["conflicts"] or reports["missing"]:
        return result
    if not grouped:
        return dict(result, status="no_changes")
    entries = [dict(file=file, variable_operations=operations) for file, operations in grouped.items()]
    if len(entries) > 100:
        return dict(result, plan_error="Expected no more than 100 explicit offline targets.")
    try:
        preview = offline._check_entries(manifest, blobs, [(entry, None) for entry in entries])
    except BridgeError as exc:
        failure = dict(result, plan_error=str(exc))
        if getattr(exc, "code", None):
            failure.update(plan_error_code=exc.code, plan_error_context=exc.context)
        return failure
    storage.write_json_new(output, dict(schema=1, targets=entries))
    return dict(result, status="declarations_review_checked", changes_file=str(output),
                changes_sha256=storage.sha256(output.read_bytes()), offline_check=preview)
