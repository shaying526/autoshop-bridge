"""Explicit declaration deletion, with an independently gated UI driver.

Empty layouts are gated by the pure candidate builder. No cascade, retry,
rollback, or implicit save.
LiteST FB, LD FB, FC, structure, GVT and FBI use separately qualified native layouts.
"""

import copy
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats import declaration_delete, fb, fc, tables, instances, st
from autoshop_bridge.storage import assert_hash, create_backup, sha256, target_lock, write_json_new, write_new
from autoshop_bridge.windows.session import snapshot, assert_native_variables, LadderDeclarationSession


VERIFIED_UI_KINDS = frozenset({"fb", "ld_fb", "fc", "stru", "gvt", "fbi"})


def _disk_inventory(project):
    """Observe registration using the same scan policy as editor connections."""
    from autoshop_bridge.projects import inventory
    from autoshop_bridge.workflows import offline
    observed = inventory.scan(Path(project))
    root = Path(observed["project"])
    registration = []
    names = set()
    for row in observed["files"]:
        entry = {key: row.get(key) for key in
                 ("id", "name", "file", "file_type_raw", "program_type_raw", "path")}
        if "path" in row:
            path = Path(row["path"])
            entry["present"] = path.is_file()
            if entry["present"]:
                names.add(offline._member(root, path.relative_to(root).as_posix())
                          .relative_to(root).as_posix())
        registration.append(entry)
    # Include unregistered native files without interpreting their formats.
    for path in root.rglob("*"):
        offline._no_links(path)
        if path.is_file() and path.suffix.lower() in offline.NATIVE_SUFFIXES:
            names.add(offline._member(root, path.relative_to(root).as_posix())
                      .relative_to(root).as_posix())
    if len({name.casefold() for name in names}) != len(names):
        raise BridgeError("Protected project filenames collide under casefold comparison.")
    source = observed["registration_source"]
    if source["kind"] == "hcp":
        names.add(Path(observed["project_file"]).name)
    return observed, registration, sorted(names)


def preflight(project, target, kind, operations):
    """Freeze disk identities; references are intentionally left to AutoShop."""
    from autoshop_bridge.projects import inventory
    observed, registration, names = _disk_inventory(project)
    root = Path(observed["project"])
    target = Path(target).resolve()
    matches = [row for row in observed["files"]
               if row.get("path") and Path(row["path"]).resolve() == target]
    expected_kind = {"fb": "function_block", "ld_fb": "function_block", "fc": "function",
                     "stru": "structure", "gvt": "global_variables",
                     "fbi": "function_block_instances"}[kind]
    source = observed["registration_source"]
    expected_status = "identified_not_parsed" if kind == "ld_fb" else "parsed"
    if (len(matches) != 1 or matches[0].get("kind") != expected_kind
            or matches[0].get("status") != expected_status):
        raise BridgeError("Declaration deletion target must be exactly registered, parsed and present.")
    if kind == "ld_fb" and (matches[0].get("language") != "LD"
            or (matches[0].get("file_type_raw"), matches[0].get("program_type_raw")) != ("45", "7")
            or source["kind"] not in ("hcp", "closed_hcp_live_tree_verified")):
        raise BridgeError("LD FB deletion requires the observed LD FB registration and direct HCP or verified baseline.")
    originals = {name: (inventory._read_hcp(root / name)
                        if name == Path(observed["project_file"]).name
                        else inventory.bounded_read(root / name)) for name in names}
    if source["kind"] == "hcp" and sha256(originals[Path(observed["project_file"]).name]) != source["sha256"]:
        raise BridgeError("Declaration project registration changed during observation.")
    relative = target.relative_to(root).as_posix()
    if sha256(originals[relative]) != matches[0]["sha256"]:
        raise BridgeError("Declaration target changed during registration observation.")
    declaration_delete.rebuild(originals[relative], kind, operations)
    source = observed["registration_source"]
    # Embedded HCP hashes identify registration evidence only. Never put mirror
    # body bytes or an embedded HCP digest in a disk-file baseline.
    return dict(frozen_sources={str(root / n): sha256(raw) for n, raw in originals.items()},
                project=str(root), project_file=observed["project_file"],
                registration=registration, registration_source=source,
                protected_names=names,
                hcp_disk_observation=dict(readable=source["kind"] == "hcp",
                                          sha256=(source["sha256"] if source["kind"] == "hcp" else None)),
                reference_check="not_performed_by_design")


def _recheck_guard(guard, target):
    if "registration" in guard:
        observed, registration, names = _disk_inventory(guard["project_file"])
        old, new = guard["registration_source"], observed["registration_source"]
        if (registration != guard["registration"]
                or any(old.get(k) != new.get(k) for k in ("path", "kind", "member", "sha256"))):
            raise BridgeError("Declaration project registration changed.")
        if names != guard["protected_names"]:
            raise BridgeError("Declaration project file set changed.")
    for path, digest in guard["frozen_sources"].items():
        if Path(path).resolve() != target.resolve():
            if "registration" in guard and Path(path).resolve() == Path(guard["project_file"]).resolve():
                # _disk_inventory already checked the actual HCP through the
                # normal shared-read helper; do not reopen with weaker sharing.
                continue
            assert_hash(Path(path), digest)


def _parse(raw, kind):
    if kind == "ld_fb":
        return fb.parse_ladder_declarations(raw)
    if kind == "fbi":
        return instances.parse(raw)
    return (fb if kind == "fb" else fc).parse(raw) if kind in ("fb", "fc") else tables.parse(raw, kind)


def verify_saved_bytes(candidate, actual, kind, *, allow_fbi_flag_refresh=False):
    """Require exact deletion bytes or an independently observed save normalization."""
    if actual == candidate:
        return "exact"
    if kind == "ld_fb":
        from autoshop_bridge.formats.ladder_network import same_archive_records, compile_connection_changes

        if same_archive_records(candidate, actual, function_block=True):
            return "ld_fb_record_order_normalized"
        if compile_connection_changes(candidate, actual, function_block=True) is not None:
            return "ld_fb_connection_ids_normalized"
        raise BridgeError("Saved LD FB changed surviving declarations or diagram outside observed normalization.")
    if kind == "fbi" and allow_fbi_flag_refresh and instances.observed_unallocated_save_flags(candidate, actual):
        return "fbi_unallocated_flags_normalized"
    if kind != "fb":
        raise BridgeError("Saved declaration bytes differ from the exact candidate.")
    old, new = fb.parse(candidate), fb.parse(actual)
    if (candidate[:old.inner_offset] == actual[:new.inner_offset] and candidate[-4:] == actual[-4:]
            and st.matches_saved_archive_upgrade(old.inner.raw, new.inner.raw)):
        return "fb_archive_62_normalized"

    if not (st.matches_saved_zero_line_refresh(old.inner, new.inner)
            and candidate[:old.inner_offset] == actual[:new.inner_offset]
            and candidate[-4:] == actual[-4:]):
        raise BridgeError("Saved FB changed outside the observed zero-field line-table refresh.")
    return "fb_zero_line_table_normalized"


def _snapshot(adapter, target, kind):
    if kind == "ld_fb":
        raw = target.read_bytes()
        rows = adapter.grid()
        modified = adapter.dirty()
        digest = sha256(raw)
        assert_hash(target, digest)
        return dict(schema=1, project=adapter.project, program=adapter.program, target=str(target),
                    pid=adapter.pid, language="LD", source=None, variables=rows,
                    native_sha256=digest, modified=modified)
    value = snapshot(adapter, target)
    if value["variables"] is None:
        value["variables"] = adapter.grid()
    return value


def _assert_same(a, b):
    if any(a[key] != b[key] for key in ("source", "variables", "native_sha256", "modified")):
        raise BridgeError("Declaration editor baseline changed.")


def _assert_native(raw, kind, rows):
    obj = _parse(raw, kind)
    if kind in ("fb", "ld_fb", "fc"):
        assert_native_variables(obj, rows)
    elif kind == "fbi":
        from autoshop_bridge.windows.instance_session import assert_native
        assert_native(raw, rows)
    else:
        from autoshop_bridge.windows.table_session import assert_native_table
        assert_native_table(obj, rows)
    return obj


def _remaining(rows, name):
    result = copy.deepcopy([r for r in rows if r["name"] != name])
    if len(result) != len(rows) - 1:
        raise BridgeError("Expected one exact UI declaration name.")
    for index, row in enumerate(result):
        row["row"] = str(index + 1)
    return result


def _verify_surviving_rows(expected, observed, kind):
    if kind == 'gvt':
        from autoshop_bridge.windows.table_session import gvt_metadata_growth

        gvt_metadata_growth(expected, observed)
        ids = [row['id'] for row in observed if row.get('id')]
        if len(ids) != len(set(ids)):
            raise BridgeError('Duplicate visible IDs after GVT deletion.')
    elif observed != expected:
        raise BridgeError('Full surviving declaration grid differs after deletion.')


def _read_gvt_companion(path):
    from autoshop_bridge.projects.inventory import bounded_read
    from autoshop_bridge.workflows.offline import _no_links

    _no_links(path)
    try:
        return bounded_read(path)
    except FileNotFoundError:
        return None


def open_declaration_row_menu(adapter, grid, owned_popups):
    if not adapter.user.PostMessageW(grid, 0x007B, grid, -1):
        raise BridgeError("Cannot open declaration row context menu.")
    popup = None

    def locate():
        nonlocal popup
        windows = owned_popups()
        if not windows:
            return False
        if len(windows) != 1 or ":800:" not in adapter.class_name(windows[0]) or adapter.text(windows[0]):
            raise BridgeError("Unknown declaration popup; stopped without answering it.")
        popup = windows[0]
        return True

    adapter.wait_until(locate, "verified declaration row context menu")
    return popup


class NormalDeleteDriver:
    """Observed declaration context-menu Delete Row (L) action."""

    def __init__(self, adapter, kind):
        self.a, self.kind = adapter, kind

    def validate(self, *, prepare=False):
        if self.kind not in VERIFIED_UI_KINDS:
            raise BridgeError("Normal declaration deletion UI profile is not verified for this kind.")
        a = self.a
        a.validate_main()
        title = a.text(a.main)
        if not ((self.kind != "ld_fb" and title.startswith("AutoShop V4.11.0.5  "))
                or title.startswith("AutoShop V4.12.0.3  ")):
            raise BridgeError("Declaration delete for this object requires the observed V4.11.0.5 or a verified V4.12.0.3 layout.")
        from autoshop_bridge.windows.session import COLUMNS, FC_COLUMNS
        from autoshop_bridge.windows.table_session import STRUCT_COLUMNS, GLOBAL_COLUMNS
        from autoshop_bridge.windows.instance_session import INSTANCE_COLUMNS
        columns = {"fb": COLUMNS, "ld_fb": COLUMNS, "fc": FC_COLUMNS,
                   "stru": STRUCT_COLUMNS, "gvt": GLOBAL_COLUMNS,
                   "fbi": INSTANCE_COLUMNS}[self.kind]
        if a.columns != columns:
            raise BridgeError("Declaration delete columns differ from observed {} profile.".format(self.kind))
        a.assert_no_cell_edit()
        popups = self._owned_popups()
        if popups:
            if not (self.kind in {"fb", "fc"} and title.startswith("AutoShop V4.12.0.3  ")
                    and len(popups) == 1 and a.class_name(popups[0]) == "CallTip"
                    and a.text(popups[0]) == "ACallTip" and a.message(2202) == 1):  # SCI_CALLTIPACTIVE
                raise BridgeError("Existing popup/dialog must be inspected before deletion.")
            if prepare:
                a.message(2201)  # SCI_CALLTIPCANCEL on the connected Scintilla.
                a.wait_until(lambda: not self._owned_popups() and a.message(2202) == 0,
                             "target declaration editor call tip to close")

    def _owned_popups(self):
        a, found = self.a, []
        @a.callback_type
        def collect(hwnd, unused):
            if (hwnd != a.main and a.window_pid(hwnd) == a.pid
                    and a.user.IsWindowVisible(hwnd)
                    and a.user.GetParent(hwnd) == a.main):
                found.append(hwnd)
            return True
        if not a.user.EnumWindows(collect, 0):
            raise BridgeError("Cannot enumerate declaration context windows.")
        return found

    def delete_row(self, name, before, *, before_dispatch=None):
        self.validate(prepare=True)
        a = self.a
        if a.grid() != before:
            raise BridgeError("UI changed before declaration deletion.")
        a.restore_for_cell_edit()
        a.activate()
        grid = a.variable_grid()
        if self.kind == "fc" and a.text(a.main).startswith("AutoShop V4.12.0.3  "):
            a.reveal_fc_declaration_rows(grid)
        if a.accessible("select_verified_cell", grid, variable=name,
                        column=a.columns["name"], expected=name) != "selection_verified":
            raise BridgeError("Declaration delete selection was not verified.")
        if a.grid() != before:
            raise BridgeError("Selecting declaration altered the grid.")
        popup = open_declaration_row_menu(a, grid, self._owned_popups)
        if before_dispatch:
            before_dispatch()
        a.post(popup, 0x100, ord("L"))
        a.post(popup, 0x101, ord("L"))
        desired = _remaining(before, name)
        def verify():
            windows = self._owned_popups()
            if windows == [popup]:
                return False  # Allow the already verified menu's posted key to run.
            if windows:
                raise BridgeError("Unknown prompt appeared after declaration deletion.")
            if self.kind != 'gvt':
                return a.grid() == desired
            actual = a.grid()
            if actual == before:
                return False
            _verify_surviving_rows(desired, actual, self.kind)
            return True
        a.wait_until(verify, "complete declaration deletion readback")
        return a.grid()


def edit_connected(adapter, target, opened, document, expected_sha256, *, kind,
                   project=None, save=False, dry_run=False, backup_root=None,
                   preflight=None, driver=None):
    """Injectable orchestration; caller's connection must establish registration."""
    target = Path(target)
    if target.suffix.lower() != (".fb" if kind == "ld_fb" else "." + kind):
        raise BridgeError("Declaration target kind differs from requested kind.")
    if not isinstance(document, dict) or set(document) != {"schema", "operations"} or document["schema"] != 1:
        raise BridgeError("Declaration delete requires schema=1 and operations only.")
    if preflight is None:
        preflight = globals()["preflight"]
    driver = driver or NormalDeleteDriver(adapter, kind)
    with target_lock(target):
        raw = assert_hash(target, expected_sha256)
        candidate = declaration_delete.rebuild(raw, kind, document["operations"])
        before = _snapshot(adapter, target, kind)
        obj = _assert_native(raw, kind, before["variables"])
        if (before["modified"] or before["native_sha256"] != expected_sha256
                or (kind in ("fb", "fc") and obj.source.decode("utf-8") != before["source"])):
            raise BridgeError("Dirty/cached declaration editor does not match native baseline.")
        if kind == "ld_fb" and obj.program_name != target.stem:
            raise BridgeError("LD FB declaration container name differs from the registered target.")
        guard = preflight(project or adapter.project, target, kind, document["operations"])
        companion = target.with_suffix(".csv") if kind == "gvt" else None
        companion_before = _read_gvt_companion(companion) if companion is not None else None

        def check_sources():
            _recheck_guard(guard, target)
            if companion is not None and _read_gvt_companion(companion) != companion_before:
                raise BridgeError("The GVT companion CSV changed before the explicit table save.")

        check_sources()
        if dry_run:
            return dict(status="declaration_delete_ready", target=str(target), opened=opened,
                        candidate_sha256=sha256(candidate),
                        preflight=dict(reference_check=guard.get("reference_check", "not_performed_by_design"),
                                       protected_count=len(guard["frozen_sources"]),
                                       registration_source={key: value for key, value in
                                           guard.get("registration_source", {}).items() if key in
                                           ("path", "kind", "member", "sha256", "possibly_stale",
                                            "hcp_read_reason", "hcp_winerror")}))
        driver.validate()
        saved = create_backup(target, raw, backup_root, "editor_declaration_delete")
        write_json_new(saved / "editor_before.json", before)
        write_json_new(saved / "deletion_preflight.json", guard)
        csv_evidence = None
        if companion is not None:
            csv_evidence = dict(path=str(companion), before_sha256=None, backup=None)
            if companion_before is not None:
                csv_backup = saved / "original.gvt-companion.csv"
                write_new(csv_backup, companion_before)
                csv_evidence.update(before_sha256=sha256(companion_before), backup=str(csv_backup))
            write_json_new(saved / "gvt_companion_before.json", csv_evidence)
        _assert_same(before, _snapshot(adapter, target, kind))
        assert_hash(target, expected_sha256)
        check_sources()
        result = dict(status="declaration_delete_started", target=str(target), backup=str(saved),
                      opened=opened, completed_operations=[], save_requested=save,
                      autoshop_compile_verified=False, automatic_retry=False,
                      reference_check="not_performed_by_design")
        if csv_evidence is not None:
            result["gvt_companion"] = csv_evidence
        current = before["variables"]
        stage = "before_delete"
        try:
            for op in document["operations"]:
                assert_hash(target, expected_sha256)
                check_sources()
                if kind != "ld_fb" and adapter.read().source.decode("utf-8") != before["source"]:
                    raise BridgeError("Declaration deletion changed editor body.")
                stage = "delete:" + op["name"]
                desired = _remaining(current, op["name"])
                actual = driver.delete_row(op["name"], current)
                _verify_surviving_rows(desired, actual, kind)
                current = adapter.grid()
                _verify_surviving_rows(actual, current, kind)
                result["completed_operations"].append(op["name"])
            stage = "verify_buffer"
            after = _snapshot(adapter, target, kind)
            _verify_surviving_rows(current, after["variables"], kind)
            current = after['variables']
            if after["source"] != before["source"] or not after["modified"]:
                raise BridgeError("Declaration final buffer verification failed.")
            assert_hash(target, expected_sha256)
            check_sources()
            write_json_new(saved / "editor_expected.json", after)
            result.update(status="declarations_updated_not_saved", requires_manual_save=True)
            if save:
                stage = "save_dispatched"
                result.update(save_dispatch_started=True, requires_manual_save=None)
                adapter.save()
                stage = "verify_saved"
                if csv_evidence is not None:
                    companion_after = _read_gvt_companion(companion)
                    csv_evidence.update(after_sha256=sha256(companion_after) if companion_after is not None else None,
                                        changed=companion_after != companion_before)
                actual = target.read_bytes()
                fbi_refresh = (kind == "fbi" and actual != candidate and isinstance(driver, NormalDeleteDriver)
                               and adapter.text(adapter.main).startswith("AutoShop V4.12.0.3  "))
                normalization = verify_saved_bytes(candidate, actual, kind, allow_fbi_flag_refresh=fbi_refresh)
                final = _snapshot(adapter, target, kind)
                _verify_surviving_rows(current, final["variables"], kind)
                if (final["modified"] or final["source"] != before["source"]
                        or final["native_sha256"] != sha256(actual)):
                    raise BridgeError("Saved declaration editor baseline differs.")
                _assert_native(actual, kind, current)
                _recheck_guard(guard, target)
                result.update(status="declarations_saved_verified", sha256=sha256(actual),
                              requires_manual_save=False, native_validation=normalization)
            result.update(stage="complete", declaration_count=len(current))
            write_json_new(saved / "declaration_result.json", result)
            return result
        except (BridgeError, OSError) as exc:
            result.update(status="declaration_delete_failed", stage=stage, error=str(exc),
                          recovery="Inspect current editor and backup; no automatic retry or rollback.")
            if result.get("save_dispatch_started"):
                try:
                    observed = sha256(target.read_bytes())
                    result.update(disk_sha256_after_save_attempt=observed,
                                  disk_changed_from_baseline=observed != expected_sha256)
                except OSError as observation_error:
                    result["disk_observation_error"] = str(observation_error)
            write_json_new(saved / "declaration_failure.json", result)
            raise BridgeError("Declaration deletion stopped at {}; backup {}; {}".format(stage, saved, exc)) from exc


def edit(project, program, document, expected_sha256, *, kind="fb", pid=None,
         open_if_missing=False, save=False, dry_run=False, backup_root=None):
    if kind not in ("fb", "fc", "stru", "gvt", "fbi"):
        raise BridgeError("Declaration deletion supports FB/FC/STRU/GVT/FBI only.")
    if kind == "fbi":
        from autoshop_bridge.windows.instance_session import connect
        adapter, target, opened, _ = connect(project, program, pid, open_if_missing)
    elif kind in ("fb", "fc"):
        from autoshop_bridge.windows.session import connect
        if kind == "fb":
            adapter, target, opened = connect(project, program, pid, open_if_missing, allow_ladder_declarations=True)
            if isinstance(adapter, LadderDeclarationSession):
                kind = "ld_fb"
        else:
            adapter, target, opened = connect(project, program, pid, open_if_missing)
    else:
        from autoshop_bridge.workflows.tables import connect
        adapter, target, opened = connect(project, program, pid, open_if_missing)
    return edit_connected(adapter, target, opened, document, expected_sha256,
                          kind=kind, project=project, save=save, dry_run=dry_run,
                          backup_root=backup_root)
