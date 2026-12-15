"""Group bindings for a closed-project object-copy transaction."""

from collections import defaultdict
from pathlib import Path
import re

from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import ladder_network
from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes
from autoshop_bridge.formats import object_copy, offline_globals, offline_instances, tables
from autoshop_bridge.formats.scalar_types import descriptor as scalar_descriptor
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.identifiers import require_new_identifier
from autoshop_bridge.workflows.object_import import _instance_binding, _instance_table, _registered_file


KINDS = {'litest_subprogram', 'litest_fb', 'litest_fc', 'structure', 'ld_subprogram', 'ld_fb'}


def groups_request(value):
    if (not isinstance(value, dict) or set(value) != {'schema', 'groups'}
            or type(value['schema']) is not int or value['schema'] != 1):
        raise BridgeError('Expected a schema 1 module group request.')
    groups = value['groups']
    if not isinstance(groups, list) or not 1 <= len(groups) <= 32:
        raise BridgeError('Expected 1..32 module groups.')
    seen = set()
    for group in groups:
        if (not isinstance(group, dict) or set(group) - {'coil_operands'} != {'name', 'objects', 'globals', 'instances'}
                or not isinstance(group['objects'], list) or not group['objects']):
            raise BridgeError('Each module group requires name, objects, globals and instances.')
        name = group['name']
        require_new_identifier(name)
        if name.casefold() in seen:
            raise ConflictError('Duplicate module group name: ' + name)
        seen.add(name.casefold())
        if not isinstance(group.get('coil_operands', []), list):
            raise BridgeError('Expected a list of explicit coil_operands.')
        for key in ('globals', 'instances'):
            if not isinstance(group[key], dict) or any(not isinstance(source, str) or not source for source in group[key]):
                raise BridgeError('Module ' + key + ' requires source-name to new-name mappings.')
    return groups


def _coil_sites(raw, is_fb):
    graph = (inspect_bytes(raw, allow_archive_62=True) if is_fb else
             inspect_program_bytes(raw, read_only_archive_62=True))
    local = {v['name'].casefold() for v in graph['variables']} if is_fb else set()
    return [dict(network=n['network_marker_ordinal'], element_id=n['id'], operand=n['text'],
                 fb_local=n['text'].split('.')[0].split('[')[0].casefold() in local,
                 row_raw=n['row_raw'], column_raw=n['column_raw'])
            for n in graph['elements'] if n['kind_raw'] == ladder_network.OPERAND_KINDS['ordinary_coil']]


def _edit_coils(group, items, candidates):
    allowed = {row['target']: row['kind'] == 'ld_fb' for row in items if row['kind'] in ('ld_subprogram', 'ld_fb')}
    seen = set()
    changes = []
    for item in group.get('coil_operands', []):
        if (not isinstance(item, dict) or set(item) != {'target', 'network', 'element_id', 'expected', 'value'}
                or not isinstance(item['target'], str) or item['target'] not in allowed
                or any(not isinstance(item[k], str) or not re.fullmatch(r'M(?:0|[1-9][0-9]{0,4})', item[k])
                       for k in ('expected', 'value'))):
            raise BridgeError('Expected a copied LD target in this group, network, element_id and exact M operands.')
        target = item['target']
        request = ladder_network.operand_intent(dict(op='set_operand', kind='ordinary_coil',
            **{k: v for k, v in item.items() if k != 'target'}))
        anchor = target, item['network'], item['element_id']
        if anchor in seen:
            raise ConflictError('Duplicate coil operand edit: ' + str(anchor))
        seen.add(anchor)
        candidates[target], readback = ladder_network.set_operand(candidates[target], request, fb=allowed[target])
        changes.append(dict(target=target, **readback))
    return changes


def output_review(project, root, files, rows, candidates, original_sites):
    """Compare explicit ordinary coil spellings. No allocation or alias inference."""
    existing, copied, skipped = [], [], []
    for node in root.findall('file'):
        role = node.findtext('FileType')
        if role not in ('1', '45'):
            continue
        name = node.findtext('FileName') or ''
        try:
            raw = _registered_file(project, files, {'file': name})
            sites = _coil_sites(raw, role == '45')
        except ConflictError:
            raise
        except (BridgeError, OSError) as exc:
            skipped.append(dict(file=name, reason=str(exc)))
            continue
        existing.extend(dict(file=name, group=None, **site) for site in sites)
    for row in rows:
        if row['kind'] not in ('ld_subprogram', 'ld_fb'):
            continue
        name = row['target']
        for site in _coil_sites(candidates[name], row['kind'] == 'ld_fb'):
            copied.append(dict(file=name, group=row['module_group'], source=row['source'], **site))
    index = defaultdict(list)
    for site in existing + copied:
        key = site['operand'].upper()
        if re.fullmatch('M[0-9]{1,5}', key):
            key = 'M' + str(int(key[1:]))
        index[key, site['file'] if site['fb_local'] else ''].append(site)
    risks = []
    for (operand, local_file), sites in sorted(index.items()):
        if len(sites) < 2:
            continue
        hosts = defaultdict(int)
        for site in sites:
            hosts[site['file']] += 1
        groups = sorted({s['group'] for s in sites if s['group'] is not None})
        risks.append(dict(operand=sites[0]['operand'] if local_file else operand, local_file=local_file or None,
                          count=len(sites), existing_count=sum(s['group'] is None for s in sites),
                          groups=groups, shared_between_groups=len(groups) > 1,
                          shared_between_files=len(hosts) > 1,
                          repeated_within=[file for file, count in hosts.items() if count > 1]))
    return dict(scope='ordinary_coil_spelling_only_no_alias_or_address_availability_check',
                source=original_sites, existing=existing, derived=copied, skipped=skipped, risks=risks)


def _global_tables(project, root, files):
    result, rows = {}, {}
    for registration in root.findall('file'):
        if (registration.findtext('FileType'), registration.findtext('ProgType')) != ('30', '3'):
            continue
        file = Path(*inventory.member_path(registration.findtext('FileName') or '')).as_posix()
        raw = _registered_file(project, files, {'file': file})
        result[file] = raw
        for row in tables.parse(raw, 'gvt').rows:
            if row.name.casefold() in rows:
                raise ConflictError('Ambiguous global variable in the module namespace: ' + row.name)
            rows[row.name.casefold()] = (file, row)
    return result, rows


def _map_declarations(group, kind, available, occupied):
    mapping = {}
    for source, target in group[kind].items():
        key = source.casefold()
        if key in mapping or key not in available:
            raise BridgeError('Expected one known source {} name: {}.'.format(kind, source))
        require_new_identifier(target, existing_names=occupied.values())
        occupied[target.casefold()] = target
        mapping[key] = target
    return mapping


def _global_copy(row, target, types):
    if row.gvt_retention() is None or row.metadata['trailing_fields_raw'] != [0, 0]:
        raise BridgeError('Module global has an unsupported retention flag or declaration trailer: ' + row.name)
    original_type = row.document()['data_type']
    code = row.type_code
    if code in (64, 128):
        if not original_type or row.initial_raw:
            raise BridgeError('Module global structure or array requires the native default initializer: ' + row.name)
        dtype, initial = original_type, None
        ref = object_copy._named_type(code, original_type)
        if ref is not None and ref[1].casefold() in types:
            mapped = types[ref[1].casefold()]
            if mapped['kind'] != 'structure':
                raise BridgeError('Module global type is not a copied structure: ' + ref[1])
            dtype = mapped['target'] + original_type[len(ref[1]):]
    else:
        scalar = scalar_descriptor(original_type)
        if scalar is None or scalar.code != code:
            raise BridgeError('Module global declaration has an unsupported type: ' + row.name)
        dtype, initial = original_type, row.initial_raw
    return dict(op='add', name=target, data_type=dtype, initial_value=initial, comment=row.comment)


def _group_objects(rows, group):
    items = [row for row in rows if row['module_group'] == group]
    sources = {Path(row['source']).stem.casefold(): row for row in items}
    if len(sources) != len(items) or any(row['kind'] not in KINDS for row in items):
        raise BridgeError('Module groups require distinct supported source objects.')
    return items, {source: dict(kind=row['kind'], target=Path(row['target']).stem) for source, row in sources.items()}


def bind_groups(project, root, files, groups, rows, candidates):
    globals_raw, globals_by_name = _global_tables(project, root, files)
    has_fbi = any(row.findtext('FileType') == '47' for row in root.findall('file'))
    instance_file, instance_raw, existing_instances = (
        _instance_table(project, root, files) if has_fbi else (None, None, []))
    instances_by_name = {row['name'].casefold(): row for row in existing_instances}
    if len(instances_by_name) != len(existing_instances) or globals_by_name.keys() & instances_by_name.keys():
        raise ConflictError('Ambiguous global FB instance or global variable namespace.')
    registered = {spelling.casefold(): spelling for row in root.findall('file')
                  for spelling in (row.findtext('Caption'), row.findtext('Alias')) if spelling}
    globals_symbols = {key: row.name for key, (_, row) in globals_by_name.items()}
    instance_symbols = {key: row['name'] for key, row in instances_by_name.items()}
    occupied = {**registered, **globals_symbols, **instance_symbols}
    for row in rows:
        name = Path(row['target']).stem
        require_new_identifier(name, existing_names=occupied.values())
        occupied[name.casefold()] = name

    global_ops, instance_ops, initial_ops = {}, [], []
    report = []
    for group in groups:
        items, types = _group_objects(rows, group['name'])
        globals_map = _map_declarations(group, 'globals', globals_by_name, occupied)
        instances_map = _map_declarations(group, 'instances', instances_by_name, occupied)
        symbols = {key: dict(kind='global', target=globals_map.get(key)) for key in globals_by_name}
        symbols.update({key: dict(kind='instance', target=instances_map.get(key)) for key in instances_by_name})
        callables = {key: data for key, data in types.items()
                     if data['kind'] in ('litest_subprogram', 'ld_subprogram', 'litest_fc')}
        if symbols.keys() & callables.keys():
            raise ConflictError('A copied callable is ambiguous with a global declaration.')
        symbols.update(callables)
        for row in items:
            target = row['target']
            candidates[target], review = object_copy.rebind_copy(candidates[target], row['kind'], types, symbols)
            row.update(review)
            for binding in row['embedded_bindings']:
                edited = review.get('embedded_source_hashes', {}).get(binding['target_reference'])
                if edited is not None:
                    binding['target_source_sha256'] = edited

        declarations, instances = [], []
        for source, target in globals_map.items():
            file, row = globals_by_name[source]
            operation = _global_copy(row, target, types)
            global_ops.setdefault(file, []).append(operation)
            if row.gvt_retention() is True:
                global_ops[file].append(dict(op='set', field='retention', name=target, expected=False, value=True))
            declarations.append(dict(source=row.name, target=target, file=file,
                                     source_type=row.document()['data_type'], target_type=operation['data_type'],
                                     source_device_address=row.metadata['device_address_text'], new_device_address=None))
        for source, target in instances_map.items():
            row = instances_by_name[source]
            block = row['type_text_raw']
            initial, comment = _instance_binding(row, row['name'], block)
            replacement = types.get(block.casefold(), dict(kind='litest_fb', target=block))
            if replacement['kind'] != 'litest_fb':
                raise BridgeError('Module instance must use a LiteST FB: ' + row['name'])
            dtype = replacement['target']
            instance_ops.append(dict(op='add', name=target, data_type=dtype, initial_value=None, comment=comment))
            if initial:
                initial_ops.append(dict(op='set', name=target, field='initial_value', expected='', value=initial))
            instances.append(dict(source=row['name'], target=target, file=instance_file,
                                  source_type=block, target_type=dtype, shared_type=dtype == block))
        report.append(dict(name=group['name'], objects=[row['target'] for row in items],
                           globals=declarations, instances=instances))
        if group.get('coil_operands'):
            report[-1]['coil_operands'] = _edit_coils(group, items, candidates)

    definitions = {Path(file).stem: raw for file, raw in candidates.items() if Path(file).suffix.lower() == '.stru'}
    fbs = {Path(file).stem: raw for file, raw in candidates.items() if Path(file).suffix.lower() == '.fb'}
    required_types = {op['data_type'].split('[', 1)[0] for ops in global_ops.values() for op in ops if op['op'] == 'add'}
    required_fbs = {op['data_type'] for op in instance_ops}
    for row in root.findall('file'):
        file = row.findtext('FileName') or ''
        kind = (row.findtext('FileType'), row.findtext('ProgType'))
        spelling = row.findtext('Caption')
        if kind == ('31', '3') and spelling in required_types:
            definitions[spelling] = _registered_file(project, files, {'file': file})
        elif kind == ('81', '7') and spelling in required_fbs:
            fbs[spelling] = _registered_file(project, files, {'file': file})
    for file, operations in global_ops.items():
        candidates[file] = offline_globals.rebuild(globals_raw[file], operations, definitions)
    if instance_ops:
        candidate = offline_instances.rebuild(instance_raw, instance_ops, fbs)
        candidates[instance_file] = offline_instances.rebuild(candidate, initial_ops) if initial_ops else candidate
    return report
