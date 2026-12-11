"""Explicit AutoShop compile dispatch and separate native/visual evidence."""

import re
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import compile_allocations
from autoshop_bridge.formats.compile_locations import declaration_abort, needs_full_declaration_pane, source_locations
from autoshop_bridge.formats.compile_panel import read_summary
from autoshop_bridge.projects import inventory, registration_baseline, registration_evidence
from autoshop_bridge.windows.editor import WindowMessageError
from autoshop_bridge.workflows.offline import _no_links, _outside
from tools.diagnostics.inspect_autoshop_compile import CompileListChanged, CompileViewportError

DIAGNOSTIC = re.compile(r"([0-9]{1,9}),([0-9]{1,9}),(错误|警告|error|warning)[:：](.+)", re.I)


class CompilePaneChanged(BridgeError):
    """AutoShop updated the compile output while a readback was in flight."""


class CompileArtifactsChanged(BridgeError):
    """AutoShop is still replacing compiler artifacts."""


def read_artifacts(project, *, compiling=False):
    """Keep raw ST diagnostics and bounded fingerprints of known outputs."""
    result = {}
    temp = project / 'STTemp'
    _no_links(temp)
    paths = sorted(temp.glob('*.rst')) if temp.is_dir() else []
    if len(paths) > 4096 or len({p.name.casefold() for p in paths}) != len(paths):
        raise BridgeError('Compile ST result files exceed the bound or have ambiguous names.')
    paths.extend(p for p in (project / 'Output.prg', project / 'userprog.prg',
                             project / compile_allocations.ADDRESS_LIST,
                             project / compile_allocations.VARIABLE_INFO) if p.exists())
    diagnostic_bytes = 0
    for path in paths:
        name = path.relative_to(project).as_posix()
        is_diagnostic = path.suffix.lower() == '.rst'
        info = None
        try:
            _no_links(path)
            info = storage.regular_file(path).stat()
            if is_diagnostic:
                diagnostic_bytes += info.st_size
                if info.st_size > 256 * 1024 or diagnostic_bytes > 4 * 1024 * 1024:
                    raise BridgeError('Compile ST diagnostic text exceeds the capture size limit.')
            data = inventory.bounded_read(path)
            if path.stat().st_mtime_ns != info.st_mtime_ns or len(data) != info.st_size:
                raise CompileArtifactsChanged('Compile output changed during read: ' + path.name)
        except (FileNotFoundError, PermissionError) as exc:
            if not is_diagnostic:
                result[name] = dict(sha256=None, modified_ns=info.st_mtime_ns if info else None,
                                    data=None, read_error=str(exc))
                continue
            if not compiling:
                raise
            raise CompileArtifactsChanged('Compile output is temporarily unavailable: ' + str(exc)) from exc
        result[name] = dict(
            sha256=storage.sha256(data), modified_ns=info.st_mtime_ns,
            data=data if is_diagnostic or name == compile_allocations.ADDRESS_LIST else None)
        generation = compile_allocations.generation_id(name, data)
        if generation is not None:
            result[name]['variable_generation_id'] = generation
    return result


def artifact_changes(before, after, rows, *, confirmed_run=None):
    """Use rewritten identical reports only when the pane confirms a new run."""
    changes, diagnostics = [], []
    for name, item in after.items():
        old = before.get(name)
        if old == item:
            continue
        if item.get('read_error'):
            freshness = 'unavailable'
        elif old is None:
            freshness = 'new_file'
        elif old.get('read_error'):
            freshness = 'previous_contents_unavailable'
        else:
            freshness = 'changed_contents' if item['sha256'] != old['sha256'] else 'timestamp_only'
        entry = dict(file=name, sha256=item['sha256'], before_sha256=old['sha256'] if old else None,
                     modified_ns=item['modified_ns'], freshness=freshness)
        changes.append(entry)
        if item.get('read_error'):
            entry['read_error'] = item['read_error']
        if item['data'] is None or name == compile_allocations.ADDRESS_LIST:
            continue
        if freshness == 'timestamp_only':
            if (confirmed_run is None or not
                    confirmed_run[0] <= item['modified_ns'] < confirmed_run[1]):
                continue
            entry['freshness_evidence'] = 'rewritten_during_pane_confirmed_compile'
        try:
            text = item['data'].decode('utf-8-sig')
        except UnicodeDecodeError:
            entry['format'] = 'unknown_encoding'
            continue
        entry['raw_text'] = text
        if text == 'Success!\r\n':
            entry['format'] = 'st_unit_success'
            continue
        entry['format'] = 'st_unit_diagnostics'
        unit = Path(name).stem
        candidates = [r['file'] for r in rows if r['file'] and
                      Path(r['file']).suffix.lower() in ('.st', '.fc', '.fb') and
                      Path(r['file']).stem.casefold() == unit.casefold()]
        for line in text.splitlines():
            match = DIAGNOSTIC.fullmatch(line)
            if match is None:
                entry['format'] = 'partly_unrecognized'
                continue
            generated_line, generated_column, severity, message = match.groups()
            diagnostics.append(dict(unit=unit, location_scope='generated_st',
                generated_line_raw=int(generated_line), generated_column_raw=int(generated_column),
                registered_object=candidates[0] if len(candidates) == 1 else None,
                registered_object_candidates=candidates, file=name, raw=line,
                severity='error' if severity.casefold() in ('错误', 'error') else 'warning', message=message))
    return changes, diagnostics


def _diagnostic_sources(project, receipt, diagnostics, artifacts, confirmed_run):
    from autoshop_bridge.formats.native import parse
    from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes

    # For source positions, require a native error record written during the
    # confirmed run even when its contents differ from the previous record.
    fresh = {item['file'] for item in artifacts if item.get('raw_text')
             and confirmed_run[0] <= item['modified_ns'] < confirmed_run[1]}
    errors = [(index, row) for index, row in enumerate(diagnostics)
              if row['severity'] == 'error' and row['file'] in fresh and row['message']]
    if not errors:
        return []
    hashes = receipt['native_hashes']
    embedded_units = {row['unit'] for _, row in errors if re.fullmatch(r'_STB[0-9]+', row['unit'])}
    fb_diagnostics = {}
    for index, row in errors:
        if row['registered_object'] is None and re.fullmatch(r'_CALL_FB_[0-9]{8}', row['unit']):
            fb_diagnostics.setdefault(row['raw'], []).append((index, row))
    embedded = {}
    if embedded_units:
        for entry in receipt['registration_rows']:
            relative = entry['file']
            if relative not in hashes or Path(relative).suffix.lower() not in ('.ld', '.fb'):
                continue
            path = project / relative
            _no_links(path)
            raw = storage.assert_hash(path, hashes[relative])
            try:
                diagram = (inspect_program_bytes(raw, read_only_archive_62=True) if path.suffix.lower() == '.ld'
                           else inspect_bytes(raw, allow_archive_62=True))
            except BridgeError:
                continue
            for element in diagram['elements']:
                body = element.get('embedded_st')
                if body is None or body['reference'] not in embedded_units or not element['network_marker_ordinal']:
                    continue
                location = dict(kind='embedded_st', program=path.stem, native_file=relative,
                                native_sha256=hashes[relative], source_sha256=body['source_sha256'],
                                source_line_count=body['source_line_count'], embedded_unit=body['reference'],
                                network=element['network_marker_ordinal'], element_id=element['id'],
                                grid_row_raw=element['row_raw'], grid_column_raw=element['column_raw'])
                prefix = (f"错误  {path.name} ,【行{element['row_raw']}，列{element['column_raw']}】: "
                          f"{body['reference']}, 【行号:")
                embedded.setdefault(body['reference'], []).append((prefix, location))
    candidates = []
    bodies = {}

    def program_body(relative):
        if relative not in bodies:
            path = project / relative
            _no_links(path)
            raw = storage.assert_hash(path, hashes[relative])
            try:
                body = parse(raw, path.suffix.lower()[1:]).source
            except BridgeError:
                bodies[relative] = None
            else:
                bodies[relative] = dict(kind='program_body', program=path.stem, native_file=relative,
                                        native_sha256=hashes[relative], source_sha256=storage.sha256(body),
                                        source_line_count=body.count(b'\n') + 1)
        return bodies[relative]

    for index, row in errors:
        relative = row['registered_object']
        if relative in hashes:
            location = program_body(relative)
            if location is not None:
                candidates.append((index, f"错误  {location['program']}, 【行号:", row['message'], location))
        for prefix, location in embedded.get(row['unit'], ()):
            candidates.append((index, prefix, row['message'], location))
    # An FC body can be included in the caller's generated ST unit. The
    # pane names the FC itself, even though the .rst is named for its caller.
    inline_errors = [(index, row) for index, row in errors if row['registered_object'] in hashes]
    if inline_errors:
        for entry in receipt['registration_rows']:
            relative = entry['file']
            if relative not in hashes or Path(relative).suffix.lower() != '.fc':
                continue
            location = program_body(relative)
            if location is None:
                continue
            prefix = f"错误  {location['program']}, 【行号:"
            candidates.extend((index, prefix, row['message'], location) for index, row in inline_errors
                              if row['registered_object'] != relative)
    if fb_diagnostics:
        for entry in receipt['registration_rows']:
            relative = entry['file']
            if relative not in hashes or Path(relative).suffix.lower() != '.fb':
                continue
            location = program_body(relative)
            if location is None:
                continue
            prefix = f"错误  {location['program']}, 【行号:"
            for group in fb_diagnostics.values():
                if len({row['unit'] for _, row in group}) == len(group):
                    indices = tuple(index for index, _ in group)
                    candidates.append((indices, prefix, group[0][1]['message'], location))
    return candidates


def capture_tail(panel, path, *, tail_rows=8):
    signature = panel.signature()
    count, visible = panel.geometry()
    if not 0 <= count <= 4096 or not 1 <= visible <= 4096:
        raise BridgeError('Compile output row count or viewport is outside the capture bound.')
    original = panel.position()
    if panel.signature() != signature:
        raise CompilePaneChanged('The compile pane changed before evidence capture.')
    last = max(0, count - visible)
    start = max(0, count - max(visible, tail_rows))
    positions = sorted({*range(start, last, visible), last})
    pages = []
    scrolled = False
    changed = False
    try:
        for position in positions:
            if panel.signature() != signature:
                raise CompilePaneChanged('The compile pane changed during evidence capture.')
            if count and panel.position() != position:
                scrolled = True
                panel.scroll(position)
            actual = panel.position()
            if panel.signature() != signature:
                raise CompilePaneChanged('The compile pane changed during evidence capture.')
            if actual != position:
                raise CompileViewportError('The compile pane did not expose the requested final rows.')
            page = path.with_name('{}-{:03d}.png'.format(path.stem, position))
            panel.capture(page)
            if panel.signature() != signature or panel.position() != actual:
                raise CompilePaneChanged('The compile pane changed during evidence capture.')
            pages.append(dict(path=str(page), sha256=storage.sha256(page.read_bytes()), start=actual,
                              visible_rows=min(visible, count - actual)))
    except (CompilePaneChanged, CompileListChanged):
        changed = True
        raise
    finally:
        # A compiler refresh can replace the list or invalidate its old top
        # index. Never restore a position from an earlier list generation.
        if not changed and scrolled and panel.signature() == signature:
            panel.restore(original)
    if panel.signature() != signature:
        raise CompilePaneChanged('The compile pane changed after evidence capture.')
    return dict(pages=pages, row_count=count,
                sha256=storage.sha256(''.join(page['sha256'] for page in pages).encode('ascii')))


def map_diagnostic_locations(result, project, receipt, panel, output, capture, after, confirmed_run):
    """Optional additional locations never change the independently verified outcome."""
    from autoshop_bridge.windows.compile_font import CompileFont
    from tools.diagnostics.inspect_autoshop_ladder import inspect_program_bytes

    diagnostics = result['diagnostics']
    candidates = _diagnostic_sources(project, receipt, diagnostics, result['artifacts'], confirmed_run)
    expected = result['whole_project_error_count']
    hashes = receipt['native_hashes']
    ladder_files = tuple(row['file'] for row in receipt['registration_rows']
                         if row['file'] in hashes and Path(row['file']).suffix.lower() == '.ld')
    diagrams = {}

    def ladder_element(relative, row, column):
        path = project / relative
        if relative not in diagrams:
            _no_links(path)
            raw = storage.assert_hash(path, hashes[relative])
            try:
                diagrams[relative] = inspect_program_bytes(raw, read_only_archive_62=True)['elements']
            except BridgeError:
                diagrams[relative] = []
        hits = [item for item in diagrams[relative] if (item['row_raw'], item['column_raw']) == (row, column)]
        if len(hits) != 1:
            return None
        node = hits[0]
        if node['kind_raw'] not in (0, 1, 6) or not node['network_marker_ordinal'] or not node['text']:
            return None
        return dict(kind='ladder_element', program=path.stem, native_file=relative,
                    native_sha256=hashes[relative], network=node['network_marker_ordinal'],
                    element_id=node['id'], operand=node['text'], grid_row_raw=row, grid_column_raw=column)

    def match(evidence, font):
        return source_locations(evidence, candidates, font, expected_errors=expected,
                                ladder_files=ladder_files, ladder_element=ladder_element)

    with CompileFont() as font:
        mapped = match(capture, font)
        if len(mapped) < expected:
            # Some diagram and project diagnostics precede the per-unit
            # status rows and do not have a corresponding .rst file.
            extra_rows = min(128, capture['row_count'])
            oldest = min(page['start'] for page in capture['pages'])
            if max(0, capture['row_count'] - extra_rows) < oldest:
                extended = capture_tail(panel, output / 'diagnostic-locations.png', tail_rows=extra_rows)
                check = capture_tail(panel, output / 'diagnostic-footer-proof.png')
                if (read_summary(extended) != read_summary(capture) or check['sha256'] != capture['sha256']
                        or read_artifacts(project, compiling=True) != after):
                    raise CompilePaneChanged('The pane or the native diagnostics changed during source location capture.')
                result['diagnostic_location_pane'] = extended
                mapped = match(extended, font)
    for relative, digest in {(item['native_file'], item['native_sha256']) for item in mapped.values()}:
        storage.assert_hash(project / relative, digest)
    locations = []
    for selector, location in mapped.items():
        if location['kind'] == 'ladder_element':
            locations.append(dict(location, native_diagnostic_indices=[],
                                  evidence='matching_live_compile_pane_and_native_ladder_element'))
        elif isinstance(selector, tuple):
            locations.append(dict(location, native_diagnostic_indices=list(selector),
                                  evidence='matching_live_compile_pane_and_generated_fb_diagnostic_group'))
        else:
            item = dict(location, evidence='matching_live_compile_pane_and_native_error')
            diagnostics[selector]['source_location'] = item
            locations.append(dict(item, native_diagnostic_indices=[selector]))
    result['diagnostic_source_locations'] = sorted(locations, key=lambda item: item['pane_row_index'])
    result['verified_source_location_count'] = len(mapped)


def complete_declaration_pane(panel, output, label, tail):
    if not needs_full_declaration_pane(tail):
        return tail
    capture = capture_tail(panel, output/f'{label}-pane.png', tail_rows=tail['row_count'])
    check = capture_tail(panel, output/f'{label}-tail-proof.png')
    if capture['row_count'] != tail['row_count'] or check['sha256'] != tail['sha256']:
        raise CompilePaneChanged('The declaration pane changed during full capture.')
    return capture


def confirmed_summary(capture, previous, dispatched_at, observed_at, *, artifacts_before=None, artifacts_after=None):
    summary = read_summary(capture)
    if summary is None:
        return None
    start = datetime.fromisoformat(dispatched_at)
    observed = datetime.fromisoformat(observed_at)
    completed = datetime.fromisoformat(summary['completed_at_local']).astimezone()
    program_completed = datetime.fromisoformat(
        summary.get('program_completed_at_local', summary['completed_at_local'])).astimezone()
    if observed < start or not start.replace(microsecond=0) <= program_completed <= completed <= observed:
        return None
    before = read_summary(previous)
    if before is not None and before['completed_at_local'] >= summary['completed_at_local']:
        return None
    if program_completed <= start:
        # The footer reports whole seconds. A blank pane or an older
        # decoded footer gives us a baseline, and a fresh compiler artifact
        # in the same second independently shows work after the dispatch.
        if before is None and previous.get('row_count') != 0:
            return None
        earliest = int(start.timestamp() * 1_000_000_000)
        latest = min(int((completed + timedelta(seconds=1)).timestamp() * 1_000_000_000) - 1,
                     int(observed.timestamp() * 1_000_000_000))
        old = artifacts_before or {}
        fresh = [name for name, item in (artifacts_after or {}).items()
                 if not item.get('read_error') and item['sha256'] is not None
                 and item != old.get(name) and earliest <= item['modified_ns'] <= latest]
        if not fresh:
            return None
        summary['same_second_artifacts'] = sorted(fresh)
    return dict(summary, completed_at=completed.isoformat())


def confirm_compile_result(result, summary, unresolved_deltas):
    if summary is None:
        return
    errors = summary['whole_project_error_count']
    result.update(pane_summary=summary, completed_at=summary['completed_at'],
                  whole_project_error_count=errors)
    if unresolved_deltas:
        result.update(status='compile_result_uncertain', unverified_compile_file_deltas=unresolved_deltas,
                      error='The compiled project baseline changed during readback.')
    elif errors == 0 and any(row['severity'] == 'error' for row in result['diagnostics']):
        result.update(status='compile_result_uncertain', error='Compile pane and native diagnostics disagree.')
    else:
        result.update(status='compile_succeeded' if errors == 0 else 'compile_failed',
                      compile_outcome='passed' if errors == 0 else 'failed',
                      outcome_evidence='fresh_stable_autoshop_compile_footer')


def verified_ladder_order_changes(project, rows, deltas, backups, *, allow_compiler_connections=False):
    """Resolve byte changes using the actual backup and readback digests for this compile."""
    from autoshop_bridge.formats.ladder_network import compile_connection_changes, same_archive_records

    diagrams = {}
    for row in rows:
        if not row['file']:
            continue
        relative = '/'.join(inventory.member_path(row['file']))
        suffix = Path(relative).suffix.lower()
        if ((suffix == '.ld' and row['file_type'] == '1' and row['program_type'] in ('0', '1', '2'))
                or (suffix == '.fb' and row['file_type'] == '45' and row['program_type'] == '7')):
            diagrams[relative] = row['program_type']
    verified = {}
    for relative, hashes in deltas.items():
        if relative not in diagrams or relative not in backups or not all(hashes.values()):
            continue
        before, after = _source_pair(project, relative, hashes, backups[relative])
        try:
            equivalent = same_archive_records(before, after, function_block=diagrams[relative] == '7')
            connection_changes = (compile_connection_changes(
                before, after, function_block=diagrams[relative] == '7', allow_active_row_rebuild=True,
                allow_fb_archive_upgrade=True)
                if not equivalent and allow_compiler_connections and diagrams[relative] in ('0', '1', '7') else None)
        except BridgeError:
            continue
        if equivalent:
            verified[relative] = dict(hashes, backup=str(backups[relative]),
                                      evidence='same_ladder_archive_records_except_element_and_mapping_order')
        elif connection_changes:
            evidence = ('same_ladder_archive_except_compiler_ld_fb_archive_upgrade_and_connection_numbering'
                        if connection_changes.get('inner_archive_upgrade') else
                        'same_ladder_archive_except_compiler_connection_numbering_and_active_rows')
            verified[relative] = dict(hashes, backup=str(backups[relative]), **connection_changes,
                                      evidence=evidence)
    return verified


def _source_pair(project, relative, hashes, backup):
    values = []
    for path, digest in ((Path(backup) / 'original.native', hashes['before']),
                         (project / relative, hashes['after'])):
        _no_links(path)
        if storage.regular_file(path).stat().st_nlink != 1:
            raise BridgeError('Unsafe file identity in compile source comparison: ' + relative)
        raw = inventory.bounded_read(path)
        if storage.sha256(raw) != digest:
            raise BridgeError('File changed during compile source comparison: ' + relative)
        values.append(raw)
    return values


def _fresh_artifact(name, before, after, confirmed_run):
    artifact = after.get(name)
    if (artifact is None or artifact.get('read_error') or artifact == before.get(name)
            or not confirmed_run[0] <= artifact['modified_ns'] < confirmed_run[1]):
        return None
    return artifact


def _easy522_allocator(hcp_raw):
    root = inventory.registration(hcp_raw)
    return (root.findtext('ProjVersion'), root.findtext('GCMModal'), root.findtext('VarAllocVersion')) == (
        'AutoShop V4.12.0.3', 'H6UA16', '1')


def _unchanged_structure_definitions(project, rows, deltas, source_hashes):
    definitions = {}
    ambiguous = set()
    for row in rows:
        if row['file_type'] != '31' or row['program_type'] != '3' or not row['file']:
            continue
        relative = '/'.join(inventory.member_path(row['file']))
        name = row.get('caption')
        if not name or Path(relative).suffix.casefold() != '.stru' or Path(relative).stem != name:
            continue
        key = name.casefold()
        if key in definitions:
            ambiguous.add(key)
        definitions[key] = (name, relative)
    verified = {}
    for key, (name, relative) in definitions.items():
        if key in ambiguous or relative in deltas or relative not in source_hashes:
            continue
        path = project / relative
        _no_links(path)
        raw = inventory.bounded_read(path)
        if storage.sha256(raw) != source_hashes[relative]:
            raise BridgeError('Structure definition changed during compile source comparison: ' + relative)
        verified[name] = raw
    return verified


def verified_allocations(project, rows, deltas, backups, before, after, confirmed_run, *, kind, source_hashes=None):
    artifact = _fresh_artifact(compile_allocations.ADDRESS_LIST, before, after, confirmed_run)
    if artifact is None or artifact.get('data') is None:
        return {}
    file_type, compare = {'gvt': ('30', compile_allocations.compare_gvt),
                          'fbi': ('47', compile_allocations.compare_fbi)}[kind]
    registered = set()
    for row in rows:
        if row['file'] and row['file_type'] == file_type and row['program_type'] == '3':
            relative = '/'.join(inventory.member_path(row['file']))
            if Path(relative).suffix.casefold() == '.' + kind:
                registered.add(relative)
    candidates = deltas.keys() & registered & backups.keys()
    if not candidates:
        return {}
    allocations = compile_allocations.address_rows(artifact['data'])
    comparison = {}
    if kind == 'gvt' and source_hashes:
        comparison['structure_definitions'] = _unchanged_structure_definitions(project, rows, deltas, source_hashes)
    verified = {}
    for relative in sorted(candidates):
        hashes = deltas[relative]
        if not all(hashes.values()):
            continue
        old, new = _source_pair(project, relative, hashes, backups[relative])
        try:
            changes = compare(old, new, allocations, **comparison)
        except BridgeError:
            continue
        if changes:
            verified[relative] = dict(hashes, backup=str(backups[relative]), changes=changes,
                                      evidence='only_' + kind + '_allocation_fields_match_fresh_compiled_address_list',
                                      address_list_sha256=artifact['sha256'])
    return verified


def verified_variable_id(project, rows, deltas, backups, before, after, confirmed_run):
    name = compile_allocations.VARIABLE_ID
    if name not in deltas or name not in backups or not any(
            row['file'] == name and row['file_type'] == '54' and row['program_type'] == '3' for row in rows):
        return {}
    hashes = {phase: deltas[name][phase].get('sha256') for phase in ('before', 'after')}
    if not all(hashes.values()):
        return {}
    evidence = {}
    for file in ('userprog.prg', compile_allocations.VARIABLE_INFO):
        item = _fresh_artifact(file, before, after, confirmed_run)
        if item is None or not item.get('variable_generation_id'):
            return {}
        evidence[file] = item
    ids = {item['variable_generation_id'] for item in evidence.values()}
    if len(ids) != 1:
        return {}
    old, new = _source_pair(project, name, hashes, backups[name])
    change = compile_allocations.compare_variable_id(old, new, ids.pop())
    if change is None:
        return {}
    previous_ids = {before[file]['variable_generation_id'] for file in evidence
                    if before.get(file, {}).get('variable_generation_id')}
    if len(previous_ids) > 1:
        return {}
    # A normal editor save can replace varid.vid before the next compile,
    # while both old output artifacts still describe the earlier generation.
    return {name: dict(hashes, **change, backup=str(backups[name]),
                       previous_artifact_generation_id=next(iter(previous_ids), None),
                       evidence='only_generation_id_matches_fresh_compiler_artifacts',
                       artifact_sha256={file: item['sha256'] for file, item in evidence.items()})}


def verified_fci_allocations(project, rows, deltas, backups, before, after, confirmed_run):
    name = 'FCInstTbl.fci'
    if (name not in deltas or name not in backups or not any(
            row['file'] == name and (row['file_type'], row['program_type']) == ('59', '3') for row in rows)):
        return {}
    artifact = _fresh_artifact(compile_allocations.ADDRESS_LIST, before, after, confirmed_run)
    if artifact is None or not artifact.get('data'):
        return {}
    hashes = deltas[name]
    if not all(hashes.values()):
        return {}
    old, new = _source_pair(project, name, hashes, backups[name])
    functions = {row['caption'] for row in rows if row['file_type'] == '82' and row['program_type'] == '8'
                 and Path(row['file']).stem == row['caption'] and Path(row['file']).suffix.casefold() == '.fc'}
    try:
        allocations = compile_allocations.address_rows(artifact['data'])
        changes = compile_allocations.compare_new_fci(old, new, allocations, functions)
        proof = 'new_fc_instances_match_fresh_compiled_address_list_and_hcp'
        if not changes:
            changes = compile_allocations.compare_fci_allocations(old, new, allocations, functions)
            proof = 'only_fci_address_fields_match_fresh_compiled_address_list_and_hcp'
    except BridgeError:
        return {}
    if not changes:
        return {}
    return {name: dict(hashes, backup=str(backups[name]), changes=changes, address_list_sha256=artifact['sha256'],
                       evidence=proof)}

def confirm_declaration_abort(result, project, receipt, capture, previous, source_deltas):
    from autoshop_bridge.formats.tables import parse
    from autoshop_bridge.windows.compile_font import CompileFont

    def load_tables():
        declarations = {}
        for relative, digest in receipt['native_hashes'].items():
            path = project / relative
            if path.suffix.casefold() != '.gvt':
                continue
            _no_links(path)
            raw = storage.assert_hash(path, digest)
            try:
                table = parse(raw, 'gvt')
            except BridgeError:
                continue
            declarations[relative] = (digest, [(row.name, row.type_text, row.type_code) for row in table.rows])
        return declarations

    with CompileFont() as font:
        observation = declaration_abort(capture, font, load_tables if not source_deltas else None)
        if observation is None:
            return False
        summary, locations = observation
        before = declaration_abort(previous, font)
    started = datetime.fromisoformat(summary['started_at_local']).astimezone()
    phase_started = datetime.fromisoformat(summary['phase_started_at_local']).astimezone()
    dispatched = datetime.fromisoformat(result['dispatched_at'])
    readback = datetime.fromisoformat(result['readback_at'])
    if (result.get('command_returned') is not True or not result.get('pane_changed')
            or capture['sha256'] == previous['sha256'] or readback < dispatched
            or not dispatched.replace(microsecond=0) <= started <= phase_started <= readback
            or (before is not None and before[0]['phase_started_at_local'] >= summary['phase_started_at_local'])):
        return False
    result.update(pane_summary=summary, completed_at=None, failed_phase=summary['phase'],
                  whole_project_error_count=summary['whole_project_error_count'])
    if source_deltas:
        result.update(status='compile_result_uncertain', error='The compiled source baseline changed during readback.')
        return True
    result.update(status='compile_failed', compile_outcome='failed',
                  outcome_evidence='fresh_stable_autoshop_declaration_abort',
                  diagnostic_source_locations=locations, verified_source_location_count=len(locations))
    for location in locations:
        result['diagnostics'].append(dict(source='compile_pane', severity='error', message=location['pane_message'],
                                          registered_object=location['native_file'], location_scope='declaration',
                                          source_location=location))
    return True


def require_visible_compile_window(driver):
    a = driver.a
    if a.user.IsIconic(a.main) or not a.user.IsWindowVisible(a.main):
        raise BridgeError('The target AutoShop window is minimized or hidden during compile evidence capture.')


def prepare_compile_window(driver, expected, evidence):
    """Restore the already verified main window before taking the baseline image."""
    a = driver.a
    driver.verify_responsive(expected)
    minimized = bool(a.user.IsIconic(a.main))
    evidence.update(minimized_before=minimized, restore_attempted=False, visible_before_capture=False)
    if minimized:
        evidence['restore_attempted'] = True
        if not a.user.ShowWindowAsync(a.main, 9):  # SW_RESTORE
            raise BridgeError('Could not restore the minimized AutoShop window before compile.')
        deadline = monotonic() + 5
        while a.user.IsIconic(a.main):
            driver._guard()
            if monotonic() >= deadline:
                raise BridgeError('The target AutoShop window remained minimized after restore.')
            sleep(0.1)
        driver.verify_responsive(expected)
    require_visible_compile_window(driver)
    evidence['visible_before_capture'] = True


def wait_for_window(driver, deadline):
    """Wait on the same window after asynchronous dispatch, without resending it."""
    a, c = driver.a, driver.c
    reply = c.c_size_t()
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise BridgeError('The AutoShop window did not respond within the compile deadline.')
        driver._guard()
        c.set_last_error(0)
        if a.user.SendMessageTimeoutW(a.main, 0, 0, 0, 0x21,
                                     max(1, min(1250, int(remaining * 1000))), c.byref(reply)):
            driver._guard()
            return
        error = c.get_last_error()
        if error != 1460:
            raise c.WinError(error)
        sleep(min(0.15, max(0, deadline - monotonic())))


def observe_compile_output(driver, panel, project, output, before_state, preimage, deadline):
    """The command can acknowledge before even starting the compile worker."""
    last_changed = None
    transient = None
    transient_reads = 0
    list_rebindings = 0
    previous_images = {page['sha256'] for page in preimage['pages']}
    while monotonic() < deadline:
        with TemporaryDirectory(prefix='pane-', dir=output) as staging:
            wait_for_window(driver, deadline)
            try:
                state = driver.snapshot()
                if (state['identity'] != before_state['identity'] or state['state'] != 'opened'
                        or not state['enabled'] or any(state[k] for k in ('dirty', 'dialogs', 'cell_edits', 'duplicates'))):
                    raise BridgeError('Compile left the observed project state; inspect the current window.')
                driver.verify_responsive(state)
                require_visible_compile_window(driver)
                capture = capture_tail(panel, Path(staging)/'after.png')
                require_visible_compile_window(driver)
                after = read_artifacts(project, compiling=True)
            except (CompilePaneChanged, CompileViewportError, CompileArtifactsChanged) as exc:
                transient = str(exc)
                transient_reads += 1
                last_changed = None
                if isinstance(exc, CompileListChanged) and panel.rebind_list():
                    list_rebindings += 1
            except WindowMessageError as exc:
                if exc.winerror != 1460:
                    raise
                transient = str(exc)
                transient_reads += 1
                last_changed = None
            else:
                images = {page['sha256'] for page in capture['pages']}
                if capture['row_count'] and capture['sha256'] != preimage['sha256'] and images - previous_images:
                    current = (capture['sha256'], after)
                    if current == last_changed:
                        for page in capture['pages']:
                            source = Path(page['path'])
                            target = output / source.name
                            source.rename(target)
                            page['path'] = str(target)
                        if transient_reads:
                            capture.update(transient_reads=transient_reads, last_transient_error=transient)
                        if list_rebindings:
                            capture['list_rebindings'] = list_rebindings
                        return state, capture, after
                    last_changed = current
                else:
                    last_changed = None
        sleep(min(1.5, max(0, deadline - monotonic())))
    message = 'No stable changed compile output was observed within the deadline.'
    if transient:
        message += ' Last transient readback error: ' + transient
    raise BridgeError(message)


def run(project, pid, registration_file, output, timeout=60, experimental=False, *, save_plan=None,
        expect_save_plan_sha256=None, save_result=None, expect_save_result_sha256=None):
    if experimental is not True or type(pid) is not int or pid <= 0 or type(timeout) is not int or not 1 <= timeout <= 180:
        raise BridgeError('Compile requires --experimental, an exact PID and a timeout of 1..180 seconds.')
    save_arguments = (save_plan, expect_save_plan_sha256, save_result, expect_save_result_sha256)
    follow_save = any(value is not None for value in save_arguments)
    if follow_save and not (save_plan is not None and save_result is not None
                            and isinstance(expect_save_plan_sha256, str) and isinstance(expect_save_result_sha256, str)
                            and re.fullmatch(r'[0-9a-f]{64}', expect_save_plan_sha256)
                            and re.fullmatch(r'[0-9a-f]{64}', expect_save_result_sha256)):
        raise BridgeError('Compile after save requires both proof files and their exact SHA-256 values.')
    from autoshop_bridge.windows.project_lifecycle import WindowsProjectDriver, FileEvidence
    from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
    from tools.diagnostics.inspect_autoshop_compile import CompilePanel

    hcp = inventory.select_project(project)
    if inventory.select_project(hcp.parent) != hcp:
        raise BridgeError('Compile requires one unique HCP in the window project directory.')
    receipt = registration_baseline.load(registration_file)
    output = _outside(output, hcp.parent)
    driver = WindowsProjectDriver(hcp, pid)
    scope = ProjectRegistrationScope(receipt, hcp, pid, driver=driver)
    result = dict(status='compile_stopped', phase='preflight', project=str(hcp), identity=driver.identity,
                  dispatch_attempted=False, command_returned=False, compile_outcome='unknown',
                  whole_project_error_count=None, whole_project_warning_count=None,
                  outcome_evidence=None, diagnostics=[], diagnostic_source_locations=[], verified_source_location_count=0,
                  source_baseline=str(output/'input.json'),
                  report=str(output/'result.json'))

    with ExitStack() as locks:
        locks.enter_context(storage.target_lock(hcp))
        with ExitStack() as preflight:
            saved_hashes = {}
            if follow_save:
                from autoshop_bridge.workflows.editor_save_list import compile_input
                try:
                    saved_input = preflight.enter_context(compile_input(scope, *save_arguments, locks))
                except (BridgeError, OSError) as exc:
                    return dict(result, phase='save_result_preflight', error=str(exc))
                saved_hashes = saved_input['saved_native_hashes']
                result['saved_compile_input'] = saved_input
            else:
                preflight.enter_context(scope.entered())
            before_state = driver.snapshot()
            if before_state['dirty'] or before_state['cell_edits']:
                raise BridgeError('Compile requires a clean project and no active cell.')
            recognized_version = before_state['title'].startswith('AutoShop V4.12.0.3  ')
            window_preparation = result['window_preparation'] = {}
            try:
                prepare_compile_window(driver, before_state, window_preparation)
            except (BridgeError, OSError) as exc:
                return dict(result, phase='window_preflight', error=str(exc))
            panel = CompilePanel(hcp.parent, pid)
            a, c = driver.a, driver.c
            module = a.kernel.LoadLibraryExW(driver.identity['exe'], None, 0x22)
            if not module:
                raise BridgeError('Could not load the AutoShop command resource as data.')
            try:
                label = c.create_unicode_buffer(1024)
                if (not a.user.LoadStringW(module, 32993, label, len(label))
                        or label.value != '编译当前工程中的所有文档\n全部编译'):
                    raise BridgeError('Unverified AutoShop Compile All command resource.')
            finally:
                a.kernel.FreeLibrary(module)
            evidence = FileEvidence(hcp, output)
            evidence.prepare(allow_locked_hcp=True)
            source_hashes = {**receipt['native_hashes'], **saved_hashes}
            registered_states = {**receipt['registered_file_states'], **{
                name: dict(state='present', sha256=digest) for name, digest in saved_hashes.items()}}
            compile_basis = dict(receipt, native_hashes=source_hashes, registered_file_states=registered_states)
            frozen = {name: state['sha256'] for name, state in registered_states.items()
                      if state['state'] == 'present'}
            frozen.update(source_hashes)
            extra_backups = {}
            for relative, digest in frozen.items():
                path = hcp.parent / relative
                if str(path) not in evidence.hashes:
                    extra_backups[relative] = str(storage.create_backup(path, storage.assert_hash(path, digest),
                                                                        output/'backups', 'compile_input'))
            if str(hcp) not in evidence.hashes:
                extra_backups[hcp.name] = str(storage.create_backup(hcp, scope.raw, output/'backups', 'compile_closed_hcp'))
            folder_digest = receipt.get(registration_baseline.PROGRAM_FOLDERS_KEY)
            if folder_digest is not None:
                folder_path = hcp.with_name('folder.txt')
                folder_before = storage.assert_hash(folder_path, folder_digest)
                if str(folder_path) not in evidence.hashes:
                    extra_backups[folder_path.name] = str(storage.create_backup(folder_path, folder_before,
                                                                                output/'backups', 'compile_tree_input'))
            evidence.verify_baseline()
            before = read_artifacts(hcp.parent)
            preimage = capture_tail(panel, output/'before.png')
            declaration_preimage = (complete_declaration_pane(panel, output, 'before-declaration', preimage)
                                    if recognized_version else preimage)
            captured_input = dict(identity=before_state['identity'],
                closed_registration_sha256=receipt['registration_sha256'], native_hashes=source_hashes,
                registered_file_states=registered_states, extra_backups=extra_backups,
                artifacts={name:{k:v for k,v in item.items() if k!='data'} for name,item in before.items()},
                output_pane=preimage, window_preparation=window_preparation)
            if follow_save:
                captured_input['saved_compile_input'] = saved_input
            if declaration_preimage is not preimage:
                captured_input['declaration_pane'] = declaration_preimage
            storage.write_json_new(output/'input.json', captured_input)
        driver.verify_responsive(before_state)
        try:
            require_visible_compile_window(driver)
        except BridgeError as exc:
            return dict(result, phase='window_preflight', error=str(exc))
        registration_baseline.verify_files(receipt, continued_draft_saves=saved_hashes)
        if inventory.select_project(hcp.parent) != hcp:
            raise BridgeError('Compile project file changed before dispatch.')
        dispatched_at = storage.utc_now()
        storage.write_json_new(output/'dispatch.json', dict(dispatched_at=dispatched_at, command=label.value))
        result.update(dispatch_attempted=True, dispatched_at=dispatched_at, phase='dispatch')
        deadline = monotonic() + timeout
        try:
            return_value = c.c_size_t()
            c.set_last_error(0)
            # Synchronous, bounded message to the exact main window. A failed
            # acknowledgement never authorizes resending the command.
            sent = a.user.SendMessageTimeoutW(a.main, 0x111, 32993, 0, 0x21, timeout*1000, c.byref(return_value))
            if not sent:
                raise BridgeError('Compile command acknowledgement failed: ' + str(c.WinError(c.get_last_error())))
            result.update(command_returned=True, observed_command_return_at=storage.utc_now(), phase='waiting_for_output')
            after_state, postimage, after = observe_compile_output(driver, panel, hcp.parent, output,
                                                                   before_state, preimage, deadline)
            result.update(phase='readback', panes=[preimage, postimage], pane_changed=True)
            current = registration_evidence._native_hashes(hcp.parent, receipt['registration_rows'])
            deltas = {n:dict(before=source_hashes.get(n), after=current.get(n))
                      for n in sorted(current.keys() | source_hashes.keys()) if current.get(n)!=source_hashes.get(n)}
            old_states = registered_states
            new_states = registration_evidence._registered_file_states(hcp.parent, receipt['registration_rows'])
            registered_deltas = {n: dict(before=old_states[n], after=state) for n, state in new_states.items()
                                 if n not in source_hashes and state != old_states[n]}
            if folder_digest is None:
                scope.observe()
            else:
                from autoshop_bridge.projects import program_folders
                folder_after = inventory.bounded_read(folder_path)
                rows = inventory.registration(scope.raw).findall('file')
                if not program_folders.verify_order_writeback(folder_before, folder_after, rows):
                    raise BridgeError('Object folder membership or non-folder content changed during compilation.')
                scope.observe(folder_layouts=program_folders.grouped(folder_after, rows))
                after_folder_hash = storage.sha256(folder_after)
                storage.assert_hash(folder_path, after_folder_hash)
                if folder_after != folder_before:
                    backups = {**evidence.backups, **extra_backups}
                    result['verified_program_folder_order_change'] = dict(before=folder_digest, after=after_folder_hash,
                                                                         backup=str(backups[folder_path.name]))
            if inventory.select_project(hcp.parent) != hcp:
                raise BridgeError('Compile project file changed during readback.')
            driver.verify_responsive(after_state)
            readback_at = storage.utc_now()
            summary = None
            confirmed_run = None
            if recognized_version:
                summary = confirmed_summary(postimage, preimage, dispatched_at, readback_at,
                                            artifacts_before=before, artifacts_after=after)
                if summary is not None:
                    completed = datetime.fromisoformat(summary['completed_at'])
                    confirmed_run = (int(datetime.fromisoformat(dispatched_at).timestamp() * 1_000_000_000),
                                     int((completed + timedelta(seconds=1)).timestamp() * 1_000_000_000))
            changes, diagnostics = artifact_changes(before, after, receipt['registration_rows'],
                                                    confirmed_run=confirmed_run)
            result.update(status='compile_visual_review_required', phase='evidence_captured',
                          readback_at=readback_at, source_file_deltas=deltas,
                          registered_non_source_deltas=registered_deltas, artifacts=changes,
                          diagnostics=diagnostics, raw_complete_project_log_available=False)
            if summary is not None:
                unresolved = {**deltas, **{name: delta for name, delta in registered_deltas.items()
                                          if name != 'CrossTable.crs'}}
                if deltas or compile_allocations.VARIABLE_ID in registered_deltas:
                    try:
                        backups = {**evidence.backups, **extra_backups}
                        easy522 = summary['whole_project_error_count'] == 0 and _easy522_allocator(scope.raw)
                        rows = receipt['registration_rows']
                        order_changes = verified_ladder_order_changes(hcp.parent, rows, deltas, backups,
                                                                       allow_compiler_connections=easy522)
                        allocations = {kind: verified_allocations(hcp.parent, rows, deltas, backups, before, after,
                                                                 confirmed_run, kind=kind, source_hashes=source_hashes)
                                       for kind in ('gvt', 'fbi')} if easy522 else {}
                        if easy522:
                            allocations['fci'] = verified_fci_allocations(hcp.parent, rows, deltas, backups, before, after,
                                                                           confirmed_run)
                        metadata = (verified_variable_id(hcp.parent, rows, registered_deltas, backups,
                                                         before, after, confirmed_run) if easy522 else {})
                        if order_changes or any(allocations.values()) or metadata:
                            if (registration_evidence._native_hashes(hcp.parent, receipt['registration_rows']) != current
                                    or registration_evidence._registered_file_states(hcp.parent, receipt['registration_rows'])
                                    != new_states or ((any(allocations.values()) or metadata)
                                                      and read_artifacts(hcp.parent, compiling=True) != after)):
                                raise BridgeError('Project files changed during compile source comparison.')
                            driver.verify_responsive(after_state)
                    except (BridgeError, OSError) as exc:
                        result['source_comparison_error'] = str(exc)
                    else:
                        result['verified_ladder_order_changes'] = order_changes
                        for kind, proven in allocations.items():
                            if proven:
                                result['verified_' + kind + '_allocation_changes'] = proven
                        if metadata:
                            result['verified_registered_compile_metadata'] = metadata
                        verified = set(order_changes).union(metadata, *allocations.values())
                        unresolved = {name: delta for name, delta in unresolved.items() if name not in verified}
                confirm_compile_result(result, summary, unresolved)
                if result['status'] == 'compile_failed':
                    try:
                        diagnostic_basis = dict(compile_basis, native_hashes=current)
                        map_diagnostic_locations(result, hcp.parent, diagnostic_basis, panel, output,
                                                 postimage, after, confirmed_run)
                    except (BridgeError, OSError, ValueError) as exc:
                        result['source_location_error'] = str(exc)
            else:
                declaration_failed = False
                if recognized_version:
                    try:
                        declaration_pane = complete_declaration_pane(panel, output, 'declaration', postimage)
                        if declaration_pane is not postimage:
                            if read_artifacts(hcp.parent, compiling=True) != after:
                                raise CompileArtifactsChanged('The native artifacts changed during declaration capture.')
                            driver.verify_responsive(after_state)
                            result['diagnostic_location_pane'] = declaration_pane
                        declaration_failed = confirm_declaration_abort(result, hcp.parent, compile_basis, declaration_pane,
                                                                        declaration_preimage, deltas)
                    except (BridgeError, OSError, ValueError) as exc:
                        result['source_location_error'] = str(exc)
                if not declaration_failed and not deltas and any(item['severity']=='error' for item in diagnostics):
                    result.update(status='compile_native_error_observed', compile_outcome='failed',
                                  outcome_evidence='new_or_changed_native_st_diagnostic_and_changed_compile_pane')
        except (OSError, BridgeError, ValueError) as exc:
            result.update(status='compile_result_uncertain', error=str(exc))
        storage.write_json_new(output/'result.json', result)
    return result
