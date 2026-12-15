"""Compare stable, unsaved AutoShop tabs with the same project's saved files."""

import json
from pathlib import Path
import re

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import native
from autoshop_bridge.projects import inventory
from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
from autoshop_bridge.windows.session import WindowsSession, draft_snapshot
from autoshop_bridge.workflows import ladder_network, table_diff
from autoshop_bridge.workflows.editor_save_list import _activate, _active_document, _caption
from autoshop_bridge.workflows.offline import _member, _outside
from autoshop_bridge.workflows.offline_fb_creation import _snapshot
from autoshop_bridge.workflows.project_diff import _digest, _source_delta, _stream_digest
from autoshop_bridge.workflows.source import bounded_int


_TABLE_SUFFIXES = frozenset(('.fb', '.fc', '.fbi', '.gvt', '.stru'))
_DRAFT_SUFFIXES = _TABLE_SUFFIXES | {'.st', '.ld'}


def _disk_changes(receipt, requests):
    result = {}
    registered = {Path(*inventory.member_path(row['file'])).as_posix()
                  for row in receipt['registration_rows'] if row['file']}
    for request in requests:
        name, separator, digest = request.rpartition('=')
        if not separator or re.fullmatch(r'[0-9A-Fa-f]{64}', digest) is None:
            raise BridgeError('Expected --disk-change as exact registered relative path=SHA-256.')
        if name in result or name not in registered or Path(name).suffix.lower() not in _DRAFT_SUFFIXES:
            raise BridgeError(f'Expected a distinct, supported registered disk change: {name!r}.')
        captured = receipt['native_hashes'].get(name)
        if captured is None or captured == digest.lower():
            raise BridgeError(f'Expected a new disk SHA-256 for {name!r}.')
        result[name] = digest.lower()
    return result


def _tabs(receipt, state, disk_changes=None):
    dirty = {_caption(row['document']) for row in state['dirty']}
    requested = set(dirty)
    for row in receipt['registration_rows']:
        if not row['file'] or not disk_changes:
            continue
        name = '/'.join(inventory.member_path(row['file']))
        if name in disk_changes:
            windows = {_caption(item['title']) for item in state['documents']
                       if _caption(item['title']) in (row['caption'], Path(name).stem)}
            if len(windows) != 1:
                raise BridgeError(f'Expected an already-open tab for changed disk file {name!r}.')
            requested.update(windows)
    result, paths = [], set()
    for caption in sorted(requested):
        windows = [item['hwnd'] for item in state['documents'] if _caption(item['title']) == caption]
        records = [row for row in receipt['registration_rows'] if row['file']
                   and caption in (row['caption'], Path(row['file']).stem)]
        if len(windows) != 1 or len(records) != 1:
            raise BridgeError(f'Cannot match the tab {caption!r} to one open document and registration.')
        row = records[0]
        name = '/'.join(inventory.member_path(row['file']))
        if name not in receipt['native_hashes'] or name in paths:
            raise BridgeError(f'The dirty tab {caption!r} is missing or ambiguous in the closed native baseline.')
        paths.add(name)
        suffix = Path(name).suffix.lower()
        language, _ = inventory.program_language(suffix, row['file_type'], row['program_type'])
        kind = 'ld_fb' if suffix == '.fb' and language == 'LD' else suffix[1:]
        result.append(dict(caption=caption, file=name, kind=kind, document=windows[0], dirty=caption in dirty))
    return result


def _state_signature(state):
    return (
        sorted((item['hwnd'], item['title']) for item in state['documents']),
        sorted((item['document'], item['reason'], item.get('hwnd', 0)) for item in state['dirty']),
    )


def _active(scope, state):
    return _active_document(scope, state['documents']) if state['documents'] else None


def _guard(scope, signature, active):
    state = scope._session()
    if _state_signature(state) != signature or _active(scope, state) != active:
        raise BridgeError('The open tabs, active tab or unsaved state changed during project draft comparison.')
    return state


def _read_body(scope, target, tab, digest):
    adapter = WindowsSession(scope.hcp.parent, tab['caption'], scope.receipt['closed_identity']['pid'])
    adapter.ensure_open(False)
    value = draft_snapshot(scope, adapter, target, disk_sha256=digest)
    if value['draft_identity']['document'] != tab['document'] or value['modified'] != tab['dirty']:
        raise BridgeError('The observed body differs from the expected editor document.')
    obj = native.parse(storage.assert_hash(target, value['native_sha256']), 'st')
    return dict(editor_source_sha256=value['source_sha256'],
                source=_source_delta(obj.source, value['source'].encode('utf-8')))


def _capture(scope, tab):
    name, caption, kind = tab['file'], tab['caption'], tab['kind']
    target = _member(scope.hcp.parent, name)
    captured = scope.receipt['native_hashes'][name]
    digest = scope.observed_draft_disks.get(name, captured)
    result = dict(tab, native_sha256=digest, closed_native_sha256=captured,
                  disk_changed_since_capture=digest != captured, coverage='observed')
    if kind == 'st':
        result.update(_read_body(scope, target, tab, digest))
    elif Path(name).suffix.lower() in _TABLE_SUFFIXES:
        table = table_diff.capture_active(scope, name, caption, kind, include_source=True, disk_sha256=digest)
        if table['document'] != tab['document'] or table['dirty'] != tab['dirty']:
            raise BridgeError('The observed declarations differ from the expected editor document.')
        result.update(declarations=table)
    if kind in ('ld', 'ld_fb'):
        graph = ladder_network.capture_active_draft(scope, target, caption, allow_unsupported=True, disk_sha256=digest)
        if graph.get('coverage') == 'unsupported':
            result['coverage'] = 'partial' if kind == 'ld_fb' else 'unsupported'
        else:
            if graph['document'] != tab['document'] or graph['dirty'] != tab['dirty']:
                raise BridgeError('The observed ladder buffer differs from the expected editor document.')
            if graph.get('coverage') == 'partial':
                result['coverage'] = 'partial'
        result['ladder'] = graph
    elif kind not in ('st', 'fb', 'fc', 'fbi', 'gvt', 'stru'):
        result.update(coverage='unsupported', reason='No draft reader for this registered file type.')
    return result


def _observe(scope, tabs, signature, initial):
    active = initial
    captures = []
    try:
        for _ in range(2):
            page = []
            for tab in tabs:
                state = _guard(scope, signature, active)
                _activate(scope, tab['document'], state['documents'])
                active = tab['document']
                _guard(scope, signature, active)
                page.append(_capture(scope, tab))
                _guard(scope, signature, active)
            captures.append(page)
    finally:
        state = _guard(scope, signature, active)
        if initial is not None:
            _activate(scope, initial, state['documents'])
        _guard(scope, signature, initial)
    first, second = captures
    if first != second:
        raise BridgeError('A draft changed between the two complete project readbacks.')
    return second


def _summary(tab):
    result = {key: tab[key] for key in ('caption', 'file', 'kind', 'document', 'coverage', 'native_sha256',
                                      'closed_native_sha256', 'disk_changed_since_capture', 'dirty')}
    declarations = tab.get('declarations', {})
    source = tab.get('source') or declarations.get('source') or {}
    ladder = tab.get('ladder', {})
    embedded = ladder.get('embedded_st', {})
    result.update(source_hunk_count=len(source.get('hunks', [])),
                  declaration_change_count=declarations.get('change_count', 0),
                  uncompared_row_count=declarations.get('uncompared_row_count', 0),
                  ladder_change_count=0 if embedded else ladder.get('change_count', 0),
                  embedded_source_candidate_count=ladder.get('change_count', 0) if embedded else 0,
                  materialized_editor_count=embedded.get('materialized_count', 0))
    if 'reason' in tab or 'reason' in ladder:
        result['reason'] = tab.get('reason', ladder.get('reason'))
    return result


def _review_baseline(raw, hcp_name, receipt):
    def unique(pairs):
        names = {name.casefold() for name, _ in pairs}
        if len(names) != len(pairs):
            raise BridgeError('Duplicate native path in review baseline.')
        return dict(pairs)

    try:
        files = json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, ValueError) as exc:
        raise BridgeError('Invalid review baseline JSON.') from exc
    if not isinstance(files, dict):
        raise BridgeError('Expected a closed relative-path SHA256 map.')
    for name, digest in files.items():
        if ('/'.join(inventory.member_path(name)) != name or not isinstance(digest, str)
                or not re.fullmatch('[0-9a-fA-F]{64}', digest)):
            raise BridgeError('Expected exact relative paths with / separators and SHA256 values.')
        files[name] = digest.lower()
    if files.get(hcp_name) != receipt['registration_sha256']:
        raise BridgeError('Review baseline must include the closed registration HCP hash.')
    return files


def _review(receipt, state, reports, baseline, current, *, registered_only=False):
    """Join all observed windows to disk evidence without opening clean documents."""
    observed = {row['document']: row for row in reports}
    if registered_only:
        current = {name: current[name] for name in baseline if name in current}
    registered = {}
    for row in receipt['registration_rows']:
        if row['file']:
            name = '/'.join(inventory.member_path(row['file']))
            for caption in {row['caption'], Path(name).stem}:
                registered.setdefault(caption, []).append(name)
    changes = {name: dict(file=name, before_sha256=baseline.get(name), after_sha256=current.get(name),
                          change='added' if name not in baseline else 'removed' if name not in current else 'modified',
                          open_documents=[])
               for name in sorted(baseline.keys() | current.keys()) if baseline.get(name) != current.get(name)}
    documents = []
    for doc in state['documents']:
        handle = doc['hwnd']
        caption = _caption(doc['title'])
        tab = observed.get(handle)
        matches = registered.get(caption, [])
        name = tab['file'] if tab else matches[0] if len(matches) == 1 else None
        item = dict(document=handle, caption=caption, file=name,
                    coverage='not_inspected', dirty=False, disk_change=None)
        if tab:
            if current.get(name) != tab['native_sha256']:
                raise BridgeError('Tab native hash differs from project review snapshot: ' + name)
            item.update(_summary(tab))
            item['observation_sha256'] = _digest(tab)
        elif name is None:
            item.update(coverage='ambiguous_registration' if matches else 'unmatched_document',
                        candidates=matches)
        else:
            item['native_sha256'] = current.get(name)
        if name in changes:
            changes[name]['open_documents'].append(handle)
            item['disk_change'] = changes[name]['change']
        item['dirty_and_disk_changed'] = item['dirty'] and name in changes
        documents.append(item)
    return dict(registration_receipt_sha256=receipt['receipt_sha256'], baseline_sha256=_digest(baseline),
                disk_scope='registration_native_hashes' if registered_only else 'caller_full_project_map',
                baseline_file_count=len(baseline), current_file_count=len(current),
                current_sha256=_digest(current), hcp_source='closed_registration',
                document_count=len(documents), disk_change_count=len(changes),
                dirty_and_disk_changed_count=sum(row['dirty_and_disk_changed'] for row in documents),
                unmatched_document_count=sum(row['file'] is None for row in documents),
                documents=documents, disk_changes=list(changes.values()), save_authorized=False)


def compare(project, pid, registration, offset=0, limit=20, output=None, disk_changes=(), review_baseline=None,
            review=False):
    bounded_int(offset, 0, 100000, 'offset')
    bounded_int(limit, 1, 100, 'limit')
    hcp = inventory.select_project(project)
    scope = ProjectRegistrationScope(_outside(registration, hcp.parent), hcp, pid)
    changes = _disk_changes(scope.receipt, disk_changes)
    include_review = review or review_baseline is not None
    if review_baseline is not None:
        path = storage.regular_file(_outside(review_baseline, hcp.parent))
        raw = path.read_bytes()
        baseline = _review_baseline(raw, hcp.name, scope.receipt)
    if output is not None:
        output = _outside(output, hcp.parent)
        if output.exists() or not output.parent.is_dir():
            raise BridgeError('Expected a new project draft report outside the project.')
    before = scope.driver.snapshot()
    tabs = _tabs(scope.receipt, before, changes)
    bindings = {tab['file']: tab['caption'] for tab in tabs}
    signature = _state_signature(before)
    initial = _active(scope, before)
    with scope.entered(allow_draft=bool(tabs), batch_drafts=bindings, observed_draft_disks=changes):
        _guard(scope, signature, initial)
        locked = {hcp.name: scope.raw}
        hashes = _snapshot(hcp, locked, digest_file=_stream_digest)
        reports = _observe(scope, tabs, signature, initial)
        if _snapshot(hcp, locked, digest_file=_stream_digest) != hashes:
            raise BridgeError('Project files changed during draft comparison.')
        _guard(scope, signature, initial)
    end = offset + limit
    result = dict(status='project_editor_diff_observed', schema=1, project=str(hcp), read_only=True,
                  capture='two_matching_passes', atomic_snapshot=False, identity=scope.receipt['closed_identity'],
                  restored_active_document=initial, draft_count=sum(tab['dirty'] for tab in tabs), tab_count=len(tabs),
                  observed_disk_change_count=len(changes),
                  incomplete_count=sum(item['coverage'] != 'observed' for item in reports),
                  draft_sha256=_digest(reports), native_file_count=len(hashes), native_sha256=_digest(hashes))
    if review_baseline is not None:
        storage.assert_hash(path, storage.sha256(raw))
    if include_review:
        registered_only = review_baseline is None
        if registered_only:
            baseline = scope.receipt['native_hashes']
        details = _review(scope.receipt, before, reports, baseline, hashes, registered_only=registered_only)
        result.update(review=details, review_sha256=_digest(details))
    if output is not None:
        storage.write_json_new(output, dict(result, tabs=reports))
        result['output'] = str(output)
    if include_review:
        result['review'] = dict(details, documents=details['documents'][offset:end],
                                disk_changes=details['disk_changes'][offset:end],
                                next_review_offset=end if end < max(details['document_count'],
                                                                    details['disk_change_count']) else None)
    return dict(result, offset=offset, limit=limit, tabs=[_summary(tab) for tab in reports[offset:end]],
                next_offset=end if end < len(tabs) else None)
