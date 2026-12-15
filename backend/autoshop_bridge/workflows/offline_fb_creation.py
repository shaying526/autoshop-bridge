"""Closed-project creation with explicit planning and durable recovery evidence."""

import json
import os
import stat
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import fb, fc, ladder_network, st, structure, tables
from autoshop_bridge.projects import inventory, litest_registration
from autoshop_bridge.projects.offline_guard import error_code, exclusive_project_file, read_locked
from autoshop_bridge.workflows.offline import _no_links, _outside, _registered, _seal, _verify

_OBJECTS = {
    litest_registration.PROFILE: ("fb", "comment", ".FB", "81", "7"),
    litest_registration.ST_PROFILE: ("st", "source", ".ST", "80", "1"),
    litest_registration.LD_PROFILE: ("ld", "initial_network", ".LD", "1", "1"),
    litest_registration.LD_FB_PROFILE: ("ld_fb", "initial", ".FB", "45", "7"),
    litest_registration.FC_PROFILE: ("fc", "source", ".FC", "82", "8"),
    litest_registration.STRUCTURE_PROFILE: ("stru", "members", ".stru", "31", "3"),
    litest_registration.GVT_PROFILE: ("gvt", "initial", ".gvt", "30", "3"),
}


def _project(path):
    _no_links(path)
    hcp = inventory.select_project(Path(path))
    if inventory.select_project(hcp.parent) != hcp:
        raise BridgeError("Expected one exact HCP in the project directory.")
    return hcp


def _snapshot(hcp, locked, *, ignored=(), digest_file=None):
    """Hash all regular project files. The HCP/folder bytes use their held handles."""
    root = hcp.parent
    hashes = {}
    for path in sorted(root.rglob("*")):
        _no_links(path)
        if path in ignored:
            continue
        if path.is_dir():
            continue
        if not path.is_file():
            raise BridgeError("Unexpected project entry: {}".format(path))
        name = path.relative_to(root).as_posix()
        if name in locked:
            hashes[name] = storage.sha256(locked[name])
        elif digest_file is not None:
            hashes[name] = digest_file(path)
        else:
            hashes[name] = storage.sha256(inventory.bounded_read(path))
    if len({name.casefold() for name in hashes}) != len(hashes):
        raise BridgeError("Project filenames collide under casefold comparison.")
    return hashes


def _comment_body(comment):
    if not isinstance(comment, str) or any(ord(c) < 32 for c in comment) or "*)" in comment or "(*" in comment:
        raise BridgeError("Provide one line of plain comment text without delimiters.")
    try:
        source = ("(* " + comment + " *)").encode("utf-8") if comment else b""
    except UnicodeError as exc:
        raise BridgeError("Invalid UTF-8 comment text.") from exc
    if len(source) > 4096:
        raise BridgeError("Initial FB comment exceeds 4096 UTF-8 bytes.")
    return source


def _candidates(hcp, original, files, name, initial, stamp, profile):
    kind, _, extension, _, _ = _OBJECTS[profile]
    if not isinstance(name, str):
        raise BridgeError("Expected a valid new object name.")
    actual_name = litest_registration.subprogram_name(name) if kind in ("st", "ld") else name
    filename = actual_name + extension
    if any(Path(path).parent == Path(".") and Path(path).stem.casefold() == actual_name.casefold()
           for path in files):
        raise ConflictError("An existing root file already uses the requested name.")
    registered = _registered(hcp.parent, original[hcp.name])
    if kind in ("st", "ld"):
        if kind == "st" and not isinstance(initial, str):
            raise BridgeError("Expected a UTF-8 ST initial body.")
        raw_hcp, raw_folder, row_id, pou_id = litest_registration.add_subprogram(
            original[hcp.name], original["folder.txt"], name, stamp, ladder=kind == "ld")
        registration = dict(registration_id=row_id, pou_id=pou_id)
        if kind == "st":
            native = st.new_subprogram(initial.encode("utf-8"))
        elif initial is None:
            native = ladder_network.new_subprogram()
        else:
            if not isinstance(initial, dict) or set(initial) != {"contact", "source"}:
                raise BridgeError("Initial LD EXECUTE requires an exact contact and source.")
            row, col = ladder_network.FIRST_EXECUTE_POSITION
            raw_hcp, reference = litest_registration.add_subprogram_execute(raw_hcp, row_id, row, col, stamp)
            native, execute = ladder_network.new_subprogram_with_execute(initial["contact"], initial["source"], reference)
            litest_registration.verify_execute_rows(inventory.registration(raw_hcp), row_id,
                                                     {reference: (row, col)}, program_type="1")
            registration["execute"] = execute
    elif kind == "fc":
        if not isinstance(initial, str):
            raise BridgeError("Expected a UTF-8 FC initial body.")
        raw_hcp, raw_folder, row_id = litest_registration.add_fc(original[hcp.name], original['folder.txt'], name, stamp)
        native = fc.new_litest(name, initial.encode('utf-8'))
        observed = fc.parse(native)
        if (observed.program_name != (name if initial else "") or observed.source.decode('utf-8') != initial
                or observed.variables or observed.line_table_count):
            raise BridgeError("New FC candidate did not match the expected name, body and empty interface.")
        registration = dict(registration_id=row_id)
    elif kind == "stru":
        raw_hcp, raw_folder, row_id = litest_registration.add_structure(
            original[hcp.name], original["folder.txt"], name, stamp)
        definitions = {Path(relative).stem: inventory.bounded_read(hcp.parent / relative)
                       for relative, row in registered.items() if row["file_type_raw"] == "31"
                       and row["program_type_raw"] == "3" and Path(relative).suffix.lower() == ".stru"}
        native = structure.new_definition(name, initial, definitions)
        registration = dict(registration_id=row_id, member_count=len(initial))
    elif kind == 'gvt':
        if initial is not None:
            raise BridgeError('Empty global table creation accepts only its name.')
        raw_hcp, raw_folder, row_id = litest_registration.add_gvt(original[hcp.name], original['folder.txt'], name, stamp)
        native = tables.new_empty_gvt()
        default = '变量表.gvt'
        baseline = registered.get(default)
        if baseline is None:
            raise BridgeError('No observed default global table registration.')
        table = tables.parse(inventory.bounded_read(hcp.parent/default), 'gvt')
        if table.raw[:table.count_offset] + bytes(4) != native:
            raise BridgeError('Unobserved default global table header.')
        registration = dict(registration_id=row_id)
    elif kind == "ld_fb":
        if initial is not None:
            raise BridgeError("Blank LD FB creation accepts only the object name.")
        raw_hcp, raw_folder, row_id, _ = litest_registration.add_ld_fb(
            original[hcp.name], original["folder.txt"], name, stamp)
        native = ladder_network.new_fb(actual_name)
        registration = dict(registration_id=row_id)
    else:
        raw_hcp, raw_folder, row_id, archive_62 = litest_registration.add_litest(
            original[hcp.name], original["folder.txt"], name, stamp)
        native = fb.new_litest(name, _comment_body(initial), archive_62=archive_62)
        registration = dict(registration_id=row_id)
    return {filename: native, "folder.txt": raw_folder, hcp.name: raw_hcp}, filename, registration


def plan(project, name, comment, output):
    return _plan(project, name, comment, output, litest_registration.PROFILE)


def plan_ld_fb(project, name, output):
    return _plan(project, name, None, output, litest_registration.LD_FB_PROFILE)


def plan_gvt(project, name, output):
    return _plan(project, name, None, output, litest_registration.GVT_PROFILE)


def _initial_source(source_file, label):
    source = ""
    if source_file is not None:
        _no_links(source_file)
        try:
            source = inventory.bounded_read(storage.regular_file(Path(source_file))).decode("utf-8")
        except UnicodeError as exc:
            raise BridgeError("Initial {} does not contain valid UTF-8 text.".format(label)) from exc
    return source


def plan_subprogram(project, name, output, source_file=None):
    return _plan(project, name, _initial_source(source_file, "ST"), output, litest_registration.ST_PROFILE)


def plan_fc(project, name, output, source_file=None):
    return _plan(project, name, _initial_source(source_file, "FC"), output, litest_registration.FC_PROFILE)


def plan_ld_subprogram(project, name, output, execute_source_file=None, execute_contact=None):
    initial = None
    if execute_source_file is not None:
        _no_links(execute_source_file)
        try:
            source = inventory.bounded_read(storage.regular_file(Path(execute_source_file))).decode("utf-8")
        except UnicodeError as exc:
            raise BridgeError("Initial LD EXECUTE source must be UTF-8.") from exc
        initial = dict(source=source, contact="M8000" if execute_contact is None else execute_contact)
    elif execute_contact is not None:
        raise BridgeError("--execute-contact requires --execute-source-file.")
    return _plan(project, name, initial, output, litest_registration.LD_PROFILE)


def plan_structure(project, name, members_file, output):
    _no_links(members_file)
    try:
        members = json.loads(inventory.bounded_read(storage.regular_file(Path(members_file))).decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError("Expected a UTF-8 JSON list of initial structure members.") from exc
    return _plan(project, name, members, output, litest_registration.STRUCTURE_PROFILE)


def _plan(project, name, initial, output, profile):
    kind, initial_key, _, _, _ = _OBJECTS[profile]
    hcp = _project(project)
    folder = hcp.parent / "folder.txt"
    _no_links(folder)
    output = _outside(output, hcp.parent)
    stamp = datetime.now().strftime(litest_registration.STAMP_FORMAT)
    with exclusive_project_file(hcp) as hcp_handle, exclusive_project_file(folder) as folder_handle:
        original = {hcp.name: read_locked(hcp_handle), folder.name: read_locked(folder_handle)}
        files = _snapshot(hcp, original)
        candidates, filename, registration = _candidates(hcp, original, files, name, initial, stamp, profile)
        if _snapshot(hcp, original) != files:
            raise ConflictError("Project changed during object creation preflight.")
        expected = {key: storage.sha256(data) for key, data in candidates.items()}
        content = {initial_key: initial}
        value = _seal(dict(schema=1, profile=profile, project=str(hcp), name=name, stamp=stamp,
                           files=files, candidates=expected, **content, **registration))
        storage.write_json_new(output, value)
    result = dict(status="offline_{}_ready".format(kind), plan_file=str(output),
                  plan_sha256=storage.sha256(output.read_bytes()), protected_files=len(files),
                  candidate_sha256=expected, **registration)
    if kind != "fb":
        result["actual_name"] = Path(filename).stem
    return result


def _write_existing(stream, data):
    stream.seek(0)
    if stream.write(data) != len(data):
        raise BridgeError("Incomplete write to guarded registration file.")
    stream.truncate()
    stream.flush()
    os.fsync(stream.fileno())
    if read_locked(stream) != data:
        raise BridgeError("Guarded registration file failed complete readback.")


def _observed_files(hcp, candidates, files, handles):
    states = {}
    for name, expected in candidates.items():
        path = hcp.parent / name
        try:
            raw = read_locked(handles[name]) if name in handles else inventory.bounded_read(path)
        except FileNotFoundError:
            states[name] = {"state": "absent"}
        except (BridgeError, OSError) as exc:
            states[name] = {"state": "unreadable", "error": str(exc)}
        else:
            digest = storage.sha256(raw)
            state = "candidate" if raw == expected else "original" if digest == files.get(name) else "other"
            states[name] = {"state": state, "sha256": digest}
    return states


def publish_registered_bodies(hcp, candidates, target_types, originals, files, handles, locks, result, *, edited_tables=()):
    """Publish new native bodies before their folder/HCP links on exclusive handles."""
    attempted = []
    try:
        for name in target_types:
            target = hcp.parent / name
            storage.write_new(target, candidates[name])
            handles[name] = locks.enter_context(exclusive_project_file(target))
            if read_locked(handles[name]) != candidates[name]:
                raise ConflictError("New native object changed before registration: " + name)
        for name in (*edited_tables, "folder.txt", hcp.name):
            attempted.append(name)
            _write_existing(handles[name], candidates[name])
        current = {name: read_locked(stream) for name, stream in handles.items()}
        entries = _registered(hcp.parent, current[hcp.name])
        for name, (file_type, program_type) in target_types.items():
            entry = entries.get(name, {})
            if (entry.get("name"), entry.get("file_type_raw"), entry.get("program_type_raw")) != (
                    Path(name).stem, file_type, program_type):
                raise ConflictError("Created object registration differs: " + name)
        if _snapshot(hcp, current) != dict(files, **{name: storage.sha256(raw) for name, raw in candidates.items()}):
            raise ConflictError("Created object, registration or non-target file readback differs.")
        result["non_targets_verified"] = True
    except (OSError, BridgeError) as exc:
        # Retain newly created objects for a hash-bound recovery instead of deleting them.
        failures = {}
        for name in reversed(attempted):
            try:
                _write_existing(handles[name], originals[name])
            except (OSError, BridgeError) as recovery_error:
                failures[name] = str(recovery_error)
        result.update(status="stopped", error=str(exc), error_code=error_code(exc), rollback_errors=failures)
    result["landed"] = _observed_files(hcp, candidates, files, handles)
    result["pair_verified"] = result["non_targets_verified"] and all(
        item["state"] == "candidate" for item in result["landed"].values())
    if result["status"] == "stopped" and any(item["state"] not in ("original", "absent")
                                             for item in result["landed"].values()):
        result["status"] = "partial"


def apply(plan_file, expected_plan_sha256, backup_root, *, profile=litest_registration.PROFILE):
    kind, initial, _, file_type, program_type = _OBJECTS[profile]
    _no_links(plan_file)
    plan_file = storage.regular_file(Path(plan_file))
    raw_plan = storage.assert_hash(plan_file, expected_plan_sha256)
    value = storage.read_json(plan_file)
    if plan_file.read_bytes() != raw_plan:
        raise ConflictError("Object creation plan changed during read.")
    _verify(value)
    keys = {"schema", "profile", "project", "name", initial, "stamp", "files", "candidates",
            "registration_id", "integrity_sha256"}
    if kind in ("st", "ld"):
        keys.add("pou_id")
    if kind == "ld" and value.get(initial) is not None:
        keys.add("execute")
    if kind == "stru":
        keys.add("member_count")
    if (set(value) != keys or value["schema"] != 1
            or value["profile"] != profile or not isinstance(value["project"], str)
            or not Path(value["project"]).is_absolute()):
        label = {"stru": "structure", "ld": "LD", "ld_fb": "LD FB"}.get(kind, "LiteST")
        raise BridgeError("Unsupported {} creation plan.".format(label))
    hcp = _project(value["project"])
    if str(hcp) != value["project"]:
        raise ConflictError("Object creation project path differs.")
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    folder = hcp.parent / "folder.txt"
    _no_links(folder)
    for path in (hcp, folder):
        if not path.stat().st_mode & stat.S_IWRITE:
            raise BridgeError("Registration file is read-only: {}".format(path))
    with ExitStack() as locks:
        handles = {path.name: locks.enter_context(exclusive_project_file(path, writable=True)) for path in (hcp, folder)}
        original = {name: read_locked(stream) for name, stream in handles.items()}
        files = _snapshot(hcp, original)
        if files != value["files"]:
            raise ConflictError("Project files differ from the reviewed object creation plan.")
        candidates, filename, registration = _candidates(hcp, original, files, value["name"], value[initial],
                                                          value["stamp"], profile)
        hashes = {name: storage.sha256(raw) for name, raw in candidates.items()}
        if hashes != value["candidates"] or any(value[key] != content for key, content in registration.items()):
            raise ConflictError("Rebuilt object creation candidates differ from the plan.")
        target = hcp.parent / filename
        run = backup_root / ("offline-{}-{}".format(kind, uuid.uuid4().hex))
        run.mkdir(parents=True)
        reason = {"ld": "offline_ld_create", "ld_fb": "offline_ld_fb_create",
                  "stru": "offline_structure_create"}.get(kind, "offline_litest_create")
        backups = {name: str(storage.create_backup(hcp.parent / name, raw, run, reason, hashes[name]))
                   for name, raw in original.items()}
        storage.write_new(run / "plan.json", raw_plan)
        storage.write_json_new(run / "intent.json", dict(project=str(hcp), absent_before=filename,
                              backups=backups, candidate_sha256=hashes, plan_sha256=expected_plan_sha256))
        if _snapshot(hcp, original) != files:
            raise ConflictError("Project changed while preparing object creation backups.")

        result = dict(status="offline_{}_created".format(kind), project=str(hcp),
                      native_path=str(target), backup_run=str(run), non_targets_verified=False, **registration)
        if kind != "fb":
            result["actual_name"] = target.stem
        publish_registered_bodies(hcp, candidates, {filename: (file_type, program_type)}, original, files,
                                  handles, locks, result)
        try:
            receipt = run / "receipt.json"
            storage.write_json_new(receipt, result)
            result["receipt"] = str(receipt)
        except (OSError, BridgeError) as exc:
            result.update(status="partial", receipt_error=str(exc))
        return result
