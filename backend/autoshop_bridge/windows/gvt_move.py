"""Move an existing GVT declaration through the observed AutoShop row menu."""

from collections import Counter
from codecs import BOM_UTF16_LE
from uuid import uuid4

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.compile_allocations import (
    EASY522_DEVICE_ADDRESS, EASY522_DEVICE_AREAS, EASY522_GVT_SCALAR_BITS, EASY522_RETAINED_START,
)
from autoshop_bridge.formats.offline_globals import RETYPE_SCALARS, move_gvt_names
from autoshop_bridge.formats.tables import UNALLOCATED_ADDRESS
from autoshop_bridge.windows.declaration_edit import NormalDeleteDriver, open_declaration_row_menu, _remaining
from autoshop_bridge.windows.table_session import add_row
from tools.diagnostics.inspect_autoshop_ladder_editor import WinClipboard
from tools.diagnostics.ladder_clipboard_snapshot import check_hglobal_formats, restore_hglobal, snapshot_hglobal


_UDV_CLIPBOARD = 'H530 UDV Clip Format'
_COPY_FIELDS = ('name', 'data_type', 'initial_raw', 'initial_value', 'retention', 'network',
                'comment', 'device_address', 'id')
_WATCH_HEADER = 'vertion\t1\ncheckposition\t1\nFullName\tVaule1\tvalue2\tvalue3\tvalue4\n'
_WATCH_BLOCK = '_var_begin\n'
_EMPTY_BOOL_WATCH = 'var_1\t\t\t\t\n'


def effective_moves(table, operations):
    """Verify eligible native records and omit per-step no-ops."""
    by_name = {row.name: row for row in table.rows}
    names = [row.name for row in table.rows]
    result = []
    for operation in operations:
        name = operation['name']
        position = {side: operation[side] for side in ('before', 'after') if side in operation}
        expected = move_gvt_names(names, name, position)
        if expected != names:
            row = by_name[name]
            metadata = row.metadata
            if (row.document()['data_type'] not in RETYPE_SCALARS
                    or row.gvt_retention() is None or metadata['trailing_fields_raw'] != [0, 0]
                    or metadata['related_type_code'] != row.type_code):
                raise BridgeError(f'GVT editor move requires a supported scalar and observed record fields: {name}.')
            result.append(operation)
        names = expected
    return result


def device_bindings(table, moves):
    """Qualify the unchanged device extent of each bound scalar being moved."""
    names = {operation['name'] for operation in moves}
    bindings = []
    for row in table.rows:
        device = row.metadata['device_address_text']
        if row.name not in names or not device:
            continue
        bits, _ = RETYPE_SCALARS[row.document()['data_type']]
        area = 'M' if bits == 1 else 'D'
        match = EASY522_DEVICE_ADDRESS.fullmatch(device)
        if match is None or match[1] != area:
            raise BridgeError(f'GVT move requires a canonical {area} binding for {row.name}: {device}.')
        base, capacity, unit = EASY522_DEVICE_AREAS[area]
        first = int(match[2])
        last = first + bits // unit - 1
        allocation = row.metadata['address_raw']
        retained = first >= EASY522_RETAINED_START
        if (EASY522_GVT_SCALAR_BITS.get(row.type_code) != bits
                or last >= capacity or first < EASY522_RETAINED_START <= last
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


def _watch_blocks(raw):
    if raw is None:
        return []
    if not raw.startswith(BOM_UTF16_LE):
        raise BridgeError('Unknown GVT monitor CSV encoding for editor move.')
    try:
        header, *blocks = raw[len(BOM_UTF16_LE):].decode('utf-16-le').split(_WATCH_BLOCK)
    except UnicodeError as exc:
        raise BridgeError('Cannot decode the GVT monitor CSV for editor move.') from exc
    if (header != _WATCH_HEADER
            or any(not block.endswith('\n') or not block.partition('\t')[0]
                   or any(line.count('\t') != 4 for line in block[:-1].split('\n')) for block in blocks)):
        raise BridgeError('Unknown GVT monitor CSV records for editor move.')
    return blocks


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


def preflight(rows, moves, companion):
    source_names = {operation['name'] for operation in moves}
    for row in rows:
        if row['name'] in source_names:
            _copy_prefix(row)
    _watch_blocks(companion)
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
