"""Position the editor view against an exactly identified live object."""

import time
from pathlib import Path
from tempfile import TemporaryDirectory

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.st import line_column_offset, validate_text
from autoshop_bridge.projects import inventory, registration_baseline
from autoshop_bridge.storage import assert_hash, sha256
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope, _draft_scope
from autoshop_bridge.windows.session import WindowsSession, assert_editor_snapshot, connect, draft_snapshot
from autoshop_bridge.workflows.offline import _outside


def _body_position(source, line, column):
    validate_text(source)
    rows = source.split(b'\n')
    if not 1 <= line <= len(rows):
        raise BridgeError('Requested line is outside the current editor body.')
    offset = line_column_offset(rows[line - 1], column)
    start = sum(len(entry) + 1 for entry in rows[:line - 1])
    return start, start + offset, len(rows)


def _live_caption(scope, program):
    matches = [alias['live_caption'] for alias in scope.observe()['caption_aliases']
               if alias['registered_caption'] == program]
    if len(matches) > 1:
        raise BridgeError('Live tree has multiple spellings for the resolved object.')
    return matches[0] if matches else program


def goto_line(baseline, *, project, program, line, column=1, pid=None, open_if_missing=False,
              expect_source_sha256=None, require_saved=False):
    """Navigate a one-based logical line and Unicode code-point column."""
    scope = _draft_scope(baseline, project, program, pid)
    item = None
    phase = 'target_readback'
    try:
        with scope.entered(allow_draft=True):
            live = _live_caption(scope, program) if require_saved else program
            aliases = {'live_caption': live} if live != program else {}
            adapter, target, opened = connect(project, program, scope.receipt['closed_identity']['pid'],
                                              open_if_missing, **aliases)
            request = dict(project=str(scope.hcp), program=program, target=str(target), opened=opened,
                           pid=adapter.pid, line=line, column=column, navigation_dispatched=False, **aliases)
            if opened:
                item = request
            before = draft_snapshot(scope, adapter, target)
            if expect_source_sha256 is not None and before['source_sha256'] != expect_source_sha256:
                raise BridgeError('Live editor source differs from the requested source hash.')
            if require_saved and before['modified']:
                raise BridgeError('Symbol positions require the saved, clean target body.')
            source = before['source'].encode('utf-8')
            start, position, line_count = _body_position(source, line, column)
            scope.get_registration(scope.hcp)
            item = dict(request, native_sha256=before['native_sha256'], source_sha256=before['source_sha256'],
                        modified=before['modified'])
            phase = 'activate_target'
            adapter.activate()
            scope.draft_identity(adapter, target)
            state = adapter.read()
            if state.source != source or adapter.dirty() != before['modified']:
                raise BridgeError('Editor body or dirty state changed before navigation.')
            line_index = line - 1
            if (adapter.message(2154) != line_count  # SCI_GETLINECOUNT
                    or adapter.message(2167, line_index) != start):  # SCI_POSITIONFROMLINE
                raise BridgeError('Scintilla line positions differ from the captured editor body.')
            mdi = adapter.user.GetParent(adapter.program_window)
            if adapter.window_message(mdi, 0x0229) != adapter.program_window:
                raise BridgeError('Requested editor is no longer the active document.')
            phase = 'navigate'
            item['navigation_dispatched'] = True
            if not adapter.message(2228, line_index):  # SCI_GETLINEVISIBLE
                adapter.message(2232, line_index)  # SCI_ENSUREVISIBLE
            adapter.message(2025, position)  # SCI_GOTOPOS
            phase = 'position_readback'
            for attempt in range(2):
                caret = adapter.message(2008)  # SCI_GETCURRENTPOS
                anchor = adapter.message(2009)  # SCI_GETANCHOR
                observed_line = adapter.message(2166, caret)  # SCI_LINEFROMPOSITION
                unfurled = bool(adapter.message(2228, line_index))  # SCI_GETLINEVISIBLE
                in_view = adapter.caret_in_view(caret)
                correct = (caret, anchor, observed_line, unfurled) == (position, position, line_index, True)
                geometry = getattr(adapter, 'last_caret_view', None)
                empty_view = isinstance(geometry, dict) and min(geometry['width'], geometry['height']) <= 0
                if not correct or in_view or empty_view or attempt:
                    break
                scope.draft_identity(adapter, target)
                if adapter.window_message(mdi, 0x0229) != adapter.program_window:
                    raise BridgeError('Active document changed before scrolling to the verified caret.')
                adapter.message(2169)  # SCI_SCROLLCARET
                item['viewport_scroll_dispatched'] = True
            if not (correct and in_view):
                evidence = dict(expected_byte_offset=position, caret_byte_offset=caret,
                                anchor_byte_offset=anchor, line=observed_line + 1,
                                line_unfolded=unfurled, caret_in_view=in_view)
                if isinstance(geometry, dict):
                    evidence['geometry'] = geometry
                item['position_readback'] = evidence
                if empty_view:
                    raise BridgeError('The target editor has no drawable viewport; restore its window layout.')
                raise BridgeError('Scintilla caret, selection or viewport differs from the requested position.')
            if adapter.window_message(mdi, 0x0229) != adapter.program_window:
                raise BridgeError('Active document changed after navigation.')
            after = draft_snapshot(scope, adapter, target)
            assert_editor_snapshot(before, after, 'Editor changed during navigation: {}.', draft=True)
            phase = 'project_readback'
        assert_hash(target, before['native_sha256'])
    except (BridgeError, OSError) as exc:
        if item is None:
            raise
        return dict(item, status='partial', phase=phase, error=str(exc))
    return dict(item, status='editor_position_verified', caret_byte_offset=caret,
                viewport_line_verified=True, native_unchanged=True, buffer_unchanged=True)


def _gvt_name_preorder(adapter, expected, size, guard):
    names, roots = [], []
    row_count = size - 18
    for offset in range(0, row_count - 2, 512):
        guard()
        page = adapter.accessible('gvt_name_page', adapter.variable_grid(), offset=offset, limit=512)
        guard()
        end = min(row_count - 2, offset + 512)
        if (not isinstance(page, dict) or page.get('status') != 'gvt_name_page'
                or page.get('physical_rows') != row_count or page.get('accessible_children') != size
                or page.get('offset') != offset or page.get('next_offset') != end
                or not isinstance(page.get('full_names'), list) or len(page['full_names']) != end - offset):
            raise BridgeError('GVT name page changed size, range or identity during readback.')
        for name in page['full_names']:
            if not isinstance(name, str) or not name:
                raise BridgeError('GVT physical preorder contains an empty or invalid name.')
            if roots and name.startswith((roots[-1][0] + '[', roots[-1][0] + '.')):
                names.append(name)
                continue
            if len(roots) >= len(expected) or name != expected[len(roots)]:
                raise BridgeError('GVT declaration name/order differs from the saved target.')
            roots.append((name, len(names) + 1))
            names.append(name)
    if len(roots) != len(expected):
        raise BridgeError('GVT declaration count differs from the saved target.')
    return ['全名称', *names, ''], dict(roots)


def _gvt_name_step(adapter, guard, checkpoint, step):
    guard()
    mdi = adapter.user.GetParent(adapter.program_window)
    if adapter.window_message(mdi, 0x0229) != adapter.program_window:
        raise BridgeError('Large GVT navigation requires the exact active document.')
    mark = adapter.accessible('gvt_name_selection', adapter.variable_grid(), step=step, **checkpoint)
    guard()
    if (not isinstance(mark, dict) or mark.get('status') != 'gvt_name_selection' or mark.get('step') != step
            or mark.get('row') != checkpoint['row'] or mark.get('physical_rows') != checkpoint['physical_rows']
            or mark.get('name') != checkpoint['variable'] or not isinstance(mark.get('values'), list)
            or len(mark['values']) != 18 or mark['values'][17] != checkpoint['variable']
            or any(not isinstance(value, str) for value in mark['values'])
            or any(type(mark.get(key)) is not bool for key in ('visible', 'selected', 'dispatched'))
            or mark['selected'] and (not mark['visible'] or mark['dispatched'] or mark['values'][1] != mark['name'])
            or step == 'observe' and mark['dispatched']):
        raise BridgeError('GVT navigation selection receipt differs from the exact row checkpoint.')
    return mark


def _select_large_gvt_name(adapter, guard, checkpoint):
    deadline = time.monotonic() + 60
    initial = None
    selected_once = False
    while time.monotonic() < deadline:
        observed = _gvt_name_step(adapter, guard, checkpoint, 'observe')
        # A cold row may populate fields as it comes into view. Compare the
        # now materialized declaration after selection, excluding watch values.
        if observed['selected']:
            if initial is not None and observed['values'][:12] != initial:
                raise BridgeError('Target GVT declaration fields changed during selection.')
            return observed['values'][:12]
        if selected_once:
            raise BridgeError('GVT name selection was dispatched once but could not be verified.')
        step = 'select' if observed['visible'] else 'reveal'
        if step == 'select':
            initial = observed['values'][:12]
            selected_once = True
        action = _gvt_name_step(adapter, guard, checkpoint, step)
        if action['selected']:
            if initial is not None and action['values'][:12] != initial:
                raise BridgeError('Target GVT declaration fields changed during selection.')
            return action['values'][:12]
        if not action['dispatched']:
            raise BridgeError('GVT name navigation did not advance the view.')
        time.sleep(.15)
    raise BridgeError('GVT name cell could not be located in the bounded navigation time.')


def goto_declaration(baseline, *, project, program, declaration, pid=None,
                     open_if_missing=False, expect_native_sha256=None, require_saved=False):
    """Select an exact declaration name without invoking an inline editor."""
    from autoshop_bridge.windows.declaration_edit import _parse, _snapshot
    from autoshop_bridge.windows.instance_session import connect as connect_instance
    from autoshop_bridge.workflows.tables import connect as connect_table

    receipt = registration_baseline.load(baseline)
    requested = program.replace('\\', '/')
    candidates = []
    for entry in receipt['registration_rows']:
        if not entry['file']:
            continue
        name = '/'.join(inventory.member_path(entry['file']))
        member = Path(name)
        kind = member.suffix.lower()[1:]
        if kind in {'fb', 'fc', 'stru', 'gvt', 'fbi'} and requested in (entry['caption'], member.stem, name):
            candidates.append((name, kind, entry['caption']))
    if len(candidates) != 1:
        raise BridgeError('Declaration navigation requires one exact registered LiteST FB, FC, structure, GVT or FBI.')
    name, kind, caption = candidates[0]
    body_editor = kind in {'fb', 'fc'}
    scope = ProjectRegistrationScope(receipt, project, pid, allowed_targets=[name] if body_editor else ())
    target = scope.hcp.parent / name
    digest = receipt['native_hashes'].get(name)
    if digest is None or (expect_native_sha256 is not None and digest != expect_native_sha256):
        raise BridgeError('Registered declaration file differs from the requested native baseline.')
    native = _parse(assert_hash(target, digest), kind)
    if body_editor:
        names = [row.name for row in native.variables]
    elif kind == 'fbi':
        names = [row['name'] for row in native['instances']]
    else:
        names = [row.name for row in native.rows]
    if any(not value for value in names) or len({value.casefold() for value in names}) != len(names) or declaration not in names:
        raise BridgeError('Expected one exact declaration name in the saved target.')

    pid = receipt['closed_identity']['pid']
    result = dict(project=str(scope.hcp), program=caption, target=str(target), pid=pid,
                  position_kind='declaration', declaration_kind=kind, declaration=declaration,
                  declaration_ordinal=names.index(declaration) + 1, native_sha256=digest,
                  opened=False, navigation_dispatched=False)
    phase = 'target_view'
    try:
        with scope.entered(allow_draft=body_editor):
            state = scope.driver.snapshot()
            if open_if_missing and not any(doc['title'].rstrip().rstrip('*').rstrip() == caption
                                           for doc in state['documents']):
                result['open_requested'] = True
            if body_editor:
                adapter, connected, opened = connect(project, caption, pid, open_if_missing)
            elif kind == 'fbi':
                adapter, connected, opened, _ = connect_instance(project, caption, pid, open_if_missing)
            else:
                adapter, connected, opened = connect_table(project, caption, pid, open_if_missing)
            result['opened'] = opened
            if connected != target:
                raise BridgeError('Opened editor did not resolve to the exact registered declaration file.')

            phase = 'declaration_readback'
            large_gvt = adapter.large_gvt_navigation_size() if kind == 'gvt' else None
            if large_gvt:
                def guard():
                    scope._session()
                    assert_hash(target, digest)
                    adapter.assert_no_cell_edit()
                    if adapter.dirty():
                        raise BridgeError('Large GVT navigation requires a clean declaration document.')

                before, positions = _gvt_name_preorder(adapter, names, large_gvt, guard)
                row = positions[declaration]
                checkpoint = dict(physical_rows=len(before), row=row, variable=declaration,
                                  before_full=before[row - 1], after_full=before[row + 1])
                result.update(modified=False, physical_row=row, physical_rows=len(before),
                              declaration_readback='complete_physical_name_preorder')
                scope.get_registration(scope.hcp)
                phase = 'select_declaration'
                result['navigation_dispatched'] = True
                adapter.restore_for_cell_edit()
                adapter.activate()
                selected_fields = _select_large_gvt_name(adapter, guard, checkpoint)
                phase = 'selection_readback'
                after, _ = _gvt_name_preorder(adapter, names, large_gvt, guard)
                selected = _gvt_name_step(adapter, guard, checkpoint, 'observe')
                if after != before or not selected['selected'] or selected['values'][:12] != selected_fields:
                    raise BridgeError('GVT declaration names or actual target selection changed after navigation.')
                phase = 'project_readback'
                return dict(result, status='editor_position_verified', selection_verified=True,
                            native_unchanged=True, buffer_unchanged=True)

            def capture():
                return draft_snapshot(scope, adapter, target) if body_editor else _snapshot(adapter, target, kind)

            phase = 'declaration_readback'
            before = capture()
            if before['native_sha256'] != digest or [row['name'] for row in before['variables']] != names:
                raise BridgeError('Editor declaration names/order or native baseline differs from the saved target.')
            if require_saved and before['modified']:
                raise BridgeError('Symbol declarations require the saved, clean target document.')
            result.update(modified=before['modified'])
            scope.get_registration(scope.hcp)
            assert_hash(target, digest)
            adapter.assert_no_cell_edit()

            phase = 'select_declaration'
            result['navigation_dispatched'] = True
            adapter.restore_for_cell_edit()
            adapter.activate()
            grid = adapter.variable_grid()
            if kind == 'fc' and adapter.text(adapter.main).startswith('AutoShop V4.12.0.3  '):
                adapter.reveal_fc_declaration_rows(grid)
            adapter.select_cell_for_edit(grid, declaration, 'name', declaration)

            phase = 'selection_readback'
            after = capture()
            if kind == 'gvt' and before['variables'] != after['variables'] and not before['modified']:
                from autoshop_bridge.windows.table_session import gvt_metadata_growth
                growth = gvt_metadata_growth(before['variables'], after['variables'])
                if growth:
                    # Scrolling may reveal previously blank row IDs and bit lengths.
                    # All other fields and the document identity must still match.
                    result['materialized_fields'] = growth
                    before = dict(before, variables=after['variables'])
            assert_editor_snapshot(before, after, 'Editor changed during declaration navigation: {}.', draft=body_editor)
            adapter.assert_no_cell_edit()
            grid = adapter.variable_grid()
            mdi = adapter.user.GetParent(adapter.program_window)
            if (adapter.window_message(mdi, 0x0229) != adapter.program_window
                    or adapter.accessible('check_cell', grid, variable=declaration,
                                          column=adapter.columns['name'], expected=declaration) != 'selection_verified'):
                raise BridgeError('Requested declaration cell is no longer selected in the active document.')
            phase = 'project_readback'
        assert_hash(target, digest)
    except (BridgeError, OSError) as exc:
        if not (result['opened'] or result['navigation_dispatched'] or result.get('open_requested')):
            raise
        return dict(result, status='partial', phase=phase, error=str(exc))
    return dict(result, status='editor_position_verified', selection_verified=True,
                native_unchanged=True, buffer_unchanged=True)


def _goto_ladder_row(window, row, target, digest, result):
    from autoshop_bridge.windows.ladder_controls import LadderControls as controls, require

    def dialog():
        return controls._ready_goto(controls._dialogs(window))

    def handles(found):
        return tuple(item['hwnd'] for item in found)

    window.validate()
    require(not any(window.window_message(hwnd, 2159)  # SCI_GETMODIFY
                    for hwnd in window.embedded_source_controls()),
            'The diagram has an unsaved embedded source.')
    require(not controls._dialogs(window), 'Unexpected owned dialog before Go To.')
    window.window_message(window.hwnd, 0x21, window.main, (0x201 << 16) | 1)
    require(window.user.PostMessageW(window.main, 0x111, 32866, 0), 'Go To command post failed.')
    found = controls._wait(dialog, 'known Go To controls')
    box, edit, go, cancel = found
    require(all(window.window_pid(h) == window.pid for h in handles(found)), 'Go To control identity changed.')
    try:
        row_mode = [child['hwnd'] for child in box['children']
                    if child['cls'] == 'Button' and child['title'] == '行号']
        require(len(row_mode) == 1 and window.window_message(row_mode[0], 0xF0) == 1,
                'Expected the observed row-number Go To mode.')
        controls._set(window, edit['hwnd'], str(row))
        window.validate()
        fresh = dialog()
        require(fresh is not None and handles(fresh) == handles(found)
                and controls._text(window, edit['hwnd']) == str(row), 'Go To controls or row changed.')
        assert_hash(target, digest)
        result['navigation_dispatched'] = True
        window.window_message(go['hwnd'], 0xF5)  # BM_CLICK on the verified Go control.
    finally:
        if controls._dialogs(window):
            fresh = dialog()
            require(fresh is not None and handles(fresh) == handles(found), 'Unexpected Go To dialog after dispatch.')
            window.window_message(cancel['hwnd'], 0xF5)
            controls._wait(lambda: True if not controls._dialogs(window) else None, 'Go To dialog closure')


def goto_network(baseline, *, project, program, network, pid=None, open_if_missing=False,
                 expect_native_sha256=None, output=None, resolve_live_caption=False, origin_window=None):
    """Navigate from a saved LD network ordinal and verify the live canvas selection."""
    from autoshop_bridge.formats.ladder_position import selected_network
    from autoshop_bridge.windows.registration_observer import RegistrationObserver
    from tools.diagnostics.inspect_autoshop_compile import capture_png
    from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes
    from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow

    receipt = registration_baseline.load(baseline)
    candidates = [entry for entry in receipt['registration_rows'] if entry['file']
                  and Path(entry['file']).suffix.lower() in ('.ld', '.fb')
                  and program in (entry['caption'], Path(entry['file']).stem)]
    if len(candidates) != 1:
        raise BridgeError('Network navigation requires one exact registered LD program or LD FB.')
    name = '/'.join(inventory.member_path(candidates[0]['file']))
    scope = ProjectRegistrationScope(receipt, project, pid)
    target = scope.hcp.parent / name
    digest = receipt['native_hashes'].get(name)
    if digest is None or (expect_native_sha256 is not None and digest != expect_native_sha256):
        raise BridgeError('Registered LD file differs from the requested native baseline.')
    raw = assert_hash(target, digest)
    if target.suffix.lower() == '.ld':
        diagram = inspect_program_bytes(raw, read_only_archive_62=True)
    else:
        diagram = inspect_bytes(raw, allow_archive_62=True)
    if not 1 <= network <= len(diagram['networks']):
        raise BridgeError('Requested network is outside the saved diagram.')
    row = diagram['networks'][network - 1]['row_raw'] + 1
    if output is not None:
        output = _outside(output, scope.hcp.parent)
        if output.exists() or not output.parent.is_dir() or output.suffix.lower() != '.png':
            raise BridgeError('Network navigation output must be a new PNG in an existing directory.')
    result = dict(project=str(scope.hcp), target=str(target), program=program, network=network,
                  grid_row=row, native_sha256=digest, opened=False, navigation_dispatched=False)
    phase = 'target_view'
    try:
        with scope.entered():
            state = scope.driver.snapshot()
            if not state['title'].startswith('AutoShop V4.12.0.3  '):
                raise BridgeError('Network navigation requires the observed AutoShop V4.12.0.3 view.')
            pid = receipt['closed_identity']['pid']
            live = _live_caption(scope, program) if resolve_live_caption else program
            if live != program:
                result['live_caption'] = live
            if origin_window is not None and [item['hwnd'] for item in state['documents']
                                              if item['title'] == live] != [origin_window['document']]:
                raise BridgeError('Original diagram tab is no longer open in the captured session.')
            if not any(item['title'] == live for item in state['documents']):
                if not open_if_missing:
                    raise BridgeError('Open the target LD tab or use --open.')
                adapter = WindowsSession(scope.hcp.parent, live, pid)
                result['open_dispatch_attempted'] = True
                adapter.accessible('open', RegistrationObserver._tree(adapter))
                adapter.wait_until(lambda: any(item['title'] == live for item in scope.driver.snapshot()['documents']),
                                   'exact LD tab to open')
                result['opened'] = True
            if origin_window is not None:
                phase = 'diagram_activation'
                result['activation_attempted'] = True
            window = LadderWindow(scope.hcp.parent, live, pid, activate=True)
            result['pid'] = pid
            if origin_window is not None:
                phase = 'diagram_binding'
                if (window.program_window, window.hwnd) != (origin_window['document'], origin_window['control']):
                    raise BridgeError('Original diagram window or canvas changed before navigation.')
            scope.get_registration(scope.hcp)
            phase = 'go_to'
            _goto_ladder_row(window, row, target, digest, result)
            phase = 'viewport_readback'
            with TemporaryDirectory(prefix='autoshop-ld-view-') as temporary:
                image = output or Path(temporary) / 'viewport.png'
                window.validate()
                capture_png(window, window.hwnd, image)
                window.validate()
                observed = selected_network(image)
                if output is not None:
                    result.update(viewport_image=str(image), viewport_image_sha256=sha256(image.read_bytes()))
            phase = 'project_readback'
        assert_hash(target, digest)
    except (BridgeError, OSError) as exc:
        if phase == 'target_view' and not result.get('open_dispatch_attempted'):
            raise
        return dict(result, status='partial', phase=phase, error=str(exc))
    if observed != network:
        return dict(result, status='partial', phase='viewport_readback', observed_network=observed,
                    error='The live selection could not be verified as the requested LD network.')
    return dict(result, status='editor_position_verified', observed_network=observed,
                native_unchanged=True, viewport_network_verified=True)


def _goto_structure_definition(receipt, project, caption, target, digest, pid, open_if_missing):
    from autoshop_bridge.workflows.tables import connect as connect_table

    scope = ProjectRegistrationScope(receipt, project, pid)
    result = dict(project=str(scope.hcp), program=caption, target=str(target), pid=pid,
                  position_kind='object_definition', native_sha256=digest,
                  opened=False, navigation_dispatched=False)
    phase = 'target_view'
    try:
        with scope.entered():
            if open_if_missing and not any(doc['title'] == caption for doc in scope.driver.snapshot()['documents']):
                result['open_requested'] = True
            adapter, connected, opened = connect_table(project, caption, pid, open_if_missing)
            result['opened'] = opened
            if connected != target:
                raise BridgeError('Opened structure does not match the resolved registered file.')
            assert_hash(target, digest)
            phase = 'activate_target'
            result['navigation_dispatched'] = True
            adapter.activate()
            adapter.assert_no_cell_edit()
            mdi = adapter.user.GetParent(adapter.program_window)
            if adapter.dirty() or adapter.window_message(mdi, 0x0229) != adapter.program_window:
                raise BridgeError('Structure definition is no longer the active, clean document.')
            phase = 'project_readback'
        assert_hash(target, digest)
    except (BridgeError, OSError) as exc:
        if not (result['opened'] or result['navigation_dispatched'] or result.get('open_requested')):
            raise
        return dict(result, status='partial', phase=phase, error=str(exc))
    return dict(result, status='editor_position_verified', active_document_verified=True,
                native_unchanged=True, buffer_unchanged=True)


def goto_symbol(baseline, *, project, symbol, relation='definitions', program=None, pid=None,
                open_if_missing=False, list_matches=False, match=None, offset=None, remember_origin=None):
    """Resolve saved symbols and navigate only against a live registered baseline."""
    from autoshop_bridge.formats.native import parse
    from autoshop_bridge.projects import query

    if relation not in ('definitions', 'references', 'callers', *query.ACCESS_RELATIONS):
        raise BridgeError('Symbol navigation requires definitions, references, callers, accesses, reads or writes.')
    if match is not None and (type(match) is not int or not 1 <= match <= 100000):
        raise BridgeError('Symbol match ordinal must be from 1 to 100000.')
    if (list_matches and match is not None) or (not list_matches and offset is not None):
        raise BridgeError('Choose --match to navigate or --list-matches with optional --offset to inspect.')
    if list_matches and remember_origin is not None:
        raise BridgeError('Remember an origin when navigating to a symbol, not when listing matches.')
    start = match - 1 if match is not None else offset if offset is not None else 0
    size = 1 if match is not None else 20
    query.validate_query(symbol, relation, size, start)
    receipt = registration_baseline.load(baseline)
    rows = [row for row in receipt['registration_rows'] if row['file']]
    member = None
    if program is not None:
        requested = program.replace('\\', '/')
        members = [row['file'] for row in rows if requested in (
            row['caption'], '/'.join(inventory.member_path(row['file'])), Path(row['file']).stem)]
        if len(members) != 1:
            raise BridgeError('Symbol filter requires one exact registered object or native file.')
        member = members[0]
    scope = ProjectRegistrationScope(receipt, project, pid)
    with scope.entered():
        index = query.build_index(scope.hcp)
        found = query.query_index(index, symbol, relation, limit=size, offset=start, file_filter=member,
                                  include_ladder_positions=True)
    matches = [dict(item, match_ordinal=number) for number, item in enumerate(found['matches'], start + 1)]
    resolution = dict(project=str(scope.hcp), symbol=symbol, symbol_relation=relation, symbol_filter=member,
                      total_matches=found['total_matches'], matches=matches, index_sha256=found['index_sha256'],
                      next_offset=found['next_offset'], coverage=found['coverage'],
                      unsupported_count=found['unsupported_count'], navigation_dispatched=False)
    if relation in query.ACCESS_RELATIONS:
        resolution.update(access_counts=found['access_counts'], ladder_files_scanned=found['ladder_files_scanned'],
                          access_scope=found['access_scope'])
    if list_matches:
        return dict(resolution, status='symbol_navigation_matches')
    refusal = None
    if not matches:
        refusal = 'requested_match_missing' if match is not None else 'symbol_not_found'
    elif match is None and found['total_matches'] != 1:
        refusal = 'symbol_ambiguous'
    elif match is None and (matches[0]['evidence'] == 'lexical_candidate' or matches[0].get('access') == 'unresolved'):
        refusal = 'explicit_match_required'
    if refusal:
        return dict(resolution, status='symbol_navigation_unresolved', phase='symbol_resolution', reason=refusal)

    chosen = matches[0]
    selected = [row for row in rows if row['file'] == chosen['file']]
    if len(selected) != 1 or not selected[0]['caption']:
        raise BridgeError('Symbol does not resolve to one registered editor object.')
    name = '/'.join(inventory.member_path(chosen['file']))
    digest = receipt['native_hashes'].get(name)
    if digest is None or digest != chosen['native_sha256']:
        raise BridgeError('Resolved symbol file differs from the recorded native baseline.')
    target = scope.hcp.parent / name
    kind = target.suffix.lower()[1:]
    caption = selected[0]['caption']
    options = dict(project=scope.hcp, pid=receipt['closed_identity']['pid'], open_if_missing=open_if_missing)
    if remember_origin is not None:
        from autoshop_bridge.workflows.editor_positions import capture

        resolution['origin'] = capture(receipt, project=scope.hcp, pid=options['pid'], output=remember_origin)
    section = chosen['section']
    if section == 'network':
        navigated = goto_network(receipt, program=caption, network=chosen['network'],
                                 expect_native_sha256=digest, resolve_live_caption=True, **options)
    elif section in ('variables', 'members', 'globals', 'instances'):
        navigated = goto_declaration(receipt, program=name, declaration=chosen['name'],
                                     expect_native_sha256=digest, require_saved=True, **options)
    elif section == 'registration' and kind == 'stru':
        navigated = _goto_structure_definition(receipt, scope.hcp, caption, target, digest,
                                               options['pid'], open_if_missing)
    elif section in ('registration', 'source') and kind in ('st', 'fb', 'fc'):
        source_hash = sha256(parse(assert_hash(target, digest), kind).source)
        navigated = goto_line(receipt, program=caption, line=chosen.get('line', 1), column=chosen.get('column', 1),
                              expect_source_sha256=source_hash, require_saved=True, **options)
    else:
        return dict(resolution, status='symbol_navigation_unresolved', phase='symbol_resolution',
                    reason='unqualified_symbol_position')
    return {**resolution, 'selected_match': chosen, **navigated}
