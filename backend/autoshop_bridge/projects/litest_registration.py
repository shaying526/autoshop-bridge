"""Observed V4.11.0.5 and V4.12.0.3 root-level object registration."""

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import PureWindowsPath

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import st
from autoshop_bridge.projects import program_folders
from autoshop_bridge.projects.identifiers import require_new_identifier
from autoshop_bridge.projects.inventory import registration

PROFILE = "litest-fb-root-registration-v1"
ST_PROFILE = "litest-st-flat-program-registration-62-v1"
LD_PROFILE = "ld-flat-program-registration-62-v1"
LD_FB_PROFILE = "ld-fb-flat-registration-62-v1"
FC_PROFILE = "litest-fc-flat-registration-62-v1"
STRUCTURE_PROFILE = "stru-flat-registration-v1"
GVT_PROFILE = "gvt-flat-registration-v1"
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
FIELDS = (
    ("FileType", "81"), ("ProgType", "7"), ("Author", ""), ("Caption", None),
    ("Alias", None), ("CreateTime", None), ("FileName", None), ("LastModifyTime", None),
    ("FileDesc", ""), ("POUID", "-1"), ("Timer", "0"), ("Encrypted", "0"),
    ("SysSTFunc", "0"), ("StbParentID", "0"), ("nStbRow", "-1"), ("nStbCol", "-1"),
)


def _matches_sparse_ids(rows):
    ids = {row.get('id') for row in rows}
    return (len(ids) == len(rows) and '1' in ids
            and all(set(row.attrib) == {'id'} and re.fullmatch(r'[1-9][0-9]{0,9}', row.get('id')) for row in rows))


def _matches_single_id_gap(rows):
    ids = {row.get('id') for row in rows}
    last = str(len(rows) + 1)
    return (len(ids) == len(rows) and {'1', last} <= ids
            and ids <= {str(i) for i in range(1, len(rows) + 2)}
            and all(set(row.attrib) == {'id'} for row in rows))


def _project_rows(hcp_raw, stamp, kind, *, allow_sparse_ids=False, allow_single_id_gap=False):
    try:
        valid_time = datetime.strptime(stamp, STAMP_FORMAT).strftime(STAMP_FORMAT) == stamp
    except (TypeError, ValueError):
        valid_time = False
    if not valid_time:
        raise BridgeError("Unsupported LiteST registration timestamp.")
    root = registration(hcp_raw)
    rows = root.findall("file")
    versions = root.findall("ProjVersion")
    if len(versions) > 1 or any(node.attrib or len(node) or not node.text for node in versions):
        raise BridgeError("Unsupported HCP project version field for new {}.".format(kind))
    version = versions[0].text if versions else None
    if version not in (None, "AutoShop V4.11.0.5", "AutoShop V4.12.0.3"):
        raise BridgeError("Unsupported HCP project version for new {}.".format(kind))
    archive_62 = version == "AutoShop V4.12.0.3"
    decoded = st.decode(hcp_raw)
    tail = "\t</file>\r\n</project>\r\n".encode("utf-16-le")
    expected_ids = [{"id": str(i)} for i in range(1, len(rows) + 1)]
    actual_ids = [row.attrib for row in rows]
    # V4.12 retains surviving numeric identities when deleting a program and
    # its EXECUTE children, then reuses the first available identity.
    if archive_62:
        actual_ids = sorted(actual_ids, key=lambda fields: fields.get("id", ""))
        expected_ids = sorted(expected_ids, key=lambda fields: fields["id"])
    known_ids = actual_ids == expected_ids or (archive_62 and (
        (allow_sparse_ids and _matches_sparse_ids(rows))
        or (allow_single_id_gap and _matches_single_id_gap(rows))))
    if (not decoded.startswith(b"\xff\xfe") or not decoded.endswith(tail)
            or root.attrib or root.findtext("Version") != "1" or not rows
            or not known_ids
            or list(root)[-len(rows):] != rows):
        raise BridgeError("Unsupported HCP registration layout for new {}.".format(kind))
    return root, rows, decoded, archive_62


def _append_row(root, rows, decoded, name, file_name, stamp, **overrides):
    occupied = {value.casefold() for row in rows for value in
                (row.findtext("Caption") or "", row.findtext("Alias") or "",
                 PureWindowsPath(row.findtext("FileName") or "").stem)}
    if name.casefold() in occupied:
        raise BridgeError("The name already occurs in the HCP registration.")
    values = {"Caption": name, "Alias": name, "FileName": file_name,
              "CreateTime": stamp, "LastModifyTime": stamp}
    values.update(overrides)
    new_id = _next_row_id(rows)
    row_xml = '\t<file id="{}">\r\n'.format(new_id)
    for key, value in FIELDS:
        row_xml += "\t\t<{0}>{1}</{0}>\r\n".format(key, values.get(key, value))
    row_xml += "\t</file>\r\n"
    end = "</project>\r\n".encode("utf-16-le")
    new_hcp = st.encode(decoded[:-len(end)] + row_xml.encode("utf-16-le") + end)
    reread = registration(new_hcp)
    if ([ET.tostring(n).rstrip() for n in list(reread)[:-1]] != [ET.tostring(n).rstrip() for n in root]
            or reread[-1].attrib != {"id": str(new_id)}
            or [(item.tag, item.text or "") for item in reread[-1]]
            != [(key, values.get(key, value)) for key, value in FIELDS]):
        raise BridgeError("HCP candidate did not preserve existing registration.")
    return new_hcp, new_id


def _next_row_id(rows):
    ids = {row.get("id") for row in rows}
    return next(number for number in range(1, len(rows) + 2) if str(number) not in ids)


def _execute_fields(parent_id, row, col, program_type):
    return dict(FileType="84", ProgType=program_type, POUID="0", CreateTime="", LastModifyTime="", StbParentID=str(parent_id),
                nStbRow=str(row), nStbCol=str(col))


def _execute_row_fields(name, alias, parent_id, row, col, program_type):
    values = dict(Caption=name, Alias=alias, FileName="", **_execute_fields(parent_id, row, col, program_type))
    return [(key, values.get(key, default)) for key, default in FIELDS]


def verify_execute_rows(root, parent_id, locations, *, program_type):
    """Require an exact bijection between native EXECUTE nodes and child rows."""
    registrations = root.findall("file")
    matching = [row for row in registrations if row.findtext("StbParentID") == str(parent_id)
                or row.findtext("Caption") in locations or row.findtext("Alias") in locations]
    if sorted(row.findtext("Caption") or "" for row in matching) != sorted(locations):
        raise BridgeError("The LD EXECUTE references and HCP child registrations do not match.")
    for row in matching:
        name = row.findtext("Caption")
        fields = [(node.tag, node.text or "") for node in row]
        observed = [_execute_row_fields(name, name, parent_id, *locations[name], program_type)]
        if program_type in ("1", "7"):
            # Native insertion can initially persist neither alias nor coordinates.
            observed.append(_execute_row_fields(name, "", parent_id, -1, -1, program_type))
        if program_type == "7":
            # V4.12's LD FB compiler can fill the alias and leave both positions
            # unset. The exact reference still binds to one native diagram node.
            observed.append(_execute_row_fields(name, name, parent_id, -1, -1, program_type))
        identifier = row.get("id")
        if (not identifier or not re.fullmatch(r"[1-9][0-9]{0,9}", identifier) or name != "_STB" + identifier
                or row.attrib != {"id": identifier}
                or sum(node.get("id") == identifier for node in registrations) != 1
                or any(node.attrib or len(node) for node in row)
                or fields not in observed):
            raise BridgeError("Unsupported or mismatched LD EXECUTE registration: " + name)


def compare_saved_registration(actual, expected):
    """Allow the observed AutoShop history timestamp update during a normal save."""
    def signature(root):
        return root.attrib, [ET.tostring(node).rstrip() for node in root]

    if signature(actual) == signature(expected):
        return True, {}
    path = './historyversions/v0/lasttime'
    seen, planned = actual.findall(path), expected.findall(path)
    if (len(seen) != 1 or len(planned) != 1 or seen[0].attrib or planned[0].attrib
            or len(seen[0]) or len(planned[0])):
        return False, {}
    after, before = seen[0].text, planned[0].text
    try:
        new, old = (datetime.strptime(value, STAMP_FORMAT) for value in (after, before))
        if new < old or new.strftime(STAMP_FORMAT) != after or old.strftime(STAMP_FORMAT) != before:
            return False, {}
    except (TypeError, ValueError):
        return False, {}
    seen[0].text = before
    matches = signature(actual) == signature(expected)
    seen[0].text = after
    return matches, {'historyversions/v0/lasttime': dict(before=before, after=after)}


def verify_added_editor_execute(before, after, parent_id, locations, reference, *, prior_locations=None, program_type="1"):
    """Verify the one AutoShop-created child in a directly read, closed HCP."""
    prior, persisted = registration(before), registration(after)
    prior_locations = prior_locations if prior_locations is not None else {k: v for k, v in locations.items() if k != reference}
    verify_execute_rows(prior, parent_id, prior_locations, program_type=program_type)
    if reference in prior_locations or locations.keys() != prior_locations.keys() | {reference}:
        raise BridgeError("The original LD EXECUTE references changed beyond the reviewed addition.")
    registration_positions, pending = _saved_execute_positions(persisted, prior_locations, locations)
    verify_execute_rows(persisted, parent_id, registration_positions, program_type=program_type)
    children = [node for node in persisted.findall("file") if node.findtext("Caption") == reference]
    if len(children) != 1 or reference not in locations:
        raise BridgeError("Expected exactly the persisted native EXECUTE child registration.")
    child, = children
    persisted.remove(child)
    matches, metadata = compare_saved_registration(persisted, prior)
    if not matches:
        raise BridgeError("The direct HCP changed outside the new EXECUTE child registration.")
    return dict(id=child.get("id"), reference=reference, parent_id=str(parent_id),
                alias=child.findtext("Alias"), row=int(child.findtext("nStbRow")),
                column=int(child.findtext("nStbCol")), metadata_changes=metadata,
                existing_coordinates_pending=pending)


def _saved_execute_positions(persisted, original, locations):
    positions, pending = dict(locations), []
    for node in persisted.findall("file"):
        name = node.findtext("Caption")
        old, new = original.get(name), locations.get(name)
        if old is None or new is None or old == new:
            continue
        registered = node.findtext("nStbRow"), node.findtext("nStbCol")
        if registered == tuple(map(str, old)):
            # A normal save can defer updates of relocated rows to the next F7.
            positions[name] = old
            pending.append(dict(reference=name, registered=list(old), native=list(new)))
    return positions, pending


def verify_deleted_editor_execute(before, after, parent_id, original, locations, *, program_type):
    prior, persisted = registration(before), registration(after)
    verify_execute_rows(prior, parent_id, original, program_type=program_type)
    if not locations.keys() <= original.keys():
        raise BridgeError("Deleting LD networks cannot add EXECUTE references.")
    positions, pending = _saved_execute_positions(persisted, original, locations)
    verify_execute_rows(persisted, parent_id, positions, program_type=program_type)
    expected_bytes = relocate_execute_rows(before, parent_id, original, positions, program_type=program_type,
                                           allow_removal=True)
    matches, metadata = compare_saved_registration(persisted, registration(expected_bytes))
    if not matches:
        raise BridgeError("The direct HCP changed beyond the reviewed EXECUTE removals and coordinates.")
    return dict(parent_id=str(parent_id), removed_references=sorted(original.keys() - locations.keys()),
                metadata_changes=metadata, existing_coordinates_pending=pending)


def add_imported_execute(hcp_raw, parent_id, row, col, stamp):
    return _add_execute(hcp_raw, parent_id, row, col, stamp, file_type="45", program_type="7")


def add_subprogram_execute(hcp_raw, parent_id, row, col, stamp):
    return _add_execute(hcp_raw, parent_id, row, col, stamp, file_type="1", program_type="1")


def relocate_execute_rows(hcp_raw, parent_id, original, relocated, *, program_type="1", allow_removal=False):
    """Keep surviving child registrations and edit only reviewed positions or removals."""
    if not relocated.keys() <= original.keys() or (not allow_removal and original.keys() != relocated.keys()):
        raise BridgeError("Cannot add or remove HCP child rows during relocation.")
    root = registration(hcp_raw)
    verify_execute_rows(root, parent_id, original, program_type=program_type)
    decoded = st.decode(hcp_raw)
    if not decoded.startswith(b"\xff\xfe"):
        raise BridgeError("Expected UTF-16LE registration for EXECUTE relocation.")
    xml = decoded.decode("utf-16-le")
    expected = registration(hcp_raw)
    for node, expected_row in zip(root, list(expected)):
        name = node.findtext("Caption")
        if name not in original or original[name] == relocated.get(name):
            continue
        remove = name not in relocated
        if not remove:
            old_row, old_col = original[name]
            new_row, new_col = relocated[name]
            if old_col != new_col or not 0 <= new_row <= 65535:
                raise BridgeError("Unsupported EXECUTE relocation for " + name)
            if node.findtext("nStbRow") == "-1":
                continue
        key = re.escape(node.get("id"))
        row_pattern = r'^\t<file id="' + key + r'">\r\n(?:(?!^\t</file>).)*^\t</file>\r\n'
        matches = list(re.finditer(row_pattern, xml, re.M | re.S))
        if len(matches) != 1:
            raise BridgeError("Native HCP row bytes differ for EXECUTE " + name)
        match = matches[0]
        changed = ""
        if remove:
            # The regex consumes the row's leading tab and final newline.
            # On the final row the preceding tail loses its indentation tab.
            index = list(expected).index(expected_row)
            if index == len(expected) - 1 and index > 0:
                previous = expected[index - 1]
                if previous.tail == "\n\t" and expected_row.tail == "\n":
                    previous.tail = "\n"
            expected.remove(expected_row)
        else:
            old_tag = "<nStbRow>{}</nStbRow>".format(old_row)
            if match.group().count(old_tag) != 1:
                raise BridgeError("Native HCP row bytes differ for EXECUTE " + name)
            changed = match.group().replace(old_tag, "<nStbRow>{}</nStbRow>".format(new_row), 1)
            expected_row.find("nStbRow").text = str(new_row)
        xml = xml[:match.start()] + changed + xml[match.end():]
    candidate = st.encode(xml.encode("utf-16-le"))
    observed = registration(candidate)
    verify_execute_rows(observed, parent_id, relocated, program_type=program_type)
    if ET.tostring(observed) != ET.tostring(expected):
        raise BridgeError("HCP EXECUTE relocation changed unrelated registration data.")
    return candidate


def _add_execute(hcp_raw, parent_id, row, col, stamp, *, file_type, program_type):
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, "LD EXECUTE", allow_sparse_ids=True)
    parent = [node for node in rows if node.get("id") == str(parent_id)]
    if (not archive_62 or len(parent) != 1 or parent[0].findtext("FileType") != file_type
            or parent[0].findtext("ProgType") != program_type or not 0 <= row <= 65535 or not 0 <= col <= 65535):
        raise BridgeError("Expected a registered V4.12.0.3 LD parent and native coordinates.")
    name = "_STB" + str(_next_row_id(rows))
    result, _ = _append_row(root, rows, decoded, name, "", stamp, **_execute_fields(parent_id, row, col, program_type))
    return result, name


def add_litest(hcp_raw, folder_raw, name, stamp):
    """Append one HCP row and one FB tree entry, and report its archive version."""
    return _add_fb(hcp_raw, folder_raw, name, stamp, "81", importing=False)


def add_ld_fb(hcp_raw, folder_raw, name, stamp):
    return _add_fb(hcp_raw, folder_raw, name, stamp, "45", importing=False)


def add_imported_fb(hcp_raw, folder_raw, name, stamp, file_type):
    if file_type not in ("81", "45"):
        raise BridgeError("Expected a LiteST or LD FB registration.")
    return _add_fb(hcp_raw, folder_raw, name, stamp, file_type, importing=True)


def _add_fb(hcp_raw, folder_raw, name, stamp, file_type, *, importing):
    kind = "LD FB" if file_type == "45" else "LiteST FB"
    require_new_identifier(name)
    if PureWindowsPath(name).is_reserved():
        raise BridgeError("Expected a non-device {} name.".format(kind))
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, kind, allow_sparse_ids=True)
    if not archive_62 and not name.isascii():
        raise BridgeError("Older FB registration requires an ASCII name.")
    if importing and not archive_62:
        raise BridgeError("FB transfer requires the observed V4.12.0.3 registration.")
    if file_type == "45" and not archive_62:
        raise BridgeError("New LD FB requires the observed V4.12.0.3 registration.")
    known_codes = {"81", "45"} if archive_62 else {"81"}
    known_fb = [r for r in rows if r.findtext("FileType") in known_codes and r.findtext("ProgType") == "7"]
    known_profile = any(
        [(x.tag, x.text or "") for x in row if x.tag not in {k for k, v in FIELDS if v is None}]
        == [(k, row.findtext("FileType") if k == "FileType" else v) for k, v in FIELDS if v is not None]
        and [x.tag for x in row] == [k for k, _ in FIELDS]
        and not any(x.attrib or len(x) for x in row)
        for row in known_fb
    )
    file_name = name + ".FB"
    new_hcp, new_id = _append_row(root, rows, decoded, name, file_name, stamp, FileType=file_type)
    layout = program_folders.read(folder_raw, 'fb')
    registered = program_folders.validate(layout, rows)
    if not archive_62 and (not folder_raw.startswith(b'AutoShop\r\n\t1\r\nPROG\r\nROOT\r\n')
                           or any(item.kind != 'FILE' or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.[Ff][Bb]', item.name)
                                  for item in layout.entries)
                           or tuple(layout.entries) != program_folders.display_order(layout, {})):
        raise BridgeError('The older FB tree requires the observed flat HCP registration.')
    first_fb = (archive_62 and folder_raw.startswith(b"AutoShop\r\n\t2\r\nPROG\r\nROOT\r\n")
                and not registered
                and not any(PureWindowsPath(row.findtext("FileName") or "").suffix.lower() == ".fb" for row in rows))
    if not (known_profile or first_fb):
        raise BridgeError("No observed {} registration profile in the selected HCP.".format(kind))
    new_folder = layout.render(program_folders.insert_program(layout.entries, (), file_name, registered))
    program_folders.validate(program_folders.read(new_folder, 'fb'), registration(new_hcp).findall('file'))
    return new_hcp, new_folder, new_id, archive_62


def subprogram_name(suffix):
    # Numeric aliases such as 002 are suffixes, never standalone identifiers.
    if not (isinstance(suffix, str) and suffix.isascii() and suffix.isdecimal()):
        require_new_identifier(suffix)
    name = "SBR_" + suffix
    require_new_identifier(name)
    return name


def add_fc(hcp_raw, folder_raw, name, stamp):
    require_new_identifier(name)
    if PureWindowsPath(name).is_reserved():
        raise BridgeError("Expected a non-device LiteST FC name.")
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, "LiteST FC", allow_sparse_ids=True)
    if not archive_62:
        raise BridgeError("Closed-project FC creation requires the observed V4.12.0.3 registration.")
    if not folder_raw.startswith(b"AutoShop\r\n\t2\r\nPROG\r\nROOT\r\n"):
        raise BridgeError("Unsupported folder.txt FC root layout.")
    layout = program_folders.read(folder_raw, 'fc')
    registered = program_folders.validate(layout, rows)
    file_name = name + ".FC"
    updated, row_id = _append_row(root, rows, decoded, name, file_name, stamp, FileType="82", ProgType="8")
    folder = layout.render(program_folders.insert_program(layout.entries, (), file_name, registered))
    program_folders.validate(program_folders.read(folder, 'fc'), registration(updated).findall('file'))
    return updated, folder, row_id


def add_subprogram(hcp_raw, folder_raw, suffix, stamp, *, ladder=False):
    name = subprogram_name(suffix)
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, "LD subprogram" if ladder else "LiteST subprogram",
                                                    allow_sparse_ids=True)
    if not archive_62:
        raise BridgeError("Closed-project subprogram creation requires the observed V4.12.0.3 registration.")
    filename = name + (".LD" if ladder else ".ST")
    layout = program_folders.read(folder_raw)
    programs = program_folders.validate(layout, rows)
    slots = {slot for role, slot in programs.values() if role == '1'}
    slot = next(index for index in range(len(slots) + 1) if str(index) not in slots)
    new_hcp, new_id = _append_row(root, rows, decoded, name, filename, stamp,
                                  FileType="1" if ladder else "80", ProgType="1", POUID=str(slot))
    folder = layout.render(program_folders.insert_program(layout.entries, (), filename, programs))
    program_folders.validate(program_folders.read(folder), registration(new_hcp).findall('file'))
    return new_hcp, folder, new_id, slot


def change_subprogram(hcp_raw, folder_raw, file, ident, locations, *, new_alias=None):
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, '2000-01-01 00:00:00', 'program maintenance',
                                                    allow_sparse_ids=True)
    if not archive_62:
        raise BridgeError('Program maintenance requires the observed V4.12.0.3 registration.')
    layout = program_folders.read(folder_raw)
    programs = program_folders.validate(layout, rows)
    target = next((row for row in rows if row.get('id') == ident), None)
    if (target is None or target.findtext('FileName') != file or programs.get(file, (None,))[0] != '1'
            or target.findtext('StbParentID') != '0'):
        raise BridgeError('Expected the exact standalone ordinary program and registration ID.')
    verify_execute_rows(root, ident, locations, program_type='1')
    slot = programs.pop(file)[1]
    source, = [item for item in layout.entries if item.kind == 'FILE' and item.name == file]
    remaining = tuple(item for item in layout.entries if item != source)
    xml = decoded.decode('utf-16-le')
    expected = registration(hcp_raw)
    affected = [ident]
    changes = {}
    new_file = None
    if new_alias is None:
        affected.extend(row.get('id') for row in rows if row.findtext('StbParentID') == ident)
    else:
        if not new_alias.startswith('SBR_') or target.findtext('FileType') != '80' or locations:
            raise BridgeError('Expected a plain LiteST subprogram and a full SBR_ destination.')
        subprogram_name(new_alias[4:])
        name = new_alias.upper()
        new_file = name + '.ST'
        changes = {'Caption': name, 'Alias': new_alias, 'FileName': new_file}
        names = {node.findtext(field, '').casefold() for node in rows for field in ('Caption', 'Alias')}
        if name.casefold() in names or any(new_file.casefold() == key.casefold() for key in programs):
            raise BridgeError('The destination already occurs in the HCP registration.')
        remaining = program_folders.insert_program(remaining, source.parent, new_file, programs)
    for row_id in affected:
        pattern = r'^\t<file id="' + re.escape(row_id) + r'">\r\n(?:(?!^\t</file>).)*^\t</file>\r\n'
        matches = list(re.finditer(pattern, xml, re.M | re.S))
        if len(matches) != 1:
            raise BridgeError('Native record bytes do not uniquely identify HCP row ' + row_id)
        match, = matches
        node = next(row for row in expected.findall('file') if row.get('id') == row_id)
        replacement = ''
        if changes:
            replacement = match.group()
            for tag, text in changes.items():
                field = node.find(tag)
                old_tag = '<{0}>{1}</{0}>'.format(tag, field.text)
                if replacement.count(old_tag) != 1:
                    raise BridgeError('Unexpected serialized HCP program field ' + tag)
                replacement = replacement.replace(old_tag, '<{0}>{1}</{0}>'.format(tag, text), 1)
                field.text = text
        else:
            expected.remove(node)
        xml = xml[:match.start()] + replacement + xml[match.end():]
    candidate = st.encode(xml.encode('utf-16-le'))
    observed = registration(candidate)
    if [ET.tostring(node).rstrip() for node in observed] != [ET.tostring(node).rstrip() for node in expected]:
        raise BridgeError('Program maintenance changed unrelated HCP registration data.')
    folder = layout.render(remaining)
    program_folders.validate(program_folders.read(folder), observed.findall('file'))
    return candidate, folder, dict(source=file, target=new_file, registration_id=ident, pou_id=int(slot),
                                   deleted_ids=affected if new_file is None else [], alias=new_alias)


def add_structure(hcp_raw, folder_raw, name, stamp):
    require_new_identifier(name)
    if PureWindowsPath(name).is_reserved():
        raise BridgeError("Expected a non-device structure name.")
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, "structure", allow_single_id_gap=True)
    if not archive_62:
        raise BridgeError("Closed-project structure creation requires the observed V4.12.0.3 registration.")

    variable_root = b"\r\nVAR\r\nROOT\r\n"
    structure_root = ("\r\n\tSTRUROOT\t结构体\r\n").encode("utf-8")
    enum_root = ("\r\n\tENUMROOT\t枚举\r\n").encode("utf-8")
    if (not folder_raw.startswith((b"AutoShop\r\n\t1\r\nPROG\r\nROOT\r\n", b"AutoShop\r\n\t2\r\nPROG\r\nROOT\r\n"))
            or any(folder_raw.count(marker) != 1 for marker in (variable_root, structure_root, enum_root))):
        raise BridgeError("Unsupported folder.txt structure root layout.")
    structure_marker = folder_raw.index(structure_root)
    start = structure_marker + len(structure_root)
    stop = folder_raw.index(enum_root) + 2
    variable_entries = folder_raw.index(variable_root) + len(variable_root)
    if structure_marker + 2 != variable_entries or stop < start:
        raise BridgeError("Expected a flat structure root before the enum root in folder.txt.")

    section = folder_raw[start:stop]
    files = re.findall(rb"\t\tFILE\t([^\t\r\n]+)\r\n", section)
    if b"".join(b"\t\tFILE\t" + path + b"\r\n" for path in files) != section:
        raise BridgeError("Expected only direct structure files under STRUROOT.")
    registered = []
    for row in rows:
        path = row.findtext("FileName") or ""
        file_type = row.findtext("FileType")
        if file_type != "31" and PureWindowsPath(path).suffix.lower() != ".stru":
            continue
        if (file_type != "31" or row.findtext("ProgType") != "3" or PureWindowsPath(path).name != path
                or PureWindowsPath(path).suffix.lower() != ".stru"):
            raise BridgeError("Unsupported structure row in the HCP.")
        registered.append(path.encode("utf-8"))
    if sorted(files) != sorted(registered):
        raise BridgeError("folder.txt structure root does not match the direct HCP.")

    filename = name + ".stru"
    new_hcp, new_id = _append_row(root, rows, decoded, name, filename, stamp, FileType="31", ProgType="3")
    new_line = ("\t\tFILE\t" + filename + "\r\n").encode("utf-8")
    return new_hcp, folder_raw[:stop] + new_line + folder_raw[stop:], new_id


def gvt_folder_bounds(folder_raw):
    var_root = b'\r\nVAR\r\nROOT\r\n'
    enum_root = '\r\n\tENUMROOT\t枚举\r\n'.encode('utf-8')
    fb_root = b'\r\nFB\r\nROOT\r\n'
    if any(folder_raw.count(marker) != 1 for marker in (var_root, enum_root, fb_root)):
        raise BridgeError('Unsupported folder.txt global variable root.')
    start = folder_raw.index(enum_root) + len(enum_root)
    stop = folder_raw.index(fb_root) + 2
    if not folder_raw.index(var_root) < start <= stop:
        raise BridgeError('Global table section lies outside the observed variable root.')
    return start, stop


def add_gvt(hcp_raw, folder_raw, name, stamp):
    require_new_identifier(name)
    if PureWindowsPath(name).is_reserved():
        raise BridgeError('Expected a non-device global table name.')
    root, rows, decoded, archive_62 = _project_rows(hcp_raw, stamp, 'global variable table', allow_single_id_gap=True)
    if not archive_62:
        raise BridgeError('Closed-project global table creation requires the observed V4.12.0.3 registration.')
    start, stop = gvt_folder_bounds(folder_raw)
    section = folder_raw[start:stop]
    files = re.findall(rb'\tFILE\t([^\t\r\n]+)\r\n', section)
    if section != b''.join(b'\tFILE\t' + path + b'\r\n' for path in files):
        raise BridgeError('Expected direct table entries after the enum root.')
    other_sections = folder_raw[:start] + folder_raw[stop:]
    registered = []
    for row in rows:
        path = row.findtext('FileName') or ''
        if row.findtext('FileType') != '30' and PureWindowsPath(path).suffix.casefold() != '.gvt':
            continue
        if (row.findtext('FileType') != '30' or row.findtext('ProgType') != '3'
                or PureWindowsPath(path).name != path or PureWindowsPath(path).suffix.casefold() != '.gvt'):
            raise BridgeError('Unsupported GVT registration row.')
        registered.append(path.encode('utf-8'))
    builtins = [b'VarList.gdt', '功能块实例.fbi'.encode('utf-8')]
    if (not registered or files[:2] != builtins or sorted(files[2:]) != sorted(registered)
            or re.search(rb'\tFILE\t[^\r\n]+\.gvt\r\n', other_sections, re.I)):
        raise BridgeError('folder.txt global tables differ from direct HCP registration.')
    filename = name + '.gvt'
    new_hcp, new_id = _append_row(root, rows, decoded, name, filename, stamp, FileType='30', ProgType='3')
    # Keep existing order and insert before the first greater GVT name. The
    # native tree places the named ASCII sample before the default Chinese table.
    entry = b'\tFILE\t'
    previous = next((path for path in files[2:] if path.decode('utf-8').casefold() > filename.casefold()), None)
    offset = stop if previous is None else folder_raw.index(entry + previous + b'\r\n', start, stop)
    return new_hcp, folder_raw[:offset] + entry + filename.encode('utf-8') + b'\r\n' + folder_raw[offset:], new_id
