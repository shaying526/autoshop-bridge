"""Table workspaces and both file/editor routes, sharing one validated change plan."""

import copy
import re
from collections import defaultdict
from contextlib import ExitStack
from functools import partial
from itertools import groupby
from math import prod
from pathlib import Path

from autoshop_bridge import __version__
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.storage import (
    assert_hash,
    create_backup,
    native_file,
    read_json,
    regular_file,
    replace_verified,
    sha256,
    target_lock,
    utc_now,
    writable_target,
    write_json_new,
    write_new,
)
from autoshop_bridge.formats.tables import (
    UNALLOCATED_ADDRESS, comment_display, parse, string, structure_comment_display, structure_type_changes,
)
from autoshop_bridge.projects import tables as table_context
from autoshop_bridge.projects import types as type_context
from autoshop_bridge.projects.identifiers import precheck_addition_names

PROFILE = "autoshop-native-tables-v1-experimental"


def _type_definitions(context, manifest):
    target = Path(manifest["native_path"])
    definitions = {}
    for name, entry in context["types"].items():
        path = Path(entry["path"])
        digest = manifest["native_sha256"] if path == target else context["hashes"].get(entry["path"])
        if digest is None:
            raise BridgeError("Missing table type dependency baseline: " + str(path))
        definitions[entry.get("element_type", name)] = assert_hash(path, digest)
    if manifest.get('bound_structure_layout'):
        registered = defaultdict(list)
        for file, digest in context['hashes'].items():
            path = Path(file)
            if path.suffix.casefold() == '.stru':
                registered[path.stem.casefold()].append((path, digest))
        for choices in registered.values():
            if len(choices) == 1:
                path, digest = choices[0]
                if path.stem not in definitions:
                    definitions[path.stem] = assert_hash(path, digest)
    return definitions


def export(native, workspace):
    target = native_file(native)
    kind = target.suffix.lower()[1:]
    raw = target.read_bytes()
    obj = parse(raw, kind)
    context = table_context.capture(target) if kind == "gvt" else None
    workspace.mkdir(parents=True)
    workspace = workspace.resolve()
    write_new(workspace / "original.native", raw)
    write_json_new(workspace / "table.json", obj.document())
    write_json_new(workspace / "changes.json", dict(schema=1, operations=[]))
    manifest = dict(
        schema=1,
        profile=PROFILE,
        kind=kind,
        tool_version=__version__,
        native_path=str(target),
        native_sha256=sha256(raw),
        created_at=utc_now(),
    )
    if context is not None:
        manifest["global_context"] = context
    write_json_new(workspace / "manifest.json", manifest)
    return dict(
        status="table_exported",
        workspace=str(workspace),
        kind=kind,
        row_count=len(obj.rows),
        native_sha256=sha256(raw),
    )


def load(workspace, *, editor_project=None):
    workspace = workspace.resolve(strict=True)
    manifest = read_json(regular_file(workspace / "manifest.json"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != 1
        or manifest.get("profile") != PROFILE
        or manifest.get("kind") not in ("stru", "gvt")
        or not isinstance(manifest.get("native_path"), str)
        or not Path(manifest["native_path"]).is_absolute()
    ):
        raise BridgeError("Unsupported table workspace manifest.")
    raw = regular_file(workspace / "original.native").read_bytes()
    if sha256(raw) != manifest.get("native_sha256"):
        raise BridgeError("Table snapshot hash mismatch.")
    obj = parse(raw, manifest["kind"])
    if read_json(regular_file(workspace / "table.json")) != obj.document():
        raise BridgeError("table.json is read-only; edit changes.json instead.")
    changes = read_json(regular_file(workspace / "changes.json"))
    if not isinstance(changes, dict) or set(changes) != {"schema", "operations"} or changes.get("schema") != 1:
        raise BridgeError("Table changes require schema=1 and operations.")
    operations = changes["operations"]
    if not isinstance(operations, list) or len(operations) > 32:
        raise BridgeError("Expected a list of at most 32 explicit table operations.")
    positioned = False
    for op in operations:
        if not isinstance(op, dict):
            raise BridgeError("Table operation must be an object.")
        if not isinstance(op.get("op"), str):
            raise BridgeError("Table operation requires a string op.")
        if op["op"] == "add":
            fields = {"op", "name", "data_type", "comment"}
            if obj.kind == "gvt":
                fields.add("initial_value")
                relative = op.keys() & {"before", "after"}
                if relative:
                    if editor_project is None:
                        raise BridgeError("Use offline-export/check/build/apply for closed-project GVT positioning.")
                    if len(relative) != 1:
                        raise BridgeError("GVT insertion requires one before/after anchor.")
                    fields.update(relative)
                    positioned = True
            if set(op) != fields or not isinstance(op.get("data_type"), str) or not op["data_type"]:
                raise BridgeError("Table addition requires exact declaration fields and a string data_type.")
        elif op["op"] == "move" and obj.kind == "gvt" and editor_project is not None:
            if any(item.get('op') != 'move' for item in operations if isinstance(item, dict)):
                raise BridgeError('GVT editor move accepts a list of moves. Apply additions or field edits separately.')
            positioned = True
    precheck_addition_names(changes)
    named = [op["data_type"] for op in operations
             if isinstance(op, dict) and op.get("op") == "add"
             and type_context.descriptor(op.get("data_type")) is None
             and type_context.builtin_array(op.get('data_type')) is None]
    if obj.kind == "stru":
        named.extend(op[key] for op in operations
                     if op["op"] == "set" and op.get("field") == "data_type"
                     for key in ("expected", "value") if type_context.structure_array(op.get(key)) is not None)
    if obj.kind == "gvt":
        from autoshop_bridge.formats.offline_globals import structure_initial_edits

        rows = {row.name: row for row in obj.rows}
        initials = structure_initial_edits(operations)
        if initials and editor_project is None:
            raise BridgeError('Use offline-export/check/build/apply for GVT structure ARRAY member initializers.')
        if initials:
            manifest['bound_structure_layout'] = True
        named.extend(rows[op['name']].document()['data_type']
                     for op in initials if isinstance(op.get('name'), str) and op['name'] in rows)
        for op in operations:
            name = op.get('name')
            root = rows.get(name) if isinstance(name, str) else None
            if op['op'] == 'move' and root is not None and root.type_code == 64:
                named.append(root.type_text)
            if op["op"] == "set" and op.get("field") == "data_type":
                old, new = op.get("expected"), op.get("value")
                named_roots = all(isinstance(kind, str) and kind.isidentifier() and type_context.descriptor(kind) is None
                                  for kind in (old, new))
                named_arrays = all(type_context.structure_array(kind) is not None for kind in (old, new))
                if named_roots or named_arrays:
                    named.extend((old, new))
                    if root is not None and root.metadata['device_address_text']:
                        manifest['bound_structure_layout'] = True
    named = list(dict.fromkeys(named))
    global_fields = any(op["op"] == "set" and op.get("field") in ("retention", "data_type", "name") for op in operations)
    if editor_project is None and obj.kind == 'gvt' and any(op.get('field') == 'name' for op in operations):
        raise BridgeError('Use offline-export/check/build/apply for a closed-project GVT name edit.')
    if editor_project is not None and named:
        from autoshop_bridge.formats.offline_globals import rebuild
        # Table declarations store the exact root identity. The IDE owns
        # semantic dependency diagnostics; freeze the readable definition
        # bytes without imposing the shared catalog's recursive constraints.
        context = type_context.ide_catalog(editor_project,named,target=Path(manifest['native_path']))
        if any(context["types"][name]["code"] not in (64,128) for name in named):
            raise BridgeError("Named table declaration edits require project structures.")
        type_context.check(context)
        definitions = _type_definitions(context, manifest)
        result = rebuild(raw, operations, definitions) if obj.kind=='gvt' else obj.rebuild(operations,structure_definitions=definitions)
        type_context.check(context)
        manifest["editor_type_context"] = context
    elif editor_project is not None and obj.kind == "gvt" and (global_fields or positioned):
        from autoshop_bridge.formats.offline_globals import rebuild

        result = rebuild(raw, operations)
    else:
        result = obj.rebuild(operations)
    return manifest, obj, changes["operations"], result


def _instance_namespace(target):
    from autoshop_bridge.formats import instances
    from autoshop_bridge.formats.st import MAX_NATIVE_SIZE
    result, names = {}, set()
    for path in sorted(target.parent.iterdir()):
        if path.suffix.lower() == ".fbi":
            path = regular_file(path)
            if path.stat().st_nlink > 1:
                raise BridgeError("Multiple hard links are unsupported for FBI namespace dependencies.")
            with path.open("rb") as stream:
                raw = stream.read(MAX_NATIVE_SIZE + 1)
            if len(raw) > MAX_NATIVE_SIZE:
                raise BridgeError("FBI namespace dependency exceeds the native size limit.")
            result[str(path)] = sha256(raw)
            names.update(row["name"].casefold() for row in instances.parse(raw)["instances"])
    return result, names


def _gvt_editor_rename_baseline(project, target, original, candidate, operations, instance_files):
    from autoshop_bridge.formats import gvt_monitor
    from autoshop_bridge.projects import inventory, registration_baseline
    from autoshop_bridge.projects.identifiers import easy522_soft_element, require_new_identifier
    from autoshop_bridge.workflows.offline import _member, _registered
    from autoshop_bridge.workflows.offline_fb_creation import _snapshot

    hcp = inventory.select_project(project)
    registration = registration_baseline.registration_for(hcp)
    if registration is None:
        raise BridgeError('GVT editor rename requires --project-registration-baseline from the closed project.')
    raw = registration[0]
    name = target.relative_to(hcp.parent).as_posix()
    registered = _registered(hcp.parent, raw)
    if name not in registered:
        raise BridgeError('GVT rename requires the exact registered table.')
    project_names = {Path(key).stem for key in registered}
    project_names.update(row['name'] for row in registered.values() if row.get('name'))
    easy522 = inventory.registration(raw).findtext('GCMModal') == 'H6UA16'
    for op in operations:
        new = op['value']
        if new != op['expected']:
            require_new_identifier(new, project_names=project_names,
                                   soft_element_names=easy522_soft_element(new) if easy522 else ())

    locked = {hcp.name: raw}
    hashes = _snapshot(hcp, locked)
    watch = target.with_suffix('.csv')
    watch_name = watch.relative_to(hcp.parent).as_posix()
    before = inventory.bounded_read(_member(hcp.parent, watch_name)) if watch_name in hashes else None
    prior_names = [row.name for row in original.rows]
    groups = [] if before is None else gvt_monitor.default_groups(before, allow_empty=True)
    if groups is None or len(groups) > len(prior_names) or (
            before is not None and sha256(before) != hashes[watch_name]):
        raise BridgeError('Unobserved GVT watch CSV layout for editor rename: {}.'.format(watch_name))
    expected = gvt_monitor.renamed_groups(groups, prior_names, [row.name for row in candidate.rows])

    lock_targets = [*table_context.global_files(target.parent), *instance_files]
    ignored = [Path(path).with_name(Path(path).name + '.autoshop_bridge.lock') for path in lock_targets]

    def guard(saved_digest=None):
        actual = _snapshot(hcp, locked, ignored=ignored)
        allowed = dict(hashes)
        watch_update = None
        if saved_digest is not None:
            allowed[name] = saved_digest
            if actual.get(watch_name) != hashes.get(watch_name):
                if watch_name not in actual:
                    raise BridgeError('AutoShop unexpectedly removed the GVT watch CSV.')
                contents = inventory.bounded_read(_member(hcp.parent, watch_name))
                if gvt_monitor.default_groups(contents) != expected or sha256(contents) != actual[watch_name]:
                    raise BridgeError('AutoShop changed the watch CSV outside the observed GVT rename layout.')
                allowed[watch_name] = actual[watch_name]
                watch_update = dict(file=watch_name, sha256=actual[watch_name], status='verified_rename_watch_refresh')
        if actual != allowed:
            changed = sorted(key for key in actual.keys() | allowed.keys() if actual.get(key) != allowed.get(key))
            raise BridgeError('Project files changed during GVT rename: ' + ', '.join(changed))
        return watch_update

    return guard, watch, before


def _bound_retype_dependencies(project, target, candidate, changes):
    from autoshop_bridge.formats.offline_globals import require_bound_retype_allocator, verify_bound_retype_expansions
    from autoshop_bridge.projects import inventory, registration_baseline

    hcp = inventory.select_project(project)
    qualified = registration_baseline.registration_for(hcp)
    raw = inventory._read_hcp(hcp) if qualified is None else qualified[0]
    require_bound_retype_allocator(inventory.registration(raw))
    view = inventory.scan(hcp)
    if hcp.parent not in target.parents or view["registration_source"]["sha256"] != sha256(raw):
        raise BridgeError("Bound GVT registration or target changed during preflight.")
    relative = target.relative_to(hcp.parent).as_posix()
    tables, definitions, dependencies = {}, {}, {}
    for entry in view["files"]:
        extension = Path(entry["file"]).suffix.casefold()
        if extension not in (".gvt", ".stru"):
            continue
        path = native_file(hcp.parent.joinpath(*inventory.member_path(entry["file"])))
        if extension == ".gvt" and path == target and entry["kind"] == "global_variables":
            tables[relative] = candidate
            continue
        content = inventory.bounded_read(path)
        digest = sha256(content)
        if digest != entry.get("sha256"):
            raise BridgeError("Registered GVT device occupancy changed during preflight: " + entry["file"])
        dependencies[str(path)] = digest
        if extension == ".gvt":
            tables[path.relative_to(hcp.parent).as_posix()] = content
        else:
            definitions[path.stem] = content
    if relative not in tables:
        raise BridgeError("Bound GVT retype requires the exact registered variable table.")
    if qualified is None:
        dependencies[str(hcp)] = sha256(raw)
    verify_bound_retype_expansions([dict(file=relative, **change) for change in changes], tables, definitions)
    return dependencies


def _gvt_shape_save_baseline(project, target, locked_paths, *, member_paths=None):
    from autoshop_bridge.formats import gvt_monitor
    from autoshop_bridge.projects import inventory, registration_baseline
    from autoshop_bridge.workflows.gvt_device import _guard, _saved_watch_csv
    from autoshop_bridge.workflows.offline import _member
    from autoshop_bridge.workflows.offline_fb_creation import _snapshot

    hcp = inventory.select_project(project)
    qualified = registration_baseline.registration_for(hcp)
    raw = inventory._read_hcp(hcp) if qualified is None else qualified[0]
    relative = target.relative_to(hcp.parent).as_posix()
    watch = target.with_suffix('.csv').relative_to(hcp.parent).as_posix()
    lock_files = tuple(path.with_name(path.name + '.autoshop_bridge.lock') for path in locked_paths)
    hashes = _snapshot(hcp, {hcp.name: raw}, ignored=lock_files)
    watch_before = (assert_hash(_member(hcp.parent, watch), hashes[watch]) if watch in hashes else None)

    def check(saved=None):
        if saved is None:
            _guard(hcp, raw, hashes, relative, hashes[relative], lock_files)
            return None
        try:
            generated, expected = _saved_watch_csv(hcp, relative, hashes, saved.rows, watch_before)
        except BridgeError:
            if not member_paths:
                raise
            contents = inventory.bounded_read(_member(hcp.parent, watch))
            digest = sha256(contents)
            added = gvt_monitor.member_refresh(watch_before, contents, [row.name for row in saved.rows], member_paths)
            generated = dict(file=watch, sha256=digest, status='refreshed_observed_member_watch_rows', added_members=added)
            expected = dict(hashes, **{watch: digest})
        _guard(hcp, raw, expected, relative, sha256(saved.raw), lock_files)
        return dict(editor_generated_files=[generated] if generated else [], non_target_files_verified=len(expected) - 1)

    return check, watch_before


def _assert_editor_saved(candidate, after, complex_names):
    """Only new complex IDE defaults/address allocation are intentionally opaque."""
    expected, actual = semantic_document(candidate), semantic_document(after)
    for left, right in zip(expected["rows"], actual["rows"]):
        if left["name"] in complex_names:
            right["initial_value_raw"] = left["initial_value_raw"]
            right["uninterpreted_metadata"]["address_raw"] = left["uninterpreted_metadata"]["address_raw"]
    if expected != actual:
        raise BridgeError("Saved table metadata or non-target fields differ from candidate.")
    if candidate.raw[:candidate.count_offset+4]!=after.raw[:after.count_offset+4]:
        raise BridgeError('Saved table changed the opaque native envelope/header.')

    def retained_regions(obj,row,spans):
        parts=[];start=row.start
        for left,right in sorted(spans):
            if not start<=left<=right<=row.end:
                raise BridgeError('Invalid protected table record boundary.')
            parts.append(obj.raw[start:left]);start=right
        parts.append(obj.raw[start:row.end])
        return parts

    for left,right in zip(candidate.rows,after.rows):
        ignored_left=[];ignored_right=[]
        # Preserve the established native comment-separator normalization only;
        # same decoded text with a rewritten CString prefix is not an exception.
        if left.comment!=right.comment:
            ignored_left.append(left.spans['comment']);ignored_right.append(right.spans['comment'])
        if left.name in complex_names:
            # These two new-row fields were already explicitly delegated to
            # IDE structure defaults/address allocation. No surrounding flags,
            # descriptors, CString fields or opaque prefix is exempted.
            ignored_left.append(left.spans['initial_value']);ignored_right.append(right.spans['initial_value'])
            left_address=left.spans['initial_value'][1]+4
            right_address=right.spans['initial_value'][1]+4
            ignored_left.append((left_address,left_address+4));ignored_right.append((right_address,right_address+4))
        if retained_regions(candidate,left,ignored_left)!=retained_regions(after,right,ignored_right):
            raise BridgeError('Saved table changed protected native record bytes: '+left.name)


def target_for(manifest, target=None):
    target = native_file(target or Path(manifest["native_path"]))
    if target.suffix.lower() != "." + manifest["kind"]:
        raise BridgeError("Table target extension differs from workspace kind.")
    return target


def _clear_editor_allocations(candidate, names):
    raw = bytearray(candidate.raw)
    for row in candidate.rows:
        if row.name in names:
            start, stop = row.spans['address_raw']
            raw[start:stop] = UNALLOCATED_ADDRESS.to_bytes(4, 'little')
    return parse(bytes(raw), candidate.kind)


def check(workspace, target=None):
    manifest, obj, ops, result = load(workspace)
    target = target_for(manifest, target)
    current = target.read_bytes()
    conflict = sha256(current) != manifest["native_sha256"]
    reasons = ["target_changed"] if conflict else []
    try:
        table_context.validate(manifest, ops, target)
    except BridgeError as exc:
        reasons.append(str(exc))
        conflict = True
    response = dict(
        status="blocked" if conflict else "table_ready",
        reasons=reasons,
        target=str(target),
        edited=result != obj.raw,
        row_count=len(parse(result, obj.kind).rows),
        native_sha256=sha256(current),
        candidate_sha256=sha256(result),
        autoshop_verified=False,
    )
    if obj.kind == "stru" and any(op.get("op") == "set" and op.get("field") == "name" for op in ops):
        response.update(execution="project_rename_batch", associated_metadata_pending=True,
                        references_updated=False, requires_close_entire_project=True)
    if obj.kind == "stru":
        type_changes = structure_type_changes(obj, parse(result, obj.kind), ops)
        if type_changes:
            response.update(execution="offline_project_batch", declaration_type_changes=type_changes,
                            requires_close_entire_project=True, compile_pending=True)
    return response


def build(workspace, output, experimental=False):
    manifest, obj, ops, result = load(workspace)
    table_context.validate(manifest, ops, target_for(manifest))
    if result != obj.raw and not experimental:
        raise BridgeError("Table modifications require --experimental.")
    write_new(output, result)
    return dict(
        status="table_built",
        output=str(output.resolve()),
        sha256=sha256(result),
        autoshop_verified=False,
    )


def apply(workspace, target=None, experimental=False, backup_root=None):
    manifest, obj, ops, result = load(workspace)
    if result != obj.raw and not experimental:
        raise BridgeError("Table modifications require --experimental.")
    target = target_for(manifest, target)
    if obj.kind == "stru" and structure_type_changes(obj, parse(result, obj.kind), ops):
        raise BridgeError("For structure member type changes, use offline-export/check/build/apply with the exact closed project.")
    if obj.kind == "stru" and any(op.get("op") == "set" and op.get("field") == "name" for op in ops):
        from autoshop_bridge.workflows.structure_rename import apply_table
        return apply_table(target, manifest["native_sha256"], ops, backup_root)
    with table_context.lock_others(manifest, ops, target):
        response = replace_verified(
            target,
            manifest["native_sha256"],
            result,
            backup_root,
            "table_apply",
            validate_context=lambda: table_context.validate(manifest, ops, target),
        )
    response["autoshop_verified"] = False
    return response


def connect(project, table, pid=None, open_if_missing=False):
    from autoshop_bridge.windows.table_session import WindowsTableSession
    from autoshop_bridge.projects.inventory import scan

    inventory = scan(project)
    found = [
        r
        for r in inventory["files"]
        if r.get("kind") in ("structure", "global_variables")
        and (r.get("name") == table or Path(r["file"]).stem == table)
    ]
    if len(found) != 1:
        raise BridgeError(
            "Expected one registered native table; found {}.".format(len(found))
        )
    target = native_file(Path(found[0]["path"]))
    kind = target.suffix.lower()[1:]
    obj = parse(target.read_bytes(), kind)
    if kind == "stru" and obj.name != table:
        raise BridgeError("Structure name differs from requested document.")
    adapter = WindowsTableSession(Path(inventory["project"]), table, kind, pid)
    opened = adapter.ensure_open(open_if_missing)
    return adapter, target, opened


def editor_read(project, table, pid=None, open_if_missing=False, output=None):
    from autoshop_bridge.windows.table_session import assert_native_table

    adapter, target, opened = connect(project, table, pid, open_if_missing)
    raw = target.read_bytes()
    obj = parse(raw, target.suffix.lower()[1:])
    read_rows = getattr(adapter, "read_complete_grid", adapter.grid)
    rows = read_rows()
    if target.read_bytes() != raw:
        raise BridgeError("Native table changed during editor readback.")
    matches, reason, array_verification = True, None, None
    try:
        array_verification=assert_native_table(obj, rows)
        if array_verification and array_verification['unverified_native_fields']:
            matches,reason=False,'Existing ARRAY native type fields are not fully interpreted; see array_type_verification.'
    except BridgeError as exc:
        matches, reason = False, str(exc)
    result = dict(
        status="table_editor_read",
        schema=1,
        project=adapter.project,
        table=table,
        target=str(target),
        pid=adapter.pid,
        kind=obj.kind,
        opened=opened,
        modified=adapter.dirty(),
        native_sha256=sha256(raw),
        native=obj.document(),
        editor_rows=rows,
        displayed_fields_match_native=matches,
        mismatch_reason=reason,
    )
    result["grid_read"] = getattr(adapter, "last_grid_read", None)
    if array_verification is not None:result['array_type_verification']=array_verification
    if output:
        write_json_new(output, result)
        summary=dict(
            status=result["status"],
            output=str(output.resolve()),
            row_count=len(rows),
            modified=result["modified"],
            displayed_fields_match_native=matches,
        )
        if array_verification is not None:summary['array_type_verification']=array_verification
        return summary
    return result


def semantic_document(obj):
    document = obj.document()
    for row in document["rows"]:
        row["comment"] = (structure_comment_display if obj.kind == 'stru' else comment_display)(row["comment"])
    return document


def _table_editor_operation_batches(operations, member_operations):
    def key(entry):
        position, operation = entry
        if operation in member_operations:
            return operation['name'], 'inner_index' in operation
        return position

    for _, entries in groupby(enumerate(operations), key=key):
        yield [op for _, op in entries]


def _gvt_member_edit_batch(adapter, observed_rows, operations, definitions, guard, proofs):
    from autoshop_bridge.formats.compile_allocations import registered_structure_layout
    from autoshop_bridge.formats.gvt_structure_initials import (
        compare_members, edit_member as edit_initializer, editor_migration_differences, member_type, primitive_initial_matches,
    )
    from autoshop_bridge.formats.offline_globals import RETYPE_SCALARS
    from autoshop_bridge.windows.gvt_member_editor import edit_members

    name = operations[0]['name']
    inner_elements = 'inner_index' in operations[0]
    index, row = next((i, row) for i, row in enumerate(observed_rows) if row['name'] == name)
    shape = type_context.array_descriptor(row['data_type'])
    layout, _ = registered_structure_layout(shape.element_type, definitions)
    planned = row['initial_raw']
    requests = []
    for op in operations:
        inner_index = op.get('inner_index')
        changed = edit_initializer(planned, shape, definitions, name, op['index'], op['member'],
                                   op['expected'], op['value'], inner_index=inner_index)
        if changed == planned:
            continue
        planned = changed
        dtype = member_type(layout, op['member'])
        if inner_elements:
            dtype = type_context.array_descriptor(dtype).element_type
        default = RETYPE_SCALARS[dtype][1]
        expected = op['expected']
        if inner_elements:
            expected = partial(primitive_initial_matches, dtype, expected=expected)
        elif expected is None:
            expected = ('', default)
        value = op['value'] if op['value'] is not None else (default if dtype == 'BOOL' else '')
        requests.append((op['index'], op['member'], expected, value, inner_index))
    if not requests:
        return None

    edit_members(adapter, name, row['data_type'], requests, guard, proofs)
    actual = adapter.grid()
    if len(actual) != len(observed_rows) or actual[index]['name'] != name:
        raise BridgeError('GVT declaration order differs after member edits.')
    live = actual[index]['initial_raw']
    changes = (editor_migration_differences(planned, live, shape, definitions, name) if inner_elements
               else compare_members(planned, live, shape, shape, definitions, name))
    if changes:
        raise FormatRejection('GVT member initializer readback differs from the approved values.',
                              code='gvt_member_readback_mismatch', context=dict(changes=changes))
    row['initial_raw'] = live
    if actual != observed_rows:
        raise BridgeError('Full table readback differs after GVT member edit.')
    return dict(preflight_initial_raw=planned, editor_initial_raw=live)


def _gvt_array_migration_assignments(change, definitions):
    from autoshop_bridge.formats.compile_allocations import registered_structure_layout
    from autoshop_bridge.formats.gvt_structure_initials import (
        editor_migration_differences, member_type, primitive_array_editor_runs,
    )
    from autoshop_bridge.formats.offline_globals import RETYPE_SCALARS

    shape = type_context.array_descriptor(change['after']['data_type'])
    layout, _ = registered_structure_layout(shape.element_type, definitions)
    planned = change['after']['initial_value_raw']
    result = []
    for run in editor_migration_differences(planned, '', shape, definitions, change['name']):
        members = []
        for leaf in run['members']:
            dtype = member_type(layout, leaf['path'])
            if dtype in RETYPE_SCALARS:
                members.append(dict(leaf, default=RETYPE_SCALARS[dtype][1]))
                continue
            inner = type_context.array_descriptor(dtype)
            if inner is None or inner.element_type not in RETYPE_SCALARS:
                raise BridgeError('Unsupported inner array initializer: ' + change['name'] + '.' + leaf['path'])
            for row, start, end, value in primitive_array_editor_runs(leaf['saved'], dtype):
                coordinate = [start] if len(inner.dimensions) == 1 else [row, start]
                members.append(dict(path=leaf['path'], saved=value, default=RETYPE_SCALARS[inner.element_type][1],
                                    inner_start=coordinate, inner_count=end-start))
        result.append(dict(run, members=members))
    return result


def _gvt_array_migration_restore(adapter, desired, index, actual, assignments, definitions, guard, proofs):
    from autoshop_bridge.formats.gvt_structure_initials import editor_migration_differences
    from autoshop_bridge.windows.gvt_member_editor import edit_members

    row = desired[index]
    planned = row['initial_raw']
    row['initial_raw'] = ''
    if actual != desired:
        raise BridgeError('The new GVT array declaration differs from the verified clean initializer layout.')
    def requests():
        for run in assignments:
            for offset in range(run['count']):
                coordinate = [*run['index'][:-1], run['index'][-1] + offset]
                for leaf in run['members']:
                    start = leaf.get('inner_start')
                    defaults = ('', '0', leaf['default']) if leaf['default'] == '0.000000' else ('', leaf['default'])
                    for inner_offset in range(leaf.get('inner_count', 1)):
                        inner_index = [*start[:-1], start[-1] + inner_offset] if start is not None else None
                        yield coordinate, leaf['path'], defaults, leaf['saved'], inner_index

    watch_paths = set()
    if assignments:
        edit_members(adapter, row['name'], row['data_type'], requests(), guard, proofs)
        watch_paths = adapter.last_gvt_member_watch_paths
        actual = adapter.grid()
    observed = actual[index]['initial_raw']
    shape = type_context.array_descriptor(row['data_type'])
    changes = editor_migration_differences(planned, observed, shape, definitions, row['name'])
    if changes:
        raise FormatRejection('Editor array migration initializer readback differs from the approved values.',
                              code='gvt_rank_readback_mismatch', context=dict(changes=changes))
    row['initial_raw'] = observed
    return actual, dict(preflight_initial_raw=planned, editor_initial_raw=observed), watch_paths


def _gvt_array_migration_watch(target, names):
    from autoshop_bridge.formats.gvt_monitor import blocks
    from autoshop_bridge.projects.inventory import bounded_read

    path = target.with_suffix('.csv')
    raw = bounded_read(path) if path.exists() else None
    prefixes = tuple(name.casefold() + '[' for name in names)
    for group in blocks(raw, allow_empty=True, member_coordinates=True):
        if any(line.lstrip('"').casefold().startswith(prefixes) for line in group.split('\n')):
            raise BridgeError('Editor array migration requires file mode when the prior watch includes old array coordinates.')
    return raw


def _gvt_element_transition(change):
    old = type_context.array_descriptor(change['before']['data_type'])
    new = type_context.array_descriptor(change['after']['data_type'])
    if len(old.dimensions) != len(new.dimensions):
        return None
    # Changing only the element in AutoShop can leave the old initializer
    # attached. Flip the old rank at the same size before selecting the final type.
    count = prod(old.dimensions)
    dimensions = f'1,{count}' if len(old.dimensions) == 1 else str(count)
    return f'{old.element_type}[{dimensions}]'


def _gvt_prepare_element_transition(adapter, current, index, intermediate, guard):
    row = current[index]
    expected = list(current)
    expected[index] = dict(row, data_type=intermediate, initial_raw='', allocated_address='')
    guard()
    if adapter.set_cell(row['name'], 'data_type', row['data_type'], intermediate) != expected:
        raise BridgeError('The intermediate GVT array declaration lost the original binding or changed protected fields.')


def editor_edit(
    workspace,
    project,
    table,
    pid=None,
    open_if_missing=False,
    experimental=False,
    dry_run=False,
    save=False,
    close_after=False,
    backup_root=None,
    backend=None,
):
    from autoshop_bridge.formats.gvt_structure_initials import compare_members
    from autoshop_bridge.formats.compile_allocations import registered_structure_layout
    from autoshop_bridge.formats.offline_globals import (
        RETYPE_ARRAY_BITS, RETYPE_SCALARS, array_initializer_after_retype, name_edits, retype_changes,
        scalar_array_explicit_initials, structure_initial_edits, structure_initial_review,
    )
    from autoshop_bridge.windows.table_session import (
        GVT_EDITOR_FIELDS, GVT_RETENTION_DISPLAY, _real_initial_display_matches, add_row, assert_native_table,
    )
    from autoshop_bridge.windows import gvt_move

    if close_after and not save:
        raise BridgeError("--close requires --save; unsaved edits are never discarded.")
    if dry_run and open_if_missing:
        raise BridgeError(
            "--dry-run does not open tabs; open first with table-editor-read --open."
        )
    manifest, obj, ops, result = load(workspace, editor_project=project)
    member_operations = structure_initial_edits(ops) if obj.kind == 'gvt' else []
    member_names = {op['name'] for op in member_operations}
    member_preview = [structure_initial_review(op) for op in member_operations]
    context = manifest.get("editor_type_context", dict(types={}, hashes={}))
    move_requested = obj.kind == 'gvt' and any(op['op'] == 'move' for op in ops)
    move_definitions = _type_definitions(context, manifest) if move_requested else None
    effective_moves = gvt_move.effective_moves(obj, ops, move_definitions) if move_requested else []
    move_bindings = gvt_move.device_bindings(obj, effective_moves, move_definitions) if effective_moves else []
    move_allocations = gvt_move.allocation_resets(obj, effective_moves)
    move_names = {operation['name'] for operation in effective_moves}
    moved_booleans = {row.name for row in obj.rows if row.name in move_names and row.type_code == 1}
    moved_arrays = {row.name for row in obj.rows if row.name in move_names and row.type_code == 128}
    moved_structures = {row.name for row in obj.rows if row.name in move_names and row.type_code == 64}
    default_roots = moved_arrays | moved_structures
    if move_allocations:
        result = _clear_editor_allocations(parse(result, 'gvt'), move_allocations).raw
    named_structure_names = {op["name"] for op in ops if op["op"] == "add"
                     and op["data_type"] in context["types"] and context['types'][op['data_type']]['code']==64}
    # STRU named members have no independent initializer/address columns. Their
    # selector preflight is shared, but the GVT opaque-default exception is not.
    complex_names = named_structure_names if obj.kind == 'gvt' else set()
    array_names={op['name'] for op in ops if op['op']=='add' and type_context.array_descriptor(op['data_type']) is not None}
    builtin_array_names={op['name'] for op in ops if op['op']=='add' and type_context.builtin_array(op['data_type']) is not None}
    retention_names = {op["name"] for op in ops if op["op"] == "set" and op["field"] == "retention"}
    definitions = _type_definitions(context, manifest) if obj.kind == 'gvt' else {}
    type_changes = retype_changes(obj.raw, result, ops, definitions) if obj.kind == "gvt" else []
    planned_array_initials = {}
    scalar_initials = set()
    array_migrations = {}
    element_transitions = {}
    for change in type_changes:
        previous, edited_row = change['before'], change['after']
        if previous['type_code'] != 128:
            continue
        named_element = previous['uninterpreted_metadata']['array_descriptor_raw'][1] == 64
        element_changed = named_element and previous['type_text_raw'] != edited_row['type_text_raw']
        if element_changed or 'initial_migration' in change:
            if change['name'] in member_names:
                raise BridgeError('Use separate plans for editor array migration and member initial edits on the same root.')
            array_migrations[change['name']] = _gvt_array_migration_assignments(change, definitions)
        if element_changed:
            intermediate = _gvt_element_transition(change)
            element_transitions[change['name']] = intermediate
            change['editor_element_transition'] = dict(intermediate=intermediate,
                                                       initial_reset='rank_change')
        if previous['initial_value_raw'] or element_changed:
            planned_array_initials[change['name']] = edited_row['initial_value_raw']
            if not named_element:
                scalar_initials.add(change['name'])
    renames = [op for op in name_edits(ops) if op['expected'] != op['value']] if obj.kind == 'gvt' else []
    rename_info = dict(gvt_renames=[dict(before=op['name'], after=op['value']) for op in renames],
                       automatic_reference_updates=False, compile_pending=True) if renames else {}
    member_changes = structure_type_changes(obj, parse(result, obj.kind), ops) if obj.kind == "stru" else []
    retype_names = {change["name"] for change in type_changes}
    resized_arrays = {change["name"] for change in type_changes if change["after"]["type_code"] == 128}
    named_array_resize = any(change['name'] in resized_arrays
                             and change['after']['uninterpreted_metadata']['array_descriptor_raw'][1] == 64
                             for change in type_changes)
    checked_array_initials = resized_arrays | moved_arrays | member_names
    strict_retentions = retention_names | retype_names | move_names | member_names
    edited = obj.raw != result
    if edited and not experimental and not dry_run:
        raise BridgeError("Table editor modifications require --experimental.")
    target = target_for(manifest)
    migration_watch = _gvt_array_migration_watch(target, array_migrations) if array_migrations and backend is None else None
    structure_guard = None
    if obj.kind == 'stru' and any(op['op'] == 'set' and op['field'] == 'name' and op['expected'] != op['value']
                                  for op in ops):
        from autoshop_bridge.projects.inventory import select_project
        from autoshop_bridge.workflows.offline import _outside
        from autoshop_bridge.workflows.structure_rename import editor_preflight

        backup_root = _outside(backup_root or workspace / 'backups', select_project(project).parent)
        structure_guard, rename_info = editor_preflight(project, target, obj, parse(result, 'stru'))
    position_info = {}
    if obj.kind == 'gvt' and any('before' in op or 'after' in op for op in ops):
        from autoshop_bridge.windows.declaration_edit import _read_gvt_companion
        from autoshop_bridge.workflows.offline import _gvt_order_summary

        position_info = _gvt_order_summary({target.name: obj.raw}, [(target.name, result)],
                                           [(dict(file=target.name, variable_operations=ops), None)])
    companion = target.with_suffix('.csv') if position_info else None
    companion_before = None
    bound_changes = [change for change in type_changes if "device_range" in change]
    bound_dependencies = {}
    if move_bindings:
        from autoshop_bridge.projects import inventory, registration_baseline

        hcp = inventory.select_project(project)
        qualified = registration_baseline.registration_for(hcp)
        try:
            project_raw = inventory._read_hcp(hcp) if qualified is None else qualified[0]
        except PermissionError as exc:
            raise BridgeError('Bound GVT move needs the closed project registration baseline for this session.') from exc
        registration = inventory.registration(project_raw)
        if tuple(registration.findtext(key) for key in ('ProjVersion', 'GCMModal', 'VarAllocVersion')) != (
            'AutoShop V4.12.0.3', 'H6UA16', '1'
        ):
            raise BridgeError('Bound GVT move requires the observed AutoShop V4.12.0.3 Easy522 allocator.')
        if qualified is None:
            bound_dependencies[str(hcp)] = sha256(project_raw)
    if bound_changes or member_names:
        manifest["bound_retype"] = True
        bound_dependencies = _bound_retype_dependencies(project, target, result, bound_changes)
    namespace_enabled = obj.kind == "gvt" and (bool(renames) or any(op["op"] == "add" for op in ops))
    instance_hashes, instance_names = _instance_namespace(target) if namespace_enabled else ({}, set())
    if (any(op['op'] == 'add' and op['name'].casefold() in instance_names for op in ops)
            or any(op['value'].casefold() in instance_names for op in renames)):
        raise BridgeError("Global variable name conflicts with an FBI instance.")
    rename_guard = None
    shape_guard = None
    shape_watch = None
    member_paths = {}
    watch_backup = None
    if renames:
        from autoshop_bridge.projects.inventory import select_project
        from autoshop_bridge.workflows.offline import _outside

        backup_root = _outside(backup_root or workspace / 'backups', select_project(project).parent)
        rename_guard, watch, watch_before = _gvt_editor_rename_baseline(
            project, target, obj, parse(result, 'gvt'), renames, instance_hashes)

    def dependencies():
        type_context.check(context)
        for path, digest in bound_dependencies.items():
            assert_hash(Path(path), digest)
        if namespace_enabled and _instance_namespace(target)[0] != instance_hashes:
            raise BridgeError("Global FBI namespace changed during editor operation.")

    def before_insert():
        assert_hash(target, manifest["native_sha256"])
        table_context.validate(manifest, ops, target)
        dependencies()
        if companion is not None and _read_gvt_companion(companion) != companion_before:
            raise BridgeError('The GVT companion CSV changed before explicit table save.')

    dependencies()
    if save:
        writable_target(target)
    if backend is None:
        adapter, registered, opened = connect(project, table, pid, open_if_missing)
        if registered != target:
            raise BridgeError("Workspace target differs from the registered table.")
        if position_info:
            adapter.validate_insert_before()
    else:
        adapter, opened = backend, False
    with ExitStack() as locks:
        locks.enter_context(table_context.lock_others(manifest, ops, target))
        if (planned_array_initials or member_names) and backend is None:
            locks.enter_context(adapter.gvt_array_initial_readback(planned_array_initials.keys() | member_names))
        if move_requested and backend is None:
            locks.enter_context(adapter.gvt_move_readback())
        if renames and backend is None:
            locks.enter_context(adapter.gvt_rename_readback())
        for path in sorted(bound_dependencies):
            dependency = Path(path)
            if dependency.suffix.casefold() == ".stru" or (
                dependency.suffix.casefold() == ".gvt" and dependency.parent != target.parent
            ):
                locks.enter_context(target_lock(dependency))
        for path in sorted(instance_hashes):
            locks.enter_context(target_lock(Path(path)))
        locks.enter_context(target_lock(target))
        raw = assert_hash(target, manifest["native_sha256"])
        if companion is not None:
            companion_before = _read_gvt_companion(companion)
        before = adapter.grid()
        if adapter.dirty():
            raise BridgeError("Table editor has unsaved changes.")
        array_verification=assert_native_table(obj, before, strict_retention_names=strict_retentions,
                                              exact_array_initials=checked_array_initials,
                                              equivalent_scalar_initials=scalar_initials)
        dependencies()
        if rename_guard:
            rename_guard()
        if structure_guard:
            structure_guard()
        prepare_rows=getattr(adapter,'prepare_edit_rows',None)
        if edited and (not dry_run or move_requested) and callable(prepare_rows):
            large_prepare = getattr(adapter, "prepare_large_field_edit_rows", None)
            large_before = None
            if callable(large_prepare) and all(op["op"] == "set" and op["field"] in GVT_EDITOR_FIELDS for op in ops):
                large_before = large_prepare(before)
            if large_before is not None:
                before = large_before
            elif position_info and backend is None:
                before = prepare_rows(before, positioned=True)
            else:
                before = prepare_rows(before)
            if adapter.dirty():raise BridgeError('Table editor became dirty while preparing actual declaration metadata.')
            assert_hash(target,manifest['native_sha256'])
            array_verification=assert_native_table(obj, before, strict_retention_names=strict_retentions,
                                                  exact_array_initials=checked_array_initials,
                                                  equivalent_scalar_initials=scalar_initials)
            dependencies()
        requested_types = {op["data_type"] for op in ops if op["op"] == "add" and op["name"] in named_structure_names}
        for op in ops:
            if op["op"] == "set" and op["field"] == "data_type" and op["expected"] != op["value"]:
                value = op["value"]
                selector = ("ARRAY" if "[" in value else "STRING" if value.startswith("STRING<") else value)
                requested_types.add(selector)
        if array_names:requested_types.add('ARRAY')
        probe = next((r for r in before if type_context.descriptor(r['data_type']) is not None),None)
        if probe is None and before and not array_names:probe=before[0]
        deferred_preflight = bool(requested_types) and probe is None
        if requested_types and probe is not None:
            choices = adapter.selector_choices(probe["name"], "data_type", probe["data_type"])
            if any(choices.count(name) != 1 for name in requested_types):
                raise BridgeError("Requested data type is unavailable or ambiguous in the IDE selector.")
            if adapter.grid() != before or adapter.dirty():
                raise BridgeError("Table changed during type selector preflight.")
        if move_requested and edited:
            gvt_move.preflight(before, effective_moves, companion_before, default_roots, move_bindings)
        move_preview = [dict(name=name, before=address, after=UNALLOCATED_ADDRESS)
                        for name, address in move_allocations.items()]
        if dry_run:
            preview = dict(
                status="table_editor_ready", row_count=len(before), edited=edited,
                selector_preflight="pending_first_default_row" if deferred_preflight else "performed" if requested_types else "not_required",
            )
            if type_changes:
                preview["gvt_type_changes"] = type_changes
            if member_operations:
                preview.update(gvt_structure_initial_changes=member_preview, compile_pending=True)
            if member_changes:
                preview.update(declaration_type_changes=member_changes, compile_pending=True)
            preview.update(rename_info)
            preview.update(position_info)
            if move_requested:
                preview['native_allocation_updates'] = move_preview
                if move_bindings:
                    preview['gvt_preserved_device_bindings'] = move_bindings
                preparation = getattr(adapter, 'last_edit_row_preparation', None)
                if preparation is not None and preparation.get('materialized_fields'):
                    preview['gvt_move_viewport_preparation'] = preparation
            return preview
        if not edited:
            if close_after:
                adapter.close()
            return dict(
                status="unchanged_closed" if close_after else "unchanged",
                row_count=len(before),
            )
        if (named_array_resize or scalar_initials or member_names) and backend is None:
            locked_paths = {target, *table_context.global_files(target.parent),
                            *(Path(path) for path in bound_dependencies), *(Path(path) for path in instance_hashes)}
            shape_guard, shape_watch = _gvt_shape_save_baseline(
                project, target, locked_paths, member_paths=member_paths if member_operations or array_migrations else None)
            if array_migrations and migration_watch != shape_watch:
                raise BridgeError('The GVT watch changed after the array migration preflight.')
        saved = create_backup(target, raw, backup_root, "table_editor")
        if shape_watch is not None:
            watch_backup = str(saved / 'original.gvt-resize-watch.csv')
            write_new(Path(watch_backup), shape_watch)
            assert_hash(Path(watch_backup), sha256(shape_watch))
        companion_receipt = None
        if companion is not None:
            companion_receipt = dict(path=str(companion), before_sha256=None, backup=None)
            if companion_before is not None:
                companion_backup = saved / 'original.gvt-companion.csv'
                write_new(companion_backup, companion_before)
                assert_hash(companion_backup, sha256(companion_before))
                companion_receipt.update(before_sha256=sha256(companion_before), backup=str(companion_backup))
            write_json_new(saved / 'gvt_companion_before.json', companion_receipt)
        if rename_guard and watch_before is not None:
            watch_backup = str(create_backup(watch, watch_before, backup_root, 'gvt_rename_watch_csv'))
        write_json_new(
            saved / "table_editor_before.json", dict(rows=before, native=obj.document(),array_type_verification=array_verification)
        )
        write_json_new(
            saved / "table_editor_changes.json", dict(schema=1, operations=ops)
        )
        write_json_new(saved / "table_editor_dependencies.json", dict(types=context, instances=instance_hashes))
        preparation=getattr(adapter,'last_edit_row_preparation',None)
        if preparation is not None and preparation.get('materialized_fields'):
            write_json_new(saved/'table_editor_preparation.json',preparation)
        if adapter.dirty() or adapter.grid() != before:
            raise BridgeError("Table editor changed during backup.")
        assert_hash(target, manifest["native_sha256"])
        table_context.validate(manifest, ops, target)
        dependencies()
        if shape_guard:
            shape_guard()
        current = copy.deepcopy(before)
        cleared_allocations = dict(move_allocations)
        move_evidence = []
        member_evidence = []
        initializer_encodings = {}
        if default_roots and backend is None:
            source = next(row for row in before if row['name'] in default_roots)
            locks.enter_context(adapter.gvt_move_removal(source))
        stage = 'buffer_edit'
        candidate_digest = sha256(result) if rename_guard or structure_guard or position_info or shape_guard else None
        try:
            for batch in _table_editor_operation_batches(effective_moves if move_requested else ops, member_operations):
                op = batch[0]
                desired = copy.deepcopy(current)
                if op["op"] == "move":
                    movement = {}
                    move_evidence.append(movement)
                    if op['name'] in default_roots:
                        desired = gvt_move.move_default_root(adapter, current, op, before_insert, movement,
                                                            structure=op['name'] in moved_structures)
                    else:
                        desired = gvt_move.move_row(adapter, current, op, before_insert, movement)
                elif op in member_operations:
                    encoding = _gvt_member_edit_batch(adapter, desired, batch, definitions, before_insert, member_evidence)
                    if encoding is not None:
                        initializer_encodings[op['name']] = encoding
                        member_paths.setdefault(op['name'], set()).update(adapter.last_gvt_member_watch_paths)
                elif op["op"] == "set":
                    index, row = next((i, r) for i, r in enumerate(desired) if r["name"] == op["name"])
                    field = op["field"]
                    expected = (
                        (structure_comment_display if obj.kind == 'stru' else comment_display)(op["expected"])
                        if field == "comment"
                        else op["expected"]
                    )
                    value = (
                        (structure_comment_display if obj.kind == 'stru' else comment_display)(op["value"])
                        if field == "comment"
                        else op["value"]
                    )
                    if field == "retention":
                        expected = GVT_RETENTION_DISPLAY[expected]
                        value = GVT_RETENTION_DISPLAY[value]
                    visible_before = row[field]
                    real_initial = obj.kind == "gvt" and field == "initial_value" and row["data_type"] == "REAL"
                    if real_initial:
                        matches_before = (row["initial_raw"] == expected
                                          and _real_initial_display_matches(expected, visible_before))
                    else:
                        matches_before = visible_before == expected or (
                            field == "data_type" and expected == "STRING<128>" and visible_before == "STRING")
                    if not matches_before:
                        raise BridgeError("Table editor field changed before edit.")
                    if expected == value:
                        continue
                    row[field] = value
                    if field == 'name' and obj.kind == 'gvt':
                        row['full_name'] = value
                    if field == "initial_value":
                        row["initial_raw"] = value
                    structure_retype = (obj.kind == "gvt" and field == "data_type"
                                        and context["types"].get(value, {}).get("code") == 64)
                    if obj.kind == "gvt" and field == "data_type":
                        if value in RETYPE_SCALARS:
                            bits, initial = RETYPE_SCALARS[value]
                            row.update(initial_raw=initial, initial_value=initial)
                        elif structure_retype:
                            bits = None  # Resolved by the live AutoShop declaration layout.
                            row.update(initial_raw="", initial_value="...")
                        elif value.startswith("STRING<"):
                            bits = type_context.descriptor(value).string_length * 8
                        else:
                            array = type_context.array_descriptor(value)
                            element_bits = RETYPE_ARRAY_BITS.get(array.element_type)
                            if element_bits is None:
                                _, element_bits = registered_structure_layout(array.element_type, definitions)
                            bits = element_bits * prod(array.dimensions)
                            if row['name'] in member_names:
                                from autoshop_bridge.formats.gvt_structure_initials import resize

                                old = type_context.array_descriptor(expected)
                                initial = (resize(row['initial_raw'], old, array, definitions, row['name'])
                                           if row['initial_raw'] else '')
                            elif row['name'] in planned_array_initials:
                                initial = planned_array_initials[row['name']]
                            else:
                                prior_array = type_context.array_descriptor(expected)
                                initial = array_initializer_after_retype(row["initial_raw"], prior_array, array)
                            row.update(initial_raw=initial, initial_value="...")
                        if row["allocated_address"]:
                            cleared_allocations[row["name"]] = int(row["allocated_address"], 16)
                        row["allocated_address"] = ""
                        if bits is not None:
                            row["bit_length"] = "nBitLen:" + str(bits)
                    intermediate = element_transitions.get(row['name']) if field == 'data_type' else None
                    if intermediate:
                        _gvt_prepare_element_transition(adapter, current, index, intermediate, before_insert)
                        visible_before = intermediate
                        before_insert()
                    actual = adapter.set_cell(op["name"], field, visible_before, value)
                    if field == 'data_type' and row['name'] in array_migrations:
                        actual, encoding, paths = _gvt_array_migration_restore(
                            adapter, desired, index, actual, array_migrations[row['name']], definitions,
                            before_insert, member_evidence)
                        initializer_encodings[row['name']] = encoding
                        if paths:
                            member_paths.setdefault(row['name'], set()).update(paths)
                    elif field == 'data_type' and row['name'] in (planned_array_initials.keys() | member_names) and index < len(actual):
                        initial = row['initial_raw']
                        observed = actual[index]['initial_raw']
                        if initial and observed and observed != initial:
                            shape = type_context.array_descriptor(value)
                            if row['name'] in scalar_initials:
                                equivalent = (scalar_array_explicit_initials(initial, shape)
                                              == scalar_array_explicit_initials(observed, shape))
                            else:
                                equivalent = not compare_members(initial, observed, shape, shape, definitions, row['name'])
                            if equivalent:
                                initializer_encodings[row['name']] = dict(preflight_initial_raw=initial,
                                                                           editor_initial_raw=observed)
                                row['initial_raw'] = observed
                    if structure_retype and index < len(actual):
                        bit_length = actual[index]["bit_length"]
                        observed_widths = {prior["bit_length"] for prior in current
                                           if prior["data_type"] == value and prior["bit_length"]}
                        if (not re.fullmatch(r"nBitLen:[1-9][0-9]*", bit_length)
                                or (observed_widths and observed_widths != {bit_length})):
                            raise BridgeError("GVT editor structure width differs: " + row["name"])
                        row["bit_length"] = bit_length
                    if (field == "data_type" and value == "STRING<128>" and index < len(actual)
                            and actual[index]["data_type"] == "STRING"):
                        row["data_type"] = "STRING"
                    if (real_initial and index < len(actual)
                            and _real_initial_display_matches(value, actual[index][field])):
                        row[field] = actual[index][field]
                    if (field == "retention" and row["allocated_address"] and index < len(actual)
                            and actual[index]["name"] == row["name"] and actual[index]["allocated_address"] == ""):
                        # A normal retention change invalidates only the selected
                        # row's allocation. The address is assigned by AutoShop.
                        cleared_allocations[row["name"]] = int(row["allocated_address"], 16)
                        row["allocated_address"] = ""
                    if actual != desired:
                        raise BridgeError("Full table readback differs after edit.")
                else:
                    desired = add_row(adapter, current, op, obj.kind, complex_type=op["name"] in complex_names,
                                      preflight_types=requested_types if deferred_preflight else (),
                                      before_insert=before_insert if position_info else None)
                    deferred_preflight=False
                current = desired
                assert_hash(target, manifest["native_sha256"])
                table_context.validate(manifest, ops, target)
                dependencies()
                if rename_guard:
                    rename_guard()
                if structure_guard:
                    structure_guard()
            if adapter.grid() != current or not adapter.dirty():
                raise BridgeError("Table final readback/dirty state differs.")
            if companion_receipt is not None:
                before_insert()
            candidate = parse(result, obj.kind)
            if initializer_encodings:
                raw_candidate = candidate.raw
                for row in reversed(candidate.rows):
                    encoding = initializer_encodings.get(row.name)
                    if encoding is not None:
                        start, end = row.spans['initial_value']
                        raw_candidate = raw_candidate[:start] + string(encoding['editor_initial_raw']) + raw_candidate[end:]
                candidate = parse(raw_candidate, obj.kind)
            if cleared_allocations and not move_requested:
                candidate = _clear_editor_allocations(candidate, cleared_allocations)
            if rename_guard or position_info or initializer_encodings:
                candidate_digest = sha256(candidate.raw)
            array_verification=assert_native_table(candidate, current,strict_array_names=array_names,
                                                   strict_retention_names=strict_retentions,
                                                   exact_array_initials=moved_arrays | planned_array_initials.keys() | member_names)
            write_json_new(
                saved / "table_editor_expected.json",
                dict(rows=current, native=candidate.document(),array_type_verification=array_verification),
            )
            response = dict(
                status="table_editor_updated_not_saved",
                target=str(target),
                backup=str(saved),
                row_count=len(current),
                opened=opened,
                requires_manual_save=True,
                autoshop_verified=False,
            )
            if strict_retentions or move_requested:
                response["pending_allocation_names"] = sorted(cleared_allocations)
            if move_requested:
                response['gvt_editor_moves'] = move_evidence
                response['native_allocation_updates'] = move_preview
                if move_bindings:
                    response['gvt_preserved_device_bindings'] = move_bindings
            if type_changes:
                response["gvt_type_changes"] = type_changes
            if initializer_encodings:
                response['gvt_initializer_encodings'] = initializer_encodings
            if member_operations:
                response.update(gvt_structure_initial_changes=member_preview, gvt_member_editor_readback=member_evidence,
                                compile_pending=True)
            elif array_migrations:
                response.update(gvt_member_editor_readback=member_evidence, compile_pending=True)
            if member_changes:
                response.update(declaration_type_changes=member_changes, compile_pending=True)
            response.update(rename_info)
            response.update(position_info)
            if companion_receipt is not None:
                response['gvt_companion'] = dict(companion_receipt, after_sha256=companion_receipt['before_sha256'],
                                                 changed=False)
            if watch_backup:
                response['watch_backup'] = watch_backup
            if renames and getattr(adapter, 'last_gvt_rename_readback', None):
                response['gvt_rename_readback'] = adapter.last_gvt_rename_readback
            for field, proof in getattr(adapter, "last_field_readbacks", {}).items():
                response[field + "_readback"] = dict(before_save=proof)
            if array_verification is not None:response['array_type_verification']=array_verification
            if save:
                assert_hash(target, manifest["native_sha256"])
                table_context.validate(manifest, ops, target)
                dependencies()
                stage = 'save'
                if rename_guard:
                    adapter.save(before_dispatch=rename_guard)
                elif structure_guard:
                    adapter.save(before_dispatch=structure_guard)
                elif position_info:
                    adapter.save(before_dispatch=before_insert)
                elif shape_guard:
                    adapter.save(before_dispatch=shape_guard)
                else:
                    adapter.save()
                stage = 'disk_readback'
                after_raw = target.read_bytes()
                after = parse(after_raw, obj.kind)
                if move_requested and after.raw != candidate.raw:
                    raise BridgeError('Saved GVT bytes differ from the approved declaration move and allocation reset.')
                if structure_guard and after_raw != candidate.raw:
                    raise BridgeError('Saved structure bytes differ from the approved member edits.')
                if adapter.dirty():
                    raise BridgeError("Table is still dirty after save.")
                if move_requested and backend is None:
                    with adapter.gvt_move_readback(after_save=True):
                        saved_grid = adapter.grid()
                else:
                    saved_grid = adapter.grid()
                if saved_grid != current:
                    raise BridgeError("Table view changed during save.")
                array_verification=assert_native_table(after, current, strict_array_names=array_names,
                                                       strict_retention_names=strict_retentions,
                                                       exact_array_initials=checked_array_initials)
                _assert_editor_saved(candidate, after, complex_names)
                if obj.kind=='gvt' and any(row.name in builtin_array_names and row.initial_raw!='' for row in after.rows):
                    raise BridgeError('Saved ARRAY default native initializer differs from the observed empty record.')
                dependencies()
                table_context.validate(manifest, ops, target, include_target=False)
                if rename_guard:
                    update = rename_guard(sha256(after_raw))
                    response['editor_generated_files'] = [update] if update else []
                if structure_guard:
                    structure_guard(sha256(after_raw))
                    response['non_target_unchanged'] = True
                if shape_guard:
                    response.update(shape_guard(after))
                response.update(
                    status="table_editor_saved",
                    requires_manual_save=False,
                    sha256=sha256(after_raw),
                )
                if strict_retentions:
                    response["native_allocation_updates"] = [dict(name=name, before=address, after=UNALLOCATED_ADDRESS)
                                                              for name, address in cleared_allocations.items()]
                for field, proof in getattr(adapter, "last_field_readbacks", {}).items():
                    response.setdefault(field + "_readback", {})["after_save"] = proof
                if array_verification is not None:response['array_type_verification']=array_verification
                if complex_names:
                    response["complex_initialization"] = dict(scope="IDE defaults; hidden preview is independent from native initializer", native=[r.document() for r in after.rows if r.name in complex_names], editor=[r for r in current if r["name"] in complex_names])
                if close_after:
                    adapter.close()
                    if rename_guard:
                        update = rename_guard(sha256(after_raw))
                        response['editor_generated_files'] = [update] if update else []
                    if structure_guard:
                        structure_guard(sha256(after_raw))
                    if shape_guard:
                        response.update(shape_guard(after))
                    response["status"] = "table_editor_saved_closed"
                if companion_receipt is not None:
                    companion_after = _read_gvt_companion(companion)
                    companion_receipt.update(after_sha256=None if companion_after is None else sha256(companion_after),
                                             changed=companion_after != companion_before)
                    if move_requested:
                        companion_receipt['added_empty_bool_placeholders'] = gvt_move.verify_watch_order(
                            companion_before, companion_after, [row.name for row in after.rows], moved_booleans)
                    response['gvt_companion'].update(companion_receipt)
            write_json_new(saved / "table_editor_result.json", response)
            return response
        except (BridgeError, OSError) as exc:
            if rename_guard or structure_guard or position_info or shape_guard:
                try:
                    actual = sha256(target.read_bytes())
                except OSError:
                    actual = None
                old_digest = manifest['native_sha256']
                state = ('unavailable' if actual is None else 'baseline_bytes' if actual == old_digest
                         else 'candidate_bytes' if actual == candidate_digest else 'different_bytes')
                error_code = ('gvt_editor_move_partial' if move_requested
                              else 'gvt_editor_rename_partial' if rename_guard
                              else 'structure_editor_rename_partial' if structure_guard
                              else 'gvt_editor_member_partial' if member_operations
                              else 'gvt_editor_element_migration_partial' if element_transitions
                              else 'gvt_editor_rank_migration_partial' if array_migrations
                              else 'gvt_editor_array_resize_partial' if shape_guard else 'gvt_editor_insert_partial')
                raise FormatRejection(str(exc), code=error_code, context=dict(
                    phase=stage, backup=str(saved), watch_backup=watch_backup, disk_state=state, native_sha256=actual,
                    original_sha256=old_digest, candidate_sha256=candidate_digest,
                    **({'gvt_editor_moves': move_evidence} if move_requested else {}),
                    **({'gvt_member_navigation': getattr(adapter, 'gvt_member_navigation', [])}
                       if member_operations or array_migrations else {}),
                    **({'gvt_member_editor_readback': member_evidence} if member_evidence else {}),
                    **({'gvt_companion': companion_receipt} if companion_receipt is not None else {}))) from exc
            raise BridgeError(
                "{} Table buffer or saved file may have changed; inspect AutoShop. Backup: {}".format(
                    exc, saved
                )
            ) from exc


def editor_close(project, table, pid=None):
    from autoshop_bridge.windows.table_session import assert_native_table

    adapter, target, _ = connect(project, table, pid)
    raw = target.read_bytes()
    obj = parse(raw, target.suffix.lower()[1:])
    if adapter.dirty():
        raise BridgeError("Refusing to close an unsaved table.")
    assert_native_table(obj, adapter.grid())
    adapter.close()
    assert_hash(target, sha256(raw))
    return dict(status="table_editor_closed", table=table, target=str(target))
