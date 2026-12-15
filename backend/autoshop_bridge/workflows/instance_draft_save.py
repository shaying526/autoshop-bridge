"""Build and verify selection-save FBI records against the real editor grid."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import declaration_delete, fb, instances, offline_instances, tables
from autoshop_bridge.formats.offline_variables import FBInstanceType
from autoshop_bridge.projects import inventory, types
from autoshop_bridge.storage import assert_hash
from autoshop_bridge.windows import instance_session as ui
from autoshop_bridge.windows.instance_edit import _assert_initial_root


_ASSIGNMENT = re.compile(r'\s*(\w+)\s*:=')
_SCALAR = re.compile(r'[^,()]*')
_NUMBER = re.compile(r'[+-]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?', re.ASCII)


def capture(scope, adapter, native, initial_instances):
    rows = adapter.grid()
    old = {record['name'] for record in native['instances']}
    added_types = sorted({row['data_type'] for row in rows if row['name'] not in old})
    if added_types:
        context = types.ide_catalog(Path(adapter.project), added_types, fb_only=True)
        if any(context['types'].get(name, {}).get('code') != 256 for name in added_types):
            raise BridgeError('FBI draft addition requires an exact observed FB type.')
        types.check(context)
    value = dict(rows=rows, fbi_add_types=added_types)
    if initial_instances:
        if any(name not in {row['name'] for row in rows} for name in initial_instances):
            raise BridgeError('Requested FBI initializer instance is absent from the active table.')
        value['fbi_initializers'] = read_initializers(scope, adapter, rows, initial_instances)
        allow_strings = getattr(adapter, 'nested_string_initials_supported', False) is True
        for record in native['instances']:
            members = value['fbi_initializers'].get(record['name'])
            if members:
                leaves, branches = _member_paths(record['name'], members, allow_strings=allow_strings)
                if branches or any(ui.scalar_descriptor(row['data_type']).string_length is not None
                                   for row in leaves.values()):
                    _native_values(record['name'], record['initial_value_raw'], leaves, branches)
        if adapter.grid() != rows:
            raise BridgeError('FBI table changed while reading initializer members.')
    return value


def read_initializers(scope, adapter, grid, names):
    expected = {row['name']: row for row in grid}
    allow_strings = getattr(adapter, 'nested_string_initials_supported', False) is True
    result = {}
    for name in names:
        members = adapter.initial_members(name)
        if not members:
            raise BridgeError('Expected an FBI initializer root: ' + name)
        _assert_initial_root(members, expected[name])
        leaves, branches = _member_paths(name, members, allow_strings=allow_strings)
        if branches:
            native = _native_tree(scope, expected[name]['data_type'])
            paths = ['.'.join(path) for path, var in native.items() if var.type_code == 256]
            members = adapter.initial_members(name, member_paths=paths)
            if not members:
                raise BridgeError('Expected the expanded FBI initializer tree: ' + name)
            _assert_initial_root(members, expected[name])
            leaves, branches = _member_paths(name, members, allow_strings=allow_strings)
            _assert_tree(name, native, leaves, branches)
        if not leaves:
            raise BridgeError('Expected a complete nonempty FBI scalar member table: ' + name)
        result[name] = members
    return result


def _assert_tree(name, native, leaves, branches):
    observed = {**leaves, **branches}
    if native.keys() != observed.keys() or any(
            var.as_dict(0)['data_type'].casefold() != observed[path]['data_type'].casefold()
            for path, var in native.items()):
        raise BridgeError('FBI toolbox does not cover its registered project FB tree: ' + name)


def _member_paths(name, members, *, allow_strings=False):
    leaves, branches = {}, {}
    for row in members[1:]:
        root, *parts = row['full_name'].casefold().split('.')
        path = tuple(parts)
        if (root != name.casefold() or not path or path[-1] != row['name'].casefold()
                or not all(part.isidentifier() for part in path) or path in leaves or path in branches
                or (len(path) > 1 and path[:-1] not in branches)):
            raise BridgeError('FBI initializer has an invalid or duplicate toolbox path: ' + row['full_name'])
        scalar = ui.scalar_descriptor(row['data_type'])
        if scalar is None:
            branches[path] = row
        else:
            ui.assert_initial_scalar(row, '.'.join(path), allow_nested_string=allow_strings)
            if scalar.string_length is not None and not allow_strings:
                raise BridgeError('FBI selection save has no observed STRING initializer profile for this editor.')
            _value(row['data_type'], row['initial_value'])
            leaves[path] = row
    return leaves, branches


def _value(kind, value):
    if kind == 'BOOL' and value in ('OFF', 'ON'):
        return value
    if kind in ('INT', 'DINT') and len(value) <= 32 and re.fullmatch(r'[+-]?[0-9]+', value, re.ASCII):
        return int(value)
    if kind == 'REAL' and len(value) <= 128 and _NUMBER.fullmatch(value):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise BridgeError('Unrepresentable FBI REAL initializer.') from exc
    scalar = ui.scalar_descriptor(kind)
    if scalar is not None and scalar.string_length is not None:
        ui.assert_initial_string(value)
        return value
    raise BridgeError('Unsupported FBI scalar initializer value: ' + kind)


def _native_values(name, raw, leaves, branches, *, texts=None):
    if not raw:
        return {}
    values = {}
    seen = set()

    def group(start, prefix):
        if raw[start:start + 1] != '(':
            raise BridgeError('Expected a native FBI initializer group: ' + '.'.join((name, *prefix)))
        pos = start + 1
        while True:
            field = _ASSIGNMENT.match(raw, pos)
            if field is None:
                raise BridgeError('Invalid native FBI initializer assignment: ' + name)
            path = prefix + (field[1].casefold(),)
            label = '.'.join((name, *path))
            if path in seen or (path not in leaves and path not in branches):
                raise BridgeError('Native FBI initializer member is unknown or duplicated: ' + label)
            seen.add(path)
            pos = field.end()
            if path in branches:
                while pos < len(raw) and raw[pos].isspace():
                    pos += 1
                pos = group(pos, path)
            else:
                scalar = _SCALAR.match(raw, pos)
                kind = leaves[path]['data_type']
                descriptor = ui.scalar_descriptor(kind)
                text = scalar[0] if descriptor.string_length is not None else scalar[0].strip()
                values[path] = _value(kind, text)
                if texts is not None:
                    texts[path] = text
                pos = scalar.end()
            while pos < len(raw) and raw[pos].isspace():
                pos += 1
            if raw[pos:pos + 1] == ')':
                return pos + 1
            if raw[pos:pos + 1] != ',':
                raise BridgeError('Invalid native FBI initializer separator: ' + label)
            pos += 1

    if group(0, ()) != len(raw):
        raise BridgeError('Unexpected data after native FBI initializer: ' + name)
    return values


def verify_initializer(name, raw, members, defaults=None, *, allow_strings=False):
    wanted, branches = _member_paths(name, members, allow_strings=allow_strings)
    present = _native_values(name, raw, wanted, branches)
    for path, value in present.items():
        expected = wanted[path]
        if value != _value(expected['data_type'], expected['initial_value']):
            raise BridgeError('Saved FBI initializer differs from approved member: ' + '.'.join((name, *path)))
    missing = {path: row for path, row in wanted.items() if path not in present}
    if missing:
        if defaults is None:
            raise BridgeError('Saved FBI initializer does not cover every approved scalar member: ' + name)
        defaults(missing)


def _native_declarations(scope, data_type):
    files = [row for row in scope.receipt['registration_rows'] if row['file']
             and Path(row['file']).suffix.lower() == '.fb'
             and Path(row['file']).stem.casefold() == data_type.casefold()]
    if len(files) != 1:
        raise BridgeError('Sparse FBI initializer requires one exact registered FB default definition: ' + data_type)
    row = files[0]
    relative = '/'.join(inventory.member_path(row['file']))
    digest = scope.receipt['native_hashes'].get(relative)
    if digest is None:
        raise BridgeError('FBI default definition is absent from the closed native baseline: ' + data_type)
    body = assert_hash(scope.hcp.parent / relative, digest)
    language, _ = inventory.program_language('.fb', row['file_type'], row['program_type'])
    declaration = fb.parse_ladder_declarations(body) if language == 'LD' else fb.parse(body)
    if declaration.program_name != Path(row['file']).stem:
        raise BridgeError('Native FBI default definition identity differs: ' + data_type)
    return declaration.variables


def _native_tree(scope, data_type):
    variables = {}

    def collect(kind, prefix):
        for var in _native_declarations(scope, kind):
            path = prefix + (var.name.casefold(),)
            if path in variables:
                raise BridgeError('Duplicate native FBI initializer path: ' + '.'.join(path))
            variables[path] = var
            if var.type_code == 256:
                if len(path) not in ui.INITIAL_GLYPH_OFFSETS or var.initial_raw:
                    raise BridgeError('Unsupported native FBI nested instance default or depth: ' + '.'.join(path))
                collect(var.as_dict(0)['data_type'], path)
            elif ui.scalar_descriptor(var.as_dict(0)['data_type']) is None:
                raise BridgeError('Unsupported native FBI initializer member layout: ' + '.'.join(path))

    collect(data_type, ())
    return variables


def initializer_diff(scope, adapter, native, rows, names):
    """Compare selected toolbox leaves, never the materialized hidden grid cell."""
    saved = {row['name']: row for row in native['instances']}
    live = {row['name']: row for row in rows}
    for name in names:
        if (name not in saved or name not in live or saved[name]['type_code'] != 256
                or saved[name]['data_type'] != live[name]['data_type']):
            raise BridgeError('Expected an existing FBI instance of the same type on disk and in the grid: ' + name)
    members = read_initializers(scope, adapter, rows, names)
    allow_strings = getattr(adapter, 'nested_string_initials_supported', False) is True
    changes, coverage = {}, {}
    for name, tree in members.items():
        leaves, branches = _member_paths(name, tree, allow_strings=allow_strings)
        texts = {}
        explicit = _native_values(name, saved[name]['initial_value_raw'], leaves, branches, texts=texts)
        defaults = {}
        if leaves.keys() - explicit.keys():
            defaults = _native_tree(scope, saved[name]['data_type'])
            _assert_tree(name, defaults, leaves, branches)
        changes[name] = []
        coverage[name] = dict(explicit=len(explicit), registered_defaults=len(leaves) - len(explicit))
        for path, row in leaves.items():
            kind = row['data_type']
            if path in explicit:
                old, text, origin = explicit[path], texts[path], 'native'
            else:
                text = defaults[path].initial_raw
                old, origin = _value(kind, text), 'registered_default'
            if old != _value(kind, row['initial_value']):
                changes[name].append(dict(path=row['full_name'], data_type=kind, saved=text,
                                          saved_origin=origin, editor=row['initial_value']))
    return changes, coverage, members


def _check_defaults(scope, data_type, missing):
    variables = _native_tree(scope, data_type) if any(len(path) > 1 for path in missing) else {
        (var.name.casefold(),): var for var in _native_declarations(scope, data_type)}
    for path, expected in missing.items():
        if (path not in variables or variables[path].as_dict(0)['data_type'] != expected['data_type']
                or _value(expected['data_type'], variables[path].initial_raw)
                != _value(expected['data_type'], expected['initial_value'])):
            raise BridgeError('Omitted FBI initializer member differs from the registered default: '
                              + '.'.join((data_type, *path)))


def candidate(raw, expected):
    baseline = raw
    native = instances.parse(raw)
    rows = expected['rows']
    if not expected['modified']:
        ui.assert_native(raw, rows, allow_allocation_preview=True)
        return raw
    old = {row['name']: row for row in native['instances']}
    live = {row['name']: row for row in rows}
    operations, additions = [], []
    for name, record in old.items():
        if name not in live:
            continue
        row = live[name]
        if row['data_type'] != record['data_type']:
            raise BridgeError('Unsupported retained FBI type change: ' + name)
        if row['comment'] != tables.comment_display(record['comment']):
            operations.append(dict(op='set', field='comment', name=name, expected=record['comment'], value=row['comment']))
    removed = old.keys() - live.keys()
    for row in rows:
        if row['name'] in old:
            continue
        if row['initial_raw'] or row['initial_value'] != '...':
            raise BridgeError('A newly added FBI instance must use the observed default before selection save.')
        additions.append(dict(op='add', name=row['name'], data_type=row['data_type'],
                              comment=row['comment'], initial_value=None))
    definitions = {name: FBInstanceType(name, 'explicit_request') for name in expected['fbi_add_types']}
    if {item['data_type'] for item in additions} != definitions.keys():
        raise BridgeError('FBI addition types differ from their live qualification.')
    if removed:
        hashes = declaration_delete.record_baselines(raw, 'fbi')
        raw = declaration_delete.rebuild(raw, 'fbi', [dict(op='delete', name=row['name'],
                                         expected_record_sha256=row['record_sha256'])
                                         for row in hashes if row['name'] in removed])
    if operations or additions:
        raw = offline_instances.rebuild(raw, operations + additions, definitions)
    parsed, start, end = offline_instances._layout(raw)
    records = {row['name']: raw[row['record_offset']:row['record_offset'] + row['record_bytes']]
               for row in parsed['instances']}
    planned = raw[:start + 4] + b''.join(records[row['name']] for row in rows) + raw[end:]
    ui.assert_native(planned, rows, allow_allocation_preview=True)
    if planned == baseline and not expected.get('fbi_initializers'):
        raise BridgeError('Dirty FBI table has no qualified declaration changes. Select initializer instances explicitly.')
    return planned


def verify(planned, saved, expected, scope=None, *, allow_flag_refresh=False, allow_strings=False):
    native = instances.parse(saved)
    allowed = expected.get('fbi_initializers', {})
    initialized_from_default = set()
    if allowed:
        earlier = {row['name']: row for row in instances.parse(planned)['instances']}
        changes = []
        for row in native['instances']:
            name = row['name']
            if name not in allowed:
                continue
            value = row['initial_value_raw']
            if scope is None:
                verify_initializer(name, value, allowed[name], allow_strings=allow_strings)
            else:
                verify_initializer(name, value, allowed[name], lambda missing: _check_defaults(
                    scope, earlier[name]['data_type'], missing), allow_strings=allow_strings)
            if value and not earlier[name]['initial_value_raw']:
                initialized_from_default.add(name)
            changes.append(dict(op='set', field='initial_value', name=name,
                                expected=earlier[name]['initial_value_raw'], value=value))
        if len(changes) != len(allowed):
            raise BridgeError('Saved FBI initializer target is absent from the native table.')
        planned = offline_instances.edit_fields(planned, changes)
    if allow_flag_refresh and instances.observed_unallocated_save_flags(
            planned, saved, initialized_from_default=initialized_from_default):
        planned = saved
    proof = ui.verify_preserved(planned, saved, [], expected_allocation_rows=expected['rows'])
    if proof['opaque_prefix_changed'] or proof['opaque_suffix_changed']:
        raise BridgeError('Saved FBI changed its protected native archive envelope.')
    ui.assert_native(saved, expected['rows'], allow_allocation_preview=True)
