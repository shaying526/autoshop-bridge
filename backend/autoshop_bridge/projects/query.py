"""Conservative declaration and lexical queries over disk and optional captured bodies.

This is a source navigator, not an IEC compiler. Every match carries evidence;
unresolved scopes and unsupported layouts remain visible in the result.
"""

import json
import re
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.native import parse
from autoshop_bridge.formats.st_usage import IDENT, masked_source, named_call_arguments, source_accesses
from autoshop_bridge.projects.inventory import scan
from autoshop_bridge.workflows.source import bounded_int, clipped
from autoshop_bridge.storage import assert_hash, sha256

TOKEN = re.compile(r"[^\W\d]\w*|:=|=>|[.()\[\],;]|\S", re.UNICODE)
ACCESS_RELATIONS = ('accesses', 'reads', 'writes')
RELATIONS = (
    "definitions",
    "references",
    "type-users",
    "dependencies",
    "callers",
    "impact",
    "instances",
) + ACCESS_RELATIONS
_LD_INDEX = r'(?:\[\s*(?:[0-9]+|[^\W\d]\w*)(?:\s*,\s*(?:[0-9]+|[^\W\d]\w*))*\s*\])?'
_LD_PATH_PART = IDENT.pattern + _LD_INDEX
_LD_OPERAND = re.compile(rf'{_LD_PATH_PART}(?:\.{_LD_PATH_PART})*')


def source_chains(text):
    tokens = list(TOKEN.finditer(masked_source(text)))
    for index, token in enumerate(tokens):
        if not IDENT.fullmatch(token.group()) or (
            index and tokens[index - 1].group() == "."
        ):
            continue
        names, cursor = [token.group()], index + 1
        while cursor < len(tokens):
            if tokens[cursor].group() == "[":
                depth, cursor = 1, cursor + 1
                while cursor < len(tokens) and depth:
                    value = tokens[cursor].group()
                    depth += (value == "[") - (value == "]")
                    cursor += 1
                if depth:
                    break
            elif (
                tokens[cursor].group() == "."
                and cursor + 1 < len(tokens)
                and IDENT.fullmatch(tokens[cursor + 1].group())
            ):
                names.append(tokens[cursor + 1].group())
                cursor += 2
            else:
                break
        # Named call arguments are parameter labels, not variable references.
        if (
            len(names) == 1
            and cursor < len(tokens)
            and tokens[cursor].group() in (":=", "=>")
            and index
            and tokens[index - 1].group() in ("(", ",")
        ):
            continue
        start = token.start()
        line = text.count("\n", 0, start) + 1
        yield dict(
            names=names,
            line=line,
            column=start - text.rfind("\n", 0, start),
            call=cursor < len(tokens) and tokens[cursor].group() == "(",
        )


def _declaration(common, row, section):
    return dict(common, symbol=common['owner'] + '.' + row['name'], name=row['name'],
                kind={'members': 'member', 'instances': 'function_block_instance'}.get(section, 'variable'),
                section=section, data_type=row.get('data_type'),
                type_reference=row.get('type_text_raw') or row.get('data_type'),
                type_code=row.get('type_code'), category=row.get('category'), comment=row.get('comment'))


def build_index(project):
    inventory = scan(project, allow_readonly_tail=True)
    declarations, sources, unsupported = [], [], []
    for item in inventory["files"]:
        if item.get("status") != "parsed":
            unsupported.append(
                dict(
                    file=item.get("file"),
                    kind=item.get("kind"),
                    reason=item.get("error", item.get("reason", item.get("status"))),
                    **{
                        key: item[key]
                        for key in ("language", "language_evidence")
                        if key in item
                    },
                )
            )
            continue
        file, owner = item["file"], item["name"] or Path(item["file"]).stem
        raw = Path(item["path"]).read_bytes()
        if sha256(raw) != item["sha256"]:
            raise BridgeError("Project changed during indexing; scan again.")
        common = dict(file=file, owner=owner, native_sha256=item["sha256"])
        kind = item["kind"]
        if kind in ("st_program", "function_block", "function", "structure"):
            declarations.append(
                dict(
                    common,
                    symbol=owner,
                    name=owner,
                    kind=kind,
                    section="registration",
                    data_type=None,
                )
            )
        if kind in ("function_block", "function"):
            rows, section = item["variables"]["variables"], "variables"
        elif kind == "structure":
            rows, section = item["structure"]["members"], "members"
        elif kind == "global_variables":
            rows, section = item["table"]["rows"], "globals"
        elif kind == "function_block_instances":
            rows, section = item["instances"]["instances"], "instances"
        else:
            rows, section = [], None
        declarations.extend(_declaration(common, row, section) for row in rows)
        if kind in ("st_program", "function_block", "function"):
            sources.append(
                dict(
                    common,
                    text=parse(raw, Path(file).suffix.lower()[1:]).source.decode(
                        "utf-8"
                    ),
                )
            )
    stamp = dict(
        registration=inventory["registration_source"]["sha256"],
        files=sorted((x.get("file"), x.get("sha256")) for x in inventory["files"]),
    )
    return (
        inventory,
        declarations,
        sources,
        unsupported,
        sha256(json.dumps(stamp, sort_keys=True).encode()),
    )


def _selected_operand(text, start, end):
    """Use only complete code tokens. Keep the member path but omit index values."""
    from autoshop_bridge.formats.st_usage import TOKEN as usage_token

    lines = [0, *(m.end() for m in re.finditer('\n', text))]
    for occurrence in source_accesses(text):
        base = lines[occurrence['line'] - 1] + occurrence['column'] - 1
        operand = occurrence['operand']
        if not base <= start <= end <= base + len(operand):
            continue
        if start == base and end == base + len(operand):
            return '.'.join(occurrence['names'])
        depth, path = 0, []
        for token in usage_token.finditer(masked_source(operand)):
            value = token.group()
            depth += (value == '[') - (value == ']')
            if depth or not IDENT.fullmatch(value):
                continue
            path.append(value)
            first, last = base + token.start(), base + token.end()
            if (start == first and end == last) or (start == end and first <= start <= last):
                return '.'.join(path)
    raise BridgeError('Select one complete ST operand or put the caret on a code identifier.')


def _captured_origin(index, snapshot, position_file, expected):
    from autoshop_bridge.windows.session import assert_native_variables
    from autoshop_bridge.workflows.editor_positions import _body_binding, _load_position, _source_point

    inventory, _, sources, _, disk_digest = index
    identity = snapshot.get('draft_identity')
    target = Path(snapshot['target'])
    root = Path(inventory['project'])
    matches = [s for s in sources if root / s['file'] == target and s['owner'] == snapshot['program']]
    if (Path(snapshot['project']) != root or len(matches) != 1 or not isinstance(identity, dict)
            or any(type(value) is not int or value <= 0 for value in
                   (snapshot.get('pid'), identity.get('document'), identity.get('editor')))
            or not re.fullmatch('[a-f0-9]{64}', str(identity.get('registration_receipt_sha256')))):
        raise BridgeError('Expected an editor-read --draft snapshot for one registered ST body in this project.')
    source = matches[0]
    try:
        body = snapshot['source'].encode('utf-8')
    except UnicodeError as exc:
        raise BridgeError('Invalid draft UTF-8 source.') from exc
    digest = sha256(body)
    if (source['native_sha256'] != snapshot['native_sha256'] or digest != snapshot.get('source_sha256')
            or sha256(source['text'].encode('utf-8')) != snapshot.get('saved_source_sha256')):
        raise BridgeError('Draft source or its saved native baseline differs.')
    raw = assert_hash(target, source['native_sha256'])
    rows = snapshot['variables']
    if target.suffix.lower() in ('.fb', '.fc'):
        if rows is None or any(not isinstance(row, dict) or not {'name','category','data_type','comment'} <= row.keys()
                               for row in rows):
            raise BridgeError('Expected the matching FB or FC declaration grid.')
        try:
            assert_native_variables(parse(raw, target.suffix.lower()[1:]), rows)
        except KeyError as exc:
            raise BridgeError('Incomplete captured FB or FC declaration grid.') from exc
    elif rows is not None:
        raise BridgeError('Unexpected declarations in a plain ST draft.')
    origin = dict(file=source['file'], owner=source['owner'], native_sha256=source['native_sha256'],
                  saved_source_sha256=snapshot['saved_source_sha256'], source_sha256=digest,
                  modified=snapshot['modified'], registration_receipt_sha256=identity['registration_receipt_sha256'])
    if position_file is not None:
        pos = _load_position(position_file, expected)
        if (pos['kind'] != 'body' or pos['program'] != source['owner'] or pos['identity'].get('pid') != snapshot['pid']
                or Path(pos['project']) != Path(inventory['project_file']) or root / pos['file'] != target
                or pos['native_sha256'] != source['native_sha256'] or pos['document'] != identity['document']
                or pos['control'] != identity['editor']
                or pos['registration_receipt_sha256'] != identity['registration_receipt_sha256']
                or any(pos.get(k) != value for k, value in _body_binding(snapshot).items())):
            raise BridgeError('Captured selection differs from the draft snapshot.')
        view = pos['view']
        if _source_point(body, view['caret']) != (view['line'], view['column']):
            raise BridgeError('Caret coordinates differ from the draft.')
        _source_point(body, view['anchor'])
        first, last = sorted((view['anchor'], view['caret']))
        symbol = _selected_operand(snapshot['source'], len(body[:first].decode()), len(body[:last].decode()))
        origin.update(symbol=symbol, position_sha256=expected, anchor=view['anchor'], caret=view['caret'])
    combined = sha256(json.dumps([disk_digest, source['file'], digest]).encode())
    replaced = [dict(item, text=snapshot['source']) if item is source else item for item in sources]
    return (*index[:2], replaced, index[3], combined), origin


def code_query(project, symbol, relation="definitions", limit=20, offset=0, *, include_ladder_calls=False,
               snapshot_file=None, position_file=None, expect_position_sha256=None, cross_language=False,
               registration_baseline=None, pid=None):
    if position_file is not None:
        if snapshot_file is None or symbol is not None or not expect_position_sha256:
            raise BridgeError('A captured position requires a draft snapshot and its expected position SHA-256 instead of --symbol.')
    else:
        if expect_position_sha256 is not None:
            raise BridgeError('Expected position SHA-256 requires a position file.')
        validate_query(symbol, relation, limit, offset)
    if cross_language and relation not in (*ACCESS_RELATIONS, 'references', 'callers'):
        raise BridgeError('Cross-language summary requires references, callers, accesses, reads or writes.')
    if include_ladder_calls and relation != 'callers':
        raise BridgeError('include_ladder_calls requires the callers relation.')
    from contextlib import nullcontext
    from autoshop_bridge.windows.session import load_editor_snapshot
    snapshot = load_editor_snapshot(snapshot_file) if snapshot_file is not None else None
    context = nullcontext()
    if registration_baseline is not None:
        if snapshot is None or type(pid) is not int or pid <= 0:
            raise BridgeError('Open project queries require a captured snapshot and its positive PID.')
        from autoshop_bridge.windows.project_registration import bound_draft_scope
        scope = bound_draft_scope(registration_baseline, snapshot, pid)
        if Path(project).resolve() not in (scope.hcp, scope.hcp.parent):
            raise BridgeError('Query project differs from the captured registration baseline.')
        context = scope.entered(allow_draft=True)
    elif pid is not None:
        raise BridgeError('An explicit PID requires a project registration baseline.')
    with context:
        return _body_query(project, symbol, relation, limit, offset, include_ladder_calls, snapshot,
                           position_file, expect_position_sha256, cross_language)


def _body_query(project, symbol, relation, limit, offset, include_ladder_calls, snapshot,
                position_file, expect_position_sha256, cross_language):
    index = build_index(project)
    if snapshot is not None:
        index, origin = _captured_origin(index, snapshot, position_file, expect_position_sha256)
        symbol = origin.get('symbol', symbol)
    result = query_index(index, symbol, relation, limit, offset, cross_language=cross_language,
                         include_ladder_calls=include_ladder_calls or (cross_language and relation == 'callers'))
    if snapshot is not None:
        result.update(source='disk_with_captured_body', captured_body=origin)
        result['limitations'][0] = 'Only the supplied ST body snapshot is overlaid. Other live buffers are not searched.'
        for item in result['matches']:
            if item['file'] == origin['file'] and item['section'] == 'source':
                item.update(source='captured_body', source_sha256=origin['source_sha256'])
            else:
                item.update(source='disk')
    return result


def validate_query(symbol, relation, limit, offset):
    if (
        not isinstance(symbol, str)
        or len(symbol) > 512
        or not all(IDENT.fullmatch(x) for x in symbol.split("."))
    ):
        raise BridgeError(
            "Symbol must be a dot-qualified identifier, not an expression."
        )
    if relation not in RELATIONS:
        raise BridgeError("Unsupported code relation.")
    bounded_int(limit, 1, 100, "limit")
    bounded_int(offset, 0, 100000, "offset")


def _ladder_diagrams(inventory, file_filter, *, owner_key=None, skipped=None):
    from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes, inspect_program_bytes

    for item in inventory.get('files', ()):
        name = item.get('file') or ''
        kind = Path(name).suffix.lower()
        owner = item.get('name') or Path(name).stem
        if ((file_filter is not None and name != file_filter)
                or (kind != '.ld' and not (kind == '.fb' and item.get('language') == 'LD'))
                or (owner_key is not None and owner.casefold() != owner_key)):
            continue
        if not item.get('sha256'):
            if skipped is not None:
                skipped.append(dict(file=name, reason=item.get('error') or item.get('reason') or 'missing_native_hash'))
            continue
        raw = assert_hash(Path(item['path']), item['sha256'])
        try:
            diagram = (inspect_program_bytes(raw, read_only_archive_62=True) if kind == '.ld'
                       else inspect_bytes(raw, allow_archive_62=True))
        except BridgeError as exc:
            if skipped is not None:
                skipped.append(dict(file=name, reason=str(exc)))
            continue
        base = dict(file=name, owner=owner, native_sha256=item['sha256'], section='network')
        yield base, diagram


def _ladder_elements(base, diagram):
    elements = sorted(diagram['elements'], key=lambda node: (node['row_raw'], node['column_raw'], node['id']))
    for node in elements:
        ordinal = node.get('network_marker_ordinal')
        if type(ordinal) is int and 1 <= ordinal <= len(diagram['networks']):
            yield node, dict(base, network=ordinal, element_id=node['id'],
                             grid_row=node['row_raw'] + 1, grid_column=node['column_raw'] + 1)


def _ladder_positions(inventory, symbol, relation, file_filter, *, call_coverage=None, declarations=()):
    matches = []
    key = symbol.casefold()
    skipped = call_coverage['ladder_files_skipped'] if call_coverage is not None else None
    for base, diagram in _ladder_diagrams(inventory, file_filter,
                                         owner_key=key if relation == 'definitions' else None, skipped=skipped):
        if call_coverage is not None:
            call_coverage['ladder_files_scanned'].append(base['file'])
        if relation == 'definitions':
            if diagram['networks']:
                owner = base['owner']
                matches.append(dict(base, symbol=owner, name=owner, network=1, evidence='native_ld_definition'))
            continue
        visible = declarations
        if call_coverage is not None and diagram.get('variables'):
            visible = [*declarations, *(_declaration(base, row, 'variables') for row in diagram['variables'])]
        for node, position in _ladder_elements(base, diagram):
            if relation == 'callers':
                action, _, target = node['text'].partition(' ')
                if (node['kind_raw'] == 5 and node['layout_u16_raw'] == 2 and action == 'CALL'
                        and target.isidentifier() and target.casefold() == key):
                    matches.append(dict(position, expression=target, evidence='native_ld_call', relation='call_candidate'))
                elif call_coverage is not None and node['kind_raw'] == 15:
                    block = node['block']
                    target, instance = block['name'], block['instance_name']
                    if key == target.casefold():
                        matched_by = 'target'
                    elif key in (instance.casefold(), (base['owner'] + '.' + instance).casefold()):
                        matched_by = 'instance'
                    else:
                        continue
                    matches.append(dict(position, expression=instance, target=target, instance=instance,
                                        matched_by=matched_by, pins=block['pins'], evidence='native_ld_project_fb_call',
                                        relation='call_candidate'))
                elif call_coverage is not None and node.get('embedded_st'):
                    embedded = node['embedded_st']
                    source = dict(base, text=embedded['source'])
                    for match in _source_matches(source, visible, key, 'callers', include_call_arguments=True):
                        matches.append(dict(match, **position, embedded_reference=embedded['reference'],
                                            embedded_source_sha256=embedded['source_sha256']))
            elif (node['kind_raw'] in (0, 1, 6) and node['layout_u16_raw'] in (1, 2)
                  and node['text'].casefold() == key):
                matches.append(dict(position, expression=node['text'], evidence='native_ld_operand', relation='reference'))
    return matches


def _operand_roles(node):
    kind, text = node['kind_raw'], node['text']
    if node['layout_u16_raw'] in (1, 2):
        if kind in (0, 1, 2, 3):
            yield text, 'read', 'native_ld_contact', {}
        elif kind == 6:
            yield text, 'write', 'native_ld_coil', {}
        elif kind == 5:
            action, _, operand = text.partition(' ')
            if action in ('SET', 'RST'):
                yield operand, 'write', 'native_ld_latching_coil', dict(instruction=action)
    block = node.get('block')
    if block:
        for pin in block['pins']:
            role = {0: 'read', 1: 'write', 2: 'read_write'}.get(pin['direction_code'])
            if role:
                yield pin['actual'], role, 'native_ld_pin_direction', dict(block=block['name'], pin=pin['name'])


def _ladder_accesses(inventory, declarations, key, file_filter, *, skipped=None, references=False):
    matches, files = [], []
    for base, diagram in _ladder_diagrams(inventory, file_filter, skipped=skipped):
        files.append(base['file'])
        visible = declarations
        if skipped is not None and diagram.get('variables'):
            visible = [*declarations, *(_declaration(base, row, 'variables') for row in diagram['variables'])]
        for node, position in _ladder_elements(base, diagram):
            if references:
                action, _, target = node['text'].partition(' ')
                if (node['kind_raw'] == 5 and node['layout_u16_raw'] == 2 and action == 'CALL'
                        and target.casefold() == key):
                    matches.append(dict(position, expression=target, relation='call_candidate', evidence='native_ld_call'))
                block = node.get('block')
                if block and node['kind_raw'] == 15:
                    instance = block.get('instance_name', '')
                    if key in (block['name'].casefold(), instance.casefold(), (base['owner']+'.'+instance).casefold()):
                        matches.append(dict(position, expression=instance, target=block['name'], relation='call_candidate',
                                            evidence='native_ld_project_fb_call'))
            for operand, access, evidence, details in _operand_roles(node):
                if not _LD_OPERAND.fullmatch(operand):
                    continue
                path = re.sub(r'\[[^]]+\]', '', operand).casefold()
                if key in (path, path.split('.')[0]):
                    matches.append(dict(position, expression=operand, relation='reference', evidence=evidence,
                                        access=access, access_evidence=evidence, **details))
                if any(key == subscript.casefold() for group in re.findall(r'\[([^]]+)\]', operand)
                       for subscript in re.findall(IDENT, group)):
                    matches.append(dict(position, expression=operand, relation='reference', evidence='native_ld_operand',
                                        access='read', access_evidence='native_ld_array_index', **details))
            embedded = node.get('embedded_st')
            if embedded:
                src = dict(base, text=embedded['source'])
                for match in _source_matches(src, visible, key, 'accesses'):
                    matches.append(dict(match, **position, embedded_reference=embedded['reference'],
                                        embedded_source_sha256=embedded['source_sha256']))
    return matches, files


def _bindings(name, local, globals_):
    key = name.casefold()
    return [row for row in local if row['name'].casefold() == key] or [
        row for row in globals_ if row['name'].casefold() == key]


def _parameter_role(occurrence, declarations, local, globals_):
    if occurrence['access_evidence'] != 'st_argument_direction_unresolved' or not occurrence.get('parameter'):
        return occurrence['access'], occurrence['access_evidence']
    callee = occurrence['callee']
    if len(callee) != 1:
        return occurrence['access'], occurrence['access_evidence']
    matches = _bindings(callee[0], local, globals_)
    if len(matches) > 1:
        return occurrence['access'], occurrence['access_evidence']
    name = (matches[0].get('type_reference') or '').casefold() if matches else callee[0].casefold()
    expected_kind = 'function_block' if matches else 'function'
    owners = [row for row in declarations if row['section'] == 'registration' and row['kind'] == expected_kind
              and row['owner'].casefold() == name]
    if len(owners) != 1:
        return occurrence['access'], occurrence['access_evidence']
    params = [row for row in declarations if row['section'] == 'variables' and row['file'] == owners[0]['file']
              and row['name'].casefold() == occurrence['parameter'].casefold()]
    if len(params) == 1 and params[0].get('category') == 'IN':
        return 'read', 'st_registered_input_parameter'
    if len(params) == 1 and params[0].get('category') == 'INOUT' and occurrence['direct_lvalue']:
        return 'read_write', 'st_registered_inout_parameter'
    return occurrence['access'], occurrence['access_evidence']


def _source_matches(source, declarations, key, relation, *, include_call_arguments=False):
    access_query = relation in ACCESS_RELATIONS
    local = [row for row in declarations if row['owner'] == source['owner'] and row['section'] == 'variables']
    globals_ = [row for row in declarations if row['section'] in ('globals', 'instances')]
    parse_source = source_accesses if access_query else source_chains
    lines = source['text'].split('\n')
    arguments = named_call_arguments(source['text']) if include_call_arguments else {}
    for occurrence in parse_source(source['text']):
        names = occurrence['names']
        root = names[0].casefold()
        binding = _bindings(names[0], local, globals_)
        expression = '.'.join(names)
        targets = {expression.casefold(), source['owner'].casefold() + '.' + root}
        if access_query:
            targets.add(root)
        evidence = 'lexical_candidate'
        if len(binding) == 1:
            item = binding[0]
            targets.add(item['symbol'].casefold())
            type_name = item.get('type_reference')
            for member in names[1:]:
                if not type_name:
                    break
                if access_query:
                    type_name = type_name.split('[', 1)[0]
                qualified = (type_name + '.' + member).casefold()
                declared = [row for row in declarations if row['symbol'].casefold() == qualified
                            and row['section'] in ('members', 'variables')]
                if not access_query or len(declared) == 1:
                    targets.add(qualified)
                if len(declared) != 1:
                    break
                type_name = declared[0].get('type_reference')
            else:
                if len(names) == 1:
                    evidence = 'scoped_identifier'
                elif access_query:
                    evidence = 'scoped_member_path'
            if occurrence['call'] and len(names) == 1 and type_name:
                targets.add(type_name.casefold())
        if key not in targets or (relation == 'callers' and not occurrence['call']):
            continue
        loc = dict(file=source['file'], owner=source['owner'], native_sha256=source['native_sha256'],
                   section='source', line=occurrence['line'], column=occurrence['column'], expression=expression,
                   evidence=evidence, relation='call_candidate' if occurrence['call'] else 'reference',
                   snippet=clipped(lines[occurrence['line'] - 1].rstrip('\r')))
        position = occurrence['line'], occurrence['column']
        if position in arguments:
            loc['named_arguments'] = [dict(argument, actual=clipped(argument['actual']))
                                      for argument in arguments[position]]
        if access_query:
            access, access_evidence = _parameter_role(occurrence, declarations, local, globals_)
            operand = clipped(occurrence['operand'])
            loc.update(access=access, access_evidence=access_evidence, operand=operand['text'])
            if operand['truncated']:
                loc['operand_truncated'] = True
            if occurrence.get('callee'):
                loc.update(callee='.'.join(occurrence['callee']), parameter=occurrence.get('parameter'))
        yield loc


def query_index(index, symbol, relation="definitions", limit=20, offset=0, *, file_filter=None,
                include_ladder_positions=False, include_ladder_calls=False, cross_language=False):
    validate_query(symbol, relation, limit, offset)
    inventory, declarations, sources, unsupported, digest = index
    key = symbol.casefold()
    results = []
    if relation == "definitions":
        candidates = [d for d in declarations if file_filter is None or d['file'] == file_filter]
        exact = [d for d in candidates if d['symbol'].casefold() == key]
        definitions = exact or [d for d in candidates if d['name'].casefold() == key]
        results = [dict(d, evidence="parsed_declaration") for d in definitions]
    elif relation == "instances":
        results = [
            dict(d, evidence="parsed_instance_record")
            for d in declarations
            if d["section"] == "instances"
            and (d.get("type_reference") or "").casefold() == key
        ]
    elif relation == "type-users":
        results = [
            dict(d, evidence="parsed_type_reference")
            for d in declarations
            if (d.get("type_reference") or "").casefold() == key
        ]
    elif relation == "dependencies":
        results = [
            dict(d, evidence="parsed_type_reference")
            for d in declarations
            if d["owner"].casefold() == key and d.get("type_reference")
        ]
    else:
        if relation == "impact":
            results.extend(
                dict(d, evidence="parsed_type_reference")
                for d in declarations
                if (d.get("type_reference") or "").casefold() == key
            )
        for source in sources:
            if file_filter is None or source['file'] == file_filter:
                results.extend(_source_matches(source, declarations, key, relation,
                                               include_call_arguments=include_ladder_calls))
    extra = {}
    if include_ladder_calls and relation == 'callers':
        extra.update(ladder_files_scanned=[], ladder_files_skipped=[])
        results.extend(_ladder_positions(inventory, symbol, relation, file_filter,
                                         call_coverage=extra, declarations=declarations))
    elif include_ladder_positions and relation in ('definitions', 'references', 'callers'):
        results.extend(_ladder_positions(inventory, symbol, relation, file_filter))
    if file_filter is not None:
        results = [item for item in results if item['file'] == file_filter]
    if relation in ACCESS_RELATIONS or (cross_language and relation == 'references'):
        skipped = [] if cross_language else None
        ladder, scanned = _ladder_accesses(inventory, declarations, key, file_filter, skipped=skipped,
                                           references=relation == 'references')
        results.extend(ladder)
        extra['ladder_files_scanned'] = scanned
        if cross_language:
            extra['ladder_files_skipped'] = skipped
    if relation in ACCESS_RELATIONS:
        directions = ('read', 'write', 'read_write', 'unresolved')
        extra.update(access_counts={role: sum(item['access'] == role for item in results) for role in directions},
                     access_scope='explicit_operand_positions_and_verified_parameter_directions')
        if relation != 'accesses':
            selected = {'reads': 'read', 'writes': 'write'}[relation]
            results = [item for item in results if item['access'] in (selected, 'read_write')]
    if cross_language:
        counts = dict(st=0, litest_fb=0, litest_fc=0, ld=0, ld_fb=0, embedded_st=0)
        for row in results:
            suffix = Path(row['file']).suffix.lower()
            if 'embedded_reference' in row:
                location = 'embedded_st'
            elif row['section'] == 'network':
                location = 'ld_fb' if suffix == '.fb' else 'ld'
            else:
                location = {'.fb': 'litest_fb', '.fc': 'litest_fc'}.get(suffix, 'st')
            row['location_kind'] = location
            counts[location] += 1
        extra.update(location_counts=counts, st_files_scanned=[s['file'] for s in sources])
        unsupported = [u for u in unsupported if u.get('file') not in extra['ladder_files_scanned']]
    return dict(
        status="code_query",
        schema=1,
        source="disk",
        read_only=True,
        relation=relation,
        symbol=symbol,
        project=inventory["project"],
        index_sha256=digest,
        registration_source=inventory["registration_source"],
        coverage="partial",
        total_matches=len(results),
        offset=offset,
        limit=limit,
        next_offset=offset + limit if offset + limit < len(results) else None,
        matches=results[offset : offset + limit],
        unsupported_count=len(unsupported),
        unsupported_program_objects=[
            u
            for u in unsupported
            if u["kind"]
            in (
                "function_block",
                "st_program",
                "structure",
                "global_variables",
                "system_variables",
                "function_block_instances",
                "function_instances_pending",
                "function_pending",
                "function",
                "ladder_pending",
            )
            or Path(u.get("file") or "").suffix.lower() in (".fbi", ".fci")
        ][:10],
        limitations=[
            "Disk snapshot excludes unsaved editor buffers.",
            "Lexical/call candidates are not compiler-resolved semantic references.",
            "Only parsed declarations and direct type/member relationships are resolved.",
            "Supported FBI record segments are read-only; surrounding archive metadata is opaque.",
            "ST-local declaration scopes and unsupported instance layouts are not yet parsed.",
            "Impact is a direct candidate list, not a complete transitive proof.",
        ] + (['Indirect effects through calls, unresolved argument directions and runtime aliasing are not inferred.']
             if relation in ACCESS_RELATIONS else [])
          + (['Ladder caller coverage depends on decoded diagrams; LiteST argument labels are lexical evidence.']
             if include_ladder_calls and relation == 'callers' else []),
        **extra,
    )


def code_context(project, symbol, max_items=20):
    """One disk index, a shared bounded budget for an AI's first inspection."""
    bounded_int(max_items, 1, 100, "max_items")
    validate_query(symbol, "definitions", 1, 0)
    index = build_index(project)
    relations = (
        "definitions",
        "dependencies",
        "instances",
        "callers",
        "references",
        "type-users",
    )
    per_relation = (max_items + len(relations) - 1) // len(relations)
    sections, remaining, common = {}, max_items, None
    for relation in relations:
        result = query_index(
            index, symbol, relation, max(1, min(per_relation, remaining))
        )
        if common is None:
            common = {
                key: result[key]
                for key in (
                    "schema",
                    "project",
                    "source",
                    "read_only",
                    "symbol",
                    "index_sha256",
                    "registration_source",
                    "coverage",
                    "limitations",
                    "unsupported_count",
                    "unsupported_program_objects",
                )
            }
        matches = result["matches"][:remaining]
        sections[relation] = dict(
            total_matches=result["total_matches"],
            matches=matches,
            next_offset=len(matches)
            if len(matches) < result["total_matches"]
            else None,
        )
        remaining -= len(matches)
    return dict(
        common,
        status="code_context",
        max_items=max_items,
        returned_items=max_items - remaining,
        sections=sections,
        complete=False,
        next_action="Use code-query with relation and next_offset for more items.",
    )
