"""Move an existing GVT declaration through the observed AutoShop row menu."""

from collections import Counter
from uuid import uuid4

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.array_types import from_gvt_row
from autoshop_bridge.formats.compile_allocations import (
    EASY522_DEVICE_ADDRESS, EASY522_DEVICE_AREAS, EASY522_GVT_SCALAR_BITS, EASY522_RETAINED_START,
)
from autoshop_bridge.formats.gvt_monitor import blocks as _watch_blocks
from autoshop_bridge.formats.offline_globals import RETYPE_SCALARS, flat_int_words, move_gvt_names
from autoshop_bridge.formats.tables import UNALLOCATED_ADDRESS, registered_structure_definition
from autoshop_bridge.windows.declaration_edit import NormalDeleteDriver, open_declaration_row_menu, _remaining
from autoshop_bridge.windows.table_session import GVT_RETENTION_DISPLAY, add_row
from tools.diagnostics.inspect_autoshop_ladder_editor import WinClipboard
from tools.diagnostics.ladder_clipboard_snapshot import check_hglobal_formats, restore_hglobal, snapshot_hglobal


_UDV_CLIPBOARD = 'H530 UDV Clip Format'
_COPY_FIELDS = ('name', 'data_type', 'initial_raw', 'initial_value', 'retention', 'network',
                'comment', 'device_address', 'id')
_EMPTY_BOOL_WATCH = 'var_1\t\t\t\t\n'


def effective_moves(table, operations, definitions=None):
    """Verify eligible native records and omit per-step no-ops."""
    by_name = {row.name: row for row in table.rows}
    names = [row.name for row in table.rows]
    result = []
    complex_moves = []
    for operation in operations:
        name = operation['name']
        position = {side: operation[side] for side in ('before', 'after') if side in operation}
        expected = move_gvt_names(names, name, position)
        if expected != names:
            row = by_name[name]
            metadata = row.metadata
            if (row.gvt_retention() is None or metadata['trailing_fields_raw'] != [0, 0]
                    or metadata['related_type_code'] != row.type_code):
                raise BridgeError(f'GVT editor move has unobserved native record fields: {name}.')
            if row.type_code == 128:
                array = from_gvt_row(row)
                if array.element_type != 'INT' or len(array.dimensions) != 1 or row.initial_raw:
                    raise BridgeError(f'GVT editor move requires a one-dimensional INT array with default initialization: {name}.')
                complex_moves.append(name)
            elif row.type_code == 64:
                registered_structure_definition(row.type_text, definitions)
                if row.initial_raw:
                    raise BridgeError(f'GVT editor move requires a structure with default initialization: {name}.')
                complex_moves.append(name)
            elif row.document()['data_type'] not in RETYPE_SCALARS:
                raise BridgeError(f'GVT editor move requires a supported native declaration type: {name}.')
            result.append(operation)
        names = expected
    if complex_moves and len(result) > 1:
        raise BridgeError('Apply one GVT array or structure move at a time with an independent readback.')
    return result


def device_bindings(table, moves, definitions=None):
    """Qualify the unchanged device extent of each supported bound declaration moved."""
    names = {operation['name'] for operation in moves}
    bindings = []
    for row in table.rows:
        device = row.metadata['device_address_text']
        if row.name not in names or not device:
            continue
        code, count = row.type_code, 1
        if code == 64:
            code = 4
            count = flat_int_words(row, definitions)
        elif code == 128:
            array = from_gvt_row(row)
            _, code, count = row.metadata['array_descriptor_raw']
            if array.element_type != 'INT' or array.dimensions != (count,):
                raise BridgeError(f'GVT move cannot verify the bound array extent for {row.name}: {device}.')
        width = EASY522_GVT_SCALAR_BITS.get(code)
        if width is None:
            raise BridgeError(f'GVT move cannot verify the bound element width for {row.name}: {device}.')
        bits = width * count
        area = 'M' if bits == 1 else 'D'
        match = EASY522_DEVICE_ADDRESS.fullmatch(device)
        if match is None or match[1] != area:
            raise BridgeError(f'GVT move requires a canonical {area} binding for {row.name}: {device}.')
        base, capacity, unit = EASY522_DEVICE_AREAS[area]
        first = int(match[2])
        last = first + bits // unit - 1
        allocation = row.metadata['address_raw']
        retained = first >= EASY522_RETAINED_START
        if (last >= capacity or first < EASY522_RETAINED_START <= last
                or row.gvt_retention() is not retained
                or allocation not in (UNALLOCATED_ADDRESS, base + first * unit)):
            raise BridgeError(f'GVT move cannot verify the saved extent, retention or allocation for {row.name}: {device}.')
        bindings.append(dict(name=row.name, device_address=device, last=f'{area}{last}',
                             bit_length=bits, retention=retained))
    return bindings


def allocation_resets(table, moves):
    source_names = {operation['name'] for operation in moves}
    return {row.name: row.metadata['address_raw'] for row in table.rows
            if row.name in source_names and row.metadata['address_raw'] != UNALLOCATED_ADDRESS}


def verify_watch_order(before, after, declaration_names, moved_bool_names=()):
    if before == after:
        return []
    previous, current = _watch_blocks(before), _watch_blocks(after)
    placeholders = []
    if before is not None:
        expected_counts, actual_counts = Counter(previous), Counter(current)
        added = actual_counts - expected_counts
        names = {name.casefold() for name in declaration_names}
        for block, count in added.items():
            root = block.partition('\t')[0]
            if (count == 1 and root in moved_bool_names and 'var_1' not in names
                    and block.endswith(_EMPTY_BOOL_WATCH)
                    and sum(item.partition('\t')[0] == root for item in current) == 1
                    and sum(item.partition('\t')[0] == root for item in previous) == 1):
                original = block[:-len(_EMPTY_BOOL_WATCH)]
                if expected_counts[original] == 1 and not actual_counts[original]:
                    del actual_counts[block]
                    actual_counts[original] += 1
                    placeholders.append(root)
        if after is None or expected_counts != actual_counts:
            raise BridgeError('AutoShop changed GVT monitor block content during declaration move.')
    else:
        roots = [block.partition('\t')[0] for block in current]
        if len(roots) != len(set(roots)) or not set(roots) <= set(declaration_names):
            raise BridgeError('AutoShop created an unverified GVT monitor CSV during declaration move.')
    positions = {name: index for index, name in enumerate(declaration_names)}
    roots = (block.partition('\t')[0] for block in current)
    visible_order = [positions[name] for name in roots if name in positions]
    if visible_order != sorted(visible_order):
        raise BridgeError('Saved GVT monitor roots are out of the approved declaration order.')
    return placeholders


def _copy_prefix(row):
    values = [row[key] for key in _COPY_FIELDS]
    if not row['id'].isdigit() or any(any(char in value for char in '\x00\t\r\n') for value in values):
        raise BridgeError(f'GVT move cannot verify the clipboard projection of {row["name"]}.')
    return '\t'.join(values) + '\t'


def preflight(rows, moves, companion, default_roots=(), bindings=()):
    source_names = {operation['name'] for operation in moves}
    by_name = {binding['name']: binding for binding in bindings}
    watch = _watch_blocks(companion)
    for row in rows:
        name = row['name']
        if name in default_roots:
            if row['initial_raw'] or row['initial_value'] != '...' or row['network'] != '私有':
                raise BridgeError(f'GVT complex move requires the observed private default root: {name}.')
            binding = by_name.get(name)
            retained = binding['retention'] if binding is not None else False
            if row['retention'] != GVT_RETENTION_DISPLAY[retained]:
                raise BridgeError(f'GVT complex move could not verify retention for {name}.')
            if binding is not None and (row['device_address'] != binding['device_address']
                                        or row['bit_length'] != f"nBitLen:{binding['bit_length']}"):
                raise BridgeError(f'GVT complex move could not verify the displayed device extent for {name}.')
            blocks = [block for block in watch if block.partition('\t')[0] == name]
            if blocks and blocks != [name + '\t\t\t\t\n']:
                raise BridgeError(f'GVT complex move cannot preserve the current monitor block: {name}.')
        elif name in source_names:
            _copy_prefix(row)
    if source_names <= set(default_roots):
        return
    clipboard = WinClipboard()
    try:
        check_hglobal_formats(clipboard)
    finally:
        clipboard.close()


def _check_clipboard(clipboard, sequence, owner):
    if clipboard.sequence() != sequence or clipboard.owner_pid() != owner:
        raise BridgeError('The clipboard changed during GVT editor move.')


def _auth_cut(clipboard, sequence, pid, prefix):
    with clipboard.opened():
        _check_clipboard(clipboard, sequence, pid)
        formats = clipboard.formats()
        if (not any(item['name'] == _UDV_CLIPBOARD for item in formats)
                or not any(item['format'] == 13 for item in formats)):
            raise BridgeError('The GVT Cut did not expose the observed native declaration formats.')
        try:
            text = clipboard.data(13).decode('utf-16-le').split('\x00', 1)[0]
        except UnicodeError as exc:
            raise BridgeError('The GVT Cut declared invalid Unicode clipboard text.') from exc
        if not text.startswith(prefix) or text.count('\n') != 1 or not text.endswith('\r\n'):
            raise BridgeError('The GVT Cut clipboard does not identify the selected full declaration.')
        _check_clipboard(clipboard, sequence, pid)


def move_row(adapter, rows, operation, before_dispatch, evidence):
    """Cut, place, and paste one row with a verified final declaration grid."""
    adapter.validate_insert_before()
    names = [row['name'] for row in rows]
    name = operation['name']
    position = {side: operation[side] for side in ('before', 'after') if side in operation}
    expected_names = move_gvt_names(names, name, position)
    ordinal = expected_names.index(name)
    source = rows[names.index(name)]
    prefix = _copy_prefix(source)
    if names == expected_names:
        return rows

    menus = NormalDeleteDriver(adapter, 'gvt')
    clipboard = WinClipboard()
    generated = None
    try:
        original = snapshot_hglobal(clipboard)
        adapter.restore_for_cell_edit()
        adapter.activate()
        grid = adapter.variable_grid()

        def guard(sequence, owner):
            if adapter.variable_grid() != grid:
                raise BridgeError('GVT editor grid changed during move.')
            before_dispatch()
            _check_clipboard(clipboard, sequence, owner)

        def dispatch(row, key, sequence, owner):
            menus.validate()
            adapter.select_cell_for_edit(grid, row['name'], 'name', row['name'])
            guard(sequence, owner)
            popup = open_declaration_row_menu(adapter, grid, menus._owned_popups)
            _check_clipboard(clipboard, sequence, owner)
            adapter.post(popup, 0x100, ord(key))
            adapter.post(popup, 0x101, ord(key))
            adapter.wait_until(lambda: not menus._owned_popups(), 'GVT move row menu to close')

        if adapter.grid() != rows:
            raise BridgeError('GVT declarations changed before move.')
        evidence.update(name=name, phase='cut_dispatch', position=position)
        dispatch(source, 'T', original.sequence, original.owner_pid)
        sequence = clipboard.sequence()
        if sequence == original.sequence or clipboard.owner_pid() != adapter.pid:
            raise BridgeError('The GVT Cut did not produce a new clipboard in the target process.')
        generated = sequence
        _auth_cut(clipboard, generated, adapter.pid, prefix)
        remaining = adapter.grid()
        if remaining != _remaining(rows, name) or not adapter.dirty():
            raise BridgeError('GVT Cut did not remove exactly the selected declaration.')

        temporary = 'BridgeMove' + uuid4().hex[:16]
        temporary_add = dict(op='add', name=temporary, data_type='BOOL', initial_value='OFF', comment='')
        if ordinal < len(remaining):
            temporary_add['before'] = remaining[ordinal]['name']
        evidence.update(phase='destination', temporary_name=temporary)
        guard(generated, adapter.pid)
        inserted = add_row(adapter, remaining, temporary_add, 'gvt',
                           before_insert=lambda: guard(generated, adapter.pid))

        placeholder = inserted[ordinal]
        desired = list(inserted)
        desired[ordinal] = dict(source, row=placeholder['row'], id=placeholder['id'], allocated_address='')
        evidence['phase'] = 'paste_dispatch'
        dispatch(placeholder, 'P', generated, adapter.pid)
        guard(generated, adapter.pid)
        actual = adapter.grid()
        if actual != desired or not adapter.dirty():
            raise BridgeError('Pasted GVT declaration or surrounding rows differ from the approved move.')
        evidence.update(phase='buffer_verified', before_ui_id=source['id'], after_ui_id=actual[ordinal]['id'])
        return actual
    finally:
        try:
            if generated is not None and clipboard.sequence() == generated and clipboard.owner_pid() == adapter.pid:
                evidence['clipboard_restoration'] = restore_hglobal(
                    clipboard, original, expected_current_sequence=generated, expected_owner_pid=adapter.pid)
        finally:
            clipboard.close()


def move_default_root(adapter, rows, operation, before_dispatch, evidence, *, structure):
    """Use the IDE type selector so a complex default stays a native default."""
    name = operation['name']
    side = 'before' if 'before' in operation else 'after'
    position = {side: operation[side]}
    source = next(row for row in rows if row['name'] == name)
    expected_names = move_gvt_names([row['name'] for row in rows], name, position)
    ordinal = expected_names.index(name)
    evidence.update(name=name, phase='remove_default_root', position=position, route='native_default_fields')
    request = dict(position, op='add', name=name, data_type=source['data_type'], initial_value=None,
                   comment=source['comment'])
    remaining = NormalDeleteDriver(adapter, 'gvt').delete_row(name, rows, before_dispatch=before_dispatch)
    if remaining != _remaining(rows, name) or not adapter.dirty():
        raise BridgeError(f'GVT complex move changed surrounding rows while removing {name}.')
    evidence['phase'] = 'insert_default_root'
    before_dispatch()
    actual = add_row(adapter, remaining, request, 'gvt', complex_type=structure, before_insert=before_dispatch)
    if source['device_address']:
        evidence['phase'] = 'restore_device_address'
        before_dispatch()
        actual = adapter.set_cell(name, 'device_address', '', source['device_address'])
    target = actual[ordinal]
    desired = dict(source, row=target['row'], id=target['id'], allocated_address='')
    if ([row['name'] for row in actual] != expected_names or target != desired
            or _remaining(actual, name) != remaining or not adapter.dirty()):
        raise BridgeError(f'GVT complex move did not reproduce the full declaration and surrounding rows: {name}.')
    evidence.update(phase='buffer_verified', before_ui_id=source['id'], after_ui_id=target['id'])
    return actual
