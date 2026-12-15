"""Six-column FC edits; no invented initializer or retention state."""

import copy
from pathlib import Path

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import fc, st, tables
from autoshop_bridge.formats.declaration_types import declaration_resize, type_changes
from autoshop_bridge.formats.fb import Reader
from autoshop_bridge.formats.tables import identifier
from autoshop_bridge.formats.scalar_types import STRING_DEFAULT_LENGTH
from autoshop_bridge.projects.identifiers import easy522_soft_element, precheck_addition_names, require_new_identifier
from autoshop_bridge.projects import types as type_context
from autoshop_bridge.projects.types import descriptor, selector_name, builtin_array, array_ui_type_matches, array_descriptor
from autoshop_bridge.storage import assert_hash, create_backup, regular_file, sha256, target_lock, write_json_new
from autoshop_bridge.windows.session import assert_clean_native, snapshot, verify_saved
from autoshop_bridge.formats.offline_fc import rebuild as rebuild_fc, NUMERIC_SCALARS


def verify_native_preserved(before, after, operations, *, expected_source=None):
    """Authenticate the FC envelope and all non-target native record bytes."""
    old,new=fc.parse(before),fc.parse(after)
    if new.source != (old.source if expected_source is None else expected_source):
        raise BridgeError('FC variable save changed the body.')
    def count_offset(raw,obj):
        reader=Reader(raw,obj.variable_header_offset,obj.inner_offset-4)
        reader.string();reader.u32()
        return reader.pos
    if before[:count_offset(before,old)]!=after[:count_offset(after,new)]:
        raise BridgeError('FC variable save changed the opaque FC envelope/header.')
    native_validation = "exact"
    body_changed = old.source != new.source
    if before[old.inner_offset - 4:old.inner_offset] != after[new.inner_offset - 4:new.inner_offset]:
        raise BridgeError("FC variable save changed the protected inner metadata or tail.")
    old_inner, new_inner = old.inner, new.inner
    if body_changed:
        protected_prefix_same = old_inner.raw[:old_inner.length_offset] == new_inner.raw[:new_inner.length_offset]
        protected_tail_same = (old_inner.raw[old_inner.payload_offset + old_inner.payload_length:]
                               == new_inner.raw[new_inner.payload_offset + new_inner.payload_length:])
        metadata_same = protected_prefix_same and protected_tail_same
    else:
        metadata_same = old_inner.raw == new_inner.raw
    if not metadata_same:
        if (not st.is_archive_62(old.inner.raw)
                or not st.matches_saved_zero_line_refresh(old_inner, new_inner, verified_body_change=body_changed)):
            raise BridgeError("FC variable save changed the protected inner metadata or tail.")
        native_validation = "fc_zero_line_table_normalized"
    native_sets = [op for op in operations if op['op']=='set' and op['field'] != 'comment']
    expected_raw = rebuild_fc(before,native_sets) if native_sets else before
    expected=fc.parse(expected_raw)
    names = [v.name for v in old.variables]
    comments = {}
    for op in operations:
        if op['op'] == 'add':
            names.append(op['name'])
        elif op['field'] in ('comment', 'name'):
            index = names.index(op['name'])
            if op['field'] == 'name':
                names[index] = op['value']
            else:
                comments[index] = op['value']
    if [v.name for v in new.variables] != names:
        raise BridgeError('FC variable save changed native record ordering/count.')
    def regions(raw,var):
        reader=Reader(raw,var.offset,var.end)
        reader.string();reader.u32();reader.string();start=reader.pos
        reader.string();end=reader.pos
        return raw[var.offset:start],raw[start:end],raw[end:var.end]
    for index, (left,right) in enumerate(zip(expected.variables,new.variables)):
        a,b=regions(expected_raw,left),regions(after,right)
        if (a[0]!=b[0] or a[2]!=b[2]
                or (index not in comments and a[1]!=b[1])
                or right.comment!=comments.get(index,left.comment)):
            raise BridgeError('FC variable save changed unrequested native record bytes: '+left.name)
    return native_validation


def validate(document, rows, types=None, *, project_names=(), easy522=False):
    from autoshop_bridge.windows.variables import validate_value

    precheck_addition_names(document, easy522=easy522)
    types=types or {}
    if not isinstance(document, dict) or set(document) != {"schema", "operations"} or document["schema"] != 1:
        raise BridgeError("FC changes require schema=1 and operations.")
    operations = document["operations"]
    if not isinstance(operations, list) or not 1 <= len(operations) <= 32:
        raise BridgeError("Expected 1..32 explicit FC operations.")
    planned = copy.deepcopy(rows)
    original_names = {row['name'] for row in rows}
    for op in operations:
        if not isinstance(op, dict):
            raise BridgeError("FC operation must be an object.")
        if op.get("op") == "set":
            if set(op) != {"op", "name", "field", "expected", "value"} or op["field"] not in ("name", "comment", "category", "data_type"):
                raise BridgeError("FC set supports name/comment/category and supported data_type changes.")
            matches = [r for r in planned if r["name"] == op["name"]]
            if (len(matches) != 1 or not isinstance(op["expected"], str)
                    or (matches[0][op['field']] != op["expected"]
                        and not (op['field'] == 'data_type' and matches[0]['data_type'] == 'STRING'
                                 and op['expected'] == 'STRING<128>'))):
                raise BridgeError("FC variable field baseline differs.")
            field=op['field']
            if field=='comment':
                validate_value("comment", op["value"], matches[0])
            elif field == 'name':
                if op['name'] not in original_names:
                    raise BridgeError('FC rename requires an existing input declaration.')
                if op['value'] != op['expected']:
                    require_new_identifier(op['value'], project_names=project_names,
                        existing_names=(r['name'] for r in planned if r is not matches[0]),
                        soft_element_names=easy522_soft_element(op['value']) if easy522 else ())
                original_names.remove(op['name'])
                original_names.add(op['value'])
            elif field == 'data_type' and matches[0]['data_type'] not in NUMERIC_SCALARS:
                if op['name'] not in original_names:
                    raise BridgeError('FC resize requires an existing declaration.')
                declaration_resize(op['expected'], op['value'], category=matches[0]['category'], host='fc')
            elif (matches[0]['data_type'] not in NUMERIC_SCALARS
                  or not isinstance(op['value'],str)
                  or op['value'] not in (NUMERIC_SCALARS if field=='data_type' else ('VAR','IN','OUT','INOUT'))
                  or op['name'] not in original_names):
                raise BridgeError('FC category/type set requires an existing numeric scalar row and an observed value.')
            matches[0][field] = op["value"]
        elif op.get("op") == "add":
            if set(op) != {"op", "name", "data_type", "category", "initial_value", "comment"}:
                raise BridgeError("FC add requires name/category/data_type/initial_value/comment.")
            array=array_descriptor(op['data_type'])
            definition=types.get(op['data_type'],{}) if isinstance(op['data_type'],str) else {}
            named_array=(array is not None and definition.get('code')==128 and definition.get('element_code')==64
                         and definition.get('element_type')==array.element_type and definition.get('path'))
            named_root=(array is None and definition.get('code')==64 and definition.get('path')
                        and isinstance(op['data_type'],str) and op['data_type'].isidentifier())
            if (not identifier(op["name"]) or op["category"] not in ("VAR", "IN", "OUT", "INOUT")
                    or (descriptor(op["data_type"]) is None and builtin_array(op['data_type']) is None
                        and not named_array and not named_root)
                    or op["initial_value"] is not None
                    or any(r["name"].casefold() == op["name"].casefold() for r in planned)
                    or len(planned) >= 4096):
                raise BridgeError("FC additions require unique supported scalar/ARRAY/structure-root variables and initial_value=null.")
            validate_value("comment", op["comment"], {})
            planned.append(dict(name=op["name"], data_type=op["data_type"], category=op["category"], comment=op["comment"]))
        else:
            raise BridgeError("FC operation unsupported; deletion/type/return-type changes are pending.")
    return operations


def edit_connected(adapter, target, opened, document, expected, save, close_after,
                   dry_run, backup_root):
    from autoshop_bridge.windows.variables import (
        _backup_rename_project, _body_rename, _check_rename_project_state, _easy522_address_additions,
        _rename_project_state,
    )

    with target_lock(target):
        raw = assert_hash(target, expected.lower())
        original = assert_clean_native(adapter, target, raw)
        before = snapshot(adapter, target)
        raw_operations=document.get('operations') if isinstance(document,dict) else None
        named=[op['data_type'] for op in raw_operations if isinstance(op,dict) and op.get('op')=='add'
               and isinstance(op.get('data_type'),str) and descriptor(op['data_type']) is None
               and builtin_array(op['data_type']) is None] if isinstance(raw_operations,list) else []
        context=(type_context.ide_catalog(Path(adapter.project),named,target.stem,target=target) if named else dict(types={},hashes={}))
        type_context.check(context)
        for dtype in named:
            definition=context['types'].get(dtype,{})
            if definition.get('code')==64 and definition.get('path'):
                tables.registered_structure_definition(dtype,
                    {dtype:regular_file(Path(definition['path'])).read_bytes()})
        type_context.check(context)
        renaming = isinstance(raw_operations, list) and any(
            isinstance(op, dict) and op.get('op') == 'set' and op.get('field') == 'name' for op in raw_operations
        )
        project = Path(adapter.project)
        protected = None
        project_names = ()
        if renaming:
            observed, registration, protected = _rename_project_state(project)
            if protected.get(target) != raw:
                raise BridgeError('FC rename baseline differs from the protected project files.')
            metadata = observed['project_metadata']
            easy522 = (metadata['ProjVersion'], metadata['GCMModal']) == ('AutoShop V4.12.0.3','H6UA16')
            project_names = tuple(row['name'] for row in registration if row['name'])
        else:
            easy522 = _easy522_address_additions(project, raw_operations)
        operations = validate(document, before["variables"], context['types'], project_names=project_names, easy522=easy522)
        native_sets=[op for op in operations if op['op']=='set' and op['field']!='comment']
        type_preview=[]
        if native_sets:
            # Qualify the real input CString/code/three-tail profile before any
            # backup or UI mutation; a displayed type alone is insufficient.
            candidate = fc.parse(rebuild_fc(raw,native_sets))
            type_preview = type_changes(original, candidate, native_sets)
        additions = [op for op in operations if op["op"] == "add"]
        rename_scope = dict(local_body='AutoShop', external_references='unchanged')
        if dry_run:
            return dict(status="variables_ready", operations=operations, variable_count=len(before["variables"]),
                        selector_preflight="pending_first_default_row" if additions and not before["variables"]
                        else "not_performed", **({'rename_scope':rename_scope} if renaming else {}),
                        **({'declaration_type_changes':type_preview,'compile_pending':True} if type_preview else {}))
        if all(op["op"] == "set" and op["expected"] == op["value"] for op in operations):
            if close_after:
                adapter.close()
            return dict(status="unchanged_closed" if close_after else "unchanged",
                        target=str(target), variable_count=len(before["variables"]))
        saved = create_backup(target, raw, backup_root, "fc_editor_variables")
        protected_backups = _backup_rename_project(target, saved, protected) if renaming else None
        write_json_new(saved / "editor_before.json", before)
        write_json_new(saved / "variable_changes.json", document)
        write_json_new(saved / 'type_context.json',context)
        again = snapshot(adapter, target)
        if any(again[k] != before[k] for k in ("source", "variables", "native_sha256", "modified")):
            raise BridgeError("FC changed during variable backup.")
        assert_hash(target, expected.lower())
        if renaming:
            _check_rename_project_state(project, registration, protected, target, raw)
        current = copy.deepcopy(before["variables"])
        expected_body = before['source']
        rename_readback = []
        phase = 'buffer_edit'

        def check_body_and_disk():
            type_context.check(context)
            if adapter.read().source.decode("utf-8") != expected_body:
                raise BridgeError("FC variable edit changed body.")
            assert_hash(target, expected.lower())

        def set_field(name, field, old, value):
            nonlocal current, expected_body
            if field == 'data_type' and old == value:
                return
            desired = copy.deepcopy(current)
            next(r for r in desired if r["name"] == name)[field] = value
            if desired == current:
                return
            if field == 'data_type':
                old = next(r['data_type'] for r in current if r['name'] == name)
            actual = adapter.set_cell(name, field, old, value)
            scalar=descriptor(value) if field=='data_type' else None
            array=array_descriptor(value) if field=='data_type' else None
            if array is not None:
                row=next(r for r in actual if r['name']==name)
                if not array_ui_type_matches(array,row['data_type']):
                    raise BridgeError('FC ARRAY selection returned different element type or dimensions.')
                next(r for r in desired if r['name']==name)['data_type']=row['data_type']
            if scalar is not None and scalar.code==2048:
                row=next(r for r in actual if r['name']==name)
                allowed_types=(scalar.canonical,'STRING') if scalar.string_length==STRING_DEFAULT_LENGTH else (scalar.canonical,)
                if row['data_type'] not in allowed_types:
                    raise BridgeError('FC STRING selection returned an unexpected display type.')
                next(r for r in desired if r['name']==name)['data_type']=row['data_type']
            if actual != desired:
                raise BridgeError("FC full-table readback differs after edit.")
            current = actual
            if field == 'name':
                observed_body = adapter.read().source.decode('utf-8')
                count = _body_rename(expected_body, observed_body, old, value)
                rename_readback.append(dict(before=old, after=value, body_identifier_replacements=count))
                expected_body = observed_body
            check_body_and_disk()

        def inspect_selectors(probe):
            types = adapter.selector_choices(probe["name"], "data_type", probe["data_type"])
            categories = adapter.selector_choices(probe["name"], "category", probe["category"])
            if categories != ["VAR", "IN", "OUT", "INOUT"] or any(types.count(selector_name(op["data_type"])) != 1 for op in additions):
                raise BridgeError("FC type/category selector differs.")

        try:
            probe = next((r for r in current if descriptor(r['data_type']) is not None), None)
            deferred_selector = bool(additions and probe is None)
            if additions and current:
                if probe is not None:
                    inspect_selectors(probe)
                    again = snapshot(adapter, target)
                    if any(again[k] != before[k] for k in ("source", "variables", "native_sha256", "modified")):
                        raise BridgeError("FC selector inspection changed the document.")
            for op in operations:
                if op["op"] == "add":
                    actual = adapter.set_cell("#row:" + str(len(current) + 1), "name", "", op["name"])
                    if actual[:-1] != current or len(actual) != len(current) + 1:
                        raise BridgeError("FC addition changed existing rows/count.")
                    row = actual[-1]
                    if (set(row) != {"row", "name", "category", "data_type", "comment", "id"}
                            or row["name"] != op["name"] or row["category"] != "VAR"
                            or row["data_type"] != "BOOL" or row["comment"] != ""
                            or row["row"] != str(len(actual)) or not row["id"]):
                        raise BridgeError("FC new variable defaults differ.")
                    current = actual
                    check_body_and_disk()
                    if deferred_selector:
                        # The real selector does not exist until the IDE creates
                        # its first default row. Failure retains that known dirty
                        # row; never save, repeat the add, or silently discard it.
                        inspect_selectors(row)
                        observed = snapshot(adapter, target)
                        if (observed["variables"] != current or observed["source"] != expected_body
                                or observed["native_sha256"] != before["native_sha256"]
                                or not observed["modified"]):
                            raise BridgeError("FC first-row selector changed the verified buffer or disk.")
                        deferred_selector = False
                    set_field(op["name"], "category", "VAR", op["category"])
                    set_field(op["name"], "data_type", "BOOL", op["data_type"])
                    set_field(op["name"], "comment", "", op["comment"])
                else:
                    set_field(op["name"], op['field'], op["expected"], op["value"])
            after = snapshot(adapter, target)
            if (after["variables"] != current or not after["modified"]
                    or after["source"] != expected_body or after["native_sha256"] != before["native_sha256"]):
                raise BridgeError("FC dirty-state/full-table verification failed.")
            write_json_new(saved / "editor_expected.json", after)
            result = dict(status="variables_updated_not_saved", target=str(target), backup=str(saved),
                          variable_count=len(current), opened=opened, requires_manual_save=True,
                          autoshop_compile_verified=False, initialization_scope="FC has no initializer/retention columns")
            if type_preview:
                result.update(declaration_type_changes=type_preview, compile_pending=True)
            if renaming:
                result.update(rename_scope=rename_scope, renames=rename_readback, protected_backups=protected_backups)
                _check_rename_project_state(project, registration, protected, target, raw)
            if save:
                phase = 'save_dispatch'
                if any('interface_category' in item for item in type_preview):
                    def guard():
                        check_body_and_disk()
                        observed = snapshot(adapter, target)
                        if any(observed[key] != value for key, value in after.items() if key != 'observed_at'):
                            raise BridgeError('FC interface grid or body changed before save.')
                        assert_hash(target, expected.lower())
                    adapter.save(before_dispatch=guard)
                else:
                    adapter.save()
                phase = 'saved_readback'
                digest = verify_saved(adapter, target, after)
                saved_raw=assert_hash(target,digest)
                native_validation = verify_native_preserved(raw, saved_raw, operations,
                    expected_source=expected_body.encode('utf-8') if renaming else None)
                obj = fc.parse(saved_raw)
                final_rows={row['name']:row for row in after['variables']}
                for op,new in zip(additions,obj.variables[len(original.variables):]):
                    scalar=descriptor(op['data_type'])
                    array=array_descriptor(op['data_type'])
                    code=array.code if array is not None else scalar.code if scalar is not None else context['types'][op['data_type']]['code']
                    type_differs=(new.type_text!=array.canonical if array is not None else
                                  new.type_text!=op['data_type'] if scalar is None else
                                  new.type_text!=scalar.type_text if scalar.code in (2048,4096,8192) else new.type_text not in ('',scalar.canonical))
                    if (new.name!=op['name'] or new.type_code!=code or type_differs
                            or new.fields!=({'VAR':0,'IN':1,'OUT':2,'INOUT':3}[op['category']],0xffffffff,0)
                            or new.comment!=final_rows[op['name']]['comment']):
                        raise BridgeError('FC saved descriptor/category/length differs from the requested declaration.')
                type_context.check(context)
                if renaming:
                    _check_rename_project_state(project, registration, protected, target, saved_raw)
                result.update(status="variables_saved", sha256=digest, requires_manual_save=False,
                              native_validation=native_validation)
                if close_after:
                    phase = 'close'
                    adapter.close()
                    result["status"] = "variables_saved_closed"
            write_json_new(saved / "variable_result.json", result)
            return result
        except (BridgeError, OSError) as exc:
            if renaming:
                try:
                    native_hash = sha256(target.read_bytes())
                except OSError:
                    native_hash = None
                raise FormatRejection(str(exc), code='editor_fc_rename_partial',
                    context=dict(phase=phase, target=str(target), backup=str(saved), native_sha256=native_hash,
                                 baseline_sha256=expected.lower(), verified_buffer_renames=rename_readback)) from exc
            raise BridgeError("{} FC buffer or saved file may have changed; inspect AutoShop. Backup: {}".format(exc, saved)) from exc
