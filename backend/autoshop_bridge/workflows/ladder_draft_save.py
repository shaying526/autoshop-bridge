"""Approve and verify ladder drafts against known native candidates."""

from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import fb, ladder_network as layout, st
from autoshop_bridge.projects import litest_registration
from autoshop_bridge.projects.inventory import bounded_read
from autoshop_bridge.storage import assert_hash, read_json, sha256
from autoshop_bridge.windows.ladder_controls import LadderControls
from autoshop_bridge.windows.ladder_network import observe_embedded_draft
from autoshop_bridge.windows.session import assert_native_variables
from autoshop_bridge.workflows import ladder_network as network_write
from autoshop_bridge.workflows.ladder_network import (
    _native_edit_graph, _verify_saved_selected_network, capture_active_draft,
)
from autoshop_bridge.workflows.offline import _no_links, _outside
from autoshop_bridge.workflows.offline_fb_creation import _snapshot


_DEVICE_KINDS = {code: name for name, code in layout.OPERAND_KINDS.items()
                 if name not in ('set_coil', 'reset_coil')}
_INSTRUCTION_COILS = {layout.operand_text(kind, ''): kind for kind in ('set_coil', 'reset_coil')}
_GRAPH_PROFILES = network_write.STANDALONE_EDITOR_PROFILES - {layout.NETWORK_REUSE_PROFILE}


def _device(record):
    code, text = record['kind_raw'], record['text']
    if code == layout.COIL_SPECS['set'][0]:
        for prefix, kind in _INSTRUCTION_COILS.items():
            if text.startswith(prefix):
                return kind, text[len(prefix):]
    return _DEVICE_KINDS.get(code), text


def _device_edits(change, anchor, element_id):
    """Translate the visible change into exact operations on the saved record."""
    old_kind, old_operand = _device(change['before'])
    new_kind, new_operand = _device(change['after'])
    where = 'network {}, row {}, column {}'.format(*anchor)
    if old_kind is None or new_kind is None:
        raise BridgeError('Unsupported ladder device change at ' + where + '.')
    address = dict(network=anchor[0], element_id=element_id)
    change_kind = old_kind != new_kind
    if change_kind and (old_kind not in layout.CONTACT_KINDS or new_kind not in layout.CONTACT_KINDS):
        raise BridgeError('Only existing contact kinds can be switched at ' + where + '.')
    # A contact becoming an edge contact must use the new operand when its
    # width is checked. In the reverse direction, check the old edge first.
    operand_first = (change_kind and change['after']['kind_raw'] in layout.EDGE_CONTACT_KINDS
                     and change['before']['kind_raw'] not in layout.EDGE_CONTACT_KINDS)
    edits = []
    if change_kind:
        operand_at_switch = new_operand if operand_first else old_operand
        edits.append((layout.set_contact, dict(address, op='set_contact', operand=operand_at_switch,
                                              expected=old_kind, value=new_kind)))
    if old_operand != new_operand:
        kind = old_kind if operand_first else new_kind
        operand = (layout.set_operand, dict(address, op='set_operand', kind=kind,
                                            expected=old_operand, value=new_operand))
        if operand_first:
            edits.insert(0, operand)
        else:
            edits.append(operand)
    return edits


def _load_buffer(scope, reference):
    if (not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}
            or not isinstance(reference['path'], str)):
        raise BridgeError('Expected an approved ladder buffer receipt path and SHA-256.')
    path = _outside(Path(reference['path']), scope.hcp.parent)
    receipt = network_write._approved(path, reference['sha256'])
    if (set(receipt) != {'schema', 'plan', 'backup', 'buffer'} or receipt['schema'] != 1
            or not isinstance(receipt['plan'], dict) or not isinstance(receipt['backup'], str)
            or not isinstance(receipt['buffer'], dict)):
        raise BridgeError('Invalid ladder buffer receipt for selection save.')
    plan = receipt['plan']
    if (network_write._validate_plan(plan) != scope.hcp or plan['mode'] != 'editor'
            or not isinstance(plan['registration'], dict)
            or plan['registration'].get('receipt_sha256') != scope.receipt['receipt_sha256']
            or not isinstance(plan['editor'], dict)):
        raise BridgeError('The ladder buffer receipt belongs to another project registration or editor session.')
    if plan['profile'] != layout.EMBEDDED_PROFILE and (
            plan['profile'] not in _GRAPH_PROFILES or 'editor_binding' in plan['network']
            or 'execute_registration' in plan['network']):
        raise BridgeError('This operation does not provide a whole-graph buffer receipt for selection save.')
    return receipt


def select_buffers(scope, programs, approvals):
    selected = {}
    for path, digest in approvals:
        reference = dict(path=str(_outside(Path(path), scope.hcp.parent)), sha256=digest)
        name = _load_buffer(scope, reference)['plan']['program']
        if name not in programs or name in selected:
            raise BridgeError('Each buffer receipt must identify a different selected ladder tab.')
        selected[name] = reference
    return selected


def _buffer_original(scope, adapter, target, reference):
    receipt = _load_buffer(scope, reference)
    plan = receipt['plan']
    relative = target.relative_to(scope.hcp.parent).as_posix()
    digest = scope.receipt['native_hashes'][relative]
    if (plan['program'] != adapter.program or plan['target'] != str(target)
            or plan['files'].get(relative) != digest):
        raise BridgeError('Buffer receipt targets a different ladder tab or native baseline.')
    raw = assert_hash(target, digest)
    backup = _outside(Path(receipt['backup']), scope.hcp.parent)
    metadata = backup / 'backup.json'
    _no_links(metadata)
    proof = read_json(metadata)
    if (not isinstance(proof, dict) or proof.get('target_path') != str(target)
            or proof.get('reason') != plan['profile'] or proof.get('sha256') != digest):
        raise BridgeError('The ladder buffer receipt does not have its original write backup.')
    if sha256(network_write._read_target(backup / 'original.native')) != digest:
        raise BridgeError('The buffer backup no longer matches the original native file.')
    return receipt, raw, digest


def _capture_embedded(scope, adapter, target, reference, receipt, raw, digest):
    plan = receipt['plan']
    function_block = target.suffix.lower() == '.fb'
    native = _native_edit_graph(raw, target)
    request = plan['request']
    candidate, source = layout.replace_embedded_st(raw, request, fb=function_block)
    block, _ = layout._anchored_node(native, request)
    root, parent = network_write._execute_parent(scope.hcp, scope.raw, target)
    role = '7' if function_block else '1'
    locations = layout.execute_locations(native)
    if parent.findtext('ProgType') != role or parent.get('id') != plan['network'].get('parent_registration_id'):
        raise BridgeError('The approved EXECUTE belongs to a different ladder parent registration.')
    litest_registration.verify_execute_rows(root, parent.get('id'), locations, program_type=role)
    network = request['network'] if len(locations) > 1 else None
    if network is not None and (block['row_raw'], block['column_raw']) != (
            native['networks'][network - 1]['row_raw'] + 1, 1):
        raise BridgeError('The selected network must have the observed first-rung EXECUTE placement.')
    expected = dict(plan['editor'], dirty=True, source_sha256=source['source_sha256'])
    if expected.get('network') != network or receipt['buffer'] != expected or sha256(candidate) != plan['candidate_sha256']:
        raise BridgeError('The EXECUTE buffer identity or native candidate differs from the approved receipt.')
    live = observe_embedded_draft(scope, target, adapter.program, dirty=True, network=network)
    if live != expected:
        raise BridgeError('The approved EXECUTE source or editor changed after the buffer receipt.')
    identity = scope.draft_identity(adapter, target)
    if (identity['document'], identity['editor']) != (live['document'], live['canvas']):
        raise BridgeError('The EXECUTE control belongs to a different ladder canvas.')
    declarations = adapter.grid() if function_block else None
    assert_hash(target, digest)
    return dict(program=adapter.program, target=str(target), draft_kind='ld', modified=True,
                native_sha256=digest, draft_identity=identity, graph_sha256=None, changes=[],
                declarations=declarations, ladder_buffer=reference,
                embedded=dict(request=request, live=live, row_raw=block['row_raw']))


def _verify_graph_dependencies(scope, target, raw, plan, details):
    profile, request = plan['profile'], plan['request']
    if profile in network_write.CALL_PROFILES:
        row, dependency = network_write._called_program(scope.hcp, scope.raw, request['subprogram'])
        relative = dependency.relative_to(scope.hcp.parent).as_posix()
        digest = plan['files'].get(relative)
        language = 'LiteST' if dependency.suffix.lower() == '.st' else 'LD'
        if (dependency == target or not digest or plan['network'].get('callee') != dict(
                file=relative, sha256=digest, registration_id=row['id'], language=language)
                or sha256(network_write._read_target(dependency)) != digest):
            raise BridgeError('The approved CALL target registration or native baseline changed.')
    if profile in network_write.PROJECT_EDITOR_PROFILES:
        pin_edit = profile == layout.PROJECT_PIN_PROFILE
        pins = {pin['name']: pin['actual'] for pin in details['call']['pins']} if pin_edit else request['pins']
        interface, dependencies = network_write._project_call_dependencies(
            scope.hcp, scope.raw, dict(request, pins=pins), plan['files'], allow_unassigned=pin_edit,
            host=(target, raw) if target.suffix.lower() == '.fb' else None)
        wanted = ([(pin['name'], pin['direction_code']) for pin in details['call']['pins']] if pin_edit
                  else plan['network'].get('interface'))
        if list(map(list, interface)) != list(map(list, wanted or ())) or dependencies != plan['network'].get('dependencies'):
            raise BridgeError('The approved project FB interface or dependency changed.')


def _capture_graph_buffer(scope, adapter, target, reference, receipt, raw, digest):
    plan = receipt['plan']
    profile, request = plan['profile'], plan['request']
    interface = plan['network'].get('interface') if profile == layout.PROJECT_CALL_PROFILE else None
    if profile == layout.PROJECT_CALL_PROFILE and (not isinstance(interface, list) or not all(
            isinstance(pin, list) and len(pin) == 2 and isinstance(pin[0], str) and type(pin[1]) is int
            for pin in interface)):
        raise BridgeError('The approved project CALL receipt has no valid pin interface.')
    candidate, details = network_write._build_edit(profile, raw, target, request, interface)
    if sha256(candidate) != plan['candidate_sha256']:
        raise BridgeError('The native ladder candidate differs from the approved buffer receipt.')
    _verify_graph_dependencies(scope, target, raw, plan, details)
    graph = _native_edit_graph(candidate, target)
    observed, report = _capture_graph(scope, adapter, target, disk_sha256=digest, expected_graph=graph)
    identity = {key: report[key] for key in ('identity', 'document', 'canvas')}
    if (receipt['buffer'] != dict(identity, graph_sha256=observed['graph_sha256'], dirty=True)
            or not observed['modified'] or not observed['changes']
            or any(plan['editor'].get(key) != value for key, value in identity.items())):
        raise BridgeError('The approved whole ladder buffer or editor changed after the receipt.')
    observed.update(ladder_buffer=reference, graph_edit=dict(profile=profile, request=request, interface=interface,
                    retired=len(details.get('removed_connections', ())), candidate_sha256=plan['candidate_sha256']))
    return observed


def capture(scope, adapter, target, *, disk_sha256=None, ladder_buffer=None):
    if ladder_buffer is not None:
        receipt, raw, digest = _buffer_original(scope, adapter, target, ladder_buffer)
        handler = _capture_embedded if receipt['plan']['profile'] == layout.EMBEDDED_PROFILE else _capture_graph_buffer
        return handler(scope, adapter, target, ladder_buffer, receipt, raw, digest)
    observed, report = _capture_graph(scope, adapter, target, disk_sha256=disk_sha256, include_graph=True)
    if any(_requires_graph_inference(change) for change in observed['changes']):
        raw = assert_hash(target, observed['native_sha256'])
        try:
            observed['inferred_graph'] = _infer_graph(scope, target, raw, report['buffer_graph'])
        except BridgeError as exc:
            observed['inference_error'] = str(exc)
    return observed


def _capture_graph(scope, adapter, target, *, disk_sha256, expected_graph=None, include_graph=False):
    report = capture_active_draft(scope, target, adapter.program, disk_sha256=disk_sha256,
                                  expected_graph=expected_graph, include_graph=include_graph)
    if report.get('scope') != 'observed_ladder_graph':
        raise BridgeError('Ladder selection save requires a complete diagram without embedded ST.')
    identity = scope.draft_identity(adapter, target)
    if (identity['document'], identity['editor']) != (report['document'], report['canvas']):
        raise BridgeError('Ladder tab or canvas changed during draft capture.')
    declarations = adapter.grid() if target.suffix.lower() == '.fb' else None
    if scope.draft_identity(adapter, target) != identity or adapter.dirty() != report['dirty']:
        raise BridgeError('Ladder draft identity or unsaved state changed during capture.')
    assert_hash(target, report['native_sha256'])
    return (dict(program=adapter.program, target=str(target), draft_kind='ld', modified=report['dirty'],
                 native_sha256=report['native_sha256'], draft_identity=identity,
                 graph_sha256=report['buffer_graph_sha256'], changes=report['changes'], declarations=declarations),
            report)


def _requires_graph_inference(change):
    kind = change['kind']
    if kind == 'connection':
        return True
    before, after = change['before'], change['after']
    return before is None or after is None or (kind == 'element' and (
        before['kind_raw'] == 15 or after['kind_raw'] == 15
        or before['text'].startswith('CALL ') or after['text'].startswith('CALL ')))


def _network_members(graph):
    members = [[] for _ in graph['networks']]
    for node in graph['elements']:
        if node['kind_raw'] != 11:
            members[node['network_marker_ordinal'] - 1].append(node)
    return [sorted(nodes, key=lambda node: (node['row_raw'], node['column_raw'])) for nodes in members]


def _network_signatures(graph):
    return [(net['title'], [(node['row_raw'] - net['row_raw'], node['column_raw'], node['kind_raw'], node['text'])
                            for node in nodes])
            for net, nodes in zip(graph['networks'], _network_members(graph))]


def _common_prefix(left, right):
    return next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))


def _rung_request(number, nodes):
    if len(nodes) == 2 and nodes[0]['kind_raw'] == 0:
        contact, terminal = nodes
        if terminal['kind_raw'] == 15:
            block = terminal['block']
            return dict(op='insert_project_call', network=number, execute=contact['text'], block=block['name'],
                        instance=block['instance_name'], pins={p['name']: p['actual'] for p in block['pins']})
        if terminal['text'].startswith('CALL '):
            return dict(op='insert_call', network=number, execute=contact['text'], subprogram=terminal['text'][5:])
    contacts = []
    coils = []
    for node in nodes:
        kind, operand = _device(node)
        if kind in layout.CONTACT_KINDS:
            contacts.append(dict(type=kind, operand=operand))
        elif kind in ('ordinary_coil', 'set_coil', 'reset_coil'):
            coils.append((node, kind.removesuffix('_coil'), operand))
        else:
            raise BridgeError('Unsupported rung instruction in manually edited network {}.'.format(number))
    if len(coils) != 1 or not contacts:
        raise BridgeError('A new rung requires supported contacts and one coil at network {}.'.format(number))
    coil, kind, operand = coils[0]
    key = 'parallel_contacts' if coil['prefix_fields_raw'][8] == 1 else 'contacts'
    return layout.coil_intent(dict(op='insert_coil_rung', network=number, coil=operand, coil_type=kind,
                                   **{key: contacts}))


def _manual_existing_requests(native, changes):
    nodes = {(node['network_marker_ordinal'], node['row_raw'], node['column_raw']): node for node in native['elements']}
    for change in changes:
        kind, number = change['kind'], change['network']
        before, after = change['before'], change['after']
        if kind == 'network':
            if before is not None and after is not None and before['title'] != after['title']:
                yield dict(op='set_network_title', network=number, expected_title=before['title'], title=after['title'])
            continue
        anchor = (number, change['row_raw'], change['column_raw'])
        node = nodes.get(anchor)
        if node is None or after is None:
            raise BridgeError('Unexplained element insertion or removal at network {}.'.format(number))
        if node['kind_raw'] == 11:
            continue
        address = dict(network=number, element_id=node['id'])
        if node['kind_raw'] == 15 and after['kind_raw'] == 15:
            old, new = before['block'], after['block']
            for old_pin, new_pin in zip(old['pins'], new['pins']):
                if old_pin['name'] != new_pin['name']:
                    raise BridgeError('Manual FB pin identity changed at network {}.'.format(number))
                if old_pin['actual'] != new_pin['actual']:
                    yield dict(address, op='set_project_call_pin', block=old['name'], instance=old['instance_name'],
                               pin=old_pin['name'], expected=old_pin['actual'], value=new_pin['actual'])
        elif before['text'].startswith('CALL ') and after['text'].startswith('CALL '):
            yield dict(address, op='set_call_target', expected=before['text'][5:], subprogram=after['text'][5:])
        else:
            yield from (request for _, request in _device_edits(change, anchor, node['id']))


def _manual_apply(scope, target, raw, request):
    profile, request = network_write._request(request)
    files = scope.receipt['native_hashes']
    if profile in network_write.CALL_PROFILES:
        if network_write._ld_program(scope.hcp, scope.raw, target.stem, '0') != target:
            raise BridgeError('The manual CALL must belong to the registered MAIN diagram.')
        _, dependency = network_write._called_program(scope.hcp, scope.raw, request['subprogram'])
        if dependency == target:
            raise BridgeError('MAIN cannot call itself.')
        relative = dependency.relative_to(scope.hcp.parent).as_posix()
        if relative not in files:
            raise BridgeError('Manual CALL target is outside the captured registration.')
        data = assert_hash(dependency, files[relative])
        if dependency.suffix.lower() == '.st':
            if not st.is_archive_62(data):
                raise BridgeError('Manual CALL target has an unsupported LiteST archive.')
            st.parse(data, allow_line_count_mismatch=True)
    host = (target, raw) if target.suffix.lower() == '.fb' else None
    interface = None
    if profile == layout.PROJECT_CALL_PROFILE:
        interface, _ = network_write._project_call_dependencies(scope.hcp, scope.raw, request, files, host=host)
    candidate, detail = network_write._build_edit(profile, raw, target, request, interface)
    if profile == layout.PROJECT_PIN_PROFILE:
        pins = detail['call']['pins']
        arguments = {pin['name']: pin['actual'] for pin in pins}
        wanted = [(pin['name'], pin['direction_code']) for pin in pins]
        actual, _ = network_write._project_call_dependencies(scope.hcp, scope.raw, dict(request, pins=arguments),
                                                              files, allow_unassigned=True, host=host)
        if actual != wanted:
            raise BridgeError('Manual pin edit differs from the registered project FB interface.')
    return candidate, dict(profile=profile, request=request,
                           interface=None if interface is None else [list(pin) for pin in interface],
                           retired=len(detail.get('removed_connections', ())))


def _infer_in_place(scope, target, raw, live):
    native = _native_edit_graph(raw, target)
    edits = []
    for number, (saved, observed) in enumerate(zip(_network_members(native), _network_members(live)), 1):
        if not saved and observed:
            request = _rung_request(number, observed)
            raw, edit = _manual_apply(scope, target, raw, request)
            edits.append(edit)
    native = _native_edit_graph(raw, target)
    changes = layout.editor_graph_differences(native, live)
    if any(change['kind'] == 'connection' for change in changes):
        raise BridgeError('The manual draft includes an unrecognized connection change.')
    for request in _manual_existing_requests(native, changes):
        raw, edit = _manual_apply(scope, target, raw, request)
        edits.append(edit)
    layout.verify_standalone_editor_graph(_native_edit_graph(raw, target), live)
    return raw, edits


def _infer_graph(scope, target, raw, live):
    native = _native_edit_graph(raw, target)
    before, after = _network_signatures(native), _network_signatures(live)
    delta = len(after) - len(before)
    if not delta:
        candidate, edits = _infer_in_place(scope, target, raw, live)
        return dict(edits=edits, candidate_sha256=sha256(candidate))

    if delta > 1:
        raise BridgeError('Manual inference can match one new network or one contiguous deleted range.')
    first = min(len(before), len(after)) - _common_prefix(before[::-1], after[::-1])
    last = _common_prefix(before, after)
    candidates = {}
    for i in range(first, last + 1):
        if delta < 0:
            request = dict(op='delete', first=i + 1, last=i - delta, include_logic=True)
        else:
            anchor = min(i + 1, len(before))
            request = dict(op='insert_network', network=anchor, position='before' if i < len(before) else 'after',
                           expected_title=before[anchor - 1][0], title=after[i][0])
        try:
            candidate, edit = _manual_apply(scope, target, raw, request)
            if delta < 0:
                layout.verify_standalone_editor_graph(_native_edit_graph(candidate, target), live)
                edits = [edit]
            else:
                candidate, subsequent = _infer_in_place(scope, target, candidate, live)
                edits = [edit, *subsequent]
        except BridgeError:
            continue
        candidates.setdefault(sha256(candidate), edits)
        if len(candidates) > 1:
            raise BridgeError('The manual change matches multiple different native ladder candidates.')
    if not candidates:
        raise BridgeError('No exact native candidate for the manual network insertion or deletion.')
    digest, edits = next(iter(candidates.items()))
    return dict(edits=edits, candidate_sha256=digest)


def validate(target, raw, expected):
    function_block = target.suffix.lower() == '.fb'
    if function_block:
        assert_native_variables(fb.parse_ladder_declarations(raw), expected['declarations'])
    if 'embedded' in expected:
        candidate, _ = layout.replace_embedded_st(raw, expected['embedded']['request'], fb=function_block)
        return candidate
    if 'graph_edit' in expected:
        edit = expected['graph_edit']
        candidate, details = network_write._build_edit(edit['profile'], raw, target, edit['request'], edit['interface'])
        if (sha256(candidate) != edit['candidate_sha256']
                or len(details.get('removed_connections', ())) != edit['retired']):
            raise BridgeError('The reviewed native ladder candidate changed.')
        return candidate
    if 'inference_error' in expected:
        raise BridgeError('Ladder selection save: ' + expected['inference_error'])
    if 'inferred_graph' in expected:
        inferred = expected['inferred_graph']
        candidate = raw
        for edit in inferred['edits']:
            candidate, detail = network_write._build_edit(edit['profile'], candidate, target,
                                                          edit['request'], edit['interface'])
            if len(detail.get('removed_connections', ())) != edit['retired']:
                raise BridgeError('The inferred ladder deletion changed after approval.')
        if sha256(candidate) != inferred['candidate_sha256']:
            raise BridgeError('The inferred native ladder candidate changed after approval.')
        return candidate
    original = _native_edit_graph(raw, target)
    elements = {(node['network_marker_ordinal'], node['row_raw'], node['column_raw']): node
                for node in original['elements']}
    candidate = raw
    changes = expected['changes']
    for change in changes:
        if change['kind'] == 'network':
            before, after = change['before'], change['after']
            if before is None or after is None or before['title'] == after['title']:
                raise BridgeError('Ladder selection save requires existing network positions.')
            request = dict(op='set_network_title', network=change['network'],
                           expected_title=before['title'], title=after['title'])
            candidate, _ = layout.set_network_title(candidate, request, fb=function_block)
        elif change['kind'] == 'element':
            anchor = (change['network'], change['row_raw'], change['column_raw'])
            node = elements.get(anchor)
            if node is None or change['before'] is None or change['after'] is None:
                raise BridgeError('Ladder selection save requires existing elements at network {}, row {}, column {}.'
                                  .format(*anchor))
            if node['kind_raw'] == 11:
                continue  # The full candidate comparison checks the native network header.
            for edit, request in _device_edits(change, anchor, node['id']):
                candidate, _ = edit(candidate, request, fb=function_block)
    observed = layout.editor_graph_differences(original, _native_edit_graph(candidate, target))
    if observed != changes or bool(changes) != expected['modified']:
        raise BridgeError('Ladder selection save requires exact network titles, contact kinds or device operands.'
                          ' The draft includes unexplained network, element or connection changes.')
    return candidate


def verify(scope, adapter, target, expected, candidate):
    if 'embedded' in expected:
        raw = LadderControls._wait(lambda: _changed_native(target, expected['native_sha256']),
                                   'the embedded source native save')
        digest = sha256(raw)
        network_write.verify_saved_embedded(candidate, raw, function_block=target.suffix.lower() == '.fb')
        embedded = expected['embedded']
        live = observe_embedded_draft(scope, target, adapter.program, dirty=False,
                                      network=embedded['live'].get('network'), reveal_row=embedded['row_raw'] - 1,
                                      digest=digest)
        if live != dict(embedded['live'], dirty=False, editor=live['editor']):
            raise BridgeError('Saved native and live EXECUTE source differ from the approved draft.')
        if expected['declarations'] is not None and expected['declarations'] != adapter.grid():
            raise BridgeError('Saved LD FB declarations differ from the approved table.')
        assert_hash(target, digest)
        return digest
    raw = (LadderControls._wait(lambda: _changed_native(target, expected['native_sha256']), 'ladder native save')
           if {'graph_edit', 'inferred_graph'} & expected.keys() else bounded_read(target))
    digest = sha256(raw)
    function_block = target.suffix.lower() == '.fb'
    edits = expected.get('inferred_graph', {}).get('edits', ())
    retired = expected.get('graph_edit', {}).get('retired', 0) + sum(edit['retired'] for edit in edits)
    deletion = edits[0]['request'] if len(edits) == 1 else {}
    range_delete = deletion.get('op') == 'delete' and deletion['first'] < deletion['last']
    _verify_saved_selected_network(candidate, raw, function_block=function_block, retired=retired,
                                   range_delete=range_delete)
    saved = capture(scope, adapter, target, disk_sha256=digest)
    if (saved['modified'] or saved['changes'] or saved['draft_identity'] != expected['draft_identity']
            or saved['declarations'] != expected['declarations']):
        raise BridgeError('Saved ladder editor or complete native readback differs from the approved draft.')
    return digest


def _changed_native(target, original_digest):
    raw = bounded_read(target)
    return raw if sha256(raw) != original_digest else None


def project_files(scope, locked_targets):
    locks = [path.with_name(path.name + '.autoshop_bridge.lock') for path in (scope.hcp, *locked_targets)]
    return _snapshot(scope.hcp, {scope.hcp.name: scope.raw}, ignored=locks)


def verify_project_files(scope, target, digest, before, after, result):
    expected = {**before, target.relative_to(scope.hcp.parent).as_posix(): digest}
    network_write._verify_editor_saved_files(expected, after, target, result, standalone=True)
