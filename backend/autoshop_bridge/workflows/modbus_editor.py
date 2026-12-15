"""Read or explicitly save Modbus mappings and existing connection properties."""

from contextlib import ExitStack, nullcontext
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats import modbus_tcp as native
from autoshop_bridge.projects import inventory
from autoshop_bridge.windows.modbus_mapping import EDITABLE_CELLS, ModbusMappingDialog, ModbusPropertiesDialog
from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.workflows import modbus_tcp
from autoshop_bridge.workflows.offline import _member, _outside
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


PROPERTY_FIELDS = ('ip', 'port', 'timeout_ms', 'enable_control')


def _visible_properties(connection):
    return {**{field: getattr(connection, field) for field in PROPERTY_FIELDS},
            'enable_checked': bool(connection.enable_control)}


def _require_properties(observed, expected):
    if observed != expected:
        changed = sorted(key for key in observed.keys() | expected.keys() if observed.get(key) != expected.get(key))
        raise ConflictError('AutoShop Modbus properties differ from the approved values: ' + ', '.join(changed))


def _known_property_backup(before, current):
    """AutoShop can refresh EIP.datBAK from the current EIP.dat when saving properties."""
    name = 'EIP.datBAK'
    digest = current.get(name)
    if digest and digest != before.get(name) and digest == before.get('EIP.dat') == current.get('EIP.dat'):
        return {name: digest}
    return {}


def _visible_row(row, ordinal):
    return dict(row=ordinal, name=row.name, station=row.station,
                mode='triggered' if row.trigger_mode==1 else 'cyclic', condition=row.condition,
                function_code=native.function_code(row), remote_start=row.remote_start, length=row.length,
                local_start=row.local_start, retries=row.fields[0])


def _visible(connection):
    return [_visible_row(row, ordinal) for ordinal, row in enumerate(connection.mappings, 1)]


def _require_rows(observed, expected):
    if observed != expected:
        different = [index for index,(left,right) in enumerate(zip(observed,expected),1) if left != right]
        raise ConflictError('AutoShop Modbus buffer differs from the approved rows. '
                            f'Observed {len(observed)}, expected {len(expected)}, differing rows {different}.')


def _validate_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise BridgeError('Provide at least one mapping row change.')
    for change in changes:
        if isinstance(change, dict) and 'add' in change:
            if (change.keys() - {'add', 'if_exists', 'before_row'} or not isinstance(change['add'], dict)
                    or not {'local_start', 'remote_start'} <= change['add'].keys()):
                raise BridgeError('Editor mapping add requires local_start and remote_start.')
            continue
        identity = {'row', 'expect_record_sha256'}
        if (not isinstance(change, dict) or not identity <= change.keys()
                or change.keys() - identity not in ({'set'}, {'delete'}, {'move_before'}, {'set', 'move_before'})):
            raise BridgeError('Select an original row and record digest, then set, delete or move_before.')
        if 'set' in change and (not isinstance(change['set'], dict) or not change['set']
                                or change['set'].keys() - (EDITABLE_CELLS.keys() | {'function_code'})):
            raise BridgeError('Editor mapping changes require supported cell fields.')


def _buffer_changes(changes, before, after):
    for change in changes:
        if 'add' in change:
            continue
        index = change['row'] - 1
        yield from _row_changes(index, before[index], after[index], change['set'])
    for index in range(len(before), len(after)):
        yield from _add_row_changes(index, after[index], 'add')


def _add_row_changes(index, new, action):
    default = _visible_row(native.default_mapping(), index + 1)
    yield index, action, None, default
    condition = 'trigger' if new['mode'] == 'triggered' else 'cycle_ms'
    yield from _row_changes(index, default, new, ('function_code', 'local_start', 'remote_start',
                                                  'length', 'station', 'name', 'retries', condition))


def _row_order_changes(changes, before, after, records):
    """Use the closed planner's final ordinals, keeping original identities through shifts."""
    placements = {record['after']['row']: record['before']['row'] if record['before'] else None
                  for record in records if record['disposition'] in {'add', 'move', 'set_and_move'}}
    removed = {record['before']['row'] for record in records if record['disposition'] == 'delete'}
    placed = set(placements.values())
    original_rows = range(1, len(before) + 1)
    unplaced = iter(row for row in original_rows if row not in removed | placed)
    desired_ids = [placements[i] if i in placements else next(unplaced) for i in range(1, len(after) + 1)]
    live = list(original_rows)
    for row in sorted(removed, reverse=True):
        index = row - 1
        del live[index]
        yield index, 'delete', None, None
    for index, row in enumerate(ident for ident in desired_ids if ident is not None):
        at = live.index(row, index)
        while at != index:
            first, second = before[live[at - 1] - 1], before[live[at] - 1]
            if dict(first, row=0) == dict(second, row=0):
                raise BridgeError('The editor cannot verify the order of visually identical Modbus mapping rows.')
            live[at - 1], live[at] = live[at], live[at - 1]
            yield at, 'move_up', None, None
            at -= 1
    fields_by_row = {change['row']: change['set'] for change in changes if 'set' in change}
    length = len(live)
    for index, row in enumerate(desired_ids):
        if row is None:
            yield from _add_row_changes(index, after[index], 'add' if index == length else 'insert')
            length += 1
        elif row in fields_by_row:
            yield from _row_changes(index, before[row - 1], after[index], fields_by_row[row])


def _row_changes(index, old, new, fields):
    function_changed = 'function_code' in fields and old['function_code'] != new['function_code']
    shrink_first = function_changed and old['length'] > native.FUNCTION_COUNTS[new['function_code']]
    if shrink_first:
        yield index, 'length', 'length', new['length']
    if function_changed:
        yield index, 'function_code', 'function_code', new['function_code']
    mode_changed = old['mode'] != new['mode']
    for field in fields:
        if field == 'function_code' or (field == 'length' and shrink_first):
            continue
        key = 'condition' if field in ('trigger','cycle_ms') else field
        changing_mode = mode_changed and key == 'condition'
        if changing_mode:
            yield index, 'polling_mode', 'mode', new['mode']
        if old[key] != new[key] or changing_mode:
            yield index, field, key, new[key]


def _nested_array_triggers_last(edits, records):
    # AutoShop can display the confirmed trigger yet keep the old CFG when
    # another mapping cell is changed after an inner structure ARRAY trigger.
    rows = {after['row'] - 1 for record in records if (after := record.get('after')) is not None
            and after['polling'].get('trigger_binding', {}).get('structure_array_segments')}
    return sorted(edits, key=lambda step: step[1] == 'trigger' and step[0] in rows)


def _validate_property_changes(changes, connection):
    if not isinstance(changes, list) or len(changes) != 1 or not isinstance(changes[0], dict):
        raise BridgeError('Provide one Modbus connection change.')
    item = changes[0]
    if set(item) == {'add'} and connection is None:
        return 'add'
    identity = {'connection', 'expect_connection_sha256'}
    if connection is not None and item.get('connection') == connection:
        if set(item) == identity | {'delete'} and item['delete'] is True:
            return 'delete'
        if set(item) == identity | {'set'} and isinstance(item['set'], dict) and set(item['set']) == {'name'}:
            return 'rename'
    if (connection is None or set(item) != identity | {'set'} or item['connection'] != connection
            or not isinstance(item['set'], dict) or not item['set']
            or item['set'].keys() - set(PROPERTY_FIELDS)):
        raise BridgeError('Use add without a connection ordinal, or select the connection with its digest '
                          'for delete, a separate name change, or ip, port, timeout_ms or enable_control.')
    return None


def read(*, project, pid, registration_file, connection):
    return _run(project,pid,registration_file,connection)


def connection_read(*, project, pid, registration_file, connection):
    return _run(project, pid, registration_file, connection, properties=True)


def edit(*, project, pid, registration_file, connection, changes, expected_sha256, dry_run=False,
         save=False, experimental=False, backup_root=None):
    return _edit(project, pid, registration_file, connection, changes, expected_sha256, dry_run, save,
                 experimental, backup_root, properties=False)


def connection_edit(*, project, pid, registration_file, connection, changes, expected_sha256, dry_run=False,
                    save=False, experimental=False, backup_root=None):
    return _edit(project, pid, registration_file, connection, changes, expected_sha256, dry_run, save,
                 experimental, backup_root, properties=True)


def _edit(project, pid, registration_file, connection, changes, expected_sha256, dry_run, save,
          experimental, backup_root, *, properties):
    if save == dry_run or (save and (not experimental or backup_root is None)):
        raise BridgeError('Choose --dry-run or explicit --save with --experimental and --backup-root.')
    hcp = _project(project)
    request = modbus_tcp._changes(_outside(changes,hcp.parent))
    tree_action = None
    if properties:
        tree_action = _validate_property_changes(request, connection)
    else:
        _validate_changes(request)
    return _run(hcp, pid, registration_file, connection, request=request, expected_sha256=expected_sha256,
                backup_root=_outside(backup_root,hcp.parent) if save else None, properties=properties,
                tree_action=tree_action)


def _edit_properties(dialog, files, digest, current, edits, desired):
    for field in edits:
        files(digest)
        arrived = dialog.set_property(field, desired[field])
        current[field] = desired[field]
        if field == 'enable_control':
            current['enable_checked'] = desired['enable_checked']
        _require_properties(arrived, current)
    return current


def _edit_mappings(dialog, files, digest, current, edits):
    for index, field, key, value in edits:
        if field in ('add', 'insert', 'delete', 'move_up'):
            files(digest)
            arrived = (dialog.append_row(current) if field == 'add'
                       else dialog.change_row_order(current, index + 1, field))
            intended = current.copy()
            if field in ('add', 'insert'):
                intended.insert(index, value)
            elif field == 'delete':
                del intended[index]
            else:
                intended[index - 1], intended[index] = intended[index], intended[index - 1]
            current = [dict(row, row=ordinal) for ordinal, row in enumerate(intended, 1)]
            _require_rows(arrived, current)
            continue
        old = current[index]
        if old[key] == value:
            continue
        files(digest)
        updated = dict(old, **{key: value})
        if field == 'polling_mode':
            arrived = dialog.set_polling_mode(index + 1, old[key], value)
            # AutoShop resets the condition as soon as the selector commits.
            updated['condition'] = {'cyclic': '1000', 'triggered': 'M0'}[value]
        elif field == 'function_code':
            arrived = dialog.set_function_code(index + 1, old[key], value)
        else:
            arrived = dialog.set_cell(index + 1, field, old[key], value)
        current = [*current[:index], updated, *current[index + 1:]]
        _require_rows(arrived, current)
    return current


def _read_saved_configuration(dialog, path, original, message):
    access_error = None

    def configuration_changed():
        nonlocal access_error
        try:
            current = inventory.bounded_read(path)
        except PermissionError as exc:
            # AutoShop can still hold its write handle after dismissing the dialog.
            access_error = exc
            return None
        access_error = None
        return current if current != original else None

    try:
        return dialog._wait(configuration_changed, message)
    except BridgeError as exc:
        if access_error is not None:
            raise access_error from exc
        raise


def _save_tree_connection(dialog, action, connections, selected, plan, candidate, result, files, before, backup_root, raw):
    digest = result['sha256']
    names = [conn.name for conn in connections if conn.port]
    desired = native.parse(candidate)
    target_names = [conn.name for conn in desired if conn.port]
    session = dialog.session
    result['window_restored'] = bool(session.user.IsIconic(session.main))
    session.restore_for_cell_edit()
    observed = dialog.connection_names()
    if names != observed:
        raise ConflictError('The Modbus tree differs from the saved connection names and order.')
    files(digest)
    result.update(tree_before=observed, tree_after_planned=target_names, disk_matches_editor=True)
    if not backup_root or raw == candidate:
        status = 'unchanged' if backup_root else 'modbus_tcp_editor_connection_ready'
        return dict(result, status=status, non_target_unchanged=True)
    path = Path(result['target'])
    updated_digest = plan['candidate_sha256']
    result['backup'] = str(storage.create_backup(path, raw, backup_root, 'modbus_tcp_connection_edit', updated_digest))
    mirror = dialog.scope.hcp.with_suffix('.hcpp')
    old_mirror = storage.assert_hash(mirror, before.get(mirror.name))
    if not old_mirror.startswith(b'PPCH'):
        raise BridgeError('Unsupported project mirror before the Modbus tree save.')
    result['mirror_backup'] = str(storage.create_backup(mirror, old_mirror, backup_root,
                                                       'modbus_tcp_editor_project_save_mirror'))
    files(digest)

    def dispatch_delete():
        files(digest)
        result.update(phase='native_delete', native_delete_dispatched=True, save_dispatched=True)

    def dispatch_project_save():
        files(updated_digest if action == 'delete' else digest)
        result.update(phase='explicit_save', project_save_dispatched=True, save_dispatched=True)

    def confirm_creation():
        dialog.buffer_touched = True
        result['creation_dialog_confirmed'] = True

    result['phase'] = 'editor_buffer'
    if action == 'delete':
        dialog.delete_connection(selected.name, dispatch_delete)
    elif action == 'rename':
        dialog.rename_connection(selected.name, plan['records'][0]['after']['name'])
    else:
        new = desired[plan['records'][0]['after']['connection'] - 1]
        desired_properties = _visible_properties(new)
        with dialog.opened():
            current = dialog.read()
            edits = [key for key in PROPERTY_FIELDS if current[key] != desired_properties[key]]
            current = _edit_properties(dialog, files, digest, current, edits, desired_properties)
            _require_properties(current, desired_properties)
            files(digest)
            dialog.save(confirm_creation)
        intermediate = dialog.connection_names()
        if len(intermediate) != len(names) + 1 or intermediate[:-1] != names:
            raise ConflictError('AutoShop did not append exactly one new connection before saving.')
        if intermediate[-1] != new.name:
            dialog.rename_connection(intermediate[-1], new.name)
    def planned_tree():
        actual = dialog.connection_names()
        return actual if actual == target_names else None

    # The last connection may leave a valid empty category.
    dialog._wait(lambda: planned_tree() is not None, 'The Modbus tree differs from the approved connection names and order.')
    actual_names = target_names
    result.update(tree_after=actual_names, buffer_verified=True)
    if action == 'delete':
        actual = _read_saved_configuration(dialog, path, raw, 'AutoShop did not persist the native Modbus deletion.')
        if actual != candidate:
            raise ConflictError('AutoShop deleted a different complete Modbus configuration.')
        result['native_delete_verified'] = True
    else:
        files(digest)
        result['disk_unchanged_before_save'] = True
    dialog.save_project(dispatch_project_save)
    result['phase'] = 'disk_readback'
    actual = _read_saved_configuration(dialog, path, raw, 'AutoShop did not persist the planned Modbus connection change.')
    result['observed_sha256'] = storage.sha256(actual)
    native.parse(actual)
    if actual != candidate:
        raise ConflictError('AutoShop saved a different complete Modbus configuration.')
    if dialog.connection_names() != actual_names:
        raise ConflictError('The Modbus tree changed during disk readback.')
    generated = files(updated_digest, saved=True, project_saved=True)
    return dict(result, status='modbus_tcp_editor_connection_saved',saved=True,sha256=updated_digest,
                disk_readback_verified=True,non_target_unchanged=not generated,generated_files=generated)


def _run(project,pid,registration_file,connection,*,request=None,expected_sha256=None,backup_root=None,properties=False,
         tree_action=None):
    hcp = _project(project)
    path = _member(hcp.parent,native.FILE_NAME)
    raw = inventory.bounded_read(path)
    digest = storage.sha256(raw)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ConflictError('Saved Modbus configuration changed. Read its current baseline first.')
    driver = WindowsProjectDriver(hcp,pid)
    if not driver.a.text(driver.a.main).startswith('AutoShop V4.12.0.3  '):
        raise BridgeError('The Modbus TCP editor requires AutoShop V4.12.0.3.')
    scope = ProjectRegistrationScope(_outside(registration_file,hcp.parent),hcp,pid,driver=driver,
                                     registered_target_hashes={path.name:digest})
    result = dict(project=str(hcp),pid=pid,target=str(path),sha256=digest,phase='preflight',
                  saved=False,save_dispatched=False,backup=None)
    status_prefix = 'modbus_tcp_editor_connection_' if properties else 'modbus_tcp_editor_'
    visible = _visible_properties if properties else _visible
    verify = _require_properties if properties else _require_rows
    dialog = None
    try:
        with scope.entered(), ExitStack() as stack, (storage.target_lock(path) if backup_root else nullcontext()):
            locked = {hcp:scope.raw}
            _,connections = modbus_tcp._load(hcp,locked,raw=raw)
            selected = modbus_tcp._select(connections,connection,'editor') if tree_action != 'add' else None
            if selected is not None and selected.port == 0:
                raise BridgeError('Select a configured Modbus TCP connection.')
            # AutoShop can reread declarations when saving symbolic mappings.
            # Keep their bytes guarded against writes/replacement while it reads.
            symbols = modbus_tcp._Symbols(stack, hcp, scope.raw, allow_evidence_readers=True)
            before = _snapshot(hcp,{hcp.name:scope.raw},ignored=(path.with_name(path.name+'.autoshop_bridge.lock'),))
            if before.get(path.name)!=digest:
                raise ConflictError('The Modbus configuration changed during registration verification.')

            def files(expected, *, saved=False, project_saved=False):
                current = _snapshot(hcp,{hcp.name:scope.raw,**symbols.files},
                                    ignored=(path.with_name(path.name+'.autoshop_bridge.lock'),))
                generated = _known_property_backup(before, current) if properties and saved else {}
                if project_saved:
                    mirror = hcp.with_suffix('.hcpp')
                    if mirror.name in current and current[mirror.name] != before.get(mirror.name):
                        if not storage.assert_hash(mirror,current[mirror.name]).startswith(b'PPCH'):
                            raise ConflictError('Modbus project save produced an unobserved mirror format.')
                        generated[mirror.name] = current[mirror.name]
                intended = {**before, path.name: expected, **generated}
                changed = sorted(key for key in current.keys()|intended.keys() if current.get(key)!=intended.get(key))
                if changed:
                    raise ConflictError('Modbus operation encountered unexpected file changes: ' + ', '.join(changed))
                return generated

            if tree_action:
                plan,candidate = modbus_tcp._connection_plan(hcp,locked,request,symbols)
                if candidate is None:
                    return dict(result,status='blocked',records=plan['records'],counts=plan['counts'])
                result.update(records=plan['records'],counts=plan['counts'],candidate_sha256=plan['candidate_sha256'],
                              connection_action=tree_action)
                if 'reindexed_connections' in plan:
                    result['reindexed_connections'] = plan['reindexed_connections']
                dialog = ModbusPropertiesDialog(scope,selected)
                return _save_tree_connection(dialog,tree_action,connections,selected,plan,candidate,result,files,
                                             before,backup_root,raw)

            expected = visible(selected)
            edits = []
            if request is not None:
                if properties:
                    plan,candidate = modbus_tcp._connection_plan(hcp, locked, request, symbols)
                else:
                    plan,candidate = modbus_tcp._edit_plan(hcp,locked,dict(connection=connection,changes=request),symbols)
                if candidate is None:
                    return dict(result,status='blocked',records=plan['records'],counts=plan['counts'])
                desired = visible(modbus_tcp._select(native.parse(candidate),connection,'editor candidate'))
                if properties:
                    edits = [key for key in request[0]['set'] if expected[key] != desired[key]]
                elif candidate != raw:
                    if any(change.keys() & {'before_row', 'delete', 'move_before'} for change in request):
                        edits = list(_row_order_changes(request, expected, desired, plan['records']))
                    else:
                        edits = list(_buffer_changes(request, expected, desired))
                    edits = _nested_array_triggers_last(edits, plan['records'])
                result.update(records=plan['records'],counts=plan['counts'],candidate_sha256=plan['candidate_sha256'])
            result['connection'] = modbus_tcp._configuration(selected,connection,symbols=symbols)
            files(digest)
            dialog = ModbusPropertiesDialog(scope,selected) if properties else ModbusMappingDialog(scope,selected)
            with dialog.opened():
                current = dialog.read() if properties else dialog.read()[0]
                verify(current,expected)
                result.update(editor_before=current,disk_matches_editor=True,window_restored=dialog.restored_for_dialog)
                files(digest)
                if backup_root and edits:
                    updated_digest = storage.sha256(candidate)
                    reason = 'modbus_tcp_connection_edit' if properties else 'modbus_tcp_edit'
                    result['backup'] = str(storage.create_backup(path,raw,backup_root,reason,updated_digest))
                    result['phase'] = 'editor_buffer'
                    current = (_edit_properties(dialog, files, digest, dict(current), edits, desired) if properties
                               else _edit_mappings(dialog, files, digest, current, edits))
                    verify(current,desired)
                    files(digest)
                    result.update(editor_after=current,buffer_verified=True,disk_unchanged_before_save=True,
                                  phase='explicit_save')
                    dialog.save(lambda: result.update(save_dispatched=True))
            if not result['save_dispatched']:
                files(digest)
                status = (status_prefix+'read' if request is None else status_prefix+'ready' if not backup_root
                          else 'unchanged')
                return dict(result,status=status,non_target_unchanged=True)
            result['phase'] = 'disk_readback'
            actual = _read_saved_configuration(dialog, path, raw, 'AutoShop did not persist the planned Modbus edit.')
            result['observed_sha256'] = storage.sha256(actual)
            native.parse(actual)
            if actual != candidate:
                raise ConflictError('AutoShop saved a different complete Modbus configuration.')
            generated = files(updated_digest,saved=True)
            return dict(result,status=status_prefix+'saved',saved=True,sha256=updated_digest,
                        disk_readback_verified=True,non_target_unchanged=not generated,generated_files=generated)
    except (BridgeError,OSError) as exc:
        if dialog is None or not (dialog.buffer_touched or result['save_dispatched']):
            if dialog is not None and dialog.dialog:
                raise FormatRejection(str(exc), code='modbus_tcp_editor_observation_stopped',
                                      context=dict(phase=result['phase'], dialog_left_open=True,
                                                   save_dispatched=False)) from exc
            raise
        if 'observed_sha256' not in result:
            try:
                result['observed_sha256'] = storage.sha256(inventory.bounded_read(path))
            except (OSError,BridgeError) as read_error:
                result['readback_error'] = str(read_error)
        return dict(result,status='partial',error=str(exc),buffer_touched=dialog.buffer_touched,
                    dialog_left_open=dialog.dialog is not None)
