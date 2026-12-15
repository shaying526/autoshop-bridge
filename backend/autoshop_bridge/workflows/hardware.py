"""Closed Easy522 template configuration. All input files are explicit HCP members."""
from contextlib import ExitStack
from pathlib import Path
import stat
import struct

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats import modbus_tcp as native
from autoshop_bridge.projects import inventory
from autoshop_bridge.projects.offline_guard import exclusive_project_file, read_locked
from autoshop_bridge.workflows import modbus_tcp as tcp
from autoshop_bridge.workflows.offline import _member, _outside, _seal, _no_links
from autoshop_bridge.workflows.offline_fb_creation import _snapshot, _write_existing


PORT = "Config.sdt"
AXES = "EtherCat.dat"
MIRROR = "EtherCat.tmp"
BAUD = (600, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)


def require(test, message):
    if not test:
        raise BridgeError(message)


def _inputs(hcp, locked, kind):
    tree = inventory.registration(locked[hcp])
    require((tree.findtext("ProjVersion"), tree.findtext("GCMModal")) == ("AutoShop V4.12.0.3", "H6UA16"),
            "Expected the observed Easy522 registration.")
    types = {PORT: "5", native.FILE_NAME: "34"} if kind == "modbus-rtu" else {AXES: "36"}
    for name, code in types.items():
        rows = [node for node in tree.findall("file") if (node.findtext("FileName") or "").casefold() == name.casefold()]
        require(len(rows) == 1 and rows[0].findtext("FileType") == code and rows[0].findtext("FileName") == name,
                "Missing or ambiguous configuration registration: " + name)
    files = {name: inventory.bounded_read(_member(hcp.parent, name)) for name in types}
    if AXES in files:
        files[MIRROR] = inventory.bounded_read(_member(hcp.parent, MIRROR))
        require(files[AXES] == files[MIRROR], "EtherCAT configuration and temporary mirror differ.")
    for name in files:
        info = (hcp.parent / name).stat()
        require(info.st_nlink == 1, "Configuration files cannot use hard links.")
    return files


def _port(raw):
    require(len(raw) == 371 and raw.startswith(b"AutoShop") and raw[20:29] == b"5.1\0\x006.0\0"
            and raw[335:340] == bytes.fromhex("0100000001")
            and raw[344:349] in (bytes.fromhex("0800012001"), bytes.fromhex("0800020001"))
            and raw[349:] == bytes([2]) + bytes(21),
            "Expected the observed COM0 RS485 RTU master 8N1 configuration.")
    baud, = struct.unpack_from("<I", raw, 340)
    require(baud in BAUD, "Unobserved COM0 baud rate.")
    enabled = raw[347] == 32
    return dict(port="COM0", protocol="MODBUS-RTU" if enabled else "none", role="master" if enabled else None,
                interface="RS485", baud=baud, data_bits=8, parity="none", stop_bits=raw[346], frame_interval_ms=2)


def _rtu(files, request=None):
    port = _port(files[PORT])
    groups = native.parse(files[native.FILE_NAME])
    zeros = [(i, g) for i, g in enumerate(groups, 1) if g.port == 0]
    require(len(zeros) <= 1, "Ambiguous serial mapping groups.")
    if zeros:
        number, group = zeros[0]
        require(group.raw == bytes.fromhex("000000000000c8000000ffffffff00000000"),
                "Unexpected COM0 mapping group metadata.")
    else:
        number, group = len(groups) + 1, None
    view = dict(serial=port, group=number if group else None,
                mappings=[tcp._mapping(row, i) for i, row in enumerate(group.mappings, 1)] if group else [])
    if request is None:
        return view
    if request.keys() == {"baud", "mode"}:
        require(request["mode"] == "rtu_master_8n1", "Expected rtu_master_8n1.")
        require(port["role"] == "master" or not zeros, "Review the existing inactive serial group first.")
        baud = request["baud"]
        require(type(baud) is int and baud in BAUD, "Choose an observed COM0 baud rate.")
        raw = files[PORT]
        return {PORT: raw[:340] + struct.pack("<I", baud) + bytes.fromhex("08000120") + raw[348:]}
    require(port["role"] == "master", "Enable COM0 RTU master 8N1 first.")
    if request.keys() == {"baud"}:
        baud = request["baud"]
        require(type(baud) is int and baud in BAUD, "Choose an observed COM0 baud rate.")
        raw = files[PORT]
        return {PORT: raw[:340] + struct.pack("<I", baud) + raw[344:]}
    require(request.keys() == {"changes"}, "Provide baud or a list of COM0 changes.")
    if not group:
        group = native.Connection(0, bytes.fromhex("000000000000c8000000ffffffff00000000"),
                                  (), "0.0.0.0", 0, 200, "", "", (0xffffffff, 0))
        groups = (*groups, group)
    after, records = tcp._edited_connections(groups, number, request["changes"], com0=True)
    require(not any(r["disposition"] == "conflict" for r in records), "Overlapping COM0 mapping.")
    rows = after[number-1].mappings
    require(rows and all(1 <= row.station <= 247 and native.importable(row) for row in rows),
            "Keep at least one valid mapping and use RTU stations 1 to 247.")
    return {native.FILE_NAME: native.serialize(after)}


def _view(kind, files, request=None):
    if kind == "modbus-rtu":
        return _rtu(files, request)
    from autoshop_bridge.formats.axis_settings import decode, rebuild
    if request is None:
        return dict(axes=decode(files[AXES]))
    result = rebuild(files[AXES], request)
    return {AXES: result, MIRROR: result}


def _plan(hcp, locked, kind, request):
    files = _inputs(hcp, locked, kind)
    before = _view(kind, files)
    require(isinstance(request, dict) and request, "Expected explicit settings changes.")
    candidate = _view(kind, files, request)
    for name in candidate:
        require((hcp.parent/name).stat().st_mode & stat.S_IWRITE, "Configuration is read-only.")
    after = _view(kind, {**files, **candidate})
    doc = _seal(dict(schema=1, kind=kind, status="configuration_ready", project=str(hcp), request=request,
                     hcp_sha256=storage.sha256(locked[hcp]), before=before, after=after,
                     originals={n: storage.sha256(raw) for n, raw in files.items()},
                     candidates={n: storage.sha256(raw) for n, raw in candidate.items()}))
    return doc, files, candidate


def read(kind, project):
    with tcp._projects(project) as ((hcp,), locked):
        files = _inputs(hcp, locked, kind)
        view = _view(kind, files)
        for name, raw in files.items():
            storage.assert_hash(hcp.parent / name, storage.sha256(raw))
        return dict(status=kind.replace("-", "_") + "_read", project=str(hcp), read_only=True,
                    files={n: storage.sha256(raw) for n, raw in files.items()}, **view)


def plan(kind, project, changes, output):
    _no_links(changes)
    request = storage.read_json(changes)
    require(type(request.get("schema")) is int and request.pop("schema", None) == 1, "Expected schema 1.")
    with tcp._projects(project) as ((hcp,), locked):
        doc, _, _ = _plan(hcp, locked, kind, request)
        return tcp._write_plan(doc, output, hcp)


def apply(kind, plan_file, expect_plan_sha256, backup_root, experimental=False):
    require(experimental, "Configuration writes require --experimental.")
    doc = tcp._read_plan(plan_file, expect_plan_sha256, kind, "configuration_ready")
    with tcp._projects(Path(doc["project"])) as ((hcp,), locked), ExitStack() as stack:
        backup_root = _outside(backup_root, hcp.parent)
        rebuilt, files, candidate = _plan(hcp, locked, kind, doc["request"])
        if rebuilt != doc:
            raise ConflictError("Configuration changed since preflight.")
        handles = {name: stack.enter_context(exclusive_project_file(hcp.parent / name, writable=name in candidate))
                   for name in sorted(files)}
        def snapshot():
            return _snapshot(hcp, {hcp.name: locked[hcp], **{n: read_locked(h) for n, h in handles.items()}})
        before = snapshot()
        if any(before[n] != digest for n, digest in doc["originals"].items()):
            raise ConflictError("Configuration changed before exclusive acquisition.")
        changed = {n: data for n, data in candidate.items() if data != files[n]}
        backups = {n: str(storage.create_backup(hcp.parent / n, files[n], backup_root, kind,
                                                storage.sha256(data))) for n, data in changed.items()}
        storage.assert_hash(plan_file, expect_plan_sha256)
        attempted = []
        try:
            for n, data in changed.items():
                attempted.append(n)
                _write_existing(handles[n], data)
            if snapshot() != {**before, **doc["candidates"]}:
                raise ConflictError("Unexpected project file change during configuration write.")
        except (BridgeError, OSError) as exc:
            failures = {}
            for n in reversed(attempted):
                try:
                    _write_existing(handles[n], files[n])
                except (BridgeError, OSError) as recovery:
                    failures[n] = str(recovery)
            raise ConflictError(f"Configuration write failed: {exc}. Recovery errors {failures}. Backups {backups}") from exc
        return dict(status=kind.replace("-", "_") + "_applied" if changed else "unchanged",
                    backups=backups, disk_readback_verified=True, non_target_unchanged=True, after=doc["after"])
