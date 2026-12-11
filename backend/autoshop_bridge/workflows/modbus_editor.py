"""Read or explicitly save existing Modbus mappings and connection properties."""

from contextlib import ExitStack, nullcontext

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


def _visible(connection):
    return [dict(row=index, name=row.name, station=row.station,
                 mode='triggered' if row.trigger_mode==1 else 'cyclic', condition=row.condition,
                 function_code=native.function_code(row), remote_start=row.remote_start, length=row.length,
                 local_start=row.local_start, retries=row.fields[0])
            for index,row in enumerate(connection.mappings,1)]


def _require_rows(observed, expected):
    if observed != expected:
        different = [index for index,(left,right) in enumerate(zip(observed,expected),1) if left != right]
        raise ConflictError('AutoShop Modbus buffer differs from the approved rows. '
                            f'Observed {len(observed)}, expected {len(expected)}, differing rows {different}.')


def _validate_changes(changes):
    if not isinstance(changes, list) or not changes:
        raise BridgeError('Provide at least one mapping row edit.')
    for change in changes:
        if (not isinstance(change, dict) or change.keys() != {'row', 'expect_record_sha256', 'set'}
                or not isinstance(change['set'], dict) or not change['set']
                or change['set'].keys() - (EDITABLE_CELLS.keys() | {'function_code'})):
            raise BridgeError('Editor mapping changes require an original row, record digest and supported cell fields.')


def _buffer_changes(changes, before, after):
    for change in changes:
        index = change['row'] - 1
        old, new = before[index], after[index]
        function_changed = 'function_code' in change['set'] and old['function_code'] != new['function_code']
        shrink_first = function_changed and old['length'] > native.FUNCTION_COUNTS[new['function_code']]
        if shrink_first:
            yield index, 'length', 'length', new['length']
        if function_changed:
            yield index, 'function_code', 'function_code', new['function_code']
        mode_changed = old['mode'] != new['mode']
        if mode_changed:
            yield index, 'polling_mode', 'mode', new['mode']
        for field in change['set']:
            if field == 'function_code' or (field == 'length' and shrink_first):
                continue
            key = 'condition' if field in ('trigger','cycle_ms') else field
            if old[key] != new[key] or (mode_changed and key == 'condition'):
                yield index, field, key, new[key]


def _validate_property_changes(changes, connection):
    if not isinstance(changes, list) or len(changes) != 1 or not isinstance(changes[0], dict):
        raise BridgeError('Provide one existing Modbus connection property change.')
    item = changes[0]
    if (set(item) != {'connection', 'expect_connection_sha256', 'set'} or item['connection'] != connection
            or not isinstance(item['set'], dict) or not item['set']
            or item['set'].keys() - set(PROPERTY_FIELDS)):
        raise BridgeError('Use the selected connection, its digest and ip, port, timeout_ms or enable_control.')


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
    if properties:
        _validate_property_changes(request, connection)
    else:
        _validate_changes(request)
    return _run(hcp, pid, registration_file, connection, request=request, expected_sha256=expected_sha256,
                backup_root=_outside(backup_root,hcp.parent) if save else None, properties=properties)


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


def _run(project,pid,registration_file,connection,*,request=None,expected_sha256=None,backup_root=None,properties=False):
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
            selected = modbus_tcp._select(connections,connection,'editor')
            if selected.port == 0:
                raise BridgeError('Select a configured Modbus TCP connection.')
            symbols = modbus_tcp._Symbols(stack,hcp,scope.raw)
            before = _snapshot(hcp,{hcp.name:scope.raw},ignored=(path.with_name(path.name+'.autoshop_bridge.lock'),))
            if before.get(path.name)!=digest:
                raise ConflictError('The Modbus configuration changed during registration verification.')

            def files(expected, *, saved=False):
                current = _snapshot(hcp,{hcp.name:scope.raw,**symbols.files},
                                    ignored=(path.with_name(path.name+'.autoshop_bridge.lock'),))
                generated = _known_property_backup(before, current) if properties and saved else {}
                intended = {**before, path.name: expected, **generated}
                changed = sorted(key for key in current.keys()|intended.keys() if current.get(key)!=intended.get(key))
                if changed:
                    raise ConflictError('Modbus operation encountered unexpected file changes: ' + ', '.join(changed))
                return generated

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
                edits = ([key for key in request[0]['set'] if expected[key] != desired[key]] if properties
                         else list(_buffer_changes(request, expected, desired)))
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
            actual = inventory.bounded_read(path)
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
