"""Read-only evidence for reviewing a GVT root rename on a closed project."""

from itertools import zip_longest
from pathlib import Path
import re

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats import gvt_monitor
from autoshop_bridge.projects import inventory, query
from autoshop_bridge.workflows import modbus_tcp
from autoshop_bridge.workflows.offline import _member


def _watch(directory, table, names, key):
    companion = Path(table).with_suffix('.csv').as_posix()
    try:
        path = _member(directory, companion)
    except FileNotFoundError:
        return dict(file=companion, status='missing')
    raw = inventory.bounded_read(path)
    result = dict(file=companion, sha256=storage.sha256(raw))
    try:
        blocks = gvt_monitor.blocks(raw, allow_empty=True, member_coordinates=True)
        differences, selected = [], []
        for ordinal, (name, block) in enumerate(zip_longest(names, blocks), 1):
            if name is None or not block:
                differences.append(dict(block=ordinal, expected=name, issue='extra_block' if name is None
                                        else 'missing_block' if block is None else 'empty_block'))
            for line, text in enumerate(block[:-1].split('\n') if block else (), 1):
                field, _ = gvt_monitor._member_fields(text)
                root = re.split(r'[.\[]', field, 1)[0]
                if root.casefold() == key:
                    selected.append(dict(block=ordinal, row=line, path=field))
                if name is not None and (field if line == 1 else root) != name:
                    differences.append(dict(block=ordinal, row=line, expected=name, observed=field,
                                            issue='header_mismatch' if line == 1 else 'member_root_mismatch'))
    except BridgeError as exc:
        return dict(result, status='unparsed', error=str(exc))
    return dict(result, status='mismatch' if differences else 'roots_match', block_count=len(blocks),
                mismatch_count=len(differences), mismatches=differences[:100],
                selected_count=len(selected), selected_rows=selected[:100], detail_limit=100)


def _mark_candidates(index, matches, key):
    catalog, declarations = index[:2]
    shadowed = {row['file'] for row in declarations
                if row['section'] == 'variables' and row['name'].casefold() == key}
    for file in {m['file'] for m in matches if m['section'] == 'network' and m['file'].lower().endswith('.fb')}:
        for _, diagram in query._ladder_diagrams(catalog, file):
            if any(row['name'].casefold() == key for row in diagram.get('variables') or ()):
                shadowed.add(file)
    for match in matches:
        match['binding_status'] = ('same_name_local_declaration' if match['file'] in shadowed
                                   else 'lexical_candidate')


def review(*, project, table, name, limit=20, offset=0):
    if not isinstance(name, str) or not name.isidentifier():
        raise BridgeError('Provide one existing GVT root name.')
    query.validate_query(name, 'accesses', limit, offset)
    key = name.casefold()
    index = query.build_index(project)
    catalog, declarations = index[:2]
    hcp = Path(catalog['project_file'])
    registration = catalog['registration_source']
    if registration['kind'] != 'hcp' or registration['possibly_stale']:
        raise BridgeError('Close the entire project and use the saved HCP.')
    globals_ = [d for d in declarations if d['section'] == 'globals']
    roots = [d for d in globals_ if d['name'].casefold() == key]
    if len(roots) != 1 or roots[0]['file'] != table or Path(table).suffix.lower() != '.gvt':
        raise BridgeError('Expected one unambiguous parsed GVT root in the specified registered file.')
    target = roots[0]
    try:
        usage = modbus_tcp._read_usage(hcp, {key: name})
    except FormatRejection as exc:
        if exc.code != 'modbus_tcp_config_missing':
            raise
        usage = dict(status='configuration_missing')
    else:
        if (usage['hcp_sha256'] != registration['sha256'] or len(usage['roots']) != 1
                or usage['roots'][0]['file'] != table or usage['roots'][0]['table_sha256'] != target['native_sha256']):
            raise BridgeError('Modbus TCP evidence differs from the indexed GVT root.')
    with modbus_tcp._projects(hcp) as ((locked_hcp,), locked):
        if locked_hcp != hcp or storage.sha256(locked[hcp]) != registration['sha256']:
            raise BridgeError('Project registration changed during impact review.')
        code = query.query_index(index, target['name'], 'accesses', limit, offset, cross_language=True)
        _mark_candidates(index, code['matches'], key)
        names = [d['name'] for d in globals_ if d['file'] == table]
        watch = _watch(hcp.parent, table, names, key)
        for item in catalog['files']:
            if item.get('sha256'):
                storage.assert_hash(Path(item['path']), item['sha256'])
        if 'config' in usage:
            storage.assert_hash(Path(usage['config']), usage['config_sha256'])
            for file, digest in usage['symbol_tables'].items():
                storage.assert_hash(_member(hcp.parent, file), digest)
        elif (hcp.parent/modbus_tcp.native.FILE_NAME).exists():
            raise BridgeError('Modbus TCP configuration appeared during review.')
        if watch != _watch(hcp.parent, table, names, key):
            raise BridgeError('Monitor CSV changed during review.')
    return dict(schema=1, status='gvt_rename_impact', read_only=True, coverage='partial', target=target,
                project=str(hcp), code=code, modbus_tcp=usage, monitor=watch,
                automatic_reference_updates=False, compiler_resolved=False,
                limitations=['Code hits may include local names and function calls with the same spelling.',
                             'Device address overlaps are separate from explicit symbol references.',
                             'Monitor checks cover root names and order only. Unparsed files and indirect uses '
                             'can hide references. Absence of matches cannot establish rename safety.'])
