"""Closed-project diagnostics for explicit ESI, library and type sources."""

import re
from collections import Counter
from pathlib import Path

from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import ethercat_esi, fb, fc, structure, system_variables
from autoshop_bridge.formats.scalar_types import descriptor
from autoshop_bridge.projects import ethercat_pdo, inventory
from autoshop_bridge.projects.offline_guard import exclusive_hcp
from autoshop_bridge.storage import sha256


_LIBRARY_FILE = re.compile(r"(?P<name>.+)-v(?P<version>[0-9]+(?:\.[0-9]+){1,3})\.fe", re.I)
_PROJECT_TYPES = {("31", "3"): "structure", ("81", "7"): "litest_fb", ("45", "7"): "ld_fb"}
_INTERFACES = {**_PROJECT_TYPES, ("82", "8"): "litest_fc"}


def _file(path):
    try:
        raw = inventory.bounded_read(path)
    except FileNotFoundError:
        return {"path": str(path), "state": "missing"}, None
    except (OSError, BridgeError) as exc:
        return {"path": str(path), "state": "unreadable", "error": str(exc)}, None
    return {"path": str(path), "state": "present", "sha256": sha256(raw)}, raw


def _observe(path, observations):
    record, raw = _file(path)
    previous = observations.setdefault(path, record)
    if previous != record:
        raise ConflictError("Dependency input changed during observation: " + str(path))
    return record, raw


def _member(root, name):
    path = root.joinpath(*inventory.member_path(name)).resolve()
    if root not in path.parents:
        raise BridgeError("Dependency file resolves outside the project: " + name)
    return path


def _catalog_files(roots, suffix, directories):
    for supplied in roots or ():
        root = Path(supplied).resolve()
        paths = _list(root, suffix)
        key = root, suffix
        if key in directories:
            continue
        directories[key] = paths
        for path in paths:
            if path.resolve().parent != root:
                raise BridgeError("Catalog file resolves outside its supplied directory: " + str(path))
            yield path


def _list(root, suffix):
    if not root.is_dir():
        raise BridgeError("Dependency catalog directory is unavailable: " + str(root))
    return tuple(sorted(path for path in root.iterdir() if path.suffix.lower() == suffix and path.is_file()))


def _esi_catalog(roots, observations, directories):
    entries, errors = [], []
    for path in _catalog_files(roots, ".xml", directories):
        source, raw = _observe(path, observations)
        if raw is None:
            errors.append(source)
            continue
        try:
            devices = ethercat_esi.devices(raw)
        except BridgeError as exc:
            errors.append(dict(source, state="unrecognized_esi", error=str(exc)))
            continue
        if devices:
            entries.extend(dict(device, source=source) for device in devices)
    return entries, errors


def _station_esi(station, catalog, *, checked, incomplete):
    same_product = [row for row in catalog if (row["vendor_id"], row["product_code"])
                    == (station["vendor_id"], station["product_code"])]
    exact = [row for row in same_product if row["revision"] == station["revision"]]
    distinct = {(row["source"]["sha256"], row["device_index"]) for row in exact}
    if not checked:
        status = "not_checked"
    elif len(distinct) > 1:
        status = "ambiguous_esi"
    elif distinct:
        status = "exact_esi_present"
    elif incomplete:
        status = "esi_catalog_incomplete"
    elif same_product:
        status = "esi_revision_mismatch"
    else:
        status = "esi_missing"
    return dict(station, esi_status=status, esi_matches=exact, other_revisions=[
        row for row in same_product if row["revision"] != station["revision"]])


def _ethercat(root, rows, roots, pdo, observations, directories):
    registered = [row for row in rows if row.findtext("FileType") == "36"]
    if not registered:
        return dict(status="not_registered", stations=[])
    if len(registered) != 1 or registered[0].findtext("FileName") != "EtherCat.dat":
        return dict(status="registration_unobserved", stations=[])
    source, raw = _observe(_member(root, "EtherCat.dat"), observations)
    result = dict(source=source, stations=[])
    if raw is None:
        return dict(result, status="configuration_" + source["state"])
    try:
        stations = ethercat_esi.stations(raw)
    except BridgeError as exc:
        return dict(result, status="station_layout_unobserved", error=str(exc),
                    diagnostic=getattr(exc, "context", {}))
    catalog, errors = _esi_catalog(roots, observations, directories) if stations else ([], [])
    result.update(status="observed" if stations else "no_configured_stations", esi_catalog_errors=errors,
                  esi_device_count=len(catalog), catalog_directories=[str(path) for path, suffix in directories
                                                                    if suffix == ".xml"],
                  stations=[_station_esi(row, catalog, checked=bool(roots), incomplete=bool(errors)) for row in stations])
    if stations:
        result["generated_pdo"] = _generated_pdo(root, rows, raw, pdo, observations)
    return result


def _generated_pdo(root, rows, configuration, pdo, observations):
    matches = [row for row in rows if row.findtext("FileType") == "52"
               and row.findtext("FileName") == "SYS_ETHERCAT.ecgvt"]
    if len(matches) != 1:
        return dict(status="generated_table_registration_unobserved")
    source, raw = _observe(_member(root, "SYS_ETHERCAT.ecgvt"), observations)
    if raw is None:
        return dict(status="generated_table_" + source["state"], source=source)
    try:
        axes = list(ethercat_pdo._axis_regions(configuration))
        entries = ethercat_pdo.read_snapshot(configuration, raw, axes, *pdo)
    except BridgeError as exc:
        return dict(status="pdo_layout_unobserved", source=source, error=str(exc))
    cache_discrepancies = [row["axis"] for row in entries if row["status"] in (
        "generated_variable_missing", "generated_variable_descriptor_mismatch")]
    return dict(status="binding_discrepancy" if cache_discrepancies else "observed",
                pdo="{:04X}:{:02X}".format(*pdo), source=source, axes=entries, inconsistent_axes=cache_discrepancies)


def _expectations(values):
    result = {}
    for value in values or ():
        if value.count("=") != 1:
            raise BridgeError("Library expectation must have the form Name=version.")
        name, version = value.split("=")
        key = name.casefold()
        if not name or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version) or key in result:
            raise BridgeError("Invalid or duplicate expected library version: " + value)
        result[key] = version
    return result


def _library_status(candidates, expected, checked):
    available = [item for item in candidates if item["source"]["state"] == "present"]
    if not checked:
        return "catalog_not_checked"
    if not candidates:
        return "library_package_missing"
    if not available:
        return "library_package_unreadable"
    matching = [item for item in available if expected is None or item["version"] == expected]
    if not matching:
        return "library_version_mismatch"
    if len({(item["version"], item["source"]["sha256"]) for item in matching}) > 1:
        return "library_package_ambiguous"
    return "expected_version_named_candidate" if expected else "named_candidate"


def _libraries(root, rows, roots, expected_versions, observations, directories):
    packages = {}
    for path in _catalog_files(roots, ".fe", directories):
        match = _LIBRARY_FILE.fullmatch(path.name)
        if match is not None:
            found, _ = _observe(path, observations)
            packages.setdefault(match["name"].casefold(), []).append(dict(version=match["version"], source=found))
    library_rows = [row for row in rows if row.findtext("FileType") == "48"]
    duplicate = Counter((row.findtext("Caption") or "").casefold() for row in library_rows)
    result, unassociated, unqualified = [], [], []
    for row in library_rows:
        name = row.findtext("Caption") or ""
        file = row.findtext("FileName") or ""
        key = name.casefold()
        if (not name or duplicate[key] != 1 or row.findtext("ProgType") != "3" or file != name+".flib"):
            unqualified.append(dict(file=file, name=name, registration_id=row.get("id"),
                                    reason="library_registration_unobserved"))
            continue
        reference, _ = _observe(_member(root, file), observations)
        candidates = packages.get(key, [])
        expected = expected_versions.get(key)
        result.append(dict(name=name, registration_id=row.get("id"), reference=reference, exports=[],
                           expected_version=expected, package_evidence="file_name_and_sha256",
                           package_status=_library_status(candidates, expected, bool(roots)), packages=candidates))
    unknown = expected_versions.keys() - duplicate.keys()
    if unknown:
        raise BridgeError("Expected versions reference unregistered libraries: " + ", ".join(sorted(unknown)))
    for row in rows:
        kind = row.findtext("FileType")
        if kind not in ("49", "50", "51"):
            continue
        file = row.findtext("FileName") or ""
        name = row.findtext("Caption") or ""
        if file != name+".libtemp" or row.findtext("ProgType") != "3":
            unassociated.append(dict(file=file, reason="export_registration_unobserved"))
            continue
        owners = [entry for entry in result if name.startswith(entry["name"]+"-")]
        if len(owners) != 1:
            unassociated.append(dict(file=file, reason="export_parent_unresolved"))
            continue
        owner = owners[0]
        source, _ = _observe(_member(root, file), observations)
        owner["exports"].append(dict(name=name[len(owner["name"])+1:], file_type_raw=kind, source=source))
    return dict(catalog_checked=bool(roots), libraries=result,
                catalog_directories=[str(path) for path, suffix in directories if suffix == ".fe"],
                unqualified_libraries=unqualified, unassociated_exports=unassociated)


def _project_declarations(kind, raw):
    if kind == "structure":
        obj = structure.parse(raw)
        return obj["name"], obj["members"]
    parser = {"litest_fb": fb.parse, "ld_fb": fb.parse_ladder_declarations, "litest_fc": fc.parse}[kind]
    obj = parser(raw)
    return obj.program_name, [var.as_dict(index) for index, var in enumerate(obj.variables)]


def _declarations(root, rows, names, installed, libraries, observations, query, trace=None):
    origin, direction, pin, default, offset, limit = query
    selected = {name.casefold() for name in names or ()}
    filtered = any(value is not None for value in (direction, pin, default))
    matches, unavailable = [], []
    total = 0

    def wanted(name):
        return not selected or name.casefold() in selected

    def collect(identity, fields):
        nonlocal total
        counts = Counter()
        size = len(fields)
        start = total
        if not fields and not filtered:
            fields = [None]
        for field in fields:
            declaration = None
            if field is not None:
                category = field.get("category", "MEMBER")
                if direction is not None and category != direction:
                    counts["direction_mismatch"] += 1
                    continue
                if pin is not None and field["name"].casefold() != pin.casefold():
                    counts["pin_name_mismatch"] += 1
                    continue
                if default is not None and field.get("initial_value_raw") != default:
                    counts["default_mismatch" if "initial_value_raw" in field else "default_not_observed"] += 1
                    continue
                declaration = dict(name=field["name"], direction=category,
                                   data_type=field.get("display_data_type", field.get("data_type")),
                                   type_code=field.get("type_code"), display_order=field.get("display_order"),
                                   default_raw=field.get("initial_value_raw"),
                                   default_observed="initial_value_raw" in field)
            if offset <= total < offset + limit:
                matches.append(dict(identity, declaration=declaration))
            total += 1
        if trace is not None and identity["origin"] != "library":
            trace.append(dict(identity, declaration_count=size, matched_count=total-start,
                              first_rejections=dict(counts), type_only_row=not size and not filtered))

    if origin in ("all", "project"):
        for row in rows:
            name = row.findtext("Caption") or ""
            kind = _INTERFACES.get((row.findtext("FileType"), row.findtext("ProgType")))
            if not kind or not wanted(name):
                continue
            file = row.findtext("FileName") or ""
            source, raw = _observe(_member(root, file), observations)
            identity = dict(origin="project", kind=kind, name=name, registration_id=row.get("id"), source=source)
            if raw is None:
                unavailable.append(dict(identity, reason="source_" + source["state"]))
                continue
            try:
                native_name, fields = _project_declarations(kind, raw)
            except BridgeError as exc:
                unavailable.append(dict(identity, reason="layout_unobserved", error=str(exc)))
                continue
            # An untouched 6.2 FC has a byte-exact anonymous container and zero declarations.
            if kind == "litest_fc" and not native_name and not fields and raw == fc.new_litest(name):
                identity["anonymous_blank"] = True
            elif native_name.casefold() != name.casefold():
                unavailable.append(dict(identity, reason="declaration_name_mismatch", native_name=native_name))
                continue
            collect(identity, fields)
    if origin in ("all", "system"):
        for name, entry in installed.items():
            if wanted(name):
                collect(dict(origin="system", kind="vendor_system_type", name=name,
                             type_code=entry["type_code"]), entry["members"])
    if origin in ("all", "library"):
        for library in libraries["libraries"]:
            for export in library["exports"]:
                name = library["name"] + "." + export["name"]
                if wanted(name):
                    identity = dict(origin="library", kind="library_export", name=name,
                                    source=export["source"], package_status=library["package_status"],
                                    reference_state=library["reference"]["state"], file_type_raw=export["file_type_raw"])
                    unavailable.append(dict(identity, reason="library_interface_not_decoded"))
                    collect(identity, [])
    if origin in ("all", "builtin"):
        for name in ("BOOL", "INT", "DINT", "REAL", "BYTE", "IP", "STRING"):
            if wanted(name):
                collect(dict(origin="builtin", kind="builtin", name=name, type_code=descriptor(name).code), [])
    return dict(matches=matches, match_count=total, offset=offset, limit=limit,
                next_offset=offset + limit if offset + limit < total else None, unavailable=unavailable)


def _explain_type(row, libraries, trace, unavailable, query, system_status):
    requested = row["requested"].casefold()
    origin, direction, pin, default, _, _ = query
    alternatives = []
    if "." not in requested:
        for library in libraries["libraries"]:
            for export in library["exports"]:
                if export["name"].casefold() == requested:
                    alternatives.append(dict(qualified_name=library["name"]+"."+export["name"],
                                             package_status=library["package_status"],
                                             reference_state=library["reference"]["state"],
                                             export_state=export["source"]["state"]))
    origins = {"builtin":"builtin", "vendor_system_type":"system", "library_export":"library"}
    candidates = [dict(origin=origins.get(item["kind"], "project"), **item) for item in row["matches"]]
    for item in candidates:
        item["in_source_filter"] = origin in ("all", item["origin"])
    reasons = []
    if row["status"] == "ambiguous_type":
        reasons.append("multiple_origins" if len({c["origin"] for c in candidates}) > 1 else "duplicate_origin")
    if candidates and not any(c["in_source_filter"] for c in candidates):
        reasons.append("source_filtered_out")
    if not candidates:
        reasons.append("no_exact_type_observed")
    if alternatives:
        reasons.append("qualified_library_name_required")
    details = [item for item in trace if item["name"].casefold() == requested]
    missing = [item for item in unavailable if item["name"].casefold() == requested]
    return dict(requested=row["requested"], status=row["status"], candidates=candidates,
                reasons=reasons, library_alternatives=alternatives, system_catalog_status=system_status,
                filters=dict(origin=origin, direction=direction, pin_name=pin, default_raw=default),
                observed=details, unavailable=missing,
                pre_page_match_count=sum(item["matched_count"] for item in details)
                + (sum(item["origin"] == "library" for item in missing)
                   if direction is None and pin is None and default is None else 0))


def _type_sources(root, rows, names, model, definitions_dir, libraries, observations, query=None, explain=False):
    installed = {}
    sources = []
    status = "not_checked"
    if definitions_dir is not None:
        directory = Path(definitions_dir).resolve()
        inputs = [_observe(directory/name, observations) for name in ("SysVarDef.xml", "SysDataTypeDef.xml")]
        sources = [info for info, _ in inputs]
        if all(raw is not None for _, raw in inputs):
            try:
                installed = system_variables.parse(*(raw for _, raw in inputs), model)["types"]
                status = "observed"
            except BridgeError as exc:
                status = "layout_unobserved"
                sources = [*sources, dict(error=str(exc))]
        else:
            status = "source_unavailable"
    types = []
    for requested in names or ():
        if not requested or not all(part.isidentifier() for part in requested.split(".")):
            raise BridgeError("Type query requires an exact identifier or qualified library type.")
        canonical = requested.casefold()
        matches = []
        builtin = descriptor(requested)
        if builtin is not None:
            matches.append(dict(kind="builtin", name=builtin.canonical, type_code=builtin.code))
        for row in rows:
            kind = (_INTERFACES if query else _PROJECT_TYPES).get((row.findtext("FileType"), row.findtext("ProgType")))
            name = row.findtext("Caption") or ""
            if kind is not None and name.casefold() == canonical:
                source, _ = _observe(_member(root, row.findtext("FileName") or ""), observations)
                matches.append(dict(kind=kind, name=name, registration_id=row.get("id"), source=source))
        for name, definition in installed.items():
            if name.casefold() == canonical:
                if builtin is not None and definition["type_code"] == builtin.code and not definition["members"]:
                    continue
                matches.append(dict(kind="vendor_system_type", name=name, type_code=definition["type_code"],
                                    member_count=len(definition["members"])))
        for library in libraries["libraries"]:
            for export in library["exports"]:
                name = library["name"] + "." + export["name"]
                if name.casefold() == canonical:
                    matches.append(dict(kind="library_export", name=name, source=export["source"],
                                        package_status=library["package_status"], file_type_raw=export["file_type_raw"]))
        if len(matches) > 1:
            outcome = "ambiguous_type"
        elif not matches:
            outcome = "type_not_observed"
        elif matches[0].get("source", {}).get("state", "present") != "present":
            outcome = "registered_type_source_unavailable"
        else:
            outcome = "type_source_identified"
        types.append(dict(requested=requested, status=outcome, matches=matches))
    result = dict(system_catalog_status=status, system_sources=sources, types=types)
    if query:
        trace = [] if explain else None
        result["declarations"] = _declarations(root, rows, names, installed, libraries, observations, query, trace)
        if explain:
            result["explanations"] = [_explain_type(row, libraries, trace, result["declarations"]["unavailable"],
                                                     query, status) for row in types]
    return result


def read(project, esi_dir=None, library_dir=None, system_definitions_dir=None, type_name=None, expect_library=None,
         pdo="6061:00", *, type_source=None, pin_direction=None, pin_name=None, default_raw=None,
         type_offset=None, type_limit=None, explain_types=False):
    query = None
    if explain_types and not type_name:
        raise BridgeError("--explain-types requires at least one --type-name.")
    if explain_types or any(v is not None for v in (type_source, pin_direction, pin_name, default_raw, type_offset, type_limit)):
        if type_source not in (None, "all", "project", "system", "library", "builtin"):
            raise BridgeError("Unknown type source.")
        if pin_direction not in (None, "IN", "OUT", "INOUT", "VAR", "MEMBER"):
            raise BridgeError("Unknown declaration direction.")
        if pin_name is not None and not pin_name.isidentifier():
            raise BridgeError("Expected a declaration identifier.")
        if type_offset is not None and type_offset < 0 or type_limit is not None and not 1 <= type_limit <= 200:
            raise BridgeError("Expected a nonnegative type offset and a type limit of 1..200.")
        query = (type_source or "all", pin_direction, pin_name, default_raw, type_offset or 0, type_limit or 20)
    hcp = inventory.select_project(project).resolve()
    observations, directories = {}, {}
    address = ethercat_pdo.pdo_address(pdo)
    with exclusive_hcp(hcp) as raw:
        registration = inventory.registration(raw)
        rows = registration.findall("file")
        model = registration.findtext("GCMModal")
        ethercat = _ethercat(hcp.parent, rows, esi_dir, address, observations, directories)
        libraries = _libraries(hcp.parent, rows, library_dir, _expectations(expect_library), observations, directories)
        types = _type_sources(hcp.parent, rows, type_name, model, system_definitions_dir, libraries, observations,
                              query, explain=explain_types)
        if any(_file(path)[0] != record for path, record in observations.items()) or any(
                _list(root, suffix) != paths for (root, suffix), paths in directories.items()):
            raise ConflictError("Project dependency files or catalog membership changed during observation.")
    return dict(status="project_dependencies_read", read_only=True, project=str(hcp), hcp_sha256=sha256(raw),
                model=model, project_version=registration.findtext("ProjVersion"), ethercat=ethercat,
                libraries=libraries, type_sources=types)
