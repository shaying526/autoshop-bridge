"""Select and edit verified member cells in the physical GVT watch grid."""

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.windows.session import write_initializer_control


def _path_key(name):
    return name.replace(', ', ',').casefold()


def _physical_names(adapter, grid):
    names = ['全名称']
    offset = 0
    rows = None
    while True:
        page = adapter.accessible('gvt_name_page', grid, offset=offset, limit=512)
        current = page['physical_rows']
        group = page['full_names']
        if (page['status'] != 'gvt_name_page' or page['offset'] != offset or rows not in (None, current)
                or page['next_offset'] != offset + len(group) or current < 3 or current > 65536):
            raise BridgeError('GVT member name page changed or has an unsupported layout.')
        rows = current
        names.extend(group)
        offset = page['next_offset']
        if offset == rows - 2:
            return [*names, '']
        if not group or offset > rows - 2:
            raise BridgeError('GVT member name pages do not cover the physical rows.')


def _find(names, full_name):
    matches = [row for row, name in enumerate(names) if _path_key(name) == _path_key(full_name)]
    if len(matches) > 1:
        raise BridgeError('Ambiguous GVT member path: ' + full_name)
    return matches[0] if matches else None


def _row_checkpoint(adapter, grid, names, root, data_type, full_name, column, depth=0):
    root_row, row = _find(names, root), _find(names, full_name)
    if root_row is None or row is None or root_row > row or row >= len(names) - 1:
        raise BridgeError('Cannot locate the physical GVT member row: ' + full_name)
    page = adapter.accessible('grid_diagnostic_page', grid, offset=row, limit=1)
    values, = page['raw_rows']
    if (page['physical_rows'] != len(names) or page['offset'] != row or not page['stable_two_pass']
            or len(values) != 18 or values[17] != names[row]):
        raise BridgeError('GVT member row changed while collecting its fields.')
    return dict(physical_rows=len(names), root_row=root_row, row=row, column=column,
                variable=root, data_type=data_type, full_name=names[row], expected_row=values,
                before_full=names[row-1], after_full=names[row+1], glyph_offset=8+16*depth)


def _step(adapter, grid, checkpoint, action):
    proof = adapter.accessible('gvt_member_step', grid, step=action, **checkpoint)
    adapter.last_gvt_member_step = proof
    trace = adapter.gvt_member_navigation
    if len(trace) < 128:
        item = {key: proof[key] for key in ('step', 'full_name', 'row', 'name_rect', 'cell_rect',
                                          'visible', 'selected', 'click_dispatched', 'stop')}
        if 'glyph_offset' in proof:
            item.update(glyph_offset=proof['glyph_offset'], glyph_verified=proof['glyph_verified'])
        trace.append(item)
    if (proof['status'] != 'gvt_member_step' or proof['step'] != action or proof['stop']
            or proof['row'] != checkpoint['row'] or proof['root_row'] != checkpoint['root_row']
            or proof['physical_rows'] != checkpoint['physical_rows']
            or proof['full_name'] != checkpoint['full_name']
            or proof['observed_row'] != checkpoint['expected_row']):
        raise BridgeError('GVT member checkpoint stopped: ' + str(proof.get('stop')))
    return proof


def _refresh_row(adapter, grid, checkpoint):
    page = adapter.accessible('grid_diagnostic_page', grid, offset=checkpoint['row'], limit=1)
    values, = page['raw_rows']
    if (page['physical_rows'] != checkpoint['physical_rows'] or page['offset'] != checkpoint['row']
            or not page['stable_two_pass'] or len(values) != 18 or values[17] != checkpoint['full_name']):
        raise BridgeError('GVT member identity changed during viewport reveal.')
    checkpoint['expected_row'] = values


def _reveal(adapter, grid, checkpoint, guard):
    proof = _step(adapter, grid, checkpoint, 'observe')
    for _ in range(32):
        if proof['visible']:
            return proof
        guard()
        proof = _step(adapter, grid, checkpoint, 'reveal_one')
        if not proof['scroll_dispatched']:
            if proof['visible']:
                return proof
            raise BridgeError('GVT member reveal did not dispatch or expose the expected cell.')
        before = proof
        _refresh_row(adapter, grid, checkpoint)
        proof = _step(adapter, grid, checkpoint, 'observe')
        if (not proof['visible'] and before['cell_rect'] == proof['cell_rect']
                and before['name_rect'] == proof['name_rect'] and before['vertical_scroll'] == proof['vertical_scroll']):
            raise BridgeError('GVT member scroll did not move its cell, row or vertical scrollbar.')
    if not proof['visible']:
        raise BridgeError('GVT member remained outside the bounded viewport reveal.')
    return proof


def _materialized(adapter, grid, names, root, data_type, child):
    if _find(names, child) is None:
        return False
    location = _row_checkpoint(adapter, grid, names, root, data_type, child, 1)
    return _step(adapter, grid, location, 'observe')['name_rect'][3] > 2


def _toggle_branch(adapter, grid, names, root, data_type, branch, expand, guard):
    parent, child, depth = branch
    checkpoint = _row_checkpoint(adapter, grid, names, root, data_type, parent, 1, depth)
    _reveal(adapter, grid, checkpoint, guard)
    guard()
    action = 'expand_once' if expand else 'collapse_once'
    if not _step(adapter, grid, checkpoint, action)['click_dispatched']:
        raise BridgeError('GVT member branch toggle was not dispatched.')

    def observe_child():
        nonlocal names
        candidate = _physical_names(adapter, grid)
        if _materialized(adapter, grid, candidate, root, data_type, child) == expand:
            names = candidate
            return True
        return False

    adapter.wait_until(observe_child, 'verified GVT member branch ' + action, seconds=6)
    return names


def _prepare_member_grid(adapter):
    adapter.restore_for_cell_edit()
    adapter.activate()
    adapter.assert_no_cell_edit()
    adapter.gvt_member_navigation = []
    grid = adapter.variable_grid()
    return grid, _physical_names(adapter, grid)


def _select_member(adapter, grid, names, root, data_type, index, member, guard, inner_index):
    parts = ['[' + ','.join(map(str, index)) + ']'] + ['.' + part for part in member.split('.')]
    if inner_index is not None:
        parts.append('[' + ','.join(map(str, inner_index)) + ']')
    parent = root
    opened = []
    for depth, part in enumerate(parts):
        child = parent + part
        if not _materialized(adapter, grid, names, root, data_type, child):
            branch = (parent, child, depth)
            names = _toggle_branch(adapter, grid, names, root, data_type, branch, True, guard)
            opened.append(branch)
        parent = child
    checkpoint = _row_checkpoint(adapter, grid, names, root, data_type, parent, 4)
    _reveal(adapter, grid, checkpoint, guard)
    guard()
    _step(adapter, grid, checkpoint, 'select_once')
    adapter.wait_until(lambda: _step(adapter, grid, checkpoint, 'observe')['selected'],
                       'exact GVT member initializer selection', seconds=4)
    return checkpoint, opened, names


def select_member(adapter, root, data_type, index, member, guard, *, inner_index=None):
    """Expand folded ancestors and select the authenticated initializer cell."""
    grid, names = _prepare_member_grid(adapter)
    checkpoint, opened, _ = _select_member(adapter, grid, names, root, data_type, index, member, guard, inner_index)
    return grid, checkpoint, opened


def _edit_selected_member(adapter, grid, checkpoint, expected, value, guard):
    guard()
    if not _step(adapter, grid, checkpoint, 'observe')['selected']:
        raise BridgeError('GVT member initializer lost its selected cell before F2.')
    adapter.post(grid, 0x100, 113)
    adapter.post(grid, 0x101, 113)

    def visible_editor():
        handles = [h for h in adapter.children(grid)
                   if adapter.class_name(h).startswith('ATL:') and adapter.user.IsWindowVisible(h)]
        if len(handles) > 1:
            raise BridgeError('GVT member initializer has multiple inline editors.')
        return handles[0] if handles else None

    adapter.wait_until(visible_editor, 'GVT member initializer inline control')
    control = visible_editor()
    if control is None:
        raise BridgeError('GVT member initializer inline editor disappeared.')
    actual = adapter.control_text(control)
    choices = expected if isinstance(expected, tuple) else (expected,)
    matches = expected(actual) if callable(expected) else actual in choices
    if not matches:
        adapter.post(control, 0x100, 27)
        adapter.post(control, 0x101, 27)
        adapter.wait_until(lambda: not adapter.user.IsWindowVisible(control), 'cancel GVT member initializer')
        raise BridgeError('GVT member inline initializer differs from its expected display value.')
    guard()
    write_initializer_control(adapter, control, value)
    if adapter.control_text(control) != value:
        raise BridgeError('GVT member initializer inline readback differs.')
    adapter.post(control, 0x100, 13)
    adapter.post(control, 0x101, 13)
    adapter.wait_until(lambda: not adapter.user.IsWindowVisible(control), 'commit GVT member initializer')
    return dict(full_name=checkpoint['full_name'], before=actual, after=value, row=checkpoint['row'])


def edit_members(adapter, root, data_type, requests, guard, proofs):
    """Keep verified branches open while editing one declaration's migrated values."""
    grid, names = _prepare_member_grid(adapter)
    opened, completed = [], []
    for index, member, expected, value, inner_index in requests:
        adapter.assert_no_cell_edit()
        checkpoint, branches, names = _select_member(adapter, grid, names, root, data_type, index, member, guard, inner_index)
        opened.extend(branches)
        proof = _edit_selected_member(adapter, grid, checkpoint, expected, value, guard)
        proofs.append(proof)
        completed.append((proof, len(branches)))
        names = _physical_names(adapter, grid)
    adapter.last_gvt_member_watch_paths = {_path_key(name) for name in names
                                           if _path_key(name).startswith(root.casefold()+'[')}
    for branch in reversed(opened):
        names = _toggle_branch(adapter, grid, names, root, data_type, branch, False, guard)
    for proof, restored_count in completed:
        proof['restored_branch_count'] = restored_count


def edit_member(adapter, root, data_type, index, member, expected, value, guard, *, inner_index=None):
    proofs = []
    edit_members(adapter, root, data_type, [(index, member, expected, value, inner_index)], guard, proofs)
    return proofs[0]
