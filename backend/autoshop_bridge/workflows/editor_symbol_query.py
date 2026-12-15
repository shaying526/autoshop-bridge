"""Query an active ST selection without opening tabs or writing snapshots."""

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.projects import query
from autoshop_bridge.storage import assert_hash
from autoshop_bridge.windows.project_registration import _draft_scope
from autoshop_bridge.windows.session import assert_editor_snapshot, connect, draft_snapshot
from autoshop_bridge.workflows.editor_navigation import _live_caption
from autoshop_bridge.workflows.editor_positions import _active_tab, _body_view


def _search(project, snapshot, view, relation, limit, offset):
    source = snapshot['source']
    raw = source.encode('utf-8')
    start, end = sorted((view['anchor'], view['caret']))
    symbol = query._selected_operand(source, len(raw[:start].decode()), len(raw[:end].decode()))
    query.validate_query(symbol, relation, limit, offset)
    index, origin = query._captured_origin(query.build_index(project), snapshot, None, None)
    result = query.query_index(index, symbol, relation, limit, offset, cross_language=relation != 'definitions',
                               include_ladder_positions=relation == 'definitions', include_ladder_calls=relation == 'callers')
    definitions = (result if relation == 'definitions' else
                   query.query_index(index, symbol, 'definitions', limit=1, include_ladder_positions=True))
    count = definitions['total_matches']
    resolution = dict(candidate_count=count, compiler_resolved=False,
                      status='ambiguous' if count > 1 else 'single_candidate' if count else 'unresolved')
    identity = snapshot['draft_identity']
    origin.update(pid=snapshot['pid'], document=identity['document'], control=identity['editor'],
                  view=view, mode='selection' if start != end else 'caret')
    result.update(status='editor_symbol_query', source='disk_with_live_body', live_body=origin,
                  declaration_resolution=resolution)
    result['limitations'][0] = 'Only the active ST body is live. Declarations and all other bodies come from disk.'
    for item in result['matches']:
        if item['file'] == origin['file'] and item['section'] == 'source':
            item.update(source='live_body', source_sha256=origin['source_sha256'])
        else:
            item.update(source='disk')
    return result


def editor_symbol_query(*, registration_baseline, project, program, pid, relation='accesses', limit=20, offset=0):
    if type(pid) is not int or pid <= 0:
        raise BridgeError('Specify the positive PID of the registered session.')
    scope = _draft_scope(registration_baseline, project, program, pid)
    with scope.entered(allow_draft=True):
        doc = _active_tab(scope)
        live = _live_caption(scope, program)
        if doc['title'].rstrip().removesuffix('*').rstrip() != live:
            raise BridgeError('Select the requested program tab before querying.')
        adapter, target, _ = connect(scope.hcp, program, pid, live_caption=live)
        if adapter.program_window != doc['hwnd']:
            raise BridgeError('Active document differs from the registered target.')
        before = draft_snapshot(scope, adapter, target)
        view = _body_view(adapter, before['source'].encode('utf-8'))
        if before['program'] != live or live.casefold() != program.casefold():
            raise BridgeError('Observed ST caption differs from its registered program.')
        result = _search(scope.hcp, dict(before, program=program), view, relation, limit, offset)
        result['live_body']['live_caption'] = live
        after = draft_snapshot(scope, adapter, target)
        assert_editor_snapshot(before, after, 'Editor changed during symbol query: {}.', draft=True)
        if (before['pid'] != pid or after['pid'] != pid or view != _body_view(adapter, after['source'].encode('utf-8'))
                or _active_tab(scope) != doc):
            raise BridgeError('Session, selection, viewport or active tab changed during symbol query.')
    assert_hash(target, before['native_sha256'])
    return result
