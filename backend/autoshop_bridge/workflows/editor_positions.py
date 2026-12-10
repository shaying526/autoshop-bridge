"""Capture and return to an exact editor view in the same AutoShop session."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.projects import inventory, registration_baseline
from autoshop_bridge.storage import assert_hash, sha256, write_json_new
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope, _draft_scope
from autoshop_bridge.windows.session import assert_editor_snapshot, connect, draft_snapshot
from autoshop_bridge.workflows.editor_navigation import _live_caption, goto_network
from autoshop_bridge.workflows.offline import _no_links, _outside


def _active_tab(scope):
    state = scope.driver.snapshot()
    if state['state'] != 'opened' or not state['enabled'] or state['dialogs'] or state['duplicates']:
        raise BridgeError('Expected one available AutoShop project window.')
    adapter = scope.adapter
    active = []
    for item in state['documents']:
        hwnd = item['hwnd']
        mdi = adapter.user.GetParent(hwnd)
        if adapter.window_pid(hwnd) != adapter.pid or not adapter.user.IsChild(adapter.main, hwnd):
            raise BridgeError('Document is outside the exact AutoShop project window.')
        if adapter.class_name(mdi) == 'MDIClient' and adapter.window_message(mdi, 0x0229) == hwnd:
            active.append(item)
    if len(active) != 1:
        raise BridgeError('Could not identify one active AutoShop document.')
    return active[0]


def _source_point(source, offset):
    if type(offset) is not int or not 0 <= offset <= len(source) or source[offset - 1:offset + 1] == b'\r\n':
        raise BridgeError('Editor position is outside the body or splits a line terminator.')
    try:
        prefix = source[:offset].decode('utf-8')
    except UnicodeDecodeError as exc:
        raise BridgeError('Editor position splits a UTF-8 character.') from exc
    return prefix.count('\n') + 1, len(prefix.rsplit('\n', 1)[-1]) + 1


def _body_view(adapter, source):
    selections = adapter.message(2570)
    legacy = (selections == 0 and adapter.text(adapter.main).startswith('AutoShop V4.12.0.3  ')
              and adapter.message(2564) == 0)
    if ((selections != 1 and not legacy) or adapter.message(2372) != 0 or adapter.message(2423) != 0
            or adapter.message(2581, 0) != 0 or adapter.message(2583, 0) != 0):
        raise BridgeError('Position capture requires one ordinary selection without virtual space.')
    caret = adapter.message(2008)
    anchor = adapter.message(2009)
    line, column = _source_point(source, caret)
    _source_point(source, anchor)
    first = adapter.message(2152)  # SCI_GETFIRSTVISIBLELINE, display coordinates
    horizontal = adapter.message(2398)
    document_line = adapter.message(2221, first)  # SCI_DOCLINEFROMVISIBLE
    if (adapter.message(2166, caret) != line - 1 or first < 0 or horizontal < 0
            or not 0 <= document_line <= source.count(b'\n')):
        raise BridgeError('Scintilla position or viewport differs from the captured body.')
    return dict(caret=caret, anchor=anchor, line=line, column=column, first_display_line=first,
                first_document_line=document_line, horizontal_offset=horizontal)


def _body_binding(snapshot):
    variables = json.dumps(snapshot['variables'], sort_keys=True, separators=(',', ':')).encode('utf-8')
    return dict(source_sha256=snapshot['source_sha256'], modified=snapshot['modified'],
                variables_sha256=sha256(variables))


def _diagram_view(scope, live, target, raw, doc):
    from autoshop_bridge.formats.ladder_position import selected_network
    from tools.diagnostics.inspect_autoshop_compile import capture_png
    from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes
    from tools.diagnostics.inspect_autoshop_ladder_editor import LadderWindow

    if not scope.driver.snapshot()['title'].startswith('AutoShop V4.12.0.3  '):
        raise BridgeError('Diagram position capture requires the observed AutoShop V4.12.0.3 viewport.')
    diagram = (inspect_program_bytes(raw, read_only_archive_62=True) if target.suffix.lower() == '.ld'
               else inspect_bytes(raw, allow_archive_62=True))
    window = LadderWindow(scope.hcp.parent, live, scope.receipt['closed_identity']['pid'])
    if window.program_window != doc['hwnd']:
        raise BridgeError('Active diagram tab changed during position capture.')
    samples = []
    with TemporaryDirectory(prefix='autoshop-origin-') as temporary:
        for sample in range(2):
            image = Path(temporary) / f'viewport-{sample}.png'
            window.validate()
            capture_png(window, window.hwnd, image)
            window.validate()
            samples.append(selected_network(image))
    ordinal, second = samples
    if ordinal is None or ordinal != second or not 1 <= ordinal <= len(diagram['networks']):
        raise BridgeError('Select an entire visible LD network before capturing its position.')
    return dict(control=window.hwnd, network=ordinal)


def capture(baseline, *, project, output, pid=None):
    scope = ProjectRegistrationScope(baseline, project, pid)
    output = _outside(output, scope.hcp.parent)
    if output.exists() or not output.parent.is_dir():
        raise BridgeError('Position capture requires a new file outside the project.')
    doc = _active_tab(scope)
    label = doc['title'].rstrip().removesuffix('*').rstrip()
    rows = [row for row in scope.receipt['registration_rows'] if row['file'] and row['caption']
            and Path(row['file']).suffix.lower() in ('.st', '.fb', '.fc', '.ld')
            and row['caption'].casefold() == label.casefold()]
    if len(rows) != 1:
        raise BridgeError('Active tab must identify one registered ST, LiteST FB, FC or LD object.')
    row = rows[0]
    program = row['caption']
    name = '/'.join(inventory.member_path(row['file']))
    target = scope.hcp.parent / name
    digest = scope.receipt['native_hashes'][name]
    language, _ = inventory.program_language(target.suffix.lower(), row['file_type'], row['program_type'])
    kind = 'network' if language == 'LD' else 'body'
    if kind == 'body':
        scope = _draft_scope(scope.receipt, scope.hcp, program, pid)
    identity = scope.receipt['closed_identity']
    with scope.entered(allow_draft=kind == 'body'):
        live = _live_caption(scope, program)
        if live != label or _active_tab(scope) != doc:
            raise BridgeError('Active editor or observed caption changed during capture.')
        raw = assert_hash(target, digest)
        if kind == 'network':
            location = _diagram_view(scope, live, target, raw, doc)
        else:
            adapter, actual, _ = connect(scope.hcp, program, identity['pid'], live_caption=live)
            if actual != target or adapter.program_window != doc['hwnd']:
                raise BridgeError('Active body does not match the registered target.')
            before = draft_snapshot(scope, adapter, target)
            view = _body_view(adapter, before['source'].encode('utf-8'))
            after = draft_snapshot(scope, adapter, target)
            assert_editor_snapshot(before, after, 'Editor changed while capturing its position: {}.', draft=True)
            if view != _body_view(adapter, after['source'].encode('utf-8')):
                raise BridgeError('Caret or viewport changed during capture.')
            location = dict(control=adapter.hwnd, view=view, **_body_binding(before))
        if _active_tab(scope) != doc:
            raise BridgeError('Active tab changed while reading its editor position.')
    assert_hash(target, digest)
    position = dict(schema=1, kind=kind, project=str(scope.hcp), identity=identity,
                    registration_receipt_sha256=scope.receipt['receipt_sha256'], program=program,
                    file=name, native_sha256=digest, document=doc['hwnd'], **location)
    write_json_new(output, position)
    return dict(status='editor_position_captured', output=str(output), position_sha256=sha256(output.read_bytes()),
                kind=kind, program=program, position=location.get('view', location.get('network')))


def _load_position(position_file, digest):
    _no_links(position_file)
    raw = inventory.bounded_read(position_file)
    if sha256(raw) != digest:
        raise BridgeError('Saved editor position differs from the expected SHA-256.')
    try:
        position = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise BridgeError('Invalid saved editor position.') from exc
    strings = ('project', 'program', 'file', 'registration_receipt_sha256', 'native_sha256')
    if (not isinstance(position, dict) or position.get('schema') != 1 or position.get('kind') not in ('body', 'network')
            or not isinstance(position.get('identity'), dict)
            or any(not isinstance(position.get(key), str) or not position[key] for key in strings)
            or any(type(position.get(key)) is not int or position[key] <= 0 for key in ('document', 'control'))):
        raise BridgeError('Unsupported saved editor position.')
    if position['kind'] == 'network':
        if type(position.get('network')) is not int or position['network'] < 1:
            raise BridgeError('Invalid saved network position.')
    else:
        view = position.get('view')
        fields = {'caret', 'anchor', 'line', 'column', 'first_display_line', 'first_document_line', 'horizontal_offset'}
        if (not isinstance(view, dict) or set(view) != fields
                or any(type(number) is not int or not 0 <= number <= 0x7fffffff for number in view.values())
                or type(position.get('modified')) is not bool
                or any(not isinstance(position.get(key), str) for key in ('source_sha256', 'variables_sha256'))):
            raise BridgeError('Invalid saved body position.')
    return position


def _return_body(scope, position, target):
    program = position['program']
    view = position['view']
    result = dict(project=str(scope.hcp), program=program, target=str(target), kind='body',
                  navigation_dispatched=False)
    phase = 'target_binding'
    try:
        with scope.entered(allow_draft=True):
            live = _live_caption(scope, program)
            document, control = position['document'], position['control']
            host = scope.adapter
            state = scope._session()
            tabs = [item['hwnd'] for item in state['documents'] if item['title'].rstrip().removesuffix('*').rstrip() == live]
            if (tabs != [document] or host.window_pid(control) != host.pid or not host.user.IsChild(document, control)
                    or host.class_name(control) != 'Scintilla'):
                raise BridgeError('Original body tab or Scintilla control is no longer open.')
            # The variable grid of an inactive FC/FB can be hidden; only bind
            # the exact registered document and control before activation.
            phase = 'activate_origin'
            if _active_tab(scope)['hwnd'] != document:
                result['navigation_dispatched'] = True
                mdi = host.user.GetParent(document)
                host.window_message(mdi, 0x0222, document)  # WM_MDIACTIVATE
                host.wait_until(lambda: host.window_message(mdi, 0x0229) == document, 'original document activation')
            adapter, actual, _ = connect(scope.hcp, program, position['identity']['pid'], live_caption=live)
            if actual != target or (adapter.program_window, adapter.hwnd) != (document, control):
                raise BridgeError('Original editor identity changed during activation.')
            phase = 'body_readback'
            before = draft_snapshot(scope, adapter, target)
            if any(position[key] != value for key, value in _body_binding(before).items()):
                raise BridgeError('Original body, declarations or unsaved state changed since capture.')
            raw = before['source'].encode('utf-8')
            if _source_point(raw, view['caret']) != (view['line'], view['column']):
                raise BridgeError('Saved caret offset disagrees with its source coordinates.')
            _source_point(raw, view['anchor'])
            phase = 'restore_position'
            if _body_view(adapter, raw) != view:
                result['navigation_dispatched'] = True
                adapter.message(2160, view['anchor'], view['caret'])  # SCI_SETSEL
                adapter.message(2168, 0, view['first_display_line'] - adapter.message(2152))  # SCI_LINESCROLL
                adapter.message(2397, view['horizontal_offset'])  # SCI_SETXOFFSET
            phase = 'position_readback'
            observed = _body_view(adapter, raw)
            result.update(observed_view=observed, selection_verified=(
                (observed['anchor'], observed['caret']) == (view['anchor'], view['caret'])))
            if observed != view or _active_tab(scope)['hwnd'] != position['document']:
                raise BridgeError('Original selection or viewport could not be completely verified.')
            after = draft_snapshot(scope, adapter, target)
            assert_editor_snapshot(before, after, 'Editor changed while returning to its origin: {}.', draft=True)
            phase = 'project_readback'
        assert_hash(target, position['native_sha256'])
    except (BridgeError, OSError) as exc:
        if not result['navigation_dispatched']:
            raise
        return dict(result, status='partial', phase=phase, error=str(exc))
    return dict(result, status='editor_position_restored', viewport_verified=True,
                native_unchanged=True, buffer_unchanged=True)


def restore(baseline, position_file, *, expect_position_sha256, pid=None):
    position = _load_position(position_file, expect_position_sha256)
    receipt = registration_baseline.load(baseline)
    if (position['project'] != receipt['project_file'] or position['identity'] != receipt['closed_identity']
            or position['registration_receipt_sha256'] != receipt['receipt_sha256']
            or (pid is not None and pid != receipt['closed_identity']['pid'])):
        raise BridgeError('Saved position belongs to a different project, registration baseline or process.')
    matches = [row for row in receipt['registration_rows'] if row['file'] and row['caption'] == position['program']
               and '/'.join(inventory.member_path(row['file'])) == position['file']]
    if len(matches) != 1 or receipt['native_hashes'].get(position['file']) != position['native_sha256']:
        raise BridgeError('Saved position does not match one registered native file.')
    row = matches[0]
    project = Path(position['project'])
    target = project.parent / position['file']
    language, _ = inventory.program_language(target.suffix.lower(), row['file_type'], row['program_type'])
    if (language == 'LD') != (position['kind'] == 'network'):
        raise BridgeError('Saved editor position kind disagrees with the registered language.')
    assert_hash(target, position['native_sha256'])
    if position['kind'] == 'body':
        scope = _draft_scope(receipt, project, position['program'], pid)
        return _return_body(scope, position, target)
    result = goto_network(receipt, project=project, program=position['program'], network=position['network'],
                          pid=pid, expect_native_sha256=position['native_sha256'], resolve_live_caption=True,
                          origin_window=position)
    if result['status'] == 'editor_position_verified':
        result['status'] = 'editor_position_restored'
    return result
