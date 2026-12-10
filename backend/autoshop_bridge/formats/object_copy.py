"""Copy a complete observed native body, changing only its serialized object name."""

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import fb, fc, st, structure, tables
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
