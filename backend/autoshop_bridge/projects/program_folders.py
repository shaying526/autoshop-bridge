"""Native program, FB and FC sections of folder.txt and their direct-HCP identities."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
import re

from autoshop_bridge.errors import BridgeError


CATEGORIES = {'program': '程序块', 'fb': '功能块(FB)', 'fc': '函数(FC)'}
_ROOTS = {'fb': b'\r\nFB\r\nROOT\r\n', 'fc': b'\r\nFC\r\nROOT\r\n'}
_DEFINITIONS = {'fb': ({'45', '81'}, '7', '.fb'), 'fc': ({'82'}, '8', '.fc')}


@dataclass(frozen=True)
class Entry:
    parent: tuple
    kind: str
    name: str

    @property
    def path(self):
        return self.parent + (self.name,)


@dataclass(frozen=True)
class Layout:
    prefix: bytes
    entries: tuple
    suffix: bytes
    category: str = 'program'

    def render(self, entries):
        lines = ['\t' * (len(item.parent) + 1) + item.kind + '\t' + item.name + '\r\n' for item in entries]
        return self.prefix + ''.join(lines).encode('utf-8') + self.suffix


def read(raw, category='program'):
    prefixes = (b'AutoShop\r\n\t1\r\nPROG\r\nROOT\r\n', b'AutoShop\r\n\t2\r\nPROG\r\nROOT\r\n')
    prefix = next((value for value in prefixes if raw.startswith(value)), None)
    if prefix is None or category not in CATEGORIES:
        raise BridgeError('Unsupported folder.txt root layout.')
    if category == 'program':
        start = len(prefix)
        boundary = b'\r\nVAR\r\nROOT\r\n'
    else:
        marker = _ROOTS[category]
        if raw.count(marker) != 1:
            raise BridgeError('Expected one native folder.txt category: ' + category)
        start = raw.index(marker) + len(marker)
        boundary = _ROOTS['fc'] if category == 'fb' else None
    if boundary is not None and raw.count(boundary) != 1:
        raise BridgeError('Unsupported folder.txt category boundary: ' + category)
    offset = raw.index(boundary) + 2 if boundary else len(raw)
    if offset < start:
        raise BridgeError('Unsupported folder.txt category order: ' + category)
    section = raw[start:offset]
    native = re.findall(rb'(\t+)(FILE|FOLDER)\t([^\t\r\n]+)\r\n', section)
    if b''.join(a + b + b'\t' + c + b'\r\n' for a, b, c in native) != section:
        raise BridgeError('Expected known FILE and FOLDER records in folder.txt category: ' + category)
    entries, path, siblings = [], (), set()
    for tabs, kind_raw, name_raw in native:
        depth = len(tabs) - 1
        if depth > len(path) or depth > 24:
            raise BridgeError('Unexpected nesting in folder.txt program tree.')
        path = path[:depth]
        try:
            name = name_raw.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise BridgeError('Unsupported encoding in folder.txt program tree.') from exc
        _name(name)
        kind = kind_raw.decode('ascii')
        label = PureWindowsPath(name).stem if kind == 'FILE' else name
        key = tuple(part.casefold() for part in path) + (label.casefold(),)
        if key in siblings:
            raise BridgeError('Ambiguous program tree sibling: ' + name)
        siblings.add(key)
        item = Entry(path, kind, name)
        entries.append(item)
        if kind == 'FOLDER':
            path = item.path
    return Layout(raw[:start], tuple(entries), raw[offset:], category)


def _name(name):
    if (not isinstance(name, str) or not name.strip() or name != name.strip() or name in ('.', '..')
            or any(ord(char) < 32 or char in '/\\:*?"<>|' for char in name)):
        raise BridgeError('Expected one native program tree name without path separators.')


def folder_path(value):
    if value == '/':
        return ()
    if not isinstance(value, str):
        raise BridgeError('Expected a program folder path, with / for the program root.')
    parts = tuple(value.split('/'))
    for part in parts:
        _name(part)
    return parts


def validate(layout, rows):
    programs = {}
    for row in rows:
        role, code = row.findtext('ProgType'), row.findtext('FileType')
        name = row.findtext('FileName') or ''
        path = PureWindowsPath(name)
        extension = path.suffix.lower()
        if layout.category == 'program':
            if role not in ('0', '1', '2') or code == '84':
                continue
            if extension not in {'.ld', '.st'} or {'1': '.ld', '80': '.st'}.get(code) != extension:
                raise BridgeError('Unsupported standalone program registration in HCP.')
        else:
            codes, expected_role, expected_suffix = _DEFINITIONS[layout.category]
            matches_type = code in codes and role == expected_role
            if not matches_type and extension != expected_suffix:
                continue
            if not matches_type or extension != expected_suffix or row.findtext('POUID') != '-1':
                raise BridgeError('Unsupported direct HCP registration in category ' + layout.category)
        if path.name != name or name in programs:
            raise BridgeError('Unsupported root or duplicate native object registration: ' + name)
        programs[name] = (role, row.findtext('POUID'))
    files = [item for item in layout.entries if item.kind == 'FILE']
    if (len(files) != len(programs) or {item.name for item in files} != programs.keys()
            or len({item.name.casefold() for item in files}) != len(files)):
        raise BridgeError('folder.txt category files do not match the direct HCP registration: ' + layout.category)
    if layout.category != 'program':
        return programs
    roots = [programs[item.name][0] for item in files if not item.parent]
    if (roots.count('0') != 1 or roots != sorted(roots)
            or any(item.parent and programs[item.name][0] != '1' for item in files)):
        raise BridgeError('Unexpected MAIN or interrupt placement in the program tree.')
    ordinary = [slot for role, slot in programs.values() if role == '1']
    if (len(set(ordinary)) != len(ordinary) or any(not re.fullmatch(r'0|[1-9][0-9]{0,9}', slot or '') for slot in ordinary)
            or any(slot != {'0': '0', '2': '-1'}[role] for role, slot in programs.values() if role != '1')):
        raise BridgeError('Standalone program POUID fields do not match the observed unique layout.')
    return programs


def summary(layout):
    return [dict(path='/'.join(item.parent), kind=item.kind.lower(), name=item.name) for item in layout.entries]


def display_order(layout, roles):
    """AutoShop displays sorted objects and folders within each parent."""
    groups = {}
    for entry in layout.entries:
        groups.setdefault(entry.parent, []).append(entry)

    def children(parent):
        def key(item):
            role = '3' if item.kind == 'FOLDER' else roles[item.name] if layout.category == 'program' else '1'
            return role, item.name.casefold() if role in ('1', '3') else ''

        for item in sorted(groups.get(parent, ()), key=key):
            yield item
            if item.kind == 'FOLDER':
                yield from children(item.path)

    return tuple(children(()))


def _require_parent(entries, parent):
    if parent and not any(item.kind == 'FOLDER' and item.path == parent for item in entries):
        raise BridgeError('Expected one exact native program folder: ' + '/'.join(parent))


def create(layout, parent, name):
    _name(name)
    if len(name.encode('utf-16-le')) > 256:
        raise BridgeError('Program folder name exceeds the observed native input limit.')
    _require_parent(layout.entries, parent)
    if any(item.parent == parent and (item.name if item.kind == 'FOLDER' else PureWindowsPath(item.name).stem).casefold()
           == name.casefold() for item in layout.entries):
        raise BridgeError('Program folder name is already in use in this location.')
    candidate = Entry(parent, 'FOLDER', name)
    entries = list(layout.entries)
    position = next((i for i, item in enumerate(entries) if item.parent == parent and item.kind == 'FOLDER'
                     and item.name.casefold() > name.casefold()), None)
    entries.insert(_subtree_end(entries, parent) if position is None else position, candidate)
    return tuple(entries)


def folder_members(layout, path):
    if not path:
        raise BridgeError('The category root is not a removable or movable folder.')
    _require_parent(layout.entries, path)
    return tuple(item for item in layout.entries if item.parent[:len(path)] == path)


def relocate_folder(layout, path, parent, name):
    members = folder_members(layout, path)
    _require_parent(layout.entries, parent)
    if parent[:len(path)] == path:
        raise BridgeError('A folder cannot be moved into its own subtree.')
    destination = parent + (name,)
    if path == destination:
        raise BridgeError('The folder name and parent are already as requested.')
    remaining = tuple(item for item in layout.entries if item.path != path and item.parent[:len(path)] != path)
    base = Layout(layout.prefix, remaining, layout.suffix, layout.category)
    moved = create(base, parent, name)
    insertion = moved.index(Entry(parent, 'FOLDER', name)) + 1
    descendants = tuple(Entry(destination + item.parent[len(path):], item.kind, item.name) for item in members)
    return moved[:insertion] + descendants + moved[insertion:]


def delete_empty_folder(layout, path):
    if folder_members(layout, path):
        raise BridgeError('Folder delete requires an empty directory. Move its members first.')
    return tuple(item for item in layout.entries if item.path != path)


def _subtree_end(entries, parent):
    if not parent:
        return len(entries)
    index = next(index for index, item in enumerate(entries) if item.path == parent and item.kind == 'FOLDER')
    stop = index + 1
    while stop < len(entries) and entries[stop].parent[:len(parent)] == parent:
        stop += 1
    return stop


def insert_program(entries, parent, name, programs):
    _require_parent(entries, parent)
    # AutoShop sorts ordinary programs by name above interrupts and folders.
    position = next((i for i, item in enumerate(entries) if item.parent == parent
                     and (item.kind == 'FOLDER' or programs[item.name][0] == '2'
                          or programs[item.name][0] in ('1', '7', '8') and item.name.casefold() > name.casefold())), None)
    if position is None:
        position = _subtree_end(entries, parent)
    return tuple(entries[:position]) + (Entry(parent, 'FILE', name),) + tuple(entries[position:])


def move(layout, file, parent, programs):
    _require_parent(layout.entries, parent)
    if programs.get(file, (None,))[0] != {'program': '1', 'fb': '7', 'fc': '8'}[layout.category]:
        raise BridgeError('Select one ordinary registered object in the requested folder category.')
    source, = [item for item in layout.entries if item.kind == 'FILE' and item.name == file]
    if source.parent == parent:
        raise BridgeError('The program is already in the requested folder.')
    remaining = tuple(item for item in layout.entries if item != source)
    return source, insert_program(remaining, parent, file, programs)


def grouped(raw, rows):
    """Prove the recognized grouped sections, leaving any other sections opaque."""
    layouts = {}
    for category in CATEGORIES:
        try:
            layout = read(raw, category)
            if any(item.kind == 'FOLDER' for item in layout.entries):
                validate(layout, rows)
                layouts[category] = layout
        except BridgeError:
            continue
    return layouts


def verify_order_writeback(before, after, rows):
    """Require every changed section to be exactly its observed display ordering."""
    result = before
    for category in CATEGORIES:
        try:
            old, new = read(result, category), read(after, category)
            roles = {name: role for name, (role, _) in validate(old, rows).items()}
        except BridgeError:
            continue
        if new.entries != old.entries:
            if new.entries != display_order(old, roles):
                return False
            result = old.render(new.entries)
    return result == after
