"""Read-only comparison of two independently frozen AutoShop project directories."""

from collections import Counter, defaultdict
from contextlib import ExitStack
from difflib import SequenceMatcher
import hashlib
from html import escape
import json
from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import device_comments, instances, ladder_network, modbus_tcp as native_modbus, tables
from autoshop_bridge.formats.native import parse
from autoshop_bridge.formats.st import MAX_NATIVE_SIZE
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.offline_guard import exclusive_hcp
from autoshop_bridge.workflows.offline import _member, _outside
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot
from autoshop_bridge.workflows.source import bounded_int
from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes


_REGISTRATION_FIELDS = ('Caption', 'Alias', 'FileType', 'ProgType', 'POUID', 'Encrypted')
_RECORD_POSITION_FIELDS = frozenset({'display_order', 'record_offset', 'record_bytes'})
_DEVICE_COMMENT_PATH = device_comments.FILE_NAME.casefold()
_MODBUS_TCP_PATH = native_modbus.FILE_NAME.casefold()


def _digest(value):
    return storage.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8'))


def _xml_value(node):
    text = node.text or ''
    if len(node) and not text.strip():
        text = ''
    return [node.tag, node.attrib, text, [_xml_value(child) for child in node]]


def _registration(raw):
    root = inventory.registration(raw)
    files, settings, placeholders = {}, defaultdict(list), []
    for node in root:
        if node.tag != 'file':
            settings[node.tag].append(_xml_value(node))
            continue
        name = node.findtext('FileName')
        if not name:
            placeholders.append(_xml_value(node))
            continue
        key = '/'.join(inventory.member_path(name)).casefold()
        if key in files:
            raise BridgeError('Ambiguous duplicate HCP registration for ' + name)
        files[key] = dict(filename=name, id=node.get('id'), fields={field: node.findtext(field)
                          for field in _REGISTRATION_FIELDS}, record_sha256=_digest(_xml_value(node)))
    extras = dict(settings={name: _digest(value) for name, value in settings.items()},
                  root_attributes=_digest(root.attrib), non_file_entries=_digest(placeholders),
                  non_file_count=len(placeholders))
    return files, extras


def _file_index(hcp, hashes):
    return {name.casefold(): dict(path=name, sha256=value) for name, value in hashes.items() if name != hcp.name}


def _changed_fields(before, after):
    return {key: dict(left=before.get(key), right=after.get(key))
            for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)}


def _registration_changes(before, after):
    result = _changed_fields(before['settings'], after['settings'])
    extras = _changed_fields({k: v for k, v in before.items() if k != 'settings'},
                             {k: v for k, v in after.items() if k != 'settings'})
    return dict(settings=result, metadata=extras)


def _source_delta(before, after):
    if before == after:
        return None
    old, new = (data.decode('utf-8').splitlines(keepends=True) for data in (before, after))
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    hunks = [dict(operation=op, left=dict(line=i + 1, lines=old[i:j]), right=dict(line=k + 1, lines=new[k:l]))
             for op, i, j, k, l in matcher.get_opcodes() if op != 'equal']
    return dict(left_sha256=storage.sha256(before), right_sha256=storage.sha256(after), hunks=hunks)


def _record_delta(before, after):
    def records(rows):
        result = {}
        for ordinal, row in enumerate(rows, 1):
            name = row['name']
            if name.casefold() in result:
                raise BridgeError('Ambiguous duplicate native declaration: ' + name)
            result[name.casefold()] = (ordinal, {key: value for key, value in row.items()
                                                 if key not in _RECORD_POSITION_FIELDS})
        return result

    left, right = records(before), records(after)
    result = []
    for key in left.keys() | right.keys():
        old = left.get(key)
        new = right.get(key)
        if old is None:
            result.append(dict(kind='added', name=new[1]['name'], right_ordinal=new[0], right=new[1]))
        elif new is None:
            result.append(dict(kind='removed', name=old[1]['name'], left_ordinal=old[0], left=old[1]))
        else:
            fields = _changed_fields(old[1], new[1])
            if fields:
                result.append(dict(kind='modified', name=old[1]['name'], left_ordinal=old[0], right_ordinal=new[0], fields=fields))
    old_order = [left[key][1]['name'] for key in left if key in right]
    new_order = [right[key][1]['name'] for key in right if key in left]
    order = ([key for key in left if key in right] != [key for key in right if key in left])
    return dict(changes=sorted(result, key=lambda row: (row.get('left_ordinal', 100000), row.get('right_ordinal', 100000))),
                relative_order=dict(left=old_order, right=new_order) if order else None)


def _native_projection(raw, entry, suffix):
    fields = entry['fields']
    language, _ = inventory.program_language(suffix, fields['FileType'], fields['ProgType'])
    if language == 'LD':
        diagram = (inspect_bytes(raw, allow_archive_62=True) if suffix == '.fb'
                   else inspect_program_bytes(raw, read_only_archive_62=True))
        return 'LD', None, diagram.get('variables'), diagram
    if suffix in ('.st', '.fb', '.fc'):
        obj = parse(raw, suffix[1:])
        variables = obj.variable_document()['variables'] if suffix in ('.fb', '.fc') else None
        return 'LiteST', obj.source, variables, None
    if suffix in ('.gvt', '.stru'):
        obj = tables.parse(raw, suffix[1:])
        return suffix[1:].upper(), None, [row.document() for row in obj.rows], None
    if suffix == '.fbi':
        return 'FBI', None, instances.parse(raw)['instances'], None
    raise BridgeError('No detailed decoder for registered ' + suffix + ' files.')


def _decode_pair(left_raw, right_raw, left_entry, right_entry, suffix):
    projections, failures = {}, {}
    for side, raw, entry in (('left', left_raw, left_entry), ('right', right_raw, right_entry)):
        try:
            projections[side] = _native_projection(raw, entry, suffix)
        except (BridgeError, UnicodeError) as exc:
            failures[side] = str(exc)
    if failures:
        return dict(coverage='hash_only', decode_errors=failures)
    left_kind, left_source, left_rows, left_diagram = projections['left']
    right_kind, right_source, right_rows, right_diagram = projections['right']
    if left_kind != right_kind:
        return dict(coverage='hash_only', decode_errors=dict(pair='Native object kinds differ.'),
                    left_kind=left_kind, right_kind=right_kind)
    result = dict(coverage='decoded_fields', native_kind=left_kind, details={})
    details = result['details']
    try:
        if left_source is not None and right_source is not None:
            delta = _source_delta(left_source, right_source)
            if delta is not None:
                details['source'] = delta
        if left_rows is not None and right_rows is not None:
            delta = _record_delta(left_rows, right_rows)
            if delta['changes'] or delta['relative_order'] is not None:
                details['declarations'] = delta
        if left_diagram is not None and right_diagram is not None:
            delta = ladder_network.archive_graph_differences(left_diagram, right_diagram)
            if delta:
                details['ladder'] = delta
    except (BridgeError, UnicodeError) as exc:
        return dict(coverage='partial_decoding' if details else 'hash_only', native_kind=left_kind,
                    details=details, decode_errors=dict(pair=str(exc)))
    return result


def _configuration_delta(key, left, right):
    comments = key == _DEVICE_COMMENT_PATH
    decoder = device_comments.parse if comments else native_modbus.parse
    projections, failures = {}, {}
    for side, raw in (('left', left), ('right', right)):
        try:
            projections[side] = decoder(raw)
        except (BridgeError, UnicodeError) as exc:
            failures[side] = str(exc)
    if failures:
        return dict(coverage='hash_only', decode_errors=failures)
    old, new = projections['left'], projections['right']
    if comments:
        changes = _changed_fields({row.address: row.comment for row in old}, {row.address: row.comment for row in new})
        return dict(coverage='decoded_fields', native_kind='device_comments', details=dict(device_comments=changes))

    from autoshop_bridge.workflows.modbus_tcp import compare_connections

    try:
        comparison = compare_connections(old, new)
    except BridgeError as exc:
        return dict(coverage='hash_only', decode_errors=dict(pair=str(exc)))
    matched = comparison['matched']
    ordinals = [entry['right']['connection'] for entry in matched]
    comparison['connection_order_changed'] = ordinals != sorted(ordinals)
    comparison['matched'] = [entry for entry in matched if entry['parameters_changed'] or entry['removed']
                             or entry['added'] or entry['row_order_changed']
                             or entry['left']['connection'] != entry['right']['connection']]
    return dict(coverage='decoded_fields', native_kind='modbus_tcp', details=dict(modbus_tcp=comparison))


def _registered_device_comments(entry):
    return entry is not None and (entry['fields']['FileType'], entry['fields']['ProgType']) == ('3', '3')


def _file_change(key, paths, entries, projects):
    left, right = (side.get(key) for side in paths)
    registered_left, registered_right = (side.get(key) for side in entries)
    representative = right or left or registered_right or registered_left
    row = dict(path=representative.get('path') or representative['filename'], left=left, right=right)
    if registered_left != registered_right:
        row['registration'] = dict(left=registered_left, right=registered_right)
    if left == right:
        return dict(row, kind='registration_only', coverage='registration')
    if left is None or right is None:
        return dict(row, kind='added' if left is None else 'removed', coverage='file_presence')
    if left['sha256'] == right['sha256']:
        return dict(row, kind='path_spelling_changed', coverage='path_and_hash')
    row['kind'] = 'modified'
    if key == _DEVICE_COMMENT_PATH:
        if not all(map(_registered_device_comments, (registered_left, registered_right))):
            return dict(row, coverage='hash_only', reason='device_comments_registration_unobserved')
    elif key != _MODBUS_TCP_PATH and (registered_left is None or registered_right is None):
        return dict(row, coverage='hash_only', reason='file_not_registered_on_both_sides')
    if any(_member(project.parent, item['path']).stat().st_size > MAX_NATIVE_SIZE
           for project, item in zip(projects, (left, right))):
        return dict(row, coverage='hash_only', reason='file_exceeds_native_decoder_size_limit')
    data = [_read_member(project, item) for project, item in zip(projects, (left, right))]
    if key in (_DEVICE_COMMENT_PATH, _MODBUS_TCP_PATH):
        return dict(row, **_configuration_delta(key, *data))
    return dict(row, **_decode_pair(*data, registered_left, registered_right, Path(key).suffix.lower()))


def _read_member(project, entry):
    path = _member(project.parent, entry['path'])
    raw = inventory.bounded_read(path)
    if storage.sha256(raw) != entry['sha256']:
        raise ConflictError('File changed while reading the two project snapshots: ' + entry['path'])
    return raw


def _stream_digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _report_path(path, projects):
    if path is None:
        return None
    for project in projects:
        path = _outside(path, project.parent)
    if path.exists() or not path.parent.is_dir():
        raise BridgeError('Expected a new report path outside both projects.')
    return path


def _detail_counts(row):
    details = row.get('details', {})
    counts = {'ladder_changes': len(details['ladder'])} if 'ladder' in details else {}
    if 'source' in details:
        counts['source_hunks'] = len(details['source']['hunks'])
    if 'declarations' in details:
        delta = details['declarations']
        counts['declaration_changes'] = len(delta['changes'])
        if delta['relative_order'] is not None:
            counts['declaration_order_changed'] = True
    if 'device_comments' in details:
        counts['device_comment_changes'] = len(details['device_comments'])
    if 'modbus_tcp' in details:
        delta = details['modbus_tcp']
        counts.update(modbus_changed_connections=len(delta['matched']),
                      modbus_removed_connections=len(delta['unmatched_left']),
                      modbus_added_connections=len(delta['unmatched_right']))
        if delta['connection_order_changed']:
            counts['modbus_connection_order_changed'] = True
    return counts


def _compact(row):
    return {**{key: value for key, value in row.items() if key != 'details'}, 'detail_counts': _detail_counts(row)}


def _markdown(report):
    def cell(value):
        return escape(str(value)).replace('|', r'\|').replace('\n', ' ')

    lines = ['# 工程磁盘差异', '', f"左侧 `{report['left']['project']}`  ",
             f"右侧 `{report['right']['project']}`", '',
             f"共 {report['change_count']} 项文件或登记差异。设置字段 {len(report['registration']['settings'])} 项。", '',
             '| 文件 | 变化 | 读取范围 | 细节 |', '| --- | --- | --- | --- |']
    for row in report['changes']:
        counts = ', '.join(f'{name}={value}' for name, value in _detail_counts(row).items())
        lines.append('| ' + ' | '.join(map(cell, (row['path'], row['kind'], row['coverage'], counts))) + ' |')
    return '\n'.join(lines) + '\n'


def compare(left, right, offset=0, limit=30, output=None, markdown=None):
    bounded_int(offset, 0, 100000, 'offset')
    bounded_int(limit, 1, 100, 'limit')
    projects = (_project(left), _project(right))
    a, b = (project.parent for project in projects)
    if a == b or a in b.parents or b in a.parents:
        raise BridgeError('Project comparison requires two independent project directories.')
    output, markdown = (_report_path(path, projects) for path in (output, markdown))
    if output is not None and markdown is not None and str(output).casefold() == str(markdown).casefold():
        raise BridgeError('JSON and Markdown require different output paths.')
    with ExitStack() as locks:
        raw = {project: locks.enter_context(exclusive_hcp(project)) for project in sorted(projects)}
        snapshots = [_snapshot(project, {project.name: raw[project]}, digest_file=_stream_digest) for project in projects]
        paths = [_file_index(project, hashes) for project, hashes in zip(projects, snapshots)]
        registrations = [_registration(raw[project]) for project in projects]
        entries = [registration[0] for registration in registrations]
        keys = sorted(set().union(*(item.keys() for item in (*paths, *entries))))
        changes = [_file_change(key, paths, entries, projects) for key in keys
                   if paths[0].get(key) != paths[1].get(key) or entries[0].get(key) != entries[1].get(key)]
        for project, before in zip(projects, snapshots):
            if _snapshot(project, {project.name: raw[project]}, digest_file=_stream_digest) != before:
                raise ConflictError('Project changed during the comparison: ' + str(project))
    missing = [sorted(entry[key]['filename'] for key in entry.keys() - side.keys())
               for entry, side in zip(entries, paths)]
    headers = [dict(project=str(project), hcp_sha256=hashes[project.name], file_count=len(hashes),
                    snapshot_sha256=_digest(hashes), registered_file_count=len(entry), missing_registered_count=len(absent))
               for project, hashes, entry, absent in zip(projects, snapshots, entries, missing)]
    common = entries[0].keys() & entries[1].keys()
    common_orders = [[key for key in entry if key in common] for entry in entries]
    registration = _registration_changes(registrations[0][1], registrations[1][1])
    registration['common_file_order_changed'] = common_orders[0] != common_orders[1]
    result = dict(status='project_diff', schema=1, read_only=True, source='closed_projects_disk_snapshots',
                  left=headers[0], right=headers[1], registration=registration, change_count=len(changes),
                  change_counts=dict(Counter(item['kind'] for item in changes)))
    complete = dict(result, changes=changes, file_hashes=dict(left=snapshots[0], right=snapshots[1]),
                    missing_registered_files=dict(left=missing[0], right=missing[1]))
    if output is not None:
        storage.write_json_new(output, complete)
        result['output'] = str(output)
    if markdown is not None:
        storage.write_new(markdown, _markdown(complete).encode('utf-8'))
        result['markdown'] = str(markdown)
    end = offset + limit
    return dict(result, offset=offset, limit=limit, changes=[_compact(row) for row in changes[offset:end]],
                next_offset=end if end < len(changes) else None)
