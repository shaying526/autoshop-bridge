"""Maintainer-only, read-only transport for an explicitly identified modal grid.

No discovery, focus, clicks, editor writes, save, compile or clipboard access.
The raw MSAA tree does not establish parameter types or ladder semantics.
"""

import argparse
import json
from pathlib import Path, PureWindowsPath
import subprocess
import sys


MAX_OUTPUT = 8 * 1024 * 1024
MAX_NODES = 5000
MAX_DEPTH = 12
MAX_TEXT = 65536


class ModalGridError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise ModalGridError(message)


def _int(value, maximum=9223372036854775807):
    return type(value) is int and 0 < value <= maximum


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate response field: " + key)
        result[key] = value
    return result


def request_identity(main, process_id, project, dialog, grid, expected_title):
    """Validate explicit identities without reading the supplied project path."""
    for name, value in (("main", main), ("dialog", dialog), ("grid", grid)):
        _require(_int(value), name + " must be a positive window handle")
    _require(len({main, dialog, grid}) == 3, "Window identities must differ")
    _require(_int(process_id, 2147483647), "process_id must be positive")
    for name, value, limit in (("project", project, 8192), ("expected_title", expected_title, 1024)):
        _require(type(value) is str and bool(value.strip()) and "\x00" not in value
                 and len(value) <= limit, name + " must be bounded NUL-free text")
        try:
            value.encode("utf-8")
        except UnicodeError as exc:
            raise ModalGridError(name + " is not valid Unicode") from exc
    project_path = PureWindowsPath(project)
    _require(project_path.is_absolute() and ".." not in project_path.parts,
             "project must be an absolute Windows path without parent traversal")
    return dict(main=main, dialog=dialog, grid=grid, pid=process_id,
                project=str(project_path), expected_title=expected_title)


def validate_response(raw, identity):
    """Reject partial, stale-identity and misleading-success helper output."""
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_OUTPUT,
             "Modal grid response missing or exceeds 8 MiB")
    try:
        envelope = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError) as exc:
        raise ModalGridError("Invalid modal grid JSON: " + str(exc)) from exc
    _require(type(envelope) is dict, "Invalid modal grid envelope")
    if envelope.get("status") == "error":
        raise ModalGridError("Modal grid helper: " + str(envelope.get("error", "unknown failure")))
    _require(set(envelope) == {"status", "result"} and envelope["status"] == "ok",
             "Invalid modal grid success envelope")
    value = envelope["result"]
    fields = {"schema", "status", "read_only", "stable_two_reads", "complete_logic_read",
              "parameter_semantics_validated", "main", "dialog", "grid", "pid", "project",
              "expected_title", "scope", "rectangle", "nodes"}
    _require(type(value) is dict and set(value) == fields, "Unexpected modal grid result schema")
    _require(type(value["schema"]) is int and value["schema"] == 1
             and value["status"] == "modal_grid_snapshot"
             and value["read_only"] is True and value["stable_two_reads"] is True
             and value["complete_logic_read"] is False
             and value["parameter_semantics_validated"] is False
             and value["scope"] == "raw_current_modal_grid_accessibility"
             and value["rectangle"] == "screen_x_y_width_height", "Invalid modal grid scope/stability")
    for key, expected in identity.items():
        _require(type(value[key]) is type(expected) and value[key] == expected,
                 "Modal grid response identity differs: " + key)
    nodes = value["nodes"]
    _require(type(nodes) is list and 1 <= len(nodes) <= MAX_NODES, "Invalid modal grid node count")
    paths = set()
    for node in nodes:
        _require(type(node) is dict and set(node) == {"child_path", "child_id", "role", "name",
                 "value", "state", "rect", "errors"}, "Invalid raw MSAA node schema")
        path = node["child_path"]
        _require(type(path) is list and len(path) <= MAX_DEPTH
                 and all(type(i) is int and 0 <= i < MAX_NODES for i in path), "Invalid MSAA child path")
        path = tuple(path)
        _require(path not in paths and (not path or path[:-1] in paths), "Duplicate/disconnected MSAA path")
        _require(bool(paths) or path == (), "MSAA root must be first")
        paths.add(path)
        for key in ("child_id", "role", "state"):
            _require((key != "child_id" and node[key] is None) or
                     (type(node[key]) is int and 0 <= node[key] <= 2147483647), "Invalid MSAA " + key)
        for key in ("name", "value"):
            text = node[key]
            _require(text is None or (type(text) is str and len(text) <= MAX_TEXT), "Invalid MSAA " + key)
            if text is not None:
                try:
                    text.encode("utf-8")
                except UnicodeError as exc:
                    raise ModalGridError("Invalid MSAA Unicode") from exc
        rect = node["rect"]
        _require(rect is None or (type(rect) is list and len(rect) == 4 and
                 all(type(i) is int and -2147483648 <= i <= 2147483647 for i in rect)), "Invalid MSAA rect")
        errors = node["errors"]
        _require(type(errors) is dict and set(errors) <= {"name", "value", "role", "state", "rect", "children"}
                 and all(type(code) is str and len(code) == 8
                         and all(c in "0123456789ABCDEF" for c in code) for code in errors.values()),
                 "Invalid MSAA field errors")
    return value


def read_modal_grid(*, main, process_id, project, dialog, grid, expected_title):
    identity = request_identity(main, process_id, project, dialog, grid, expected_title)
    helper = Path(__file__).with_name("inspect_autoshop_modal_grid.ps1")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(helper), "-Main", str(main), "-ProcessId", str(process_id),
            "-Project", identity["project"], "-Dialog", str(dialog), "-Grid", str(grid),
            "-ExpectedTitle", expected_title]
    try:
        call = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=30, creationflags=0x08000000)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ModalGridError("Modal grid helper failed: " + str(exc)) from exc
    result = validate_response(call.stdout, identity)
    _require(call.returncode == 0, "Modal grid helper returned nonzero status")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("main", "process-id", "dialog", "grid"):
        parser.add_argument("--" + name, required=True, type=int)
    parser.add_argument("--project", required=True)
    parser.add_argument("--expected-title", required=True)
    args = parser.parse_args(argv)
    try:
        result = read_modal_grid(main=args.main, process_id=args.process_id, project=args.project,
                                 dialog=args.dialog, grid=args.grid, expected_title=args.expected_title)
    except ModalGridError as exc:
        print(json.dumps(dict(status="error", error=str(exc)), ensure_ascii=True))
        return 2
    print(json.dumps(dict(status="ok", result=result), ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
