"""Transfer saved native project objects and their dependencies between closed projects."""

import re
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import fb, instances, ladder_network, offline_instances, st, tables
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.formats.offline_variables import FBInstanceType
from autoshop_bridge.formats.scalar_types import descriptor
from autoshop_bridge.projects import inventory, litest_registration, system_variables
from autoshop_bridge.projects.offline_guard import error_code, exclusive_project_file, read_locked
from autoshop_bridge.projects.query import source_chains
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _observed_files, _project, _snapshot, _write_existing
from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes


_KINDS = {("81", "7"): "litest_fb", ("45", "7"): "ld_fb", ("31", "3"): "structure",
          ("80", "1"): "litest_subprogram", ("1", "1"): "ld_subprogram"}
_SUBPROGRAMS = {"litest_subprogram": ".ST", "ld_subprogram": ".LD"}


@contextmanager
def _opened(source, target, *, writable=False):
    source, target = _project(source), _project(target)
    if (source.parent == target.parent or source.parent in target.parents or target.parent in source.parents):
        raise BridgeError("Object transfer requires two independent closed projects.")
    folders = (source.with_name("folder.txt"), target.with_name("folder.txt"))
    for folder in folders:
        _no_links(folder)
    with ExitStack() as stack:
        handles = {
            path: stack.enter_context(exclusive_project_file(path, writable=writable and path in (target, folders[1])))
            for path in sorted((source, target, *folders))
        }
        yield source, target, folders, handles


def _registry(raw):
    root = inventory.registration(raw)
    entries = {}
    for node in root.findall("file"):
        name = node.findtext("FileName") or ""
        caption = node.findtext("Caption") or ""
        if not name:
            continue
        path = Path(*inventory.member_path(name))
        kind = _KINDS.get((node.findtext("FileType"), node.findtext("ProgType")))
        entry = dict(file=path.as_posix(), name=path.stem, caption=caption, kind=kind,
                     alias=node.findtext("Alias"), id=node.get("id"), code=node.findtext("FileType"),
                     encrypted=node.findtext("Encrypted"), pou_id=node.findtext("POUID"))
        for key in {path.stem.casefold(), caption.casefold()} - {""}:
            entries.setdefault(key, []).append(entry)
    return root, entries


def _tree_link(folder, entry):
    if entry["kind"] in _SUBPROGRAMS:
        head, end, prefix = b"\r\nPROG\r\nROOT\r\n", b"VAR\r\nROOT\r\n", b"\tFILE\t"
    elif entry["kind"] == "structure":
        head = "\r\n\tSTRUROOT\t结构体\r\n".encode()
        end = "\tENUMROOT\t枚举\r\n".encode()
        prefix = b"\t\tFILE\t"
    else:
        head, end, prefix = b"\r\nFB\r\nROOT\r\n", b"FC\r\nROOT\r\n", b"\tFILE\t"
    if folder.count(head) != 1:
        return False
    section = folder.split(head, 1)[1]
    if section.count(end) != 1:
        return False
    rows = section.split(end, 1)[0].split(b"\r\n")
    return rows.count(prefix + entry["file"].encode()) == 1


def _validate_entry(entry, folder, root):
    ext = Path(entry["file"]).suffix
    program = entry["kind"] in _SUBPROGRAMS
    extension = _SUBPROGRAMS.get(entry["kind"], ".stru" if entry["kind"] == "structure" else ".FB")
    rows = root.findall("file")
    if (entry["kind"] is None or Path(entry["file"]).parent != Path(".")
            or ext != extension
            or entry["name"] != entry["caption"] or entry["name"] != entry["alias"]
            or not re.fullmatch(r"[1-9][0-9]{0,9}", entry["id"] or "")
            or sum(row.get("id") == entry["id"] for row in rows) != 1
            or (not program and entry["pou_id"] != "-1")
            or entry["encrypted"] != "0" or not _tree_link(folder, entry)):
        raise BridgeError("Unsupported object registration or folder link: " + entry["file"])
    if program and (not entry["name"].startswith("SBR_") or not entry["name"][4:].isidentifier()
                    or not re.fullmatch(r"0|[1-9][0-9]{0,9}", entry["pou_id"] or "")
                    or sum((row.findtext("ProgType"), row.findtext("POUID")) == ("1", entry["pou_id"])
                           and row.findtext("FileType") != "84" for row in rows) != 1):
        raise BridgeError("Unsupported or ambiguous ordinary subprogram POUID: " + entry["file"])


def _model(entry, raw):
    kind, name = entry["kind"], entry["name"]
    source, elements = "", ()
    if kind == "structure":
        parsed = tables.parse(raw, "stru")
        internal = parsed.name
        raw_rows = parsed.rows
    elif kind == "litest_fb":
        parsed = fb.parse(raw)
        internal, source, raw_rows = parsed.program_name, parsed.source.decode("utf-8"), parsed.variables
    elif kind == "ld_fb":
        graph = inspect_bytes(raw, allow_archive_62=True)
        internal, elements = graph["program_name"], graph["elements"]
        raw_rows = ()
    else:
        if not st.is_archive_62(raw):
            raise BridgeError("Expected the observed standalone subprogram 6.2 archive.")
        internal, raw_rows = name, ()  # Standalone programs take their identity from the direct HCP.
        if kind == "litest_subprogram":
            source = st.parse(raw).source.decode("utf-8")
        else:
            elements = inspect_program_bytes(raw, read_only_archive_62=True)["elements"]
    if internal != name:
        raise BridgeError("Native object name differs from its registration.")
    declarations = [(v.name, v.type_code, v.type_text, None) for v in raw_rows]
    if kind == "ld_fb":
        declarations = [(v["name"], v["type_code"], v["type_text_raw"], v["category"]) for v in graph["variables"]]
    return declarations, source, elements


def _references(rows):
    for name, code, text, _ in rows:
        if code in (64, 256):
            yield name, text, "structure" if code == 64 else "fb"
        elif code == 128:
            dtype = array_descriptor(text)
            if dtype is None:
                raise BridgeError("Unsupported ARRAY declaration: " + name)
            if descriptor(dtype.element_type) is None:
                yield name, dtype.element_type, "structure_array"
        else:
            scalar = descriptor(text or fb.BUILTIN_TYPES.get(code))
            if scalar is None or scalar.code != code:
                raise BridgeError("Unsupported declaration type for " + name + ": " + repr((code, text)))


def _executions(root, entry, elements):
    executions = []
    for node in elements:
        if "embedded_st" not in node:
            continue
        execution = node["embedded_st"]
        executions.append(dict(reference=execution["reference"], row=node["row_raw"], col=node["column_raw"],
                               network=node["network_marker_ordinal"], element_id=node["id"],
                               source_sha256=execution["source_sha256"]))
    locations = {item["reference"]: (item["row"], item["col"]) for item in executions}
    if len(locations) != len(executions) or len(set(locations.values())) != len(executions):
        raise BridgeError("LD FB EXECUTE references or coordinates are duplicated.")
    litest_registration.verify_execute_rows(root, entry["id"], locations,
                                           program_type="7" if entry["kind"] == "ld_fb" else "1")
    return sorted(executions, key=lambda item: (item["row"], item["col"]))


def _compare_existing_executions(raw, target_raw, target_root, target_entry, source_executions):
    _, _, target_elements = _model(target_entry, target_raw)
    target_executions = _executions(target_root, target_entry, target_elements)
    def anchors(items):
        return [(item["row"], item["col"], item["element_id"]) for item in items]
    if anchors(source_executions) != anchors(target_executions):
        return None
    references = {old["reference"]: new["reference"] for old, new in zip(source_executions, target_executions)}
    function_block = target_entry["kind"] == "ld_fb"
    rebound = ladder_network.rebind_execute(raw, references, function_block=function_block)
    return references if (rebound == target_raw or (not function_block and _equivalent_ld(rebound, target_raw))) else None


def _equivalent_ld(before, after):
    return (ladder_network.same_archive_records(before, after, function_block=False)
            or bool(ladder_network.compile_connection_changes(
                before, after, function_block=False, allow_active_row_rebuild=True)))


def _add_executions(hcp, parent_id, bindings, stamp, raw, *, function_block):
    register = litest_registration.add_imported_execute if function_block else litest_registration.add_subprogram_execute
    references = {}
    for item in bindings:
        hcp, name = register(hcp, parent_id, item["row"], item["col"], stamp)
        item["target_reference"] = name
        references[item["reference"]] = name
    return hcp, ladder_network.rebind_execute(raw, references, function_block=function_block)


def _project_call(node):
    if (node["kind_raw"] != 15 or not node["text"].startswith("CALL_FB ")
            or node["tail_fields_raw"][2:] != [0xFFFFFFFF, 1, 15] or node["mapping_value_raw"] != 0xFFFFFFFF):
        raise BridgeError("Unsupported project FB call record at element {}.".format(node["id"]))
    block = node["block"]
    name, instance = block["name"], block["instance_name"]
    if not name.isidentifier() or not instance.isidentifier():
        raise BridgeError("Project FB call requires exact block and instance names.")
    return name, instance


def _local_project_call(declarations, instance, block):
    matching = [item for item in declarations if item[0].casefold() == instance.casefold()]
    return len(matching) == 1 and matching[0] in (
        (instance, 256, block, "VAR"), (instance, 256, block.upper(), "VAR"))


def _registered_file(project, files, entry):
    name = entry["file"]
    if name not in files:
        raise BridgeError("Registered dependency is missing: " + name)
    return storage.assert_hash(_member(project.parent, name), files[name])


def _instance_table(hcp, root, files):
    rows = [row for row in root.findall("file") if row.findtext("FileType") == "47" or
            Path(row.findtext("FileName") or "").suffix.casefold() == ".fbi"]
    if len(rows) != 1:
        raise BridgeError("Expected exactly one registered global FB instance table.")
    row, = rows
    name = row.findtext("FileName") or ""
    path = Path(*inventory.member_path(name))
    if (path.parent != Path(".") or path.suffix.casefold() != ".fbi" or
            (row.findtext("FileType"), row.findtext("ProgType")) != ("47", "3")):
        raise BridgeError("Unsupported global FB instance table registration.")
    data = _registered_file(hcp, files, {"file": path.name})
    return path.name, data, instances.parse(data)["instances"]


def _instance_binding(row, name, block):
    metadata = row["uninterpreted_metadata"]
    if (row["name"] != name or row["type_code"] != 256 or row["type_text_raw"] != block
            or metadata["device_address_text"] or metadata["trailing_fields_raw"] != [0, 0]
            or metadata["flags_raw"] not in (0, 256)):
        raise BridgeError("Unsupported global FB instance or different type: " + name)
    return row["initial_value_raw"], row["comment"]


def _instance_candidates(source, target, source_root, target_root, projects, requests, definitions):
    source_file, _, source_rows = _instance_table(source, source_root, projects[source])
    target_file, target_raw, target_rows = _instance_table(target, target_root, projects[target])
    global_names = set()
    for row in target_root.findall("file"):
        if (row.findtext("FileType"), row.findtext("ProgType")) == ("30", "3"):
            name = Path(*inventory.member_path(row.findtext("FileName") or "")).as_posix()
            data = _registered_file(target, projects[target], {"file": name})
            global_names.update(item.name.casefold() for item in tables.parse(data, "gvt").rows)
    changes, initial, result = [], [], []
    for name, block in requests.values():
        origin = [row for row in source_rows if row["name"].casefold() == name.casefold()]
        existing = [row for row in target_rows if row["name"].casefold() == name.casefold()]
        if len(origin) != 1 or len(existing) > 1 or name.casefold() in global_names:
            raise BridgeError("Missing or conflicting global FB instance: " + name)
        setting, comment = _instance_binding(origin[0], name, block)
        if existing and _instance_binding(existing[0], name, block) != (setting, comment):
            raise BridgeError("Target instance initializer or comment differs: " + name)
        result.append(dict(name=name, block=block, disposition="already_present" if existing else "add",
                           source_file=source_file, target_file=target_file))
        if not existing:
            changes.append(dict(op="add", name=name, data_type=block, initial_value=None, comment=comment))
            if setting:
                initial.append(dict(op="set", name=name, field="initial_value", expected="", value=setting))
    if changes:
        target_raw = offline_instances.rebuild(target_raw, changes, definitions)
        if initial:
            target_raw = offline_instances.rebuild(target_raw, initial)
    return result, {target_file: target_raw} if changes else {}


def _candidate(source, target, folders, handles, names, stamp, definitions_dir):
    original = {p: read_locked(handles[p]) for p in (source, target, *folders)}
    projects = {
        hcp: _snapshot(hcp, {hcp.name: original[hcp], "folder.txt": original[folder]})
        for hcp, folder in zip((source, target), folders)
    }
    source_root, source_index = _registry(original[source])
    target_root, target_index = _registry(original[target])
    model = source_root.findtext("GCMModal")
    if (not model or model != target_root.findtext("GCMModal")
            or any(root.findtext("ProjVersion") != "AutoShop V4.12.0.3" for root in (source_root, target_root))):
        raise BridgeError("Object transfer requires the same model and observed V4.12.0.3 project versions.")
    vendor, vendor_files = ({}, [])
    if definitions_dir is not None:
        for name in ("SysVarDef.xml", "SysDataTypeDef.xml"):
            _no_links(definitions_dir / name)
        vendor, vendor_files = system_variables.load_catalog(definitions_dir, model)
    vendor_types = vendor.get("types", {})
    folded_vendor = {key.casefold() for key in vendor_types}
    records, active, issues, objects = {}, set(), [], {}
    instance_requests, definitions = {}, {}
    target_hcp, target_folder = original[target], original[folders[1]]
    target_root_files = {Path(name).stem.casefold() for name in projects[target] if Path(name).parent == Path(".")}

    def issue(owner, reason, **context):
        issues.append(dict(object=owner, reason=reason, **context))

    def visit(name, expected=None, owner=None, field=None):
        key = name.casefold()
        match = source_index.get(key, [])
        if len(match) != 1:
            issue(owner or name, "missing_dependency" if not match else "ambiguous_source_name", dependency=name, field=field)
            return
        entry, = match
        canonical = entry["name"]
        if expected and ((expected == "fb" and entry["kind"] not in ("litest_fb", "ld_fb"))
                         or (expected == "subprogram" and entry["kind"] not in _SUBPROGRAMS)
                         or (expected in ("structure", "structure_array") and entry["kind"] != "structure")):
            issue(owner or name, "dependency_kind_mismatch", dependency=name, field=field)
            return
        if key in active:
            issue(owner or name, "recursive_dependency", dependency=canonical, field=field)
            return
        if key in records:
            return
        if name != canonical and not (expected == "fb" and name == canonical.upper()):
            issue(owner or name, "source_spelling_differs", dependency=name, canonical=canonical, field=field)
            return
        if not entry["kind"]:
            issue(owner or name, "unsupported_project_object", dependency=name, field=field)
            return

        active.add(key)
        dependencies = []
        record = dict(name=canonical, kind=entry["kind"], file=entry["file"], source_registration_id=entry["id"],
                      dependencies=dependencies, disposition="unresolved")
        try:
            _validate_entry(entry, original[folders[0]], source_root)
            raw = _registered_file(source, projects[source], entry)
            record["sha256"] = storage.sha256(raw)
            declarations, body, elements = _model(entry, raw)
            executions = _executions(source_root, entry, elements) if entry["kind"] in ("ld_fb", "ld_subprogram") else []
            if executions:
                record["embedded_bindings"] = executions
            if entry["kind"] in _SUBPROGRAMS:
                record["source_pou_id"] = entry["pou_id"]
            if entry["kind"] in ("litest_fb", "ld_fb"):
                definitions[canonical] = raw if entry["kind"] == "litest_fb" else FBInstanceType(canonical, "registered_ld")
            local_names = {var.casefold() for var, _, _, _ in declarations}
            for member, dependency, kind in _references(declarations):
                system = vendor_types.get(dependency)
                if (kind == "structure" and system is not None and system["type_code"] == 64
                        and system["members"] and dependency.casefold() not in source_index
                        and dependency.casefold() not in target_index):
                    dependencies.append(dict(name=dependency, field=member, binding="vendor_system_structure"))
                elif dependency.casefold() in folded_vendor:
                    issue(canonical, "vendor_type_identity_conflict", dependency=dependency, field=member)
                else:
                    dependencies.append(dict(name=dependency, field=member, binding="declared_type"))
                    visit(dependency, kind, canonical, member)
            bodies = [(None, body)] + [(node["id"], node["embedded_st"]["source"])
                                      for node in elements if "embedded_st" in node]
            for element_id, source_body in bodies:
                for token in source_chains(source_body):
                    called = token["names"][0]
                    if (token["call"] and len(token["names"]) == 1
                            and (called.casefold() in source_index or called.upper().startswith("SBR_"))
                            and called.casefold() not in local_names):
                        context = {"element_id": element_id} if element_id is not None else {}
                        dependencies.append(dict(name=called, binding="registered_body_call", line=token["line"], **context))
                        matches = source_index.get(called.casefold(), [])
                        dependency = matches[0]["name"] if len(matches) == 1 else called
                        visit(dependency, owner=canonical, field=token["line"])
            for node in elements:
                is_call = node["text"].upper().startswith("CALL ")
                if entry["kind"] == "ld_subprogram" and is_call:
                    called = ladder_network.ordinary_call_target(node)
                    dependencies.append(dict(name=called, binding="ladder_subprogram_call", element_id=node["id"],
                                             network=node["network_marker_ordinal"]))
                    visit(called, "subprogram", canonical, node["id"])
                elif node["kind_raw"] == 15 and (entry["kind"] == "ld_subprogram" or (
                        entry["kind"] == "ld_fb" and node["text"].startswith("CALL_FB "))):
                    block, instance = _project_call(node)
                    local = entry["kind"] == "ld_fb"
                    if local:
                        if not _local_project_call(declarations, instance, block):
                            issue(canonical, "unresolved_ladder_local_instance", instance=instance, dependency=block,
                                  element_id=node["id"], network=node["network_marker_ordinal"])
                            continue
                    else:
                        previous = instance_requests.setdefault(instance.casefold(), (instance, block))
                        if previous != (instance, block):
                            raise BridgeError("Inconsistent project FB calls for instance: " + instance)
                    binding = "ladder_local_fb_call" if local else "ladder_project_fb_call"
                    dependencies.append(dict(name=block, instance=instance, binding=binding,
                                             element_id=node["id"], network=node["network_marker_ordinal"]))
                    visit(block, "fb", canonical, node["id"])
                elif node["kind_raw"] == 15 or is_call:
                    issue(canonical, "project_bound_ladder_element", element_id=node["id"],
                          network=node["network_marker_ordinal"], text=node["text"])
            existing = target_index.get(key, [])
            if len(existing) == 1:
                found, = existing
                _validate_entry(found, original[folders[1]], target_root)
                digest = projects[target].get(found["file"])
                same = found["kind"] == entry["kind"] and found["file"] == entry["file"]
                identical = same and digest == record["sha256"]
                if same and executions:
                    target_raw = _registered_file(target, projects[target], found)
                    references = _compare_existing_executions(raw, target_raw, target_root, found, executions)
                    identical = references is not None
                    if identical:
                        for item in executions:
                            item["target_reference"] = references[item["reference"]]
                        record["target_native_sha256"] = digest
                elif same and not identical and entry["kind"] == "ld_subprogram":
                    target_raw = _registered_file(target, projects[target], found)
                    identical = _equivalent_ld(raw, target_raw)
                    if identical:
                        record["target_native_sha256"] = digest
                if identical:
                    record.update(disposition="already_present", target_registration_id=found["id"])
                    if entry["kind"] in _SUBPROGRAMS:
                        record["target_pou_id"] = found["pou_id"]
                else:
                    record.update(disposition="conflict", target_file=found["file"], target_sha256=digest)
                    issue(canonical, "target_name_conflict", target_file=found["file"], target_sha256=digest)
            elif existing or key in target_root_files:
                record["disposition"] = "conflict"
                issue(canonical, "target_name_conflict", target_files=[item["file"] for item in existing])
            else:
                record["disposition"] = "add"
                objects[entry["file"]] = raw
        except ConflictError:
            raise
        except (BridgeError, UnicodeError) as exc:
            issue(canonical, "unsupported_native_object", detail=str(exc))
        finally:
            active.remove(key)
        records[key] = record

    for name in names:
        visit(name)
    instance_records, instance_files = [], {}
    if not issues and instance_requests:
        try:
            instance_records, instance_files = _instance_candidates(
                source, target, source_root, target_root, projects, instance_requests, definitions)
        except BridgeError as exc:
            issue(names[0], "unresolved_ladder_instance_dependency", detail=str(exc))
    if not issues:
        for item in records.values():
            if item["disposition"] != "add":
                continue
            try:
                if item["kind"] == "structure":
                    target_hcp, target_folder, number = litest_registration.add_structure(
                        target_hcp, target_folder, item["name"], stamp)
                elif item["kind"] in _SUBPROGRAMS:
                    target_hcp, target_folder, number, pou = litest_registration.add_subprogram(
                        target_hcp, target_folder, item["name"][4:], stamp, ladder=item["kind"] == "ld_subprogram")
                    item["target_pou_id"] = str(pou)
                else:
                    target_hcp, target_folder, number, _ = litest_registration.add_imported_fb(
                        target_hcp, target_folder, item["name"], stamp,
                        "81" if item["kind"] == "litest_fb" else "45")
                if "embedded_bindings" in item:
                    filename = item["file"]
                    target_hcp, objects[filename] = _add_executions(
                        target_hcp, number, item["embedded_bindings"], stamp, objects[filename],
                        function_block=item["kind"] == "ld_fb")
                    item["target_native_sha256"] = storage.sha256(objects[filename])
                item["target_registration_id"] = str(number)
            except BridgeError as exc:
                issue(item["name"], "target_registration_unsupported", detail=str(exc))
                break
    candidates = {}
    if not issues:
        candidates = {**objects, **instance_files}
        if objects:
            candidates.update({"folder.txt": target_folder, target.name: target_hcp})
        for item in records.values():
            for dependency in item["dependencies"]:
                if dependency["binding"] in ("ladder_subprogram_call", "ladder_project_fb_call", "ladder_local_fb_call"):
                    destination = records[dependency["name"].casefold()]
                    dependency.update({field: destination[field] for field in (
                        "source_registration_id", "target_registration_id", "source_pou_id", "target_pou_id"
                    ) if field in destination})
    return _seal(dict(
        schema=1, kind="offline_object_import", status="blocked" if issues else "offline_import_ready",
        source=str(source), target=str(target), model=model, stamp=stamp, requested=names,
        system_definitions_dir=str(definitions_dir) if definitions_dir is not None else None,
        system_definition_files=vendor_files, objects=list(records.values()), instances=instance_records, issues=issues,
        dependency_scope=["native_declared_types", "registered_litest_calls", "checked_vendor_structures",
                          "standalone_ladder_calls", "ld_fb_project_calls", "referenced_global_fb_instances"],
        source_files=projects[source], target_files=projects[target],
        candidates={name: storage.sha256(raw) for name, raw in candidates.items()},
    )), candidates, original


def plan(*, source, target, objects, output, system_definitions_dir=None):
    if (not objects or len(objects) > 128 or any(not name.isidentifier() for name in objects)
            or len(set(name.casefold() for name in objects)) != len(objects)):
        raise BridgeError("Give one or more unique object names without filename suffixes.")
    if system_definitions_dir is not None:
        _no_links(system_definitions_dir)
        system_definitions_dir = system_definitions_dir.resolve(strict=True)
    with _opened(source, target) as (source, target, folders, handles):
        output = _outside(_outside(output, source.parent), target.parent)
        stamp = datetime.now().strftime(litest_registration.STAMP_FORMAT)
        document, _, _ = _candidate(source, target, folders, handles, objects, stamp, system_definitions_dir)
        storage.write_json_new(output, document)
    result = {key: value for key, value in document.items() if key not in ("source_files", "target_files")}
    return dict(result, plan_file=str(output), plan_sha256=storage.sha256(output.read_bytes()))


def _verify_baseline(document, source, target, original):
    for hcp, field in ((source, "source_files"), (target, "target_files")):
        locked = {path.name: raw for path, raw in original.items() if path.parent == hcp.parent}
        if _snapshot(hcp, locked) != document[field]:
            raise ConflictError("Project changed after import planning: " + str(hcp))
    for item in document["system_definition_files"]:
        storage.assert_hash(Path(item["path"]), item["sha256"])


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError("Object transfer requires --experimental and both projects closed.")
    _no_links(plan_file)
    raw_plan = storage.assert_hash(plan_file, expect_plan_sha256)
    document = storage.read_json(plan_file)
    storage.assert_hash(plan_file, expect_plan_sha256)
    _verify(document)
    if (document.get("schema"), document.get("kind"), document.get("status")) != (
            1, "offline_object_import", "offline_import_ready"):
        raise BridgeError("Expected a conflict-free object import plan.")
    vendor_dir = document["system_definitions_dir"]
    with _opened(document["source"], document["target"], writable=True) as (source, target, folders, handles), \
            ExitStack() as extra_handles:
        backup_root = _outside(_outside(backup_root, source.parent), target.parent)
        _outside(_outside(plan_file, source.parent), target.parent)
        rebuilt, candidates, original = _candidate(source, target, folders, handles, document["requested"],
                                                    document["stamp"], Path(vendor_dir) if vendor_dir else None)
        if rebuilt != document:
            raise ConflictError("Object import baseline or decision changed. Run preflight again.")
        _verify_baseline(document, source, target, original)
        if not candidates:
            return dict(status="unchanged", objects=document["objects"], instances=document["instances"], backup=None)
        extra_paths = []
        for name in sorted((candidates.keys() & document["target_files"].keys()) - {"folder.txt", target.name}):
            path = _member(target.parent, name)
            stream = extra_handles.enter_context(exclusive_project_file(path, writable=True))
            handles[path] = stream
            original[path] = read_locked(stream)
            if storage.sha256(original[path]) != document["target_files"][name]:
                raise ConflictError("Instance table changed after import planning: " + name)
            extra_paths.append(path)
        run = backup_root / ("object-import-" + uuid.uuid4().hex)
        run.mkdir(parents=True)
        registrations = (*extra_paths, *(path for path in (folders[1], target) if path.name in candidates))
        backups = {path.name: str(storage.create_backup(path, original[path], run, "offline_object_import",
                                                        document["candidates"][path.name]))
                   for path in registrations}
        storage.write_new(run / "plan.json", raw_plan)
        storage.write_json_new(run / "intent.json", dict(project=str(target), backups=backups,
                               candidates=document["candidates"], absent_before=[
                                   row["file"] for row in document["objects"] if row["disposition"] == "add"]))
        storage.assert_hash(plan_file, expect_plan_sha256)
        _verify_baseline(document, source, target, original)
        result = dict(status="offline_import_applied", source=str(source), target=str(target), backup=str(run),
                      objects=document["objects"], instances=document["instances"],
                      pair_verified=False, phase="create_bodies")
        attempted, created = [], {}
        try:
            for row in document["objects"]:
                if row["disposition"] == "add":
                    file = row["file"]
                    storage.write_new(target.parent / file, candidates[file])
                    created[file] = document["candidates"][file]
            _verify_baseline(
                dict(document, target_files={**document["target_files"], **created}), source, target, original)
            result["phase"] = "register"
            for path in registrations:
                attempted.append(path)
                _write_existing(handles[path], candidates[path.name])
            result["phase"] = "readback"
            _verify_baseline(dict(document, target_files={**document["target_files"], **document["candidates"]}),
                             source, target,
                             {**original, **{path: read_locked(handles[path]) for path in registrations}})
            result["pair_verified"] = True
        except (BridgeError, OSError) as exc:
            failures = {}
            for path in reversed(attempted):
                try:
                    _write_existing(handles[path], original[path])
                except (BridgeError, OSError) as failure:
                    failures[path.name] = str(failure)
            result.update(status="stopped", error=str(exc), error_code=error_code(exc), rollback_errors=failures)
        result["landed"] = _observed_files(target, candidates, document["target_files"],
                                         {path.name: handles[path] for path in registrations})
        if result["status"] == "stopped" and any(
                item["state"] not in ("original", "absent") for item in result["landed"].values()):
            result["status"] = "partial"
        receipt = run / "receipt.json"
        result["receipt"] = str(receipt)
        try:
            storage.write_json_new(receipt, result)
        except (OSError, BridgeError) as exc:
            result.update(status="partial", receipt_error=str(exc))
        return result
