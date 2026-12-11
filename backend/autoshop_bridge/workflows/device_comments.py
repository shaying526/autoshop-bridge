"""Closed-project read, plan and verified replacement of direct device comments."""

from pathlib import Path

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats import device_comments as native
from autoshop_bridge.formats.compile_allocations import EASY522_DEVICE_ADDRESS, EASY522_DEVICE_AREAS
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.identifiers import easy522_soft_element
from autoshop_bridge.projects.offline_guard import exclusive_hcp
from autoshop_bridge.workflows.offline import _member, _no_links, _outside, _seal, _verify
from autoshop_bridge.workflows.offline_fb_creation import _project, _snapshot


def _load(hcp, hcp_bytes, *, writing=False):
    registration = inventory.registration(hcp_bytes)
    if writing and (registration.findtext('ProjVersion'), registration.findtext('GCMModal')) != (
        'AutoShop V4.12.0.3', 'H6UA16',
    ):
        raise FormatRejection('Device comment editing requires an AutoShop V4.12.0.3 Easy522 project.',
                              code='device_comments_project_profile_unobserved')
    matches = [entry for entry in registration.findall('file')
               if (entry.findtext('FileName') or '').casefold() == native.FILE_NAME.casefold()]
    if len(matches) != 1 or (matches[0].findtext('FileType'), matches[0].findtext('ProgType')) != ('3', '3'):
        raise FormatRejection(f'Expected one native {native.FILE_NAME} registration.',
                              code='device_comments_registration_unobserved')
    path = _member(hcp.parent, matches[0].findtext('FileName'))
    raw = inventory.bounded_read(path)
    rows = native.parse(raw)
    return path, raw, rows


def _rows(rows):
    return [dict(address=row.address, comment=row.comment) for row in rows]


def _writable_address(address):
    if not isinstance(address, str) or not address:
        return False
    if address[0] in 'XY':
        return easy522_soft_element(address) == (address,)
    match = EASY522_DEVICE_ADDRESS.fullmatch(address)
    return bool(match and int(match[2]) < EASY522_DEVICE_AREAS[match[1]][1])


def read(*, project, addresses=()):
    hcp = _project(project)
    requested = {address.upper() for address in addresses}
    with exclusive_hcp(hcp) as hcp_bytes:
        path, raw, rows = _load(hcp, hcp_bytes)
        items = _rows(row for row in rows if not requested or row.address in requested)
        storage.assert_hash(path, storage.sha256(raw))
        return dict(status='device_comments_read', project=str(hcp), file=path.name, profile=native.PROFILE,
                    hcp_sha256=storage.sha256(hcp_bytes), sha256=storage.sha256(raw), total=len(rows),
                    items=items, missing_addresses=sorted(requested - {row['address'] for row in items}))


def _changes(request):
    if set(request) != {'schema', 'operations'} or type(request['schema']) is not int or request['schema'] != 1:
        raise BridgeError('Expected a schema 1 device comment request with operations.')
    operations = request['operations']
    if not isinstance(operations, list) or not operations:
        raise BridgeError('Provide a nonempty list of device comment operations.')
    seen = set()
    for operation in operations:
        if not isinstance(operation, dict) or set(operation) != {'address', 'expected', 'comment'}:
            raise BridgeError('Each operation requires address, expected and comment.')
        address, expected, comment = (operation[key] for key in ('address', 'expected', 'comment'))
        if not _writable_address(address):
            raise FormatRejection('Use canonical D0–D7999, M0–M7999, or octal X0–X1777 and Y0–Y1777.',
                                  code='device_comments_address_unobserved', context={'address': address})
        if address in seen:
            raise BridgeError(f'Duplicate device comment operation for {address}.')
        if expected is not None and (not isinstance(expected, str) or not expected):
            raise BridgeError(f'Provide the exact existing comment for {address}, or null if absent.')
        if not isinstance(comment, str):
            raise BridgeError(f'Provide comment text for {address}, using an empty string to clear it.')
        comment = comment.replace('\r\n', '\n').replace('\n', '\r\n')
        if any(ord(char) < 32 and char not in '\t\r\n' for char in comment) or '\r' in comment.replace('\r\n', ''):
            raise BridgeError(f'Unsupported control character in comment for {address}.')
        try:
            size = len(comment.encode('utf-8'))
        except UnicodeEncodeError as exc:
            raise BridgeError(f'Invalid UTF-8 comment for {address}.') from exc
        if size > 254:
            raise BridgeError(f'Comment for {address} exceeds 254 UTF-8 bytes after newline conversion.')
        seen.add(address)
        yield address, expected, comment


def _build(hcp, hcp_bytes, path, raw, rows, request):
    final = {row.address: row for row in rows}
    preview = []
    for address, expected, comment in _changes(request):
        original = final[address].comment if address in final else None
        if original != expected:
            raise ConflictError(f'Existing comment for {address} differs from the expected value.')
        value = comment or None
        if value == original:
            action = 'unchanged'
        elif not comment:
            action = 'clear'
            del final[address]
        else:
            action = 'set' if original is not None else 'add'
            final[address] = native.make_row(address, comment)
        preview.append(dict(address=address, before=original, after=value, action=action))
    candidate = native.rebuild(raw, list(final.values()))
    return _seal(dict(schema=1, kind='device_comments_plan', status='device_comments_ready', project=str(hcp),
                      file=path.name, profile=native.PROFILE, hcp_sha256=storage.sha256(hcp_bytes),
                      sha256=storage.sha256(raw), candidate_sha256=storage.sha256(candidate),
                      request=request, preview=preview, total_before=len(rows), total_after=len(final))), candidate


def plan(*, project, changes, output):
    hcp = _project(project)
    changes, output = (_outside(path, hcp.parent) for path in (changes, output))
    with exclusive_hcp(hcp) as hcp_bytes:
        path, raw, rows = _load(hcp, hcp_bytes, writing=True)
        document, _ = _build(hcp, hcp_bytes, path, raw, rows, storage.read_json(changes))
        storage.assert_hash(path, document['sha256'])
        storage.write_json_new(output, document)
        return dict(document, plan=str(output), plan_sha256=storage.sha256(output.read_bytes()))


def apply(*, plan_file, expect_plan_sha256, backup_root, experimental=False):
    if not experimental:
        raise BridgeError('Device comment apply requires --experimental and a closed project.')
    _no_links(plan_file)
    plan_file = Path(plan_file).resolve(strict=True)
    storage.assert_hash(plan_file, expect_plan_sha256)
    document = storage.read_json(plan_file)
    _verify(document)
    if (document.get('schema'), document.get('kind'), document.get('status')) != (1, 'device_comments_plan', 'device_comments_ready'):
        raise BridgeError('Expected an approved device comment plan.')
    hcp = _project(Path(document['project']))
    _outside(plan_file, hcp.parent)
    backup_root = _outside(backup_root, hcp.parent)
    with exclusive_hcp(hcp) as hcp_bytes:
        path, raw, rows = _load(hcp, hcp_bytes, writing=True)
        rebuilt, candidate = _build(hcp, hcp_bytes, path, raw, rows, document['request'])
        if rebuilt != document:
            raise ConflictError('The engineering project or device comment baseline changed. Run preflight again.')
        hcp_data = {hcp.name: hcp_bytes}
        before = _snapshot(hcp, hcp_data)
        if before.get(path.name) != document['sha256']:
            raise ConflictError('Device comments changed during the project snapshot.')
        receipt = dict(project=str(hcp), target=str(path), preview=document['preview'], backup=None)
        if raw != candidate:
            expected = dict(before, **{path.name: document['candidate_sha256']})

            def check_staged(staged, backup):
                receipt['backup'] = str(backup)
                storage.assert_hash(plan_file, expect_plan_sha256)
                lock = path.with_name(path.name + '.autoshop_bridge.lock')
                if _snapshot(hcp, hcp_data, ignored=(lock, staged)) != before:
                    raise ConflictError('Project files changed during device comment preflight.')

            try:
                replacement = storage.replace_verified(path, document['sha256'], candidate, backup_root,
                                                       'device_comments', allow_device_comments=True,
                                                       validate_staged=check_staged)
                receipt['backup'] = replacement['backup']
            except (OSError, BridgeError) as exc:
                try:
                    observed = storage.sha256(inventory.bounded_read(path))
                except (OSError, BridgeError) as read_error:
                    return dict(receipt, status='partial', phase='replace', observed_sha256=None,
                                error=str(exc), readback_error=str(read_error))
                if observed == document['sha256']:
                    raise
                return dict(receipt, status='partial', phase='replace', observed_sha256=observed, error=str(exc))
        else:
            expected = before
            storage.assert_hash(plan_file, expect_plan_sha256)
        try:
            actual = native.parse(storage.assert_hash(path, document['candidate_sha256']))
            after = _snapshot(hcp, hcp_data)
            changed = sorted(name for name in after.keys() | expected.keys() if after.get(name) != expected.get(name))
            if changed:
                return dict(receipt, status='partial', phase='disk_readback', unexpected_files=changed,
                            observed_sha256=after.get(path.name), items=_rows(actual))
        except (OSError, BridgeError) as exc:
            return dict(receipt, status='partial', phase='disk_readback', error=str(exc))
        return dict(receipt, status='device_comments_applied' if raw != candidate else 'unchanged',
                    sha256=document['candidate_sha256'], disk_readback_verified=True, non_target_unchanged=True,
                    total=len(actual), items=_rows(actual))
