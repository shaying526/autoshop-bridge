"""Read registered EtherCAT PDO allocation, axis entries and explicit ST bindings."""

import re
import struct
from pathlib import Path

from autoshop_bridge.errors import BridgeError, ConflictError, FormatRejection
from autoshop_bridge.formats.tables import UNALLOCATED_ADDRESS, parse
from autoshop_bridge.projects.inventory import bounded_read, member_path, registration, select_project
from autoshop_bridge.projects.query import IDENT, masked_source
from autoshop_bridge.storage import regular_file, sha256


_FIELD = struct.Struct("<II")
_AXIS_NAME = 0x80000129
_AXIS_ENTRY = 0x8000021B
_SLAVE_ENTRY = 0x30000202


def _fields(data, start, first, count):
    """Read consecutive, length-bounded fields from one observed native record."""
    fields = []
    for tag in range(first, first + count):
        if start + _FIELD.size > len(data):
            return None
        code, length = _FIELD.unpack_from(data, start)
        start += _FIELD.size
        if code != tag or length > 4096 or start + length > len(data):
            return None
        fields.append(data[start:start + length])
        start += length
    return fields


def _entry(data, offset, first):
    fields = _fields(data, offset, first, 10)
    if fields is None or any(len(fields[n]) != 4 for n in (0, 2, 3, 4, 5, 6, 9)):
        return None
    flag, index, subindex, bits = (int.from_bytes(fields[n], "little") for n in (0, 2, 3, 4))
    try:
        label, alias, wire_type = (fields[n].decode("utf-8") for n in (1, 7, 8))
    except UnicodeDecodeError:
        return None
    if (index > 0xFFFF or subindex > 0xFF or not 1 <= bits <= 256 or not label
            or not wire_type or alias and not alias.isidentifier()):
        return None
    return dict(index=index, subindex=subindex, bit_length=bits, label=label,
                generated_variable=alias, wire_type=wire_type, record_offset=offset, flag_raw=flag)


def _offsets(data, tag):
    return (m.start() for m in re.finditer(re.escape(struct.pack("<I", tag)), data))


def _axis_regions(data):
    axes = []
    names = set()
    for offset in _offsets(data, _AXIS_NAME):
        fields = _fields(data, offset, _AXIS_NAME, 2)
        if fields is None or len(fields[1]) != 4 or not fields[0].startswith(b"Axis_"):
            continue
        try:
            name = fields[0].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if not re.fullmatch(r"Axis_[0-9]+[^\x00-\x1f]*", name) or name.casefold() in names:
            raise FormatRejection("Invalid or duplicate EtherCAT axis identity.",
                                  code="ethercat_axis_layout_unobserved", context=dict(offset=offset))
        names.add(name.casefold())
        axes.append((name, offset))
    if not axes:
        raise FormatRejection("No supported EtherCAT axis declaration records.",
                              code="ethercat_axis_layout_unobserved", context=dict(stage="axis_records"))
    limits = [offset for _, offset in axes[1:]] + [len(data)]
    return {name: (offset, end) for (name, offset), end in zip(axes, limits)}


def _use_sites(project_file, data, aliases):
    from tools.diagnostics.inspect_autoshop_ladder import inspect_program_bytes

    document = inspect_program_bytes(data, read_only_archive_62=True)
    sites = {alias: [] for alias in aliases}
    canonical = {alias.casefold(): alias for alias in aliases}
    identifier = IDENT.pattern
    assignment = re.compile(rf"(?<![\w.])({identifier}(?:\.{identifier})*)\s*:=\s*({identifier})\s*(?=[,;)]|\Z)")
    for element in document["elements"]:
        source = masked_source(element.get("embedded_st", {}).get("source", ""))
        for match in assignment.finditer(source):
            alias = canonical.get(match[2].casefold())
            if alias:
                sites[alias].append(dict(file=project_file, network=element["network_marker_ordinal"],
                                         element_id=element["id"], parameter=match[1],
                                         line=source.count("\n", 0, match.start()) + 1))
    return sites


def read_snapshot(configuration, generated, axes, index, subindex, *, consumer=None):
    regions = _axis_regions(configuration)
    if not axes or len(set(axes)) != len(axes) or any(name not in regions for name in axes):
        raise BridgeError("Select unique exact EtherCAT axis names. Available: " + ", ".join(regions))
    try:
        table = parse(generated, "gvt")
    except BridgeError as exc:
        raise FormatRejection("Cannot read the generated EtherCAT variable table: " + str(exc),
                              code="ethercat_generated_table_unobserved",
                              context=dict(stage="generated_variable_table")) from exc
    variables = {row.name: row for row in table.rows}
    slaves = {}
    bindings = []
    for tag, target in ((_SLAVE_ENTRY, slaves), (_AXIS_ENTRY, bindings)):
        for offset in _offsets(configuration, tag):
            entry = _entry(configuration, offset, tag)
            if entry is None or (entry["index"], entry["subindex"]) != (index, subindex):
                continue
            if tag == _SLAVE_ENTRY and entry["flag_raw"] == 1 and entry["generated_variable"]:
                target.setdefault(entry["generated_variable"], []).append(entry)
            elif tag == _AXIS_ENTRY:
                target.append(entry)
    items = []
    for name in axes:
        start, end = regions[name]
        found = [binding for binding in bindings if start < binding["record_offset"] < end]
        row = dict(axis=name, axis_record_offset=start, status="axis_entry_not_observed")
        if len(found) > 1:
            row.update(status="ambiguous_axis_entry", axis_entry_offsets=[f["record_offset"] for f in found])
        if len(found) == 1:
            axis_entry = found[0]
            alias = axis_entry["generated_variable"]
            row.update(axis_entry=axis_entry, status="unmapped" if not alias else "pdo_entry_unverified")
            matching = slaves.get(alias, [])
            if len(matching) > 1:
                row.update(status="ambiguous_txpdo", txpdo_offsets=[entry["record_offset"] for entry in matching])
            if len(matching) == 1:
                tx = matching[0]
                row.update(txpdo=tx, status="txpdo_axis_descriptor_mismatch")
                if any(tx[key] != axis_entry[key] for key in ("label", "wire_type", "bit_length")):
                    items.append(row)
                    continue
                var = variables.get(alias)
                row["status"] = "generated_variable_missing"
                if var is not None:
                    row["status"] = "generated_variable_descriptor_mismatch"
                if var is not None and var.comment == axis_entry["label"]:
                    address = var.metadata["address_raw"]
                    row.update(status=("generated_variable_unallocated" if address == UNALLOCATED_ADDRESS
                                       else "verified_axis_txpdo_and_variable"), generated_variable=dict(
                        name=alias, type=var.document()["data_type"], address_raw=address,
                        record_offset=var.start))
        items.append(row)
    if consumer is not None:
        aliases = [row["generated_variable"]["name"] for row in items if "generated_variable" in row]
        try:
            sites = _use_sites(*consumer, aliases)
        except BridgeError as exc:
            raise FormatRejection("Cannot read the EtherCAT consumer: " + str(exc),
                                  code="ethercat_consumer_layout_unobserved",
                                  context=dict(stage="embedded_st_use", file=consumer[0])) from exc
        for row in items:
            if "generated_variable" in row:
                row["consumer_assignments"] = sites[row["generated_variable"]["name"]]
    return items


def pdo_address(pdo):
    if not re.fullmatch(r"[0-9a-fA-F]{1,4}:[0-9a-fA-F]{1,2}", pdo):
        raise BridgeError("PDO must be a hexadecimal index:subindex, such as 6061:00.")
    return tuple(int(value, 16) for value in pdo.split(":"))


def _load_inputs(project, consumer, *, generated):
    hcp = regular_file(select_project(project))
    try:
        before = bounded_read(hcp)
    except PermissionError as exc:
        raise FormatRejection("Cannot read direct HCP registration. Save and close this project, then recheck access.",
                              code="ethercat_hcp_unavailable",
                              context=dict(stage="direct_hcp", path=str(hcp), os_error=str(exc))) from exc
    registered = registration(before).findall("file")
    files = {"EtherCat.dat": "36"}
    if generated:
        files["SYS_ETHERCAT.ecgvt"] = "52"
    if consumer is not None:
        if Path(consumer).suffix.lower() != ".ld":
            raise BridgeError("Select an exact registered LD file for the optional consumer query.")
        # LD program tags can vary by layout. The registered extension and the
        # independent ladder reader both qualify the actual consumer document.
        files[consumer] = None
    sources = {}
    for name, expected in files.items():
        nodes = [node for node in registered if (node.findtext("FileName") or "").casefold() == name.casefold()]
        if (len(nodes) != 1 or nodes[0].findtext("FileName") != name
                or expected is not None and nodes[0].findtext("FileType") != expected):
            raise BridgeError("No supported EtherCAT input registration for " + name)
        parts = member_path(name)
        path = regular_file(hcp.parent.joinpath(*parts))
        if hcp.parent not in path.parents:
            raise BridgeError("EtherCAT input resolves outside the project.")
        sources[name] = (path, bounded_read(path))
    return hcp, before, sources


def _verify_inputs(hcp, before, sources):
    if bounded_read(hcp) != before or any(bounded_read(path) != raw for path, raw in sources.values()):
        raise ConflictError("EtherCAT registration or source files changed during observation.")


def read_axes(project, consumer=None):
    """Report observed axis records and exact direct MC axis operands, without inferring station order."""
    hcp, before, sources = _load_inputs(project, consumer, generated=False)
    regions = _axis_regions(sources["EtherCat.dat"][1])
    references = []
    if consumer:
        from tools.diagnostics.inspect_autoshop_ladder import inspect_program_bytes
        graph = inspect_program_bytes(sources[consumer][1], read_only_archive_62=True)
        for element in graph["elements"]:
            block = element.get("block", {})
            if element["kind_raw"] != 14 or not block.get("name", "").startswith("MC_"):
                continue
            for pin in block["pins"]:
                if pin["name"] == "Axis" and pin["direction_code"] == 0:
                    references.append(dict(network=element["network_marker_ordinal"], element_id=element["id"],
                                           instruction=block["name"], operand=pin["actual"],
                                           exact_name_match=pin["actual"] in regions))
    _verify_inputs(hcp, before, sources)
    return dict(status="axis_read", read_only=True, project=str(hcp), consumer=consumer,
                axes=[dict(name=name, record_offset=start) for name, (start, _) in regions.items()],
                mc_references=references, scope="observed_ethercat_axes_and_direct_ld_mc_inputs",
                unverified=["station_binding", "mechanical_parameters", "indirect_references"],
                hcp_sha256=sha256(before), files={name: sha256(raw) for name, (_, raw) in sources.items()})


def read(project, axis, pdo="6061:00", consumer=None):
    hcp, before, sources = _load_inputs(project, consumer, generated=True)
    index, subindex = pdo_address(pdo)
    items = read_snapshot(sources["EtherCat.dat"][1], sources["SYS_ETHERCAT.ecgvt"][1],
                          axis, index, subindex,
                          consumer=(consumer, sources[consumer][1]) if consumer else None)
    _verify_inputs(hcp, before, sources)
    return dict(status="ethercat_pdo_read", read_only=True, project=str(hcp), pdo=f"{index:04X}:{subindex:02X}",
                esi_status="not_checked",
                consumer=consumer, axes=items, hcp_sha256=sha256(before),
                files={name: dict(path=str(path), sha256=sha256(raw)) for name, (path, raw) in sources.items()})
