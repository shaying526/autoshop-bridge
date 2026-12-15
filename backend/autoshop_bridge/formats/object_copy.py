"""Copy and explicitly rebind observed registered object archives."""

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import fb, fc, offline_source, st, st_usage, structure, tables
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.formats.scalar_types import descriptor as scalar_descriptor
from tools.diagnostics.inspect_autoshop_ladder import inspect_program_bytes


def _named_copy(raw, offset, prefix, source_name, new_name):
    name = tables.string(source_name)
    if raw[:offset] != prefix or raw[offset:offset + len(name)] != name:
        raise BridgeError('Unsupported serialized object-name field for copy.')
    return raw[:offset] + tables.string(new_name) + raw[offset + len(name):]


def clone_native(raw, kind, source_name, new_name):
    if kind == 'litest_subprogram':
        st.parse(raw)
        if not st.is_archive_62(raw):
            raise BridgeError('Expected the observed 6.2 LiteST subprogram.')
        return raw
    if kind == 'ld_subprogram':
        inspect_program_bytes(raw, read_only_archive_62=True)
        if not st.is_archive_62(raw):
            raise BridgeError('Expected the observed 6.2 LD subprogram.')
        return raw
    if kind == 'structure':
        table = tables.parse(raw, 'stru')
        if table.name != source_name:
            raise BridgeError('Source structure name differs from its direct registration.')
        offset = table.count_offset - 4 - len(tables.string(source_name))
        candidate = _named_copy(raw, offset, structure._NEW_STRUCTURE_PREFIX, source_name, new_name)
        actual = tables.parse(candidate, 'stru')
        old_members = raw[table.count_offset:]
        if actual.name != new_name or candidate[actual.count_offset:] != old_members:
            raise BridgeError('Copied structure name or complete native members differ.')
        return candidate
    if kind == 'litest_fc':
        original = fc.parse(raw)
        if not original.program_name:
            # The observed empty FC has no internal name field until first save.
            return raw
        parse, prefix = fc.parse, fc._OUTER_62
    elif kind == 'litest_fb':
        parse, prefix = fb.parse, fb._NEW_OUTER
        original = parse(raw)
    elif kind == 'ld_fb':
        parse, prefix = fb.parse_ladder_declarations, fb._NEW_OUTER
        original = parse(raw)
    else:
        raise BridgeError('Unsupported native object kind for copy: ' + str(kind))
    if (original.program_name != source_name
            or not st.is_archive_62(raw[original.inner_offset:])):
        raise BridgeError('Expected a named registered 6.2 body for copy.')
    candidate = _named_copy(raw, original.variable_header_offset, prefix, source_name, new_name)
    actual = parse(candidate)
    old_tail = original.variable_header_offset + len(tables.string(source_name))
    new_tail = actual.variable_header_offset + len(tables.string(new_name))
    if actual.program_name != new_name or candidate[new_tail:] != raw[old_tail:]:
        raise BridgeError('Copied native declaration and body bytes differ.')
    return candidate


def _declarations(raw, kind):
    if kind == 'ld_fb':
        return fb.parse_ladder_declarations(raw).variables
    if kind == 'structure':
        return tables.parse(raw, 'stru').rows
    if kind == 'litest_fb':
        return fb.parse(raw).variables
    if kind == 'litest_fc':
        return fc.parse(raw).variables
    return ()


def _named_type(code, text):
    if code == 128:
        array = array_descriptor(text)
        return ('structure', array.element_type) if array and scalar_descriptor(array.element_type) is None else None
    if code in (64, 256):
        return ('structure' if code == 64 else 'litest_fb', text)
    return None


def rebind_copy(raw, kind, types, symbols):
    """Rebind declaration type names and exact source operands in a new copy."""
    declarations = _declarations(raw, kind)
    patches, bindings, shared_types = [], [], []
    for row in declarations:
        reference = _named_type(row.type_code, row.type_text)
        if reference is None:
            continue
        expected_kind, name = reference
        binding = types.get(name.casefold())
        if binding is None:
            shared_types.append(dict(declaration=row.name, type=name))
            continue
        if binding['kind'] != expected_kind:
            raise BridgeError('Module declaration type and copied object kind differ: ' + name)
        target = binding['target']
        if row.type_code == 256 and row.type_text == row.type_text.upper():
            target = target.upper()
        value = target + row.type_text[len(name):] if row.type_code == 128 else target
        start = row.start if kind == 'structure' else row.offset
        old = tables.string(row.type_text)
        if raw[start:start+len(old)] != old:
            raise BridgeError('Module declaration type span is unsupported: ' + row.name)
        patches.append((start, start+len(old), tables.string(value)))
        bindings.append(dict(declaration=row.name, before=row.type_text, after=value))
    for start, end, new in reversed(patches):
        raw = raw[:start] + new + raw[end:]
    actual = _declarations(raw, kind)
    expected = {row['declaration']: row['after'] for row in bindings}
    fields = ('name', 'comment', 'type_code', 'initial_raw', 'fields', 'metadata')
    if len(actual) != len(declarations) or any(
            any(getattr(before, field, None) != getattr(after, field, None) for field in fields)
            or after.type_text != expected.get(before.name, before.type_text)
            for before, after in zip(declarations, actual)):
        raise BridgeError('Module declaration rebinding changed a protected record.')
    detail = dict(type_bindings=bindings, shared_types=shared_types, source_bindings=[], shared_calls=[], shared_symbols=[])
    if kind == 'structure':
        return raw, detail
    if kind in ('ld_subprogram', 'ld_fb'):
        return _rebind_ladder(raw, kind, detail, types, symbols, {row.name.casefold() for row in declarations})
    parser, rebuild, profile = {
        'litest_subprogram': (st.parse, offline_source.rebuild_fold_row_st, offline_source.ST_FOLD_ROWS_V1),
        'litest_fb': (fb.parse, offline_source.rebuild_preserved_row_fb, offline_source.FB_PRESERVE_ROWS_V1),
        'litest_fc': (fc.parse, offline_source.rebuild_zero_row_fc, offline_source.FC_ZERO_ROWS_V1),
    }[kind]
    text = parser(raw).source.decode('utf-8')
    changed, source_report = rebind_source(text, symbols, {row.name.casefold() for row in declarations})
    detail.update(source_report)
    if changed != text:
        updated = rebuild(raw, changed.encode('utf-8'), profile=profile)
        if parser(updated).source.decode('utf-8') != changed:
            raise BridgeError('Copied module source rebinding failed complete readback.')
        raw = updated
    return raw, detail


def _rebind_ladder(raw, kind, report, types, symbols, local):
    """Use verified native operations for ordinary CALL and embedded ST only."""
    from autoshop_bridge.formats import ladder_network
    from tools.diagnostics.inspect_autoshop_ladder import inspect_bytes

    is_fb = kind == 'ld_fb'
    graph = inspect_bytes(raw, allow_archive_62=True) if is_fb else inspect_program_bytes(raw, read_only_archive_62=True)
    mapped = {key for key, value in symbols.items() if value['target'] is not None} | set(types)
    report['embedded_source_hashes'] = {}
    for node in graph['elements']:
        anchor = dict(network=node['network_marker_ordinal'], element_id=node['id'])
        embedded = node.get('embedded_st')
        if embedded:
            text, inner = rebind_source(embedded['source'], symbols, local)
            for key, rows in inner.items():
                report[key].extend(dict(item, **anchor, reference=embedded['reference']) for item in rows)
            if text != embedded['source']:
                request = dict(op='replace_embedded_st', **anchor, reference=embedded['reference'],
                               expected_source_sha256=embedded['source_sha256'], source=text)
                raw, _ = ladder_network.replace_embedded_st(raw, request, fb=is_fb)
                from autoshop_bridge.storage import sha256
                report['embedded_source_hashes'][embedded['reference']] = sha256(text.encode('utf-8'))
            continue
        text = node['text']
        if node['kind_raw'] == 5 and text.startswith('CALL '):
            name = text[5:]
            mapping = types.get(name.casefold())
            if mapping:
                if is_fb or mapping['kind'] not in ('litest_subprogram', 'ld_subprogram'):
                    raise BridgeError('Unsupported grouped CALL target or LD host: ' + text)
                request = dict(op='set_call_target', **anchor, expected=name, subprogram=mapping['target'])
                raw, _ = ladder_network.set_call_target(raw, request)
                report['source_bindings'].append(dict(**anchor, kind='ld_call', before=name, after=mapping['target']))
                continue
            report['shared_calls'].append(dict(**anchor, operand=text))
        if node['kind_raw'] == 15:
            report['shared_calls'].append(dict(**anchor, operand=text))
        if node['kind_raw'] != 11 and any(token.casefold() in mapped for token in st_usage.IDENT.findall(text)):
            raise BridgeError('Selected module binding requires an unsupported graphic operand edit: ' + text)
    return raw, report


def rebind_source(text, symbols, locals_):
    locations = [0, *(index+1 for index, char in enumerate(text) if char == '\n')]
    report = dict(source_bindings=[], shared_calls=[], shared_symbols=[])
    patches = []
    inline_variables = any(token.group().upper() in st_usage.VARIABLE_SECTIONS
                           for token in st_usage.TOKEN.finditer(st_usage.masked_source(text)))
    if inline_variables:
        raise BridgeError('Module source with inline VAR declarations requires explicit scope support.')
    for item in st_usage.source_accesses(text):
        name = item['names'][0]
        key = name.casefold()
        if key in locals_:
            continue
        binding = symbols.get(key)
        span = dict(line=item['line'], column=item['column'], operand=item['operand'])
        if binding is None:
            if item['call']:
                report['shared_calls'].append(span)
            continue
        if binding['target'] is None:
            report['shared_calls' if item['call'] else 'shared_symbols'].append(span)
            continue
        direct_call = binding['kind'] in ('litest_subprogram', 'ld_subprogram', 'litest_fc')
        if (direct_call and (not item['call'] or len(item['names']) != 1)
                or binding['kind'] == 'global' and item['call']
                or item['access_evidence'] == 'st_unbalanced_delimiters'):
            raise BridgeError('Unqualified module source reference: {} at {}:{}.'.format(
                item['operand'], item['line'], item['column']))
        offset = locations[item['line']-1] + item['column']-1
        if text[offset:offset+len(name)] != name:
            raise BridgeError('Module source position differs: ' + name)
        value = binding['target']
        if value.casefold() in locals_:
            raise BridgeError('Module replacement would be shadowed by a local declaration: ' + value)
        patches.append((offset, offset+len(name), value))
        report['source_bindings'].append(dict(span, before=name, after=value, kind=binding['kind']))
    for start, end, value in reversed(patches):
        text = text[:start] + value + text[end:]
    return text, report
