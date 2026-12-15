"""Explicit disk-only project workspace workflow; no public service integration.

Existing registered targets and their qualified GVT monitor companions are
eligible. HCPP never establishes write authority. Every batch retains an
exclusive HCP handle and backs up every baseline file before replacement.
The receipt records multi-file progress and backups for explicit recovery.
"""

import os
import json
import stat
import xml.etree.ElementTree as ET
import tempfile
import uuid
from collections import Counter
from pathlib import Path

from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge import storage
from autoshop_bridge.formats import fb, fc, st, tables, instances, declaration_delete, gvt_monitor
from autoshop_bridge.formats.offline_source import (
    ST_FOLD_ROWS_V1, FB_PRESERVE_ROWS_V1, rebuild_fold_row_st, rebuild_preserved_row_fb,
    FC_ZERO_ROWS_V1, rebuild_zero_row_fc,
)
from autoshop_bridge.formats.offline_variables import rebuild_fb, validate_ladder_addition, FBInstanceType, SystemStructureInput
from autoshop_bridge.formats.scalar_types import descriptor
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.projects import inventory, deletion_preflight
from autoshop_bridge.projects.offline_guard import exclusive_hcp, OfflineProjectUnavailable, error_code
from autoshop_bridge.projects.identifiers import easy522_soft_element, precheck_addition_names, require_new_identifier

NATIVE_SUFFIXES = {".st", ".fb", ".fc", ".ld", ".stru", ".gvt", ".fbi", ".fci", ".svt"}
LADDER_OPERATIONS_LIMIT = 100


def _digest(value):
    return storage.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf8"))


def _seal(value):
    return dict(value, integrity_sha256=_digest(value))


def _verify(value):
    payload = {k: v for k, v in value.items() if k != "integrity_sha256"}
    if value.get("integrity_sha256") != _digest(payload):
        raise ConflictError("Offline metadata integrity changed.")


def _no_links(path):
    for candidate in [Path(path).absolute(), *Path(path).absolute().parents]:
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise BridgeError("Reparse-point and linked paths are unsupported.")
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise BridgeError("Files with multiple hard links are unsupported.")


def _inside(path, root):
    return path == root or root in path.parents


def _outside(path, project):
    _no_links(path)
    path = Path(path).resolve()
    if _inside(path, project):
        raise BridgeError("Workspace and backups must be outside the project.")
    return path


def _member(project, name):
    parts = inventory.member_path(name)
    path = project.joinpath(*parts)
    _no_links(path)
    for parent in [path, *path.parents]:
        if parent == project:
            break
        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
            raise BridgeError("Linked project paths are unsupported.")
    path = path.resolve(strict=True)
    if not _inside(path, project) or not path.is_file():
        raise BridgeError("Expected an existing project file within the selected project.")
    return path


def _registered(project, hcp_bytes):
    root = inventory.registration(hcp_bytes)
    entries = {}
    for node in root.findall("file"):
        name = node.findtext("FileName") or ""
        if not name:
            continue  # Explicitly captured by _nonfile_registration, never a target.
        try:
            path = project.joinpath(*inventory.member_path(name))
            _no_links(path)
            path = path.resolve()
            if not _inside(path, project):
                raise BridgeError("Registered filename escapes project.")
            if path.exists():
                path = _member(project, name)
                state = "present"
            else:
                if path.suffix.lower() in NATIVE_SUFFIXES | {".hcp", ".hcpp"}:
                    raise BridgeError("Missing registered native/type dependency.")
                state = "missing_config"
        except (OSError, BridgeError) as exc:
            raise BridgeError("Registered file unavailable or unsafe: {!r}: {}".format(name, exc)) from exc
        key = path.relative_to(project).as_posix()
        if any(k.casefold() == key.casefold() for k in entries):
            raise BridgeError("Duplicate registration filename.")
        entries[key] = {"file": key, "name": node.findtext("Caption"),
                        "file_type_raw": node.findtext("FileType"),
                        "program_type_raw": node.findtext("ProgType"), "state": state}
    return entries


def _nonfile_registration(hcp_bytes):
    return [dict(registration_id=node.get("id"), name=node.findtext("Caption"),
                 file_type_raw=node.findtext("FileType"), program_type_raw=node.findtext("ProgType"),
                 reason="no_standalone_filename", registration_xml=ET.tostring(node, encoding="unicode"))
            for node in inventory.registration(hcp_bytes).findall("file") if not node.findtext("FileName")]


def _gvt_monitor_files(project, registered):
    companions = {}
    registered_names = {name.casefold() for name in registered}
    for name, row in registered.items():
        if row["state"] != "present" or Path(name).suffix.lower() != ".gvt":
            continue
        companion = Path(name).with_suffix(".csv").as_posix()
        if companion.casefold() in registered_names:
            continue  # Separately registered files retain their own authority.
        path = project / companion
        _no_links(path)
        if path.exists():
            _member(project, companion)
            companions[name] = companion
    return companions


def _names(project, hcp_name, registered, companions=()):
    names = {name for name, row in registered.items() if row["state"] == "present"} | {hcp_name} | set(companions)
    # Also protect unregistered native files; none become write-authorized.
    for path in project.rglob("*"):
        _no_links(path)
        if path.is_file() and path.suffix.lower() in NATIVE_SUFFIXES:
            names.add(_member(project, path.relative_to(project).as_posix()).relative_to(project).as_posix())
    if len({name.casefold() for name in names}) != len(names):
        raise BridgeError("Protected project filenames collide under casefold comparison.")
    return sorted(names)


def _assert_baseline(manifest, expected=None, locked_hcp=None):
    project = Path(manifest["project"])
    hcp_name = manifest["hcp"]
    current_hcp = locked_hcp if locked_hcp is not None else inventory.bounded_read(_member(project, hcp_name))
    registered = _registered(project, current_hcp)
    if registered != manifest["registered"]:
        raise ConflictError("Project registration changed.")
    if (_nonfile_registration(current_hcp) != manifest["excluded_nonfile_registration"]
            or sorted(name for name, row in registered.items() if row["state"] == "missing_config") != manifest["declared_missing"]):
        raise ConflictError("Nonfile registration or missing-config state changed.")
    expected = expected or manifest["hashes"]
    companions = manifest.get("gvt_monitor_companions")
    if companions is not None and _gvt_monitor_files(project, registered) != companions:
        raise ConflictError("GVT monitor companion file set changed.")
    if _names(project, hcp_name, registered, (companions or {}).values()) != sorted(expected):
        raise ConflictError("Protected native file set changed.")
    result = {}
    for name, digest in expected.items():
        data = current_hcp if name == hcp_name else inventory.bounded_read(_member(project, name))
        if storage.sha256(data) != digest:
            raise ConflictError("Project baseline changed: {}".format(name))
        result[name] = data
    return result


def export(project, workspace, system_definitions_dir=None):
    """Freeze direct-HCP registration, all registered files and extra native files."""
    selected = Path(project)
    _no_links(selected)
    if selected.is_symlink():
        raise BridgeError("Linked project selection is unsupported.")
    hcp = inventory.select_project(selected)
    directory = hcp.parent
    workspace = _outside(workspace, directory)
    if workspace.exists():
        raise BridgeError("Export requires a new workspace directory.")
    try:
        # The normal shared-read retry preserves Win32 sharing diagnostics
        # that Python's CRT file open can reduce to generic errno 13. It never
        # reads HCPP and cannot override another handle's sharing restrictions.
        raw = inventory._read_hcp(hcp)
    except PermissionError as exc:
        if getattr(exc, "winerror", None) in (32, 33):
            raise OfflineProjectUnavailable("requires_close_entire_project: HCP is shared/locked; close the entire selected project, not only its document tabs.", winerror=exc.winerror) from exc
        raise
    registered = _registered(directory, raw)
    companions = _gvt_monitor_files(directory, registered)
    names = _names(directory, hcp.name, registered, companions.values())
    blobs = {name: raw if name == hcp.name else inventory.bounded_read(_member(directory, name)) for name in names}
    manifest = dict(schema=1, project=str(directory), hcp=hcp.name,
                    registration_source="direct_hcp", registered=registered,
                    gvt_monitor_companions=companions,
                    excluded_nonfile_registration=_nonfile_registration(raw),
                    declared_missing=sorted(name for name, row in registered.items() if row["state"] == "missing_config"),
                    hashes={name: storage.sha256(data) for name, data in blobs.items()}, originals={})
    if system_definitions_dir is not None:
        from autoshop_bridge.projects.system_variables import load_catalog

        definitions_dir = Path(system_definitions_dir).resolve(strict=True)
        _, sources = load_catalog(definitions_dir, inventory.registration(raw).findtext("GCMModal"))
        manifest["system_definitions"] = dict(directory=str(definitions_dir), hashes={
            Path(source["path"]).name: source["sha256"] for source in sources})
        _check_system_sources(manifest)
    workspace.mkdir(parents=True)
    for index, (name, data) in enumerate(blobs.items()):
        snapshot = "original-{}.native".format(index)
        storage.write_new(workspace / snapshot, data)
        manifest["originals"][name] = snapshot
    _assert_baseline(manifest)
    storage.write_json_new(workspace / "workspace.json", _seal(manifest))
    return dict(status="exported", workspace=str(workspace), manifest=str(workspace / "workspace.json"),
                protected_files=len(blobs), registration_source="direct_hcp",
                excluded_nonfile_registration_count=len(manifest["excluded_nonfile_registration"]),
                declared_missing_count=len(manifest["declared_missing"]))


def _load(workspace):
    _no_links(workspace)
    workspace = Path(workspace).resolve(strict=True)
    manifest = storage.read_json(_member(workspace, "workspace.json"))
    _verify(manifest)
    if manifest.get("schema") != 1 or manifest.get("registration_source") != "direct_hcp":
        raise BridgeError("Expected a direct-HCP offline workspace.")
    _validate_manifest(manifest)
    _outside(workspace, Path(manifest["project"]))
    if not isinstance(manifest.get("originals"), dict) or set(manifest["originals"]) != set(manifest["hashes"]):
        raise BridgeError("Incomplete offline original snapshot set.")
    originals = {}
    for name, filename in manifest["originals"].items():
        if not isinstance(filename, str):
            raise BridgeError("Invalid original snapshot filename.")
        originals[name] = inventory.bounded_read(_member(workspace, filename))
        if storage.sha256(originals[name]) != manifest["hashes"][name]:
            raise ConflictError("Offline original snapshot changed.")
    if _registered(Path(manifest["project"]), originals[manifest["hcp"]]) != manifest["registered"]:
        raise ConflictError("Frozen direct-HCP registration differs from manifest.")
    return workspace, manifest


def _validate_manifest(manifest):
    if (not isinstance(manifest.get("project"), str)
            or not Path(manifest["project"]).is_absolute()
            or not isinstance(manifest.get("hcp"), str)
            or Path(manifest["hcp"]).suffix.lower() != ".hcp"
            or not isinstance(manifest.get("hashes"), dict)
            or not isinstance(manifest.get("registered"), dict)
            or manifest["hcp"] not in manifest["hashes"]
            or not isinstance(manifest.get("declared_missing"), list)
            or not isinstance(manifest.get("excluded_nonfile_registration"), list)):
        raise BridgeError("Invalid offline project manifest.")
    if ({name for name, row in manifest["registered"].items() if row.get("state") == "present"} - set(manifest["hashes"])
            or sorted(name for name, row in manifest["registered"].items() if row.get("state") == "missing_config") != manifest["declared_missing"]
            or any(row.get("state") not in {"present", "missing_config"} for row in manifest["registered"].values())):
        raise BridgeError("Invalid present/missing registration state.")
    for name, digest in manifest["hashes"].items():
        if not isinstance(name, str) or not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise BridgeError("Invalid offline baseline identity/hash.")
        inventory.member_path(name)
    if "gvt_monitor_companions" in manifest:
        companions = manifest["gvt_monitor_companions"]
        if (not isinstance(companions, dict)
                or any(table not in manifest["registered"] or Path(table).suffix.lower() != ".gvt"
                       or manifest["registered"][table]["state"] != "present"
                       or companion != Path(table).with_suffix(".csv").as_posix()
                       or companion not in manifest["hashes"]
                       or companion in manifest["registered"]
                       for table, companion in companions.items())):
            raise BridgeError("Invalid GVT monitor companion baseline.")
    if "system_definitions" in manifest:
        item = manifest["system_definitions"]
        if (not isinstance(item, dict) or set(item) != {"directory", "hashes"}
                or not isinstance(item["directory"], str) or not Path(item["directory"]).is_absolute()
                or not isinstance(item["hashes"], dict)
                or set(item["hashes"]) != {"SysVarDef.xml", "SysDataTypeDef.xml"}
                or any(not isinstance(h, str) or len(h) != 64 or any(c not in "0123456789abcdef" for c in h)
                       for h in item["hashes"].values())):
            raise BridgeError("Invalid installed system definition baseline.")


def _check_system_sources(manifest):
    if "system_definitions" not in manifest:
        return
    item = manifest["system_definitions"]
    for name, expected in item["hashes"].items():
        storage.assert_hash(storage.regular_file(Path(item["directory"]) / name), expected)


def _system_requests(entries):
    return [(entry["file"], op) for entry, _ in entries for op in entry.get("variable_operations", [])
            if isinstance(op, dict) and op.get("op") == "add" and op.get("type_kind") == "system_structure"]


def _system_structure_definitions(manifest, blobs, entries, definitions):
    requests = _system_requests(entries)
    if not requests:
        return
    from autoshop_bridge.formats.system_variables import verify_fb_structure_default
    from autoshop_bridge.projects.system_variables import load_catalog

    if "system_definitions" not in manifest:
        raise BridgeError("System structure inputs require offline-export with the installed definitions directory.")
    _check_system_sources(manifest)
    directory = manifest["system_definitions"]["directory"]
    model = inventory.registration(blobs[manifest["hcp"]]).findtext("GCMModal")
    catalog, sources = load_catalog(directory, model)
    hashes = {Path(item["path"]).name: item["sha256"] for item in sources}
    if hashes != manifest["system_definitions"]["hashes"]:
        raise ConflictError("Installed system definition bytes changed during qualification.")
    for target, op in requests:
        sample = op.get("system_sample")
        dtype = op.get("data_type")
        if (Path(target).suffix.lower() != ".fb" or not isinstance(dtype, str)
                or not isinstance(sample, dict) or set(sample) != {"file", "variable"}
                or not all(isinstance(value, str) and value for value in sample.values())):
            raise BridgeError("System structure inputs require a registered LiteST FB sample file and exact variable.")
        if (any(Path(name).suffix.lower() in {".fb", ".stru"} and Path(name).stem.casefold() == dtype.casefold()
                for name in manifest["registered"])
                or any(name.casefold() == dtype.casefold() and not isinstance(value, SystemStructureInput)
                       for name, value in definitions.items())):
            raise BridgeError("Project definition conflicts with installed system structure: " + dtype)
        filename = sample["file"]
        registered = manifest["registered"].get(filename)
        if (not registered or registered["state"] != "present" or Path(filename).suffix.lower() != ".fb"):
            raise BridgeError("System structure sample must be an exact registered FB filename.")
        document = fb.parse(blobs[filename])
        match = [row for row in document.variables if row.name == sample["variable"]]
        if (document.program_name != Path(filename).stem or len(match) != 1 or match[0].type_code != 64
                or match[0].type_text != dtype or match[0].fields != (1, 1, 0xFFFFFFFF, 0)):
            raise BridgeError("Saved system structure sample is not an exact native FB input: " + filename)
        verify_fb_structure_default(match[0].initial_raw, catalog, dtype)
        definition = SystemStructureInput(dtype, match[0].initial_raw)
        if dtype in definitions and definitions[dtype] != definition:
            raise BridgeError("Conflicting saved defaults for installed system structure: " + dtype)
        definitions[dtype] = definition
    _check_system_sources(manifest)


def _changes(workspace, changes_file, manifest):
    _no_links(changes_file)
    changes_file = storage.regular_file(Path(changes_file))
    value = storage.read_json(changes_file)
    if set(value) != {"schema", "targets"} or value["schema"] != 1 or not isinstance(value["targets"], list) or not 1 <= len(value["targets"]) <= 100:
        raise BridgeError("Expected schema=1 and 1..100 explicit targets.")
    entries, seen = [], set()
    for entry in value["targets"]:
        if (not isinstance(entry, dict) or not {"file"} <= set(entry)
                or set(entry) - {"file", "source_file", "source_patch", "variable_operations", "ladder_operations"}
                or not (set(entry) & {"source_file", "source_patch", "variable_operations", "ladder_operations"})):
            raise BridgeError("Expected file and source_file, source_patch, variable_operations or ladder_operations.")
        if "source_patch" in entry and ("source_file" in entry or "ladder_operations" in entry):
            raise BridgeError("An inline source_patch cannot share its target with source_file or ladder_operations.")
        if not isinstance(entry["file"], str) or ("source_file" in entry and not isinstance(entry["source_file"], str)):
            raise BridgeError("Target and source filenames must be text.")
        if "variable_operations" in entry and not isinstance(entry["variable_operations"], list):
            raise BridgeError("Variable operations must be an explicit list.")
        name = "/".join(inventory.member_path(entry["file"]))
        if name not in manifest["registered"] or manifest["registered"][name]["state"] != "present" or name.casefold() in seen:
            raise BridgeError("Target must be uniquely registered with exact filename.")
        if Path(name).suffix.lower() not in {".st", ".fb", ".fc", ".stru", ".gvt", ".fbi", ".ld"}:
            raise BridgeError("Unsupported offline mutation target.")
        if ("variable_operations" in entry and Path(name).suffix.lower() == ".fb"
                and str(manifest["registered"][name]["file_type_raw"]) == "81"):
            from autoshop_bridge.formats.offline_variables import declaration_defaults
            entry = dict(entry, variable_operations=[declaration_defaults(op) for op in entry["variable_operations"]])
        seen.add(name.casefold())
        source = None
        if "source_file" in entry:
            source_path = changes_file.parent.joinpath(*inventory.member_path(entry["source_file"]))
            _no_links(source_path)
            source_path = storage.regular_file(source_path)
            if not _inside(source_path, changes_file.parent):
                raise BridgeError("Source file escapes changes directory.")
            source = inventory.bounded_read(source_path)
            st.validate_program_edit(source)
        entries.append((dict(entry, file=name), source))
    return entries


def _source_patches(manifest, blobs, entries, *, frozen=False):
    """Resolve inline body patches against the same originals used to rebuild the native batch."""
    from autoshop_bridge.formats.native import parse
    from autoshop_bridge.workflows.source import plan_patch

    resolved, previews = [], []
    for entry, source in entries:
        if "source_patch" in entry:
            name = entry["file"]
            suffix = Path(name).suffix.lower()
            row = manifest["registered"][name]
            if (suffix not in (".st", ".fb", ".fc") or "ladder_operations" in entry
                    or inventory.program_language(suffix, row["file_type_raw"], row["program_type_raw"])[0] == "LD"):
                raise BridgeError("Inline source_patch requires a registered LiteST body: " + name)
            patch = entry["source_patch"]
            try:
                original = parse(blobs[name], suffix[1:]).source
                changed, preview = plan_patch(original, patch)
            except BridgeError as exc:
                raise FormatRejection("Source patch rejected for {}: {}".format(name, exc),
                                      code="offline_source_patch_refused",
                                      context=dict(file=name, stage="source_patch")) from exc
            if frozen and source != changed:
                raise ConflictError("Frozen source differs from replayed source patch: " + name)
            source = changed
            previews.append(dict(file=name, schema=patch["schema"], operation_count=len(patch["operations"]),
                                 patch_sha256=_digest(patch), **preview))
        resolved.append((entry, source))
    return resolved, (dict(source_patches=previews) if previews else {})


def check(workspace, changes_file, *, candidate_builder=None):
    workspace, manifest = _load(workspace)
    blobs = _assert_baseline(manifest)
    entries = _changes(workspace, changes_file, manifest)
    return _check_entries(manifest, blobs, entries, candidate_builder=candidate_builder)


def _check_entries(manifest, blobs, entries, *, candidate_builder=None):
    entries, patches = _source_patches(manifest, blobs, entries)
    call_inputs = []
    candidates = _qualify(manifest, blobs, entries, candidate_builder, call_inputs=call_inputs)
    _assert_baseline(manifest)
    result = dict(status="checked", targets=[name for name, _ in candidates],
                protected_files=len(manifest["hashes"]), candidate_built=False,
                qualification="format_type_source_and_namespace_checked", **patches)
    if call_inputs:
        result.update(project_call_inputs=call_inputs, compile_pending=True)
    choices = _instance_type_choices(manifest, entries)
    if choices:
        result.update(instance_type_choices=choices, compile_pending=True,
                      reference_check="not_performed_by_design")
    if _system_requests(entries):
        result["system_type_samples"] = [dict(target=target, data_type=op["data_type"], sample=op["system_sample"])
                                         for target, op in _system_requests(entries)]
    type_changes = _gvt_type_changes(blobs, candidates, entries)
    if type_changes:
        result.update(gvt_type_changes=type_changes, compile_pending=True)
    result.update(_gvt_member_initial_summary(entries))
    result.update(_gvt_rename_summary(entries))
    result.update(_gvt_order_summary(blobs, candidates, entries))
    result.update(_gvt_monitor_summary(manifest, blobs, candidates, entries))
    declaration_changes = _declaration_type_changes(blobs, candidates, entries)
    if declaration_changes:
        result.update(declaration_type_changes=declaration_changes, compile_pending=True)
    if _has_deletions(entries):
        result["deletion_preflight_scope"] = deletion_preflight.SCOPE
        result["qualification"] = "explicit_declaration_targets_checked_compile_pending"
        result.update(reference_check="not_performed_by_design", compile_pending=True, cascade=False)
    return result


def _gvt_type_changes(blobs, candidates, entries):
    from autoshop_bridge.formats.offline_globals import retype_changes

    output = dict(candidates)
    definitions = {Path(name).stem: raw for name, raw in blobs.items() if Path(name).suffix.lower() == ".stru"}
    return [dict(file=entry["file"], **change)
            for entry, _ in entries if Path(entry["file"]).suffix.lower() == ".gvt"
            for change in retype_changes(blobs[entry["file"]], output[entry["file"]],
                                         entry.get("variable_operations", []), definitions)]


def _gvt_rename_summary(entries):
    from autoshop_bridge.formats.offline_globals import name_edits

    changes = [dict(file=entry['file'], before=op['name'], after=op['value'])
               for entry, _ in entries if Path(entry['file']).suffix.lower() == '.gvt'
               for op in name_edits(entry.get('variable_operations', [])) if op['name'] != op['value']]
    if not changes:
        return {}
    return dict(gvt_renames=changes, compile_pending=True, automatic_reference_updates=False,
                explicit_source_targets=[entry['file'] for entry, source in entries if source is not None])


def _gvt_member_initial_summary(entries):
    from autoshop_bridge.formats.offline_globals import structure_initial_edits, structure_initial_review

    changes = [dict(file=entry['file'], **structure_initial_review(op))
               for entry, _ in entries if Path(entry['file']).suffix.casefold() == '.gvt'
               for op in structure_initial_edits(entry.get('variable_operations', ()))]
    return dict(gvt_structure_initial_changes=changes, compile_pending=True) if changes else {}


def _gvt_placements(entry):
    if Path(entry['file']).suffix.lower() != '.gvt':
        return []
    return [op for op in entry.get('variable_operations', [])
            if op.get('op') in ('add', 'move') and isinstance(op.get('name'), str)
            and ('before' in op or 'after' in op)]


def _gvt_monitor_rename(entry):
    operations = entry.get('variable_operations', [])
    return (Path(entry['file']).suffix.lower() == '.gvt' and all(op.get('op') == 'set' for op in operations)
            and any(op.get('field') == 'name' and op.get('expected') != op.get('value') for op in operations))


def _watch_rank_changes(entry):
    if Path(entry['file']).suffix.lower() != '.gvt':
        return []
    return [op['name'] for op in entry.get('variable_operations', [])
            if 'initial_migration' in op]


def _watch_rank_candidate(raw, old_table, new_table, names, definitions=None):
    from autoshop_bridge.formats.array_types import from_gvt_row
    before, after = [tables.parse(source, 'gvt').rows for source in (old_table, new_table)]
    if [row.name for row in before] != [row.name for row in after]:
        raise BridgeError('Apply watch migration separately from declaration order or name changes.')
    shapes, changed = {}, {}
    for old, new in zip(before, after):
        if old.name in names:
            source, target = from_gvt_row(old), from_gvt_row(new)
            if source.element_type != target.element_type:
                changed[old.name] = source.element_type, target.element_type
            shapes[old.name] = (source.dimensions, target.dimensions)
    if len(shapes) != len(names):
        raise BridgeError('Cannot resolve all GVT watch migrations.')
    return gvt_monitor.migrate_coordinates(raw, shapes, types=changed if definitions is not None else None,
                                           definitions=definitions)


def _gvt_monitor_summary(manifest, originals, candidates, entries):
    output = dict(candidates)
    renamed = {entry['file'] for entry, _ in entries if _gvt_monitor_rename(entry)}
    ranks = {entry['file']: _watch_rank_changes(entry) for entry, _ in entries}
    changes = []
    for table, companion in manifest.get('gvt_monitor_companions', {}).items():
        if companion not in output:
            continue
        change = dict(table=table, companion=companion, before_sha256=storage.sha256(originals[companion]),
                      planned_sha256=storage.sha256(output[companion]))
        if ranks.get(table):
            planned, moves = _watch_rank_candidate(originals[companion], originals[table], output[table], ranks[table])
            if planned != output[companion]:
                raise BridgeError('Unexpected monitor contents after coordinate migration.')
            change.update(operation='array_watch_migration', reviewed_rows=moves)
        elif table in renamed:
            change['operation'] = 'rename_default_watch_groups'
        else:
            old = [row.name for row in tables.parse(originals[table], 'gvt').rows]
            _, recovered = gvt_monitor.reconciled_blocks(originals[companion], old)
            if recovered:
                change['recovered_roots'] = recovered
        changes.append(change)
    return dict(gvt_monitor_changes=changes) if changes else {}


def _gvt_monitor_candidates(manifest, originals, candidates, entries, definitions):
    companions = manifest.get('gvt_monitor_companions')
    registered_names = {name.casefold() for name in manifest['registered']}
    output = dict(candidates)
    for entry, _ in entries:
        rename = _gvt_monitor_rename(entry)
        ranks = _watch_rank_changes(entry)
        if not ranks and not rename and not _gvt_placements(entry):
            continue
        table = entry['file']
        old = [row.name for row in tables.parse(originals[table], 'gvt').rows]
        new = [row.name for row in tables.parse(output[table], 'gvt').rows]
        if old == new and not ranks:
            continue
        if companions is None:
            live = _gvt_monitor_files(Path(manifest['project']), manifest['registered'])
            if table in live:
                raise ConflictError('Re-export this GVT workspace to capture its monitor companion: ' + live[table])
            continue
        companion = companions.get(table)
        if companion is None:
            registered_companion = Path(table).with_suffix(".csv").as_posix()
            if not rename and registered_companion.casefold() in registered_names:
                raise BridgeError('A separately registered CSV cannot be written as a GVT monitor companion: '
                                  + registered_companion)
            continue
        try:
            if ranks:
                contents, moves = _watch_rank_candidate(originals[companion], originals[table], output[table], ranks, definitions)
                if not moves or contents == originals[companion]:
                    continue
            else:
                contents = (gvt_monitor.renamed if rename else gvt_monitor.positioned)(originals[companion], old, new)
        except BridgeError as exc:
            raise FormatRejection(str(exc), code='offline_gvt_monitor_layout',
                                  context=dict(getattr(exc, 'context', {}), target=table, companion=companion)) from exc
        if contents is not None:
            output[companion] = contents
    return list(output.items())


def _gvt_order_summary(blobs, candidates, entries):
    output, changes = dict(candidates), []
    for entry, _ in entries:
        name = entry['file']
        placements = _gvt_placements(entry)
        if not placements:
            continue
        original = {row.name: i for i, row in enumerate(tables.parse(blobs[name], 'gvt').rows, 1)}
        planned = {row.name: i for i, row in enumerate(tables.parse(output[name], 'gvt').rows, 1)}
        changes.append(dict(file=name, original_count=len(original), planned_count=len(planned),
                            operations=[dict({key: op[key] for key in ('op', 'name', 'before', 'after') if key in op},
                                             original_ordinal=original.get(op['name']),
                                             planned_ordinal=planned.get(op['name'])) for op in placements]))
    return dict(gvt_order_changes=changes, compile_pending=True) if changes else {}


def _declaration_type_changes(blobs, candidates, entries):
    from autoshop_bridge.formats import fb, fc
    from autoshop_bridge.formats.declaration_types import type_changes

    output = dict(candidates)
    result = []
    for entry, _ in entries:
        name = entry["file"]
        suffix = Path(name).suffix.lower()
        parser = {".fb": fb.parse, ".fc": fc.parse}.get(suffix)
        operations = entry.get("variable_operations", [])
        if not any(op.get("op") == "set" and op.get("field") == "data_type" for op in operations):
            continue
        if parser:
            result.extend(dict(file=name, **change) for change in type_changes(parser(blobs[name]), parser(output[name]), operations))
        elif suffix == ".stru":
            before, after = (tables.parse(raw, "stru") for raw in (blobs[name], output[name]))
            result.extend(dict(file=name, **change) for change in tables.structure_type_changes(before, after, operations))
    return result


def _instance_type_choices(manifest, entries):
    """Describe new record-kind choices without claiming library existence."""
    result = []
    for entry, _ in entries:
        suffix = Path(entry["file"]).suffix.lower()
        if suffix not in (".fb", ".fbi"):
            continue
        for op in entry.get("variable_operations", []):
            if not isinstance(op, dict) or op.get("op") != "add":
                continue
            dtype = op.get("data_type", "")
            matches = [(name, row) for name, row in manifest["registered"].items()
                       if row["state"] == "present" and Path(name).suffix.lower() == ".fb"
                       and Path(name).stem == dtype]
            source = None
            if matches:
                name, row = matches[0]
                if inventory.program_language(".fb", row["file_type_raw"], row["program_type_raw"])[0] == "LD":
                    source = "registered_ld"
            elif "." in dtype and (suffix == ".fbi" or op.get("type_kind") == "function_block"):
                source = "explicit_request"
            if source:
                result.append(dict(target=entry["file"], name=op["name"], data_type=dtype,
                                   type_kind="function_block", type_identity_source=source,
                                   library_existence_checked=False))
    return result


def default_candidate_builder(entry, raw, source, definitions, *, ladder=False):
    suffix = Path(entry["file"]).suffix.lower()
    operations = entry.get("variable_operations", [])
    if any(isinstance(op, dict) and op.get("op") == "delete" for op in operations):
        result = declaration_delete.rebuild(raw, "ld_fb" if ladder else suffix[1:], operations)
        if suffix == ".fb" and source is not None:
            return rebuild_preserved_row_fb(result, source, profile=FB_PRESERVE_ROWS_V1)
        if suffix == ".fc" and source is not None:
            return rebuild_zero_row_fc(result, source, profile=FC_ZERO_ROWS_V1)
        if source is not None:
            raise BridgeError("Deletion source_file is supported only for FB/FC targets.")
        return result
    if suffix == ".fb":
        result = rebuild_fb(raw, entry["variable_operations"], definitions, ladder=ladder) if "variable_operations" in entry else raw
        return rebuild_preserved_row_fb(result, source, profile=FB_PRESERVE_ROWS_V1) if source is not None else result
    if suffix == ".st" and "variable_operations" not in entry and source is not None:
        return rebuild_fold_row_st(raw, source, profile=ST_FOLD_ROWS_V1)
    if suffix == ".fc":
        from autoshop_bridge.formats.fc import name_blank_litest
        from autoshop_bridge.formats.offline_fc import rebuild
        raw = name_blank_litest(raw, Path(entry["file"]).stem)
        result = rebuild(raw, operations, structure_definitions=definitions) if operations else raw
        return rebuild_zero_row_fc(result, source, profile=FC_ZERO_ROWS_V1) if source is not None else result
    if suffix == ".gvt" and source is None and "variable_operations" in entry:
        from autoshop_bridge.formats.offline_globals import rebuild
        return rebuild(raw, entry["variable_operations"], structure_definitions=definitions)
    if suffix == ".fbi" and source is None and "variable_operations" in entry:
        from autoshop_bridge.formats.offline_instances import rebuild
        return rebuild(raw, entry["variable_operations"], definitions)
    if suffix == ".stru" and source is None and "variable_operations" in entry:
        try:
            return tables.parse(raw, "stru").rebuild(entry["variable_operations"], structure_definitions=definitions)
        except UnicodeError as exc:
            raise BridgeError("Invalid Unicode in offline structure declaration.") from exc
    raise BridgeError("No proven default offline builder for this target/operation.")


def _has_deletions(entries):
    return any(isinstance(op, dict) and op.get("op") == "delete"
               for entry, _ in entries for op in entry.get("variable_operations", []))


def _qualify(manifest, blobs, entries, candidate_builder=None, *, call_inputs=None):
    root = inventory.registration(blobs[manifest['hcp']])
    easy522 = (root.findtext('ProjVersion'), root.findtext('GCMModal')) == ('AutoShop V4.12.0.3', 'H6UA16')
    ladder_targets = {
        entry["file"] for entry, _ in entries
        if inventory.program_language(Path(entry["file"]).suffix.lower(),
            manifest["registered"][entry["file"]]["file_type_raw"],
            manifest["registered"][entry["file"]]["program_type_raw"])[0] == "LD"
        and Path(entry["file"]).suffix.lower() == ".fb"
    }
    for entry, source in entries:
        suffix = Path(entry["file"]).suffix.lower()
        if suffix == ".ld" or "ladder_operations" in entry:
            operations = entry.get("ladder_operations")
            if (suffix != ".ld" or not isinstance(operations, list) or not 1 <= len(operations) <= LADDER_OPERATIONS_LIMIT
                    or set(entry) != {"file", "ladder_operations"} or source is not None):
                raise BridgeError("Offline LD targets require only a ladder_operations list of 1..100 operations.")
            if candidate_builder is not None:
                raise BridgeError("Offline ladder operations require the default candidate builder.")
        if entry["file"] in ladder_targets:
            operations = entry.get("variable_operations")
            if source is not None or not operations:
                raise BridgeError("Registered LD FBs accept declaration operations without source_file.")
            for op in operations:
                if (isinstance(op, dict) and op.get("op") == "add"
                        and not (easy522 and op.get("type_kind") == "function_block")):
                    validate_ladder_addition(op)
    deleting = _has_deletions(entries)
    if deleting:
        if candidate_builder is not None:
            raise BridgeError("Declaration deletion requires the exact default candidate builder.")
        for entry, source in entries:
            operations = entry.get("variable_operations", [])
            if any(not isinstance(op, dict) or op.get("op") != "delete" for op in operations):
                raise BridgeError("Mixed delete and add/set batches are unsupported.")
            suffix = Path(entry["file"]).suffix.lower()
            if suffix == ".fc" and source is None and not operations:
                raise BridgeError("Offline FC requires a source_file or variable operations.")
            if source is not None and suffix not in (".st", ".fc") and not operations:
                raise BridgeError("Deletion batch source repair requires an ST/FC source or a deletion target FB.")
    else:
        for entry, source in entries:
            suffix = Path(entry["file"]).suffix.lower()
            if suffix == ".fbi" and (source is not None or not entry.get("variable_operations")):
                raise BridgeError("Offline FBI mutations require variable_operations without source_file.")
            if suffix == ".fc" and source is None and not entry.get("variable_operations"):
                raise BridgeError("Offline FC requires a source_file or variable operations.")
    definitions = {}
    # Only target records determine deletion eligibility; type users and other
    # native languages remain protected bytes for subsequent AutoShop compilation.
    field_only_fbi = (any(Path(entry["file"]).suffix.lower() == ".fbi" and any(
        isinstance(op, dict) and op.get("op") == "set" for op in entry.get("variable_operations", []))
        for entry, _ in entries) and not any(isinstance(op, dict) and (op.get("op") == "add" or (
            Path(entry["file"]).suffix.lower() == ".stru" and op.get("op") == "set"
            and op.get("field") == "data_type"))
        for entry, _ in entries for op in entry.get("variable_operations", [])))
    for name in (() if deleting or field_only_fbi else manifest["registered"]):
        if Path(name).suffix.lower() == ".stru" and manifest["registered"][name]["state"] == "present":
            try:
                definition = tables.parse(blobs[name], "stru")
            except BridgeError:
                continue
            if definition.name in definitions:
                raise BridgeError("Duplicate structure definition identity.")
            definitions[definition.name] = blobs[name]
    # The neutral FB-instance record contains an exact type name and an empty
    # initializer, not a serialization of its dependency graph. Qualify only
    # requested project FB definitions; unrelated LD/unknown bodies stay opaque
    # protected bytes. Syntax, calls and recursive type use belong to compilation.
    requested_fbs = {op["data_type"] for entry, _ in entries
                     if Path(entry["file"]).suffix.lower() in (".fb", ".fbi")
                     for op in entry.get("variable_operations", [])
                     if isinstance(op, dict) and op.get("op") == "add"
                     and isinstance(op.get("data_type"), str)
                     and descriptor(op["data_type"]) is None}
    for dtype in sorted(requested_fbs):
        matches = [(name, row) for name, row in manifest["registered"].items()
                   if row["state"] == "present" and Path(name).suffix.lower() == ".fb"
                   and Path(name).stem.casefold() == dtype.casefold()]
        if not matches:
            requested_as_fb = any(
                isinstance(op, dict) and op.get("op") == "add" and op.get("data_type") == dtype
                and (Path(entry["file"]).suffix.lower() == ".fbi" or op.get("type_kind") == "function_block")
                for entry, _ in entries for op in entry.get("variable_operations", []))
            # A qualified library identifier does not reveal whether it is a
            # structure or FB. Explicit VAR kind / the FBI target selects the
            # already observed FB record format; existence is compiled later.
            if (requested_as_fb and dtype not in definitions and len(dtype.split(".")) > 1
                    and all(part.isidentifier() for part in dtype.split("."))):
                definitions[dtype] = FBInstanceType(dtype, "explicit_request")
            continue  # Scalars/structures or an unsupported name, checked by encoder.
        context = dict(data_type=dtype, definition_files=[name for name, _ in matches])
        if len(matches) != 1 or Path(matches[0][0]).stem != dtype or any(
                name.casefold() == dtype.casefold() for name in definitions):
            raise FormatRejection("Ambiguous or nonexact registered FB type identity.",
                                  code="offline_unsupported_fb_instance", context=context)
        name, row = matches[0]
        language, _ = inventory.program_language(".fb", row["file_type_raw"], row["program_type_raw"])
        try:
            if language == "LD":
                definitions[dtype] = FBInstanceType(dtype, "registered_ld")
                continue
            definition = fb.parse(blobs[name])
            if definition.program_name != dtype:
                raise BridgeError("Registered filename and native FB type identity differ.")
        except BridgeError as exc:
            raise FormatRejection(str(exc), code="offline_unsupported_fb_instance",
                                  context=dict(context, definition_file=name, original_error=str(exc))) from exc
        definitions[dtype] = blobs[name]
    _system_structure_definitions(manifest, blobs, entries, definitions)
    changed_structures = {tables.parse(blobs[entry["file"]], "stru").name.casefold()
                          for entry, _ in entries if Path(entry["file"]).suffix.lower() == ".stru"}
    project_names = {row["name"] for row in manifest["registered"].values() if row.get("name")}
    project_names.update(row["name"] for row in manifest["excluded_nonfile_registration"] if row.get("name"))
    project_names.update(Path(name).stem for name in manifest["registered"])
    global_namespace_edits = {Path(entry["file"]).suffix.lower() for entry, _ in entries
                        if Path(entry["file"]).suffix.lower() in (".gvt", ".fbi")
                        and any(isinstance(op, dict) and (op.get("op") == "add" or (
                            op.get("op") == "set" and op.get("field") == "name"))
                                for op in entry.get("variable_operations", []))}
    global_names = Counter()
    if global_namespace_edits:
        for name, raw in blobs.items():
            try:
                if Path(name).suffix.lower() == ".gvt":
                    global_names.update(row.name.casefold() for row in tables.parse(raw, "gvt").rows)
                elif Path(name).suffix.lower() == ".fbi":
                    global_names.update(row["name"].casefold() for row in instances.parse(raw)["instances"])
            except BridgeError:
                if ".gvt" in global_namespace_edits:
                    raise  # Preserve the existing GVT workflow's qualification.
                # New FBI append only: check names available from known tables;
                # unknown siblings stay hash-protected, with semantics left to
                # compilation. The target still requires its exact layout below.
    for entry, _ in entries:
        operations = entry.get("variable_operations", [])
        precheck_addition_names(dict(operations=operations))
        suffix = Path(entry["file"]).suffix.lower()
        fbi_names = [r["name"] for r in instances.parse(blobs[entry["file"]])["instances"]] if suffix == ".fbi" else []
        local_names = set()
        if suffix == '.gvt' and suffix in global_namespace_edits and operations:
            local_names = {row.name for row in tables.parse(blobs[entry['file']], 'gvt').rows}
        if suffix == ".fb" and operations:
            parse = fb.parse_ladder_declarations if entry["file"] in ladder_targets else fb.parse
            local_names = {v.name for v in parse(blobs[entry["file"]]).variables}
        if suffix == ".fc" and operations:
            local_names = {v.name for v in fc.parse(blobs[entry["file"]]).variables}
        for op in operations:
            if not isinstance(op, dict):
                raise BridgeError("Each variable operation must be an object.")
            if op.get("op") == "add":
                dtype = str(op.get("data_type", ""))
                array = array_descriptor(dtype)
                definition_name = array.element_type if array is not None else dtype
                if definition_name.casefold() in changed_structures:
                    raise BridgeError("Editing a structure and adding a reference to it in one batch is unsupported.")
                name = op.get('name')
                require_new_identifier(name, existing_names=global_names if suffix in (".gvt", ".fbi") else local_names,
                                       project_names=project_names if suffix in (".gvt", ".fbi") else (),
                                       soft_element_names=easy522_soft_element(name) if easy522 else ())
                if suffix in (".gvt", ".fbi"):
                    global_names[op["name"].casefold()] += 1
                    if suffix == ".fbi":
                        fbi_names.append(op["name"])
                    else:
                        local_names.add(op['name'])
                else:
                    local_names.add(op["name"])
            elif suffix in ('.fb', '.fc') and op.get('op') == 'set' and op.get('field') == 'name':
                old, new = op.get('name'), op.get('value')
                if not isinstance(old, str) or old not in local_names:
                    raise BridgeError(suffix[1:].upper() + ' rename requires an exact existing declaration.')
                if suffix == '.fc' and new == old:
                    continue
                require_new_identifier(new, existing_names=local_names-{old}, project_names=project_names,
                                       soft_element_names=easy522_soft_element(new) if easy522 else ())
                local_names.remove(old)
                local_names.add(new)
            elif suffix == '.gvt' and op.get('op') == 'set' and op.get('field') == 'name':
                old, new = op.get('name'), op.get('value')
                if not isinstance(old, str) or old not in local_names or op.get('expected') != old:
                    raise BridgeError('GVT rename requires the exact existing name and its baseline.')
                if new == old:
                    continue
                old_key = old.casefold()
                global_names[old_key] -= 1
                if not global_names[old_key]:
                    del global_names[old_key]
                require_new_identifier(new, existing_names=global_names, project_names=project_names,
                                       soft_element_names=easy522_soft_element(new) if easy522 else ())
                global_names[new.casefold()] += 1
                local_names.remove(old)
                local_names.add(new)
            elif suffix == ".fbi" and op.get("op") == "set" and op.get("field") == "name":
                matches = [i for i, name in enumerate(fbi_names) if name == op.get("name")]
                value = op.get("value")
                if len(matches) != 1 or not isinstance(value, str) or not value.isidentifier():
                    raise BridgeError("FBI rename requires an exact existing name and a native identifier.")
                if easy522:
                    require_new_identifier(value, soft_element_names=easy522_soft_element(value))
                old_key = op["name"].casefold()
                global_names[old_key] -= 1
                if global_names[old_key] == 0:
                    del global_names[old_key]
                if global_names.get(value.casefold(), 0):
                    raise BridgeError("FBI rename conflicts with a known global declaration: " + value)
                global_names[value.casefold()] += 1
                fbi_names[matches[0]] = value
    candidates = []
    for entry, source in entries:
        if "ladder_operations" in entry:
            continue
        ladder = entry["file"] in ladder_targets
        try:
            if candidate_builder is not None:
                if ladder:
                    raise BridgeError("LD FB declarations require the exact default candidate builder.")
                result = candidate_builder(entry, blobs[entry["file"]], source, definitions)
            else:
                result = default_candidate_builder(entry, blobs[entry["file"]], source, definitions, ladder=ladder)
        except FormatRejection as exc:
            exc.context.setdefault("target", entry["file"])
            raise
        except ConflictError:
            raise
        except BridgeError as exc:
            raise FormatRejection(str(exc), code="offline_invalid_request", context={
                "target": entry["file"], "original_error": str(exc),
            }) from exc
        if not isinstance(result, bytes) or len(result) > st.MAX_NATIVE_SIZE:
            raise BridgeError("Candidate builder must return bounded bytes.")
        if "source_patch" in entry:
            from autoshop_bridge.formats.native import parse
            if parse(result, Path(entry["file"]).suffix.lower()[1:]).source != source:
                raise ConflictError("Native candidate differs from the reviewed source patch: " + entry["file"])
        if ladder:
            fb.parse_ladder_declarations(result)
        elif Path(entry["file"]).suffix.lower() == ".fb":
            st.validate_program_edit(fb.parse(result).source)
        elif Path(entry["file"]).suffix.lower() == ".fc":
            st.validate_program_edit(fc.parse(result).source)
        elif Path(entry["file"]).suffix.lower() == ".st":
            st.validate_program_edit(st.parse(result).source)
        elif Path(entry["file"]).suffix.lower() in {".stru", ".gvt"}:
            tables.parse(result, Path(entry["file"]).suffix.lower()[1:])
        elif Path(entry["file"]).suffix.lower() == ".fbi":
            instances.parse(result)
        candidates.append((entry["file"], result))
    from autoshop_bridge.formats.offline_globals import (
        check_bound_structure_retype_dependencies, name_edits, require_bound_retype_allocator, verify_bound_retype_expansions,
    )

    bound_retypes = [change for change in _gvt_type_changes(blobs, candidates, entries) if "device_range" in change]
    member_initials = _gvt_member_initial_summary(entries).get('gvt_structure_initial_changes', ())
    if bound_retypes or member_initials:
        require_bound_retype_allocator(root)
        check_bound_structure_retype_dependencies(bound_retypes, definitions, changed_structures)
    if member_initials and changed_structures:
        output = dict(candidates)
        for entry, _ in entries:
            file = entry['file']
            names = {change['name'] for change in member_initials if change['file'] == file}
            if not names:
                continue
            renames = name_edits(entry.get('variable_operations', ()))
            for rename in (*reversed(renames), *renames):
                endpoints = {rename['name'], rename['value']}
                if endpoints & names:
                    names.update(endpoints)
            rows = [row.document() for raw in (blobs[file], output[file])
                    for row in tables.parse(raw, 'gvt').rows if row.name in names]
            check_bound_structure_retype_dependencies(
                [dict(before=row, after=row) for row in rows], definitions, changed_structures)
    if bound_retypes:
        all_tables = {name: raw for name, raw in {**blobs, **dict(candidates)}.items()
                      if Path(name).suffix.lower() == ".gvt" and name in manifest["registered"]}
        candidate_definitions = dict(definitions)
        for name, raw in candidates:
            if Path(name).suffix.lower() == ".stru":
                candidate_definitions[tables.parse(raw, "stru").name] = raw
        verify_bound_retype_expansions(bound_retypes, all_tables, candidate_definitions)
    if deleting:
        deletion_preflight.check(manifest, blobs, candidates, entries)
    renamed_targets = [entry['file'] for entry, _ in entries if Path(entry['file']).suffix.casefold() == '.fb'
                       and any(op.get('op') == 'set' and op.get('field') == 'name'
                               for op in entry.get('variable_operations', []))]
    if renamed_targets:
        if candidate_builder is not None:
            raise BridgeError('FB declaration rename requires the default offline candidate builder.')
        candidates = _synchronize_port_initializers(manifest, blobs, dict(candidates), renamed_targets, ladder_targets)
    ladder_steps = [(entry["file"], op) for entry, _ in entries for op in entry.get("ladder_operations", ())]
    if ladder_steps:
        if len(ladder_steps) > LADDER_OPERATIONS_LIMIT:
            raise BridgeError("Expected at most 100 ladder operations per batch.")
        candidates, reviewed = _project_input_candidates(manifest, blobs, candidates, ladder_steps)
        if call_inputs is not None:
            call_inputs.extend(reviewed)
    return _gvt_monitor_candidates(manifest, blobs, candidates, entries, definitions)


def _project_input_candidates(manifest, originals, candidates, steps):
    from autoshop_bridge.formats.ladder_network import add_project_input, project_input_intent
    from autoshop_bridge.workflows.ladder_network import _ld_program, _verify_project_call_interface

    project = Path(manifest["project"])
    hcp = project / manifest["hcp"]
    raw_hcp = originals[manifest["hcp"]]
    proposed = dict(candidates)
    frozen = {**originals, **proposed}
    hashes = {**manifest["hashes"], **{name: storage.sha256(raw) for name, raw in proposed.items()}}
    reports, seen = [], set()
    for file, op in steps:
        report = dict(file=file, status="refused")
        for key in ("network", "element_id"):
            if isinstance(op, dict) and type(op.get(key)) is int:
                report[key] = op[key]
        try:
            request = project_input_intent(op)
            anchor = (file, request["network"], request["element_id"])
            if anchor in seen:
                raise BridgeError("Duplicate project call target in this batch.")
            seen.add(anchor)
            if _ld_program(hcp, raw_hcp, Path(file).stem, "0", "1") != project / file:
                raise BridgeError("Ladder target does not match the exact registered program.")
            candidate, review = add_project_input(frozen[file], request)
            _verify_project_call_interface(hcp, raw_hcp, request, hashes, review, frozen=frozen)
        except BridgeError as exc:
            report['reason'] = str(exc)
        else:
            proposed[file] = frozen[file] = candidate
            hashes[file] = storage.sha256(candidate)
            report.update(status="ready", block=request["block"], instance=request["instance"],
                          previous_pins=review["previous_pins"], pins=review["call"]["pins"],
                          added_input=request["pin"], dependencies=review["dependencies"])
        reports.append(report)
    ready = sum(report["status"] == "ready" for report in reports)
    if ready != len(reports):
        raise FormatRejection("One or more requested LD call changes failed preflight.",
                              code="offline_project_call_inputs_refused",
                              context=dict(ready_count=ready, refused_count=len(reports) - ready, operations=reports))
    return list(proposed.items()), reports


def _synchronize_port_initializers(manifest, originals, candidates, targets, ladder_targets):
    from autoshop_bridge.formats.ladder_network import rename_project_call_pins
    from autoshop_bridge.formats.offline_instances import edit_fields, rename_port_keys
    from autoshop_bridge.formats.offline_variables import synchronize_instance_port_keys

    renames = {}
    for target in targets:
        parse = fb.parse_ladder_declarations if target in ladder_targets else fb.parse
        old, new = parse(originals[target]), parse(candidates[target])
        if old.program_name != Path(target).stem or old.program_name != new.program_name:
            raise BridgeError('FB port rename requires matching registered and native FB names.')
        names = {a.name.casefold(): b.name for a, b in zip(old.variables, new.variables) if a.name != b.name}
        if names:
            renames[old.program_name.casefold()] = names
    if not renames:
        return list(candidates.items())
    for name, registration in manifest['registered'].items():
        if registration['state'] != 'present':
            continue
        suffix = Path(name).suffix.casefold()
        raw = candidates.get(name, originals[name])
        if suffix == '.ld':
            try:
                updated = rename_project_call_pins(raw, renames)
            except FormatRejection as exc:
                exc.context.setdefault('target', name)
                raise
            except BridgeError as exc:
                raise FormatRejection(str(exc), code='ld_project_pin_rename_unobserved', context=dict(target=name)) from exc
            if updated != raw:
                candidates[name] = updated
            continue
        try:
            if suffix == '.fbi':
                edits = []
                for row in instances.parse(raw)['instances']:
                    mapping = renames.get(row['data_type'].casefold())
                    if mapping and row['initial_value_raw']:
                        before = row['initial_value_raw']
                        after = rename_port_keys(before, mapping)
                        if after != before:
                            edits.append(dict(op='set', name=row['name'], field='initial_value', expected=before, value=after))
                for i in range(0, len(edits), 32):
                    raw = edit_fields(raw, edits[i:i + 32])
            elif suffix == '.fb' and inventory.program_language('.fb', registration['file_type_raw'],
                                                                  registration['program_type_raw'])[0] == 'ST':
                try:
                    fb.parse(raw)
                except BridgeError:
                    continue  # An opaque unrelated FB is not a target of automatic rewriting.
                raw = synchronize_instance_port_keys(raw, renames, rename_port_keys)
            else:
                continue
        except BridgeError as exc:
            raise FormatRejection(str(exc), code='offline_fb_initializer_unobserved', context=dict(target=name)) from exc
        if raw != candidates.get(name, originals[name]):
            candidates[name] = raw
    return list(candidates.items())


def build(workspace, changes_file, *, candidate_builder=None):
    workspace, manifest = _load(workspace)
    blobs = _assert_baseline(manifest)
    entries = _changes(workspace, changes_file, manifest)
    entries, patches = _source_patches(manifest, blobs, entries)
    call_inputs = []
    candidates = _qualify(manifest, blobs, entries, candidate_builder, call_inputs=call_inputs)
    _assert_baseline(manifest)
    directory = workspace / ("build-" + uuid.uuid4().hex)
    directory.mkdir()
    targets = []
    requests = []
    for index, (name, data) in enumerate(candidates):
        filename = "candidate-{}.native".format(index)
        storage.write_new(directory / filename, data)
        targets.append(dict(file=name, candidate=filename, sha256=storage.sha256(data)))
    for index, (entry, source) in enumerate(entries):
        request = dict(entry)
        request.pop("source_file", None)
        if source is not None:
            source_name = "source-{}.st".format(index)
            storage.write_new(directory / source_name, source)
            request["frozen_source"] = source_name
            request["source_sha256"] = storage.sha256(source)
        requests.append(request)
    plan_data = dict(schema=1, workspace=str(workspace), targets=targets, requests=requests,
                     manifest_sha256=_digest(manifest), builder_profile="injected" if candidate_builder else "default")
    if _has_deletions(entries):
        plan_data["deletion_preflight_scope"] = deletion_preflight.SCOPE
        plan_data.update(reference_check="not_performed_by_design", compile_pending=True, cascade=False)
    plan = _seal(plan_data)
    storage.write_json_new(directory / "plan.json", plan)
    result = dict(status="built", plan=str(directory / "plan.json"), targets=targets,
                plan_sha256=storage.sha256((directory / "plan.json").read_bytes()),
                validation="candidate_only_reload_save_compile_pending", **patches)
    if call_inputs:
        result.update(project_call_inputs=call_inputs, compile_pending=True)
    choices = _instance_type_choices(manifest, entries)
    if choices:
        result.update(instance_type_choices=choices, compile_pending=True,
                      reference_check="not_performed_by_design")
    type_changes = _gvt_type_changes(blobs, candidates, entries)
    if type_changes:
        result.update(gvt_type_changes=type_changes, compile_pending=True)
    result.update(_gvt_member_initial_summary(entries))
    result.update(_gvt_rename_summary(entries))
    result.update(_gvt_order_summary(blobs, candidates, entries))
    result.update(_gvt_monitor_summary(manifest, blobs, candidates, entries))
    declaration_changes = _declaration_type_changes(blobs, candidates, entries)
    if declaration_changes:
        result.update(declaration_type_changes=declaration_changes, compile_pending=True)
    if _has_deletions(entries):
        result["deletion_preflight_scope"] = deletion_preflight.SCOPE
        result.update(reference_check="not_performed_by_design", compile_pending=True, cascade=False)
    return result


def _replace(target, expected, data, *, allow_ld=False, allow_gvt_monitor=False):
    """Already backed up by the batch; stage durably and read back completely."""
    target = storage.writable_target(target, allow_ld=allow_ld, allow_gvt_monitor=allow_gvt_monitor)
    with storage.target_lock(target):
        storage.assert_hash(target, expected)
        fd, name = tempfile.mkstemp(prefix="." + target.name, suffix=".tmp", dir=str(target.parent))
        staged = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if staged.read_bytes() != data:
                raise BridgeError("Candidate staging verification failed.")
            os.chmod(staged, target.stat().st_mode)
            storage.assert_hash(target, expected)
            os.replace(str(staged), str(target))
            if target.read_bytes() != data:
                raise BridgeError("Written file readback differs.")
        finally:
            if staged.exists():
                staged.unlink()


def _execute(manifest, candidates, backup_root, *, guard_factory, reason, expected=None):
    project = Path(manifest["project"])
    backup_root = _outside(backup_root, project)
    expected = dict(expected or manifest["hashes"])
    receipt = dict(schema=1, status="stopped", project=str(project), manifest=manifest,
                   before_hashes=dict(expected), after_hashes=dict(expected), backups={}, written=[], attempted=[], reason=reason)
    run = None
    with guard_factory(_member(project, manifest["hcp"])) as locked_hcp:
        try:
            blobs = _assert_baseline(manifest, expected, locked_hcp)
            if reason == "offline_apply":
                _check_system_sources(manifest)
            monitor_sources = {companion: table for table, companion in
                               manifest.get("gvt_monitor_companions", {}).items()}
            for name in candidates.keys() & monitor_sources.keys():
                if monitor_sources[name] not in candidates:
                    raise BridgeError("GVT monitor writes require the paired registered table.")
                storage.writable_target(_member(project, name), allow_gvt_monitor=True)
            backup_root.mkdir(parents=True, exist_ok=True)
            run = backup_root / ("offline-" + uuid.uuid4().hex)
            run.mkdir()
            for name, data in blobs.items():
                receipt["backups"][name] = str(storage.create_backup(_member(project, name), data, run, reason))
            # All backups (including HCP) have been independently read back.
            _assert_baseline(manifest, expected, locked_hcp)
            for name, data in candidates.items():
                registered = manifest["registered"].get(name)
                suffix = Path(name).suffix.lower()
                is_ladder = suffix == ".ld" and registered and inventory.program_language(
                    suffix, registered["file_type_raw"], registered["program_type_raw"])[0] == "LD"
                is_monitor = name in monitor_sources
                if not is_monitor and (not registered or registered["state"] != "present"
                        or (not is_ladder and suffix not in {".st", ".fb", ".fc", ".stru", ".gvt", ".fbi"})):
                    raise BridgeError("Candidate is not an authorized registered native target.")
                if storage.sha256(data) == expected[name]:
                    continue
                _assert_baseline(manifest, receipt["after_hashes"], locked_hcp)
                if reason == "offline_apply":
                    _check_system_sources(manifest)
                receipt["attempted"].append(name)
                try:
                    if is_ladder:
                        _replace(_member(project, name), expected[name], data, allow_ld=True)
                    elif is_monitor:
                        _replace(_member(project, name), expected[name], data, allow_gvt_monitor=True)
                    else:
                        _replace(_member(project, name), expected[name], data)
                except (OSError, BridgeError):
                    # Replacement may have occurred before a failed readback.
                    # Record an exact candidate outcome if it can be established;
                    # otherwise keep the old expected hash so restore refuses it.
                    if inventory.bounded_read(_member(project, name)) == data:
                        receipt["written"].append(name)
                        receipt["after_hashes"][name] = storage.sha256(data)
                    raise
                receipt["written"].append(name)
                receipt["after_hashes"][name] = storage.sha256(data)
            _assert_baseline(manifest, receipt["after_hashes"], locked_hcp)
            if reason == "offline_apply":
                _check_system_sources(manifest)
            receipt["status"] = "applied"
        except (OSError, BridgeError) as exc:
            receipt["status"] = "partial" if receipt["attempted"] else "stopped"
            receipt["error"] = str(exc)
            receipt["error_code"] = error_code(exc)
        if run is not None:
            receipt["backup_run"] = str(run)
            try:
                storage.write_json_new(run / "receipt.json", _seal(receipt))
                receipt["receipt"] = str(run / "receipt.json")
                receipt["receipt_sha256"] = storage.sha256((run / "receipt.json").read_bytes())
            except (OSError, BridgeError) as exc:
                receipt["status"] = "partial" if receipt["attempted"] else "stopped"
                receipt["error"] = "{} Receipt persistence failed: {}".format(receipt.get("error", ""), exc).strip()
                receipt["error_code"] = error_code(exc)
    receipt["validation"] = "disk_readback_only_reload_save_compile_pending"
    return receipt


def apply(plan_file, backup_root, *, guard_factory=None, candidate_builder=None, expected_plan_sha256=None):
    _no_links(plan_file)
    plan_file = storage.regular_file(Path(plan_file))
    plan_bytes = inventory.bounded_read(plan_file)
    if expected_plan_sha256 is not None and storage.sha256(plan_bytes) != expected_plan_sha256:
        raise ConflictError("Offline plan differs from the explicitly authorized build digest.")
    try:
        plan = json.loads(plan_bytes.decode("utf8"))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError("Invalid offline plan JSON.") from exc
    if not isinstance(plan, dict):
        raise BridgeError("Offline plan must be a JSON object.")
    _verify(plan)
    if plan.get("schema") != 1:
        raise BridgeError("Unsupported offline plan.")
    if not isinstance(plan.get("targets"), list) or not 1 <= len(plan["targets"]) <= 100:
        raise BridgeError("Expected a nonempty bounded offline plan.")
    workspace, manifest = _load(plan["workspace"])
    if plan.get("manifest_sha256") != _digest(manifest):
        raise ConflictError("Workspace baseline differs from built plan.")
    if plan.get("builder_profile") != ("injected" if candidate_builder else "default"):
        raise BridgeError("Plan requires the same explicit candidate builder profile.")
    _outside(plan_file, Path(manifest["project"]))
    candidates = {}
    for row in plan["targets"]:
        if (not isinstance(row, dict) or set(row) != {"file", "candidate", "sha256"}
                or not all(isinstance(row[k], str) for k in row)):
            raise BridgeError("Invalid built candidate record.")
        name = row["file"]
        if name in candidates:
            raise BridgeError("Duplicate candidate target.")
        path = _member(plan_file.parent, row["candidate"])
        data = inventory.bounded_read(path)
        if storage.sha256(data) != row["sha256"]:
            raise ConflictError("Built candidate changed.")
        candidates[name] = data
    if not isinstance(plan.get("requests"), list) or not 1 <= len(plan["requests"]) <= len(candidates):
        raise BridgeError("Built plan requires its complete frozen operations.")
    entries, seen = [], set()
    for request in plan["requests"]:
        if (not isinstance(request, dict) or "file" not in request
                or set(request) - {"file", "variable_operations", "frozen_source", "source_sha256", "source_patch", "ladder_operations"}
                or not isinstance(request["file"], str)):
            raise BridgeError("Invalid frozen offline request.")
        name = request["file"]
        if name not in manifest["registered"] or manifest["registered"][name]["state"] != "present" or name in seen:
            raise BridgeError("Frozen request target is not uniquely registered.")
        seen.add(name)
        entry = {k: v for k, v in request.items() if k not in {"frozen_source", "source_sha256"}}
        source = None
        if "frozen_source" in request:
            if not isinstance(request["frozen_source"], str):
                raise BridgeError("Invalid frozen source path.")
            source = inventory.bounded_read(_member(plan_file.parent, request["frozen_source"]))
            if storage.sha256(source) != request.get("source_sha256"):
                raise ConflictError("Frozen offline source changed.")
        if "variable_operations" in entry and not isinstance(entry["variable_operations"], list):
            raise BridgeError("Frozen variable operations must be a list.")
        if source is None and not ({"variable_operations", "ladder_operations"} & entry.keys()):
            raise BridgeError("Frozen request is empty.")
        entries.append((entry, source))
    originals = {name: inventory.bounded_read(_member(workspace, filename)) for name, filename in manifest["originals"].items()}
    entries, patches = _source_patches(manifest, originals, entries, frozen=True)
    call_inputs = []
    regenerated = dict(_qualify(manifest, originals, entries, candidate_builder, call_inputs=call_inputs))
    if regenerated != candidates:
        raise ConflictError("Candidate does not equal the fully rebuilt frozen request.")
    order_summary = _gvt_order_summary(originals, candidates, entries)
    result = _execute(manifest, candidates, backup_root, guard_factory=guard_factory or exclusive_hcp, reason="offline_apply")
    if patches:
        result["source_patches"] = [dict(file=p["file"], patch_sha256=p["patch_sha256"],
                                         after_sha256=p["after_sha256"],
                                         status="written" if p["file"] in result["written"] else "pending")
                                    for p in patches["source_patches"]]
    if call_inputs:
        result.update(project_call_inputs=[dict(op, status="written" if op["file"] in result["written"] else "pending")
                                           for op in call_inputs], compile_pending=True)
    result.update(_gvt_rename_summary(entries))
    result.update(order_summary)
    result.update(_gvt_monitor_summary(manifest, originals, candidates, entries))
    return result


def restore(receipt_file, backup_root, *, guard_factory=None, expected_receipt_sha256=None):
    _no_links(receipt_file)
    receipt_file = storage.regular_file(Path(receipt_file))
    receipt_bytes = inventory.bounded_read(receipt_file)
    if expected_receipt_sha256 is not None and storage.sha256(receipt_bytes) != expected_receipt_sha256:
        raise ConflictError("Offline receipt differs from the explicitly authorized apply digest.")
    try:
        receipt = json.loads(receipt_bytes.decode("utf8"))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError("Invalid offline receipt JSON.") from exc
    if not isinstance(receipt, dict):
        raise BridgeError("Offline receipt must be a JSON object.")
    _verify(receipt)
    if receipt.get("schema") != 1 or receipt.get("status") not in {"applied", "partial"}:
        raise BridgeError("Expected an applied or partial offline receipt.")
    manifest = receipt["manifest"]
    _verify(manifest)
    _validate_manifest(manifest)
    _outside(receipt_file, Path(manifest["project"]))
    if (not isinstance(receipt.get("written"), list)
            or len(set(receipt["written"])) != len(receipt["written"])
            or not set(receipt["written"]) <= (set(manifest["registered"])
                                                | set(manifest.get("gvt_monitor_companions", {}).values()))
            or set(receipt.get("before_hashes", {})) != set(manifest["hashes"])
            or set(receipt.get("after_hashes", {})) != set(manifest["hashes"])):
        raise BridgeError("Invalid offline recovery receipt.")
    candidates = {}
    for name in receipt["written"]:
        _no_links(receipt["backups"][name])
        backup = Path(receipt["backups"][name]).resolve(strict=True)
        if not _inside(backup, receipt_file.parent):
            raise BridgeError("Receipt backup escapes its batch directory.")
        data = inventory.bounded_read(_member(backup, "original.native"))
        metadata = storage.read_json(_member(backup, "backup.json"))
        if storage.sha256(data) != receipt["before_hashes"][name] or metadata["sha256"] != storage.sha256(data):
            raise ConflictError("Restore backup differs from recorded baseline.")
        candidates[name] = data
    return _execute(manifest, candidates, backup_root, guard_factory=guard_factory or exclusive_hcp,
                    reason="offline_restore", expected=receipt["after_hashes"])
