"""Narrow, explicit FB variable edits through the application, never raw patches."""

import copy
import re
from pathlib import Path

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import st
from autoshop_bridge.formats.fb import parse, parse_ladder_declarations, Reader, array_comment_display
from autoshop_bridge.formats.declaration_types import declaration_resize, resize_type, type_changes
from autoshop_bridge.formats.offline_variables import rebuild_fb, validate_ladder_addition
from autoshop_bridge.formats.scalar_types import STRING_DEFAULT_LENGTH
from autoshop_bridge.formats.tables import identifier, string
from autoshop_bridge.projects import types as type_context
from autoshop_bridge.projects.identifiers import easy522_soft_element, precheck_addition_names, require_new_identifier
from autoshop_bridge.windows.session import (
    LadderDeclarationSession,
    assert_clean_native,
    assert_native_variables,
    connect,
    snapshot,
    verify_saved,
)
from autoshop_bridge.storage import (
    assert_hash,
    create_backup,
    read_json,
    sha256,
    target_lock,
    writable_target,
    write_json_new,
)


def validate_value(field, value, row):
    if (
        not isinstance(value, str)
        or any(ord(c) < 32 for c in value)
        or len(value.encode("utf-8")) > 4096
    ):
        raise BridgeError(
            "Variable values must be bounded strings without control characters."
        )
    if field == "comment":
        return
    if field != "initial_value":
        raise BridgeError(
            "Only comment and supported scalar initial_value edits are implemented; other fields are pending."
        )
    if row["data_type"] == "BOOL" and value in ("OFF", "ON"):
        return
    scalar=type_context.descriptor(row["data_type"])
    if scalar is not None and scalar.code in (32,2048,4096,8192):
        # The native initializer is an explicit source string. AutoShop/compiler owns
        # expression and numeric semantics; retain the bounded representation
        # checks above and require exact full-field readback after editing.
        return
    if row["data_type"] in ("INT", "DINT"):
        bits = 16 if row["data_type"] == "INT" else 32
        try:
            number = int(value)
        except ValueError:
            number = None
        if (
            number is not None
            and -(2 ** (bits - 1)) <= number < 2 ** (bits - 1)
            and str(number) == value
        ):
            return
    raise BridgeError(
        "Unsupported scalar initial value/type; BOOL uses OFF/ON, INT/DINT use canonical integers, REAL/STRING/BYTE/IP retain the explicit string."
    )


def validate_changes(document, rows, types=None, *, project_names=(), easy522=False):
    precheck_addition_names(document, easy522=easy522)
    types = types or {}
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "operations"}
        or document["schema"] != 1
    ):
        raise BridgeError("Variable changes must contain schema=1 and operations.")
    operations = document["operations"]
    if not isinstance(operations, list) or not 1 <= len(operations) <= 32:
        raise BridgeError("Expected 1..32 explicit variable operations.")
    planned = copy.deepcopy(rows)
    for op in operations:
        if not isinstance(op, dict):
            raise BridgeError("Variable operation must be an object.")
        if op.get("op") == "set":
            if set(op) != {"op", "name", "field", "expected", "value"}:
                raise BridgeError("Set requires name, field, expected and value.")
            matches = [r for r in planned if r["name"] == op["name"]]
            if len(matches) != 1:
                raise BridgeError("Expected one exact variable name.")
            row = matches[0]
            if not isinstance(op["field"], str) or op["field"] not in (
                "comment",
                "initial_value",
                "name",
                "data_type",
            ):
                raise BridgeError(
                    "Unsupported variable field; comment, initial_value, name and supported LiteST FB type changes are enabled."
                )
            if op["field"] == "initial_value" and row["category"] == "INOUT":
                raise BridgeError("INOUT has no independently editable initializer.")
            if (
                not isinstance(op["expected"], str)
                or (row[op["field"]] != op["expected"]
                    and not (op["field"] == "data_type" and row["data_type"] == "STRING"
                             and op["expected"] == "STRING<128>"))
            ):
                raise BridgeError(
                    "Variable field baseline differs: {}.".format(op["name"])
                )
            if op["field"] == "name":
                if op["value"] != op["expected"]:
                    require_new_identifier(op["value"],
                                           existing_names=(r["name"] for r in planned if r is not row),
                                           project_names=project_names,
                                           soft_element_names=easy522_soft_element(op["value"]) if easy522 else ())
            elif op["field"] == "data_type":
                wanted = declaration_resize(op["expected"], op["value"], category=row["category"],
                                            initial=row.get("initial_raw"))
                if op["expected"] != op["value"]:
                    row.update(initial_raw="", initial_value="..." if wanted.code == 128 else "")
            else:
                validate_value(op["field"], op["value"], row)
            row[op["field"]] = op["value"]
            if op["field"] == "initial_value":
                row["initial_raw"] = op["value"]
        elif op.get("op") == "add":
            if set(op) != {
                "op",
                "name",
                "data_type",
                "category",
                "initial_value",
                "comment",
            }:
                raise BridgeError(
                    "Add requires name, data_type, category, initial_value and comment."
                )
            if (
                not identifier(op["name"])
                or any(r["name"].casefold() == op["name"].casefold() for r in planned)
                or not isinstance(op["data_type"], str)
                or op["category"] not in ("VAR", "IN", "OUT", "INOUT")
            ):
                raise BridgeError("Invalid or duplicate variable definition.")
            scalar=type_context.descriptor(op['data_type'])
            array=type_context.array_descriptor(op['data_type'])
            definition=types.get(op['data_type'],{})
            array_allowed=array is not None and (type_context.builtin_array(op['data_type']) is not None
                or (definition.get('code')==128 and definition.get('element_code')==64
                    and definition.get('element_type')==array.element_type and definition.get('path')))
            code = (scalar.code if scalar is not None else array.code if array_allowed else None
                    if array is not None else definition.get('code'))
            if (
                code is None
                or (code in (256, "ide_resolved") and op["category"] != "VAR")
            ):
                raise BridgeError(
                    "Only supported scalar/ARRAY/structure variables and ordinary VAR FB instances are enabled."
                )
            if definition.get("source") == "vendor_system_structure" and op["category"] != "IN":
                raise BridgeError("Installed system structures are qualified for LiteST FB inputs.")
            default = op["category"] == "INOUT" or code in (64, 128, 256, "ide_resolved")
            if default and op["initial_value"] is not None:
                raise BridgeError(
                    "INOUT/complex additions require initial_value=null (IDE defaults)."
                )
            row = {
                "row": str(len(planned) + 1),
                "name": op["name"],
                "data_type": scalar.canonical if scalar is not None else array.canonical if array is not None else op["data_type"],
                "category": op["category"],
                "initial_value": op["initial_value"],
                "initial_raw": op["initial_value"],
                "comment": op["comment"],
                "retention": "不保持",
                "id": None,
            }
            validate_value("comment", op["comment"], row)
            if not default:
                validate_value("initial_value", op["initial_value"], row)
            planned.append(row)
        else:
            raise BridgeError(
                "Unsupported variable operation; deletion, interfaces and type changes are pending."
            )
    return copy.deepcopy(operations)


def _body_rename(before, after, old, new):
    """Check the actual IDE refactor one cell at a time, at whole-token boundaries."""
    def protected_spans(text):
        return [(kind, text[start:end], closed) for kind, start, end, closed in st.lexical_spans(text)]

    if protected_spans(before) != protected_spans(after):
        raise BridgeError("Declaration rename changed a comment or quoted string in the program body.")
    left = re.split(r"(\w+)", before)
    right = re.split(r"(\w+)", after)
    if len(left) != len(right) or any(
        a != b and (not a.isidentifier() or a.casefold() != old.casefold() or b != new)
        for a, b in zip(left, right)
    ):
        raise BridgeError("FB rename changed the body beyond the requested identifier.")
    return sum(a != b for a, b in zip(left, right))


def _rename_project_state(project):
    from autoshop_bridge.projects.inventory import bounded_read
    from autoshop_bridge.windows.declaration_edit import _disk_inventory

    observed, registration, names = _disk_inventory(project)
    root = Path(observed["project"])
    paths = {root / name for name in names}
    source = Path(observed["registration_source"]["path"])
    if source.suffix.lower() == ".hcpp":
        paths.add(source)
    return observed, registration, {path: bounded_read(path) for path in sorted(paths)}


def _easy522_address_additions(project, operations):
    if not isinstance(operations, list) or not any(
        isinstance(op, dict) and op.get("op") == "add" and easy522_soft_element(op.get("name"))
        for op in operations
    ):
        return False

    from autoshop_bridge.projects import inventory, registration_baseline

    hcp = inventory.select_project(Path(project))
    qualified = registration_baseline.registration_for(hcp)
    try:
        raw = inventory._read_hcp(hcp) if qualified is None else qualified[0]
    except PermissionError:
        return False  # An unverified HCPP mirror cannot establish the model for a new rejection.
    root = inventory.registration(raw)
    return (root.findtext("ProjVersion"), root.findtext("GCMModal")) == ("AutoShop V4.12.0.3", "H6UA16")


def _check_rename_project_state(project, registration, protected, target, expected_target):
    _, current_registration, actual = _rename_project_state(project)
    if current_registration != registration or actual != {**protected, target: expected_target}:
        changed = sorted(str(path) for path in protected.keys() | actual.keys()
                         if path != target and protected.get(path) != actual.get(path))
        raise BridgeError("Declaration project file or registration verification failed: "
                          + (", ".join(changed) or str(target)))


def _backup_rename_project(target, saved, protected):
    backups = {str(target): str(saved)}
    for path, data in protected.items():
        if path != target:
            backups[str(path)] = str(create_backup(path, data, saved / "project_backups",
                                                  "editor_declaration_rename_project"))
    output = saved / "protected_backups.json"
    write_json_new(output, backups)
    return str(output)


def _ld_rename_archive_match(candidate, actual):
    from autoshop_bridge.formats import ladder_network

    if candidate == actual:
        return "exact"
    if ladder_network.same_archive_records(candidate, actual, function_block=True):
        return "ld_fb_record_order_normalized"
    if ladder_network.compile_connection_changes(candidate, actual, function_block=True) is not None:
        return "ld_fb_connection_ids_normalized"
    return None


def _ld_rename_progress(before, candidate, prior_disk, actual):
    """A committed name can reach the canvas before the declaration is saved."""
    if prior_disk == actual:
        return "unchanged_since_previous_cell"
    if _ld_rename_archive_match(candidate, actual):
        return "declaration_and_diagram_persisted"
    previous = parse_ladder_declarations(before)
    next_region = parse_ladder_declarations(candidate)
    hybrid = before[:previous.inner_offset - 4] + candidate[next_region.inner_offset - 4:]
    if _ld_rename_archive_match(hybrid, actual):
        return "diagram_persisted_before_declaration"
    raise BridgeError("LD FB cell commit changed disk beyond the expected declaration and diagram states.")


def _edit_ld_renames(adapter, target, opened, project, raw, before, document, operations, registration, protected,
                     observe, *, save, close_after, dry_run, backup_root):
    from autoshop_bridge.formats.ladder_network import rename_fb_operands
    from autoshop_bridge.projects.inventory import bounded_read

    if any(op["op"] != "set" or op["field"] != "name" for op in operations):
        raise BridgeError("Submit LD FB editor renames in a separate explicit batch.")
    renamed = []
    candidate = raw
    for op in operations:
        if op["expected"] == op["value"]:
            continue
        _, operands = rename_fb_operands(candidate, op["expected"], op["value"])
        updated = rebuild_fb(candidate, [op], ladder=True)
        renamed.append((op, candidate, updated, operands))
        candidate = updated
    plan = [dict(before=op["expected"], after=op["value"], operands=operands) for op, _, _, operands in renamed]
    rename_scope = dict(local_diagram="ordinary_operands", external_references="unchanged",
                        native_changes_may_precede_save=True)
    if dry_run:
        return dict(status="variables_ready", operations=operations, variable_count=len(before["variables"]),
                    rename_scope=rename_scope, renames=plan, requires_explicit_save=bool(renamed))
    if not renamed:
        if close_after:
            adapter.close()
        return dict(status="unchanged_closed" if close_after else "unchanged", target=str(target),
                    variable_count=len(before["variables"]))
    if not save:
        raise BridgeError("LD FB editor rename requires --save because AutoShop can persist diagram changes during a cell commit.")

    steps = target.parent / "steps.dat"
    steps_original = bounded_read(steps) if steps.exists() else None
    saved = create_backup(target, raw, backup_root, "editor_ld_fb_rename", sha256(candidate))
    protected_backups = _backup_rename_project(target, saved, protected)
    if steps_original is not None:
        create_backup(steps, steps_original, saved / "project_backups", "editor_ld_fb_rename_cache")
    write_json_new(saved / "editor_before.json", before)
    write_json_new(saved / "variable_changes.json", document)
    write_json_new(saved / "rename_plan.json", dict(renames=plan, candidate_sha256=sha256(candidate)))
    if observe() != before:
        raise BridgeError("LD FB changed during rename backup.")
    _check_rename_project_state(project, registration, protected, target, raw)
    assert_hash(target, sha256(raw))
    current = copy.deepcopy(before["variables"])
    disk = raw
    progress = []
    phase = "cell_commit"

    def check_disk(actual):
        expected_files = protected
        if not steps.exists():
            expected_files = {path: data for path, data in protected.items() if path != steps}
        elif steps_original is None or bounded_read(steps) != steps_original:
            raise BridgeError("LD FB rename changed steps.dat outside its known cache invalidation.")
        _check_rename_project_state(project, registration, expected_files, target, actual)
        assert_hash(target, sha256(actual))

    try:
        for (op, previous, updated, _), entry in zip(renamed, plan):
            check_disk(disk)
            actual = adapter.set_cell(op["name"], "name", op["expected"], op["value"])
            next(row for row in current if row["name"] == op["name"])["name"] = op["value"]
            if actual != current:
                raise BridgeError("LD FB declaration table differs after rename cell commit.")
            current_disk = bounded_read(target)
            state = _ld_rename_progress(previous, updated, disk, current_disk)
            progress.append(dict(entry, native_state=state, sha256=sha256(current_disk)))
            write_json_new(saved / ("rename-cell-{:02d}.json".format(len(progress))), progress[-1])
            disk = current_disk
        check_disk(disk)
        phase = "save_dispatch"
        adapter.save()
        phase = "saved_readback"
        post = observe()
        if post["modified"] or post["variables"] != current:
            raise BridgeError("LD FB declaration table differs after explicit save.")
        actual = assert_hash(target, post["native_sha256"])
        native_validation = _ld_rename_archive_match(candidate, actual)
        if native_validation is None:
            raise BridgeError("LD FB rename failed full declaration, operand and connection readback.")
        assert_native_variables(parse_ladder_declarations(actual), current)
        check_disk(actual)
        result = dict(status="variables_saved", target=str(target), backup=str(saved), variable_count=len(current),
                      opened=opened, sha256=sha256(actual), native_validation=native_validation,
                      rename_scope=rename_scope, renames=progress, protected_backups=protected_backups,
                      requires_manual_save=False, autoshop_compile_verified=False,
                      native_generated_file_invalidations=[str(steps)] if steps_original is not None and not steps.exists() else [])
        if close_after:
            phase = "close"
            adapter.close()
            check_disk(actual)
            result["status"] = "variables_saved_closed"
        write_json_new(saved / "variable_result.json", result)
        return result
    except (OSError, BridgeError) as exc:
        try:
            disk_hash = sha256(bounded_read(target))
        except (OSError, BridgeError):
            disk_hash = None
        raise FormatRejection(str(exc), code="editor_ld_fb_rename_partial",
                              context=dict(phase=phase, target=str(target), backup=str(saved), native_sha256=disk_hash,
                                           baseline_sha256=sha256(raw), verified_cells=progress)) from exc


def verify_native_preserved(before, after, operations, types=None, expected_rows=None, *, ladder=False,
                            expected_source=None):
    types = types or {}
    read = parse_ladder_declarations if ladder else parse
    old, new = read(before), read(after)
    if not ladder and new.source != (old.source if expected_source is None else expected_source):
        raise BridgeError("Variable save unexpectedly changed FB body.")
    # Normal IDE scalar additions retain these complete bytes (including the
    # embedded line table). Parsed source/variables alone cannot authenticate
    # opaque envelope fields or the native boundary after the variable records.
    def header_count_offset(raw,obj):
        reader=Reader(raw,obj.variable_header_offset,obj.inner_offset-4)
        reader.string();reader.u32()
        return reader.pos
    old_count=header_count_offset(before,old);new_count=header_count_offset(after,new)
    if before[:old_count]!=after[:new_count]:
        raise BridgeError('Variable save changed the opaque FB envelope/header.')
    native_validation = "exact"
    old_inner = before[old.inner_offset - 4:]
    new_inner = after[new.inner_offset - 4:]
    if not ladder and old.source != new.source:
        # Isolate the verified body bytes. The prefix, recorded line fields
        # (even if stale), archive trailer and FB envelope remain protected.
        start = 4 + old.inner.length_offset
        end = 4 + old.inner.payload_offset + old.inner.payload_length
        new_body = new.inner.raw[new.inner.length_offset:new.inner.payload_offset + new.inner.payload_length]
        old_inner = old_inner[:start] + new_body + old_inner[end:]
    if old_inner != new_inner:
        if ladder:
            from autoshop_bridge.formats.ladder_network import same_archive_records

            saved_diagram = before[:old.inner_offset - 4] + after[new.inner_offset - 4:]
            local_instance_added = any(op["op"] == "add" and types.get(op["data_type"], {}).get("code") == 256
                                       for op in operations)
            if local_instance_added:
                native_validation = _ld_rename_archive_match(before, saved_diagram)
            elif same_archive_records(before, saved_diagram, function_block=True):
                native_validation = "ld_fb_record_order_normalized"
            else:
                native_validation = None
            if native_validation is None:
                raise BridgeError("Variable save changed the protected LD FB diagram.")
        elif (before[old.inner_offset - 4:old.inner_offset] != after[new.inner_offset - 4:new.inner_offset]
                or before[-4:] != after[-4:]
                or not st.matches_saved_archive_upgrade(old_inner[4:-4], new.inner.raw)):
            raise BridgeError("Variable save changed the protected FB inner metadata or tail.")
        else:
            native_validation = "fb_archive_62_normalized"

    def record_regions(raw,var):
        reader=Reader(raw,var.offset,var.end)
        reader.string();reader.u32()
        name_start=reader.pos;reader.string()
        comment_start=reader.pos;reader.string();initial_start=reader.pos
        reader.string();tail_start=reader.pos
        return (raw[var.offset:name_start],raw[name_start:comment_start],raw[comment_start:initial_start],
                raw[initial_start:tail_start],raw[tail_start:var.end])
    changes = {}
    names = [var.name for var in old.variables]
    additions = {}
    for op in operations:
        if op["op"] == "set":
            index = names.index(op["name"])
            changes[(index, op["field"])] = op["value"]
            if op["field"] == "name":
                names[index] = op["value"]
            if op["field"] == "data_type" and op["expected"] != op["value"]:
                changes[(index, "initial_value")] = ""
        else:
            additions[len(names)] = op
            names.append(op["name"])
    if [v.name for v in new.variables] != names:
        raise BridgeError(
            "Saved variable ordering/names differ from requested changes."
        )
    for index, (before_row, after_row) in enumerate(zip(old.variables, new.variables)):
        left,right=record_regions(before,before_row),record_regions(after,after_row)
        type_text = changes.get((index, "data_type"), before_row.type_text)
        type_prefix = left[0] if type_text == before_row.type_text else string(type_text) + left[0][-4:]
        if (type_prefix!=right[0] or left[4]!=right[4]
                or (before_row.name == after_row.name and left[1]!=right[1])
                or ((index,'comment') not in changes and left[2]!=right[2])
                or ((index,'initial_value') not in changes and left[3]!=right[3])):
            raise BridgeError('Variable save changed unrequested native record bytes: '+before_row.name)
        for attr, expected_value in (("type_text", type_text), ("type_code", before_row.type_code), ("fields", before_row.fields)):
            if expected_value != getattr(after_row, attr):
                raise BridgeError(
                    "Unrequested native variable metadata changed: {}.".format(
                        before_row.name
                    )
                )
        if after_row.comment != changes.get(
            (index, "comment"), before_row.comment
        ):
            raise BridgeError("Saved native variable comment differs.")
        if after_row.initial_raw != changes.get(
            (index, "initial_value"), before_row.initial_raw
        ):
            raise BridgeError("Saved native variable initial value differs.")
    for index, var in enumerate(new.variables[len(old.variables):], len(old.variables)):
        op = additions[index]
        scalar=type_context.descriptor(op['data_type'])
        array=type_context.array_descriptor(op['data_type'])
        code = scalar.code if scalar is not None else array.code if array is not None else types.get(op['data_type'],{}).get('code')
        if code == "ide_resolved":
            if var.type_code not in (64, 256):
                raise BridgeError("Saved IDE named type has an unsupported native descriptor: "
                                  + str(var.type_code))
            code = var.type_code
        initial = op["initial_value"]
        local_ladder_instance = ladder and code == 256
        complex_default = initial is None and code in (64, 256) and not local_ladder_instance
        if array is not None and type_context.builtin_array(op['data_type']) is not None:
            # Normal saved ARRAY defaults are empty native text, independently
            # of the hidden monitor preview. Do not substitute that preview.
            initial=''
        elif array is not None:
            definition=types.get(op['data_type'],{})
            if definition.get('element_code')!=64 or definition.get('element_type')!=array.element_type:
                raise BridgeError('Named ARRAY element differs from its frozen structure definition.')
            if expected_rows is None:raise BridgeError('Named ARRAY defaults require the complete actual UI hidden field.')
            initial=next(row for row in expected_rows if row['name']==var.name)['initial_raw']
            if not isinstance(initial,str):raise BridgeError('Named ARRAY actual UI hidden field is not a complete string.')
        elif local_ladder_instance:
            initial = ""
        elif initial is None and not complex_default:
            if expected_rows is None:
                raise BridgeError("IDE defaults require captured expected rows.")
            initial = next(r for r in expected_rows if r["name"] == var.name)[
                "initial_raw"
            ]
        if code==256:
            type_differs=var.type_text not in (op['data_type'],op['data_type'].upper())
        elif code==64:
            type_differs=var.type_text!=op['data_type']
        elif code in (2048,4096,8192):
            type_differs=scalar is None or var.type_text!=scalar.type_text
        elif code==128:
            type_differs=array is None or var.type_text!=array.canonical
        else:
            type_differs=var.type_text not in ('',op['data_type'])
        if (
            var.type_code != code
            or type_differs
            or var.fields
            != (
                {"VAR": 0, "IN": 1, "OUT": 2, "INOUT": 3}[op["category"]],
                1,
                0xFFFFFFFF,
                0,
            )
            or (array_comment_display(var.comment) if code == 128 else var.comment)
            != changes.get((index, "comment"), op["comment"])
            or (
                not complex_default
                and var.initial_raw != changes.get((index, "initial_value"), initial)
            )
        ):
            raise BridgeError(
                "Saved added variable type/category/value differs from requested definition."
            )
    return native_validation


def edit(
    project,
    program,
    changes,
    expected,
    pid=None,
    open_if_missing=False,
    experimental=False,
    dry_run=False,
    save=False,
    close_after=False,
    backup_root=None,
    system_definitions_dir=None,
):
    if close_after and not save:
        raise BridgeError(
            "--close requires --save; unsaved changes are never discarded."
        )
    if (
        not isinstance(expected, str)
        or len(expected) != 64
        or any(c not in "0123456789abcdefABCDEF" for c in expected)
    ):
        raise BridgeError("Expected SHA-256 must be 64 hexadecimal characters.")
    document = read_json(changes)
    if not experimental and not dry_run:
        raise BridgeError("Variable editing requires --experimental.")
    if dry_run and open_if_missing:
        raise BridgeError("--dry-run does not open tabs; use editor-open first.")
    precheck_addition_names(document)
    adapter, target, opened = connect(project, program, pid, open_if_missing, allow_ladder_declarations=True)
    ladder = isinstance(adapter, LadderDeclarationSession)
    if system_definitions_dir is not None:
        from autoshop_bridge.projects.inventory import select_project
        from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver

        if target.suffix.lower() != ".fb" or ladder:
            raise BridgeError("Installed system type declarations require a LiteST FB editor.")
        driver = WindowsProjectDriver(select_project(Path(project)), adapter.pid)
        expected_dir = Path(driver.identity["exe"]).parent / "xml"
        if driver.identity["main"] != adapter.main or Path(system_definitions_dir).resolve() != expected_dir.resolve():
            raise BridgeError("System definitions directory differs from the selected AutoShop installation.")
    if target.suffix.lower() == ".fc":
        from autoshop_bridge.windows.function_variables import edit_connected
        if save:
            writable_target(target)
        return edit_connected(adapter, target, opened, document, expected, save,
                              close_after, dry_run, backup_root)
    if target.suffix.lower() != ".fb":
        raise BridgeError("Editor variable updates currently support FB only.")
    if save:
        writable_target(target)
    with target_lock(target):
        raw = assert_hash(target, expected.lower())

        def observe():
            if not ladder:
                return snapshot(adapter, target)
            disk = target.read_bytes()
            rows = adapter.grid()
            modified = adapter.dirty()
            assert_hash(target, sha256(disk))
            return dict(schema=1, project=adapter.project, program=adapter.program, target=str(target),
                        pid=adapter.pid, language="LD", source=None, native_sha256=sha256(disk),
                        modified=modified, variables=rows)

        before = observe()
        if ladder:
            if before["modified"] or before["native_sha256"] != sha256(raw):
                raise BridgeError("The LD FB declaration editor must match a clean native baseline.")
            assert_native_variables(parse_ladder_declarations(raw), before["variables"])
        else:
            assert_clean_native(adapter, target, raw, observed=before)
        raw_ops = document.get("operations", [])
        requested = [
            op.get("data_type")
            for op in (raw_ops if isinstance(raw_ops, list) else [])
            if isinstance(op, dict)
            and op.get("op") == "add"
            and isinstance(op.get("data_type"), str)
        ]
        local_types = {name for name in requested if type_context.descriptor(name) is None} if ladder else set()
        context = (
            type_context.ide_catalog(project, requested, target.stem, target=target, **(
                {"system_definitions_dir": system_definitions_dir} if system_definitions_dir is not None else {}))
            if any(type_context.descriptor(name) is None and type_context.builtin_array(name) is None for name in requested)
            else dict(types={}, hashes={})
        )
        type_context.check(context)
        rename_requested = isinstance(raw_ops, list) and any(
            isinstance(op, dict) and op.get("op") == "set" and op.get("field") == "name"
            for op in raw_ops
        )
        project_names = ()
        protected = None
        if rename_requested or local_types:
            observed, registration, protected = _rename_project_state(project)
            if protected.get(target) != raw:
                raise BridgeError("FB declaration baseline differs from the protected project files.")
            metadata = observed["project_metadata"]
            easy522 = (metadata["ProjVersion"], metadata["GCMModal"]) == ("AutoShop V4.12.0.3", "H6UA16")
            project_names = tuple(row["name"] for row in registration if row["name"])
        else:
            easy522 = _easy522_address_additions(project, raw_ops)
        if ladder and isinstance(raw_ops, list):
            definitions = {}
            if local_types:
                if not easy522 or observed["registration_source"]["kind"] not in ("hcp", "closed_hcp_live_tree_verified"):
                    raise BridgeError("LD FB local instances require V4.12.0.3 Easy522 with direct HCP or a verified project registration baseline.")
                for name in sorted(local_types):
                    definition = context["types"].get(name, {})
                    path = definition.get("path")
                    rows = [row for row in registration if row["name"] == name and row["path"] == path]
                    if (definition.get("code") != 256 or definition.get("source") != "registered_project"
                            or len(rows) != 1 or (rows[0]["file_type_raw"], rows[0]["program_type_raw"]) != ("81", "7")):
                        raise BridgeError("LD FB local instances require an exact registered LiteST FB: " + name)
                    definitions[name] = assert_hash(Path(path), context["hashes"][path])
            for op in raw_ops:
                if isinstance(op, dict) and op.get("op") == "add":
                    dtype = op.get("data_type")
                    if isinstance(dtype, str) and dtype in local_types:
                        validate_ladder_addition(dict(op, type_kind="function_block"), definitions)
                    else:
                        validate_ladder_addition(op)
        operations = validate_changes(document, before["variables"], context["types"],
                                      project_names=project_names, easy522=easy522)
        resizing = any(op["op"] == "set" and op["field"] == "data_type" for op in operations)
        resize_preview = []
        if resizing:
            if ladder or any(op["op"] != "set" for op in operations):
                raise BridgeError("Existing type changes require a LiteST FB set batch.")
            resize_candidate = rebuild_fb(raw, operations)
            resize_preview = type_changes(parse(raw), parse(resize_candidate), operations)
        interface_resize = any("interface_category" in item for item in resize_preview)
        if rename_requested and ladder:
            return _edit_ld_renames(adapter, target, opened, project, raw, before, document, operations,
                                    registration, protected, observe, save=save, close_after=close_after,
                                    dry_run=dry_run, backup_root=backup_root)
        rename_scope = dict(local_body="AutoShop", external_references="unchanged") if rename_requested else {}
        system_types = {name: data for name, data in context["types"].items()
                        if data.get("source") == "vendor_system_structure"}
        if dry_run:
            return dict(
                status="variables_ready",
                operations=operations,
                variable_count=len(before["variables"]),
                **({"rename_scope": rename_scope} if rename_requested else {}),
                **({"declaration_type_changes": resize_preview, "compile_pending": True} if resizing else {}),
                **({"vendor_system_types": system_types, "system_type_selector_verified": False} if system_types else {}),
            )
        if all(
            op["op"] == "set" and op["expected"] == op["value"] for op in operations
        ):
            if close_after:
                adapter.close()
                return dict(
                    status="unchanged_closed",
                    target=str(target),
                    variable_count=len(before["variables"]),
                )
            return dict(
                status="unchanged",
                target=str(target),
                variable_count=len(before["variables"]),
            )
        saved = create_backup(target, raw, backup_root, "editor_variables")
        protected_backups = _backup_rename_project(target, saved, protected) if rename_requested else None

        def check_protected(expected_target):
            if protected is not None:
                _check_rename_project_state(project, registration, protected, target, expected_target)

        write_json_new(saved / "editor_before.json", before)
        write_json_new(saved / "variable_changes.json", document)
        write_json_new(saved / "type_context.json", context)
        again = observe()
        for key in ("source", "variables", "native_sha256", "modified"):
            if again[key] != before[key]:
                raise BridgeError("Editor changed during variable backup.")
        assert_hash(target, expected.lower())
        check_protected(raw)
        current = copy.deepcopy(before["variables"])
        expected_body = before["source"]
        rename_readback = []
        local_readback = []
        phase = "buffer_edit"
        # Existing comments/scalar initializers do not change the table layout.
        # Keep per-cell identity/old-value/commit checks, then verify the entire
        # expected table once before saving. Adds and legacy adapters keep the
        # original per-field full-table checks.
        write_cell = getattr(adapter, "write_cell", None)
        deferred_sets = not resizing and callable(write_cell) and all(
            op["op"] == "set" for op in operations
        )
        try:
            if local_types:
                known_types = local_types | {name.upper() for name in local_types}
                probe = next((r for r in current if r["category"] == "VAR"
                              and (type_context.descriptor(r["data_type"]) is not None
                                   or r["data_type"] in known_types)), None)
            else:
                probe = next((r for r in current if type_context.descriptor(r["data_type"]) is not None), None)
            deferred_selector = bool(requested and probe is None)
            if requested and current:
                if probe is not None:
                    choices = adapter.selector_choices(
                        probe["name"], "data_type", probe["data_type"]
                    )
                    if any(choices.count(type_context.selector_name(dtype)) != 1 for dtype in requested):
                        raise BridgeError(
                            "Requested type is unavailable/ambiguous in the IDE selector."
                        )
                    again = observe()
                    if any(
                        again[k] != before[k]
                        for k in ("source", "variables", "native_sha256", "modified")
                    ):
                        raise BridgeError("Type-selector preflight changed the document.")
            for op in operations:
                type_context.check(context)
                if interface_resize:
                    assert_hash(target, expected.lower())
                    if adapter.read().source.decode("utf-8") != expected_body or adapter.grid() != current:
                        raise BridgeError("FB body or declaration grid changed before interface edit.")
                if op["op"] == "add":
                    new_row_number = str(len(current) + 1)
                    actual = adapter.set_cell(
                        "#row:" + new_row_number, "name", "", op["name"]
                    )
                    if actual[:-1] != current or len(actual) != len(current) + 1:
                        raise BridgeError(
                            "Variable addition changed existing rows/count."
                        )
                    new_row = actual[-1]
                    if (
                        new_row["name"] != op["name"]
                        or new_row["category"] != "VAR"
                        or new_row["data_type"] != "BOOL"
                        or new_row["retention"] != "不保持"
                        or new_row["initial_value"] != "OFF"
                        or new_row["comment"] != ""
                    ):
                        raise BridgeError(
                            "New variable defaults differ from the supported VAR BOOL profile."
                        )
                    current = actual
                    if deferred_selector:
                        # A new FB has no declaration to inspect. The verified
                        # first name creates AutoShop's VAR/BOOL default; probe
                        # its real selector before category/type changes. If a
                        # type is missing, retain this known partial buffer and
                        # stop; never claim no modification or repeat the add.
                        choices = adapter.selector_choices(op['name'], 'data_type', 'BOOL')
                        if any(choices.count(type_context.selector_name(dtype)) != 1 for dtype in requested):
                            raise BridgeError('Requested type is unavailable/ambiguous after first variable creation.')
                        observed = observe()
                        if (observed['variables'] != current or observed['source'] != before['source']
                                or observed['native_sha256'] != before['native_sha256'] or not observed['modified']):
                            raise BridgeError('First-variable selector changed the verified buffer.')
                        type_context.check(context)
                        deferred_selector = False
                    if op["category"] != "VAR":
                        desired = copy.deepcopy(current)
                        desired[-1]["category"] = op["category"]
                        actual = adapter.set_cell(
                            op["name"], "category", "VAR", op["category"]
                        )
                        if op["category"] == "INOUT":
                            # References have no editable independent initializer.
                            desired[-1].update(
                                initial_raw=actual[-1]["initial_raw"],
                                initial_value=actual[-1]["initial_value"],
                            )
                        if actual != desired:
                            raise BridgeError(
                                "FB category full-table readback differs."
                            )
                        current = actual
                    if op["data_type"] != "BOOL":
                        desired = copy.deepcopy(current)
                        desired[-1]["data_type"] = op["data_type"]
                        actual = adapter.set_cell(
                            op["name"], "data_type", "BOOL", op["data_type"]
                        )
                        scalar=type_context.descriptor(op['data_type'])
                        array=type_context.array_descriptor(op['data_type'])
                        if array is not None:
                            if not type_context.array_ui_type_matches(array,actual[-1]['data_type']):
                                raise BridgeError('ARRAY selection returned a different element type or dimensions.')
                            desired[-1]['data_type']=actual[-1]['data_type']
                        if scalar is not None and scalar.code==2048:
                            allowed_types=(scalar.canonical,'STRING') if scalar.string_length==STRING_DEFAULT_LENGTH else (scalar.canonical,)
                            if actual[-1]['data_type'] not in allowed_types:
                                raise BridgeError('STRING type/length selection returned an unexpected display type.')
                            desired[-1]['data_type']=actual[-1]['data_type']
                        # V4.11.0.5 normalizes newly selected project FB names
                        # to uppercase. Accept only that observed spelling or
                        # the exact selector name; all other row fields remain
                        # part of the full-table comparison.
                        if (context["types"].get(op["data_type"], {}).get("code") in (256, "ide_resolved")
                                and actual[-1]["data_type"] == op["data_type"].upper()):
                            desired[-1]["data_type"] = op["data_type"].upper()
                        if (
                            op["data_type"] in ("INT", "DINT")
                            and op["category"] != "INOUT"
                        ):
                            desired[-1].update(initial_value="0", initial_raw="0")
                        else:
                            desired[-1].update(
                                initial_raw=actual[-1]["initial_raw"],
                                initial_value=actual[-1]["initial_value"],
                            )
                        if actual != desired:
                            raise BridgeError(
                                "FB integer type/default full-table readback differs."
                            )
                        current = actual
                    subops = [
                        dict(
                            name=op["name"],
                            field=f,
                            expected=current[-1][f],
                            value=op[f],
                        )
                        for f in ("initial_value", "comment")
                        if op[f] is not None and current[-1][f] != op[f]
                    ]
                else:
                    subops = [op]
                for item in subops:
                    if item["field"] == "data_type" and item["expected"] == item["value"]:
                        continue
                    desired = copy.deepcopy(current)
                    row = next(r for r in desired if r["name"] == item["name"])
                    row[item["field"]] = item["value"]
                    if item["field"] == "initial_value":
                        row["initial_raw"] = item["value"]
                    if item["field"] == "data_type" and item["expected"] != item["value"]:
                        wanted = resize_type(item["expected"], item["value"])
                        row.update(initial_raw="", initial_value="..." if wanted.code == 128 else "")
                    if desired == current:
                        continue
                    if deferred_sets:
                        write_cell(
                            item["name"], item["field"], item["expected"], item["value"]
                        )
                    else:
                        old = item["expected"]
                        if item["field"] == "data_type":
                            old = next(r["data_type"] for r in current if r["name"] == item["name"])
                        actual = adapter.set_cell(item["name"], item["field"], old, item["value"])
                        if item["field"] == "data_type" and item["value"] == "STRING<128>" and actual:
                            visible = next((r["data_type"] for r in actual if r["name"] == item["name"]), None)
                            if visible == "STRING":
                                row["data_type"] = visible
                        if actual != desired:
                            raise BridgeError(
                                "Full variable table readback differs after edit."
                            )
                    current = desired
                    if item["field"] == "name":
                        actual_body = adapter.read().source.decode("utf-8")
                        replacements = _body_rename(expected_body, actual_body, item["expected"], item["value"])
                        rename_readback.append(dict(before=item["expected"], after=item["value"],
                                                    body_identifier_replacements=replacements))
                        expected_body = actual_body
                if not ladder and adapter.read().source.decode("utf-8") != expected_body:
                    raise BridgeError("Variable edit unexpectedly changed body.")
                assert_hash(target, expected.lower())
                type_context.check(context)
            after = observe()
            if after["variables"] != current or after["source"] != expected_body:
                raise BridgeError("Full variable table readback differs after edits.")
            if not after["modified"]:
                raise BridgeError("Variable readback/dirty state verification failed.")
            if local_types:
                names = {op["name"] for op in operations if op["op"] == "add" and op["data_type"] in local_types}
                local_readback = [dict(name=row["name"], editor_type=row["data_type"])
                                  for row in current if row["name"] in names]
            write_json_new(saved / "editor_expected.json", after)
            result = dict(
                status="variables_updated_not_saved",
                target=str(target),
                backup=str(saved),
                variable_count=len(current),
                opened=opened,
                requires_manual_save=True,
                autoshop_compile_verified=False,
                initialization_scope="scalar_exact; complex IDE defaults recorded as opaque, display previews may differ",
            )
            if rename_requested:
                result.update(rename_scope=rename_scope, renames=rename_readback,
                              protected_backups=protected_backups)
            if protected is not None:
                check_protected(raw)
            if local_readback:
                result["local_instances"] = local_readback
            if resizing:
                result.update(declaration_type_changes=resize_preview, compile_pending=True)
            if any(row.get("code") == "ide_resolved" for row in context["types"].values()):
                result["named_type_resolution"] = "IDE selector confirmed; native descriptor awaits save/readback"
            if system_types:
                result.update(vendor_system_types=system_types, system_type_selector_verified=True)
            if save:
                assert_hash(target, expected.lower())
                type_context.check(context)
                phase = "save_dispatch"
                if interface_resize:
                    def guard_interface():
                        type_context.check(context)
                        actual = observe()
                        if any(actual[k] != v for k, v in after.items() if k != "observed_at"):
                            raise BridgeError("FB interface buffer changed before save.")
                        assert_hash(target, expected.lower())
                    adapter.save(before_dispatch=guard_interface)
                else:
                    adapter.save()
                phase = "saved_readback"
                if ladder:
                    observed = observe()
                    if observed["modified"] or observed["variables"] != current:
                        raise BridgeError("The saved LD FB declarations differ from the verified editor buffer.")
                    new_hash = observed["native_sha256"]
                    new_raw = assert_hash(target, new_hash)
                    new_obj = parse_ladder_declarations(new_raw)
                    assert_native_variables(new_obj, current)
                    native_validation = verify_native_preserved(raw, new_raw, operations, context["types"], current,
                                                                 ladder=True)
                else:
                    new_hash = verify_saved(adapter, target, after)
                    new_raw = assert_hash(target, new_hash)
                    if interface_resize and not rename_requested and new_raw != resize_candidate:
                        raise BridgeError("Saved FB interface differs from the complete native candidate.")
                    native_validation = verify_native_preserved(
                        raw, new_raw, operations, context["types"], current,
                        expected_source=expected_body.encode("utf-8") if rename_requested else None,
                    )
                    new_obj = parse(new_raw)
                type_context.check(context)
                check_protected(new_raw)
                named_arrays={op['name'] for op in operations if op['op']=='add'
                              and type_context.structure_array(op['data_type']) is not None}
                if named_arrays:
                    result['array_initialization']=dict(scope='native initial CString equals frozen actual complete UI hidden field; no default-grammar generation',
                        native=[v.as_dict(i) for i,v in enumerate(new_obj.variables) if v.name in named_arrays],
                        editor=[row for row in current if row['name'] in named_arrays])
                if "named_type_resolution" in result:
                    result["named_type_resolution"] = dict(
                        status="native_verified", variables=[
                            dict(name=v.name, data_type=v.type_text, type_code=v.type_code)
                            for v in new_obj.variables[len(before["variables"]):]
                        ],
                    )
                if local_readback:
                    native_instances = {row.name: row for row in new_obj.variables}
                    for item in local_readback:
                        row = native_instances[item["name"]]
                        item.update(native_type=row.type_text, type_code=row.type_code)
                write_json_new(
                    saved / "native_added_variables.json",
                    dict(
                        schema=1,
                        variables=[
                            v.as_dict(i)
                            for i, v in enumerate(new_obj.variables)
                            if i >= len(before["variables"])
                        ],
                        initialization_scope="IDE default for complex variables; raw preview is not native equality",
                    ),
                )
                result.update(
                    status="variables_saved",
                    sha256=new_hash,
                    requires_manual_save=False,
                    native_validation=native_validation,
                )
                if close_after:
                    phase = "close"
                    adapter.close()
                    result["status"] = "variables_saved_closed"
            write_json_new(saved / "variable_result.json", result)
            return result
        except (OSError, BridgeError) as exc:
            if rename_requested or local_types:
                try:
                    native_hash = sha256(target.read_bytes())
                except OSError:
                    native_hash = None
                evidence = (dict(verified_buffer_renames=rename_readback) if rename_requested
                            else dict(verified_buffer_local_instances=local_readback))
                raise FormatRejection(str(exc), code="editor_fb_rename_partial" if rename_requested
                                      else "editor_ld_fb_local_instance_partial",
                                      context=dict(phase=phase, target=str(target), backup=str(saved),
                                                   native_sha256=native_hash, baseline_sha256=expected.lower(),
                                                   **evidence)) from exc
            raise BridgeError(
                "{} Variable buffer or saved file may have changed; inspect AutoShop. Backup: {}".format(
                    exc, saved
                )
            ) from exc
