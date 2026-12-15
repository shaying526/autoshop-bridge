"""Read-only inspection of a target AutoShop project and its editor session."""

from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.windows.editor import WindowsDesktop
from autoshop_bridge.windows.project_identity import abbreviated_title_matches
from autoshop_bridge.windows.project_lifecycle import (
    WindowsProjectDriver, classify_title, observed_version_title, project_path, snapshot_sha256,
    verify_unique_project_hcp,
)


def _windows(desktop, project):
    result = []
    foreground = desktop.user.GetForegroundWindow()
    for hwnd in desktop.top_level_windows():
        title = desktop.text(hwnd)
        if not title.startswith("AutoShop") or desktop.user.GetWindow(hwnd, 4):  # GW_OWNER
            continue
        pid = desktop.window_pid(hwnd)
        if not desktop.is_autoshop(pid):
            continue
        state = classify_title(title, project)
        if state == "other" and abbreviated_title_matches(title, project) and desktop.abbreviated_project_matches(hwnd, title, project):
            state = "opened"
        result.append(dict(hwnd=hwnd, pid=pid, title=title, version=observed_version_title(title),
                           state=state, visible=bool(desktop.user.IsWindowVisible(hwnd)),
                           minimized=bool(desktop.user.IsIconic(hwnd)), foreground=hwnd == foreground))
    return sorted(result, key=lambda w: (w["pid"], w["hwnd"]))


def _select(windows, pid):
    eligible = [w for w in windows if pid is None or w["pid"] == pid]
    for state, reason in (("opened", "exact_project"), ("closed", "idle_autoshop")):
        matches = [w for w in eligible if w["state"] == state]
        if len(matches) == 1:
            return matches[0], reason
        if len(matches) > 1:
            return None, "ambiguous_project_windows" if state == "opened" else "ambiguous_idle_windows"
    if not eligible:
        return None, "requested_pid_not_found" if pid is not None else "no_autoshop_window"
    if any(w["state"] == "transition" for w in eligible):
        return None, "window_transition"
    if any(w["version"] is not None for w in eligible):
        return None, "different_project_open"
    return None, "unsupported_autoshop_version"


def _active_document(adapter, snapshot):
    documents = snapshot["documents"]
    if not documents or not snapshot["enabled"]:
        return None
    parents = {adapter.user.GetParent(doc["hwnd"]) for doc in documents}
    if len(parents) != 1:
        raise BridgeError("Observed documents do not share one MDI client.")
    mdi, = parents
    if adapter.class_name(mdi) != "MDIClient" or not adapter.user.IsChild(adapter.main, mdi):
        raise BridgeError("Observed MDI client is not owned by the bound AutoShop window.")
    active = adapter.window_message(mdi, 0x0229)  # WM_MDIGETACTIVE
    if active:
        for doc in documents:
            if doc["hwnd"] == active:
                return dict(doc)
        raise BridgeError("The active document changed during observation.")
    raise BridgeError("Enabled AutoShop window has documents but no active MDI document.")


def _dialog_info(adapter, dialog):
    hwnd = dialog["hwnd"]
    owner = adapter.user.GetWindow(hwnd, 4)
    ancestor, seen = owner, set()
    while ancestor and ancestor != adapter.main and ancestor not in seen and len(seen) < 16:
        seen.add(ancestor)
        ancestor = adapter.user.GetWindow(ancestor, 4)
    labels = []
    if ancestor == adapter.main:
        for child in adapter.children(hwnd):
            if adapter.class_name(child) == "Static" and adapter.user.IsWindowVisible(child):
                title = adapter.text(child).strip()
                if title and title not in labels:
                    labels.append(title[:512])
                    if len(labels) == 8:
                        break
    return dict(dialog, owner_hwnd=owner or None, owned_by_window=ancestor == adapter.main,
                class_name=adapter.class_name(hwnd), visible_labels=labels)


def _documents(adapter, snapshot, active):
    resolved = []
    for doc in snapshot["documents"]:
        hwnd = doc["hwnd"]
        modified = doc["title"].rstrip().endswith("*") or any(
            item["reason"] == "modified_scintilla" and adapter.user.IsChild(hwnd, item["hwnd"])
            for item in snapshot["dirty"])
        editing = any(adapter.user.IsChild(hwnd, item["hwnd"]) for item in snapshot["cell_edits"])
        resolved.append(dict(doc, modified=modified, active_cell_edit=editing,
                             active=hwnd == active["hwnd"] if active is not None else None))
    return resolved


def _observe(driver, selected, progress):
    progress["stage"] = "window_snapshot"
    snapshot = driver.snapshot()
    if (snapshot["identity"]["main"] != selected["hwnd"]
            or snapshot["identity"]["pid"] != selected["pid"]
            or snapshot["title"] != selected["title"]
            or snapshot["state"] != selected["state"]):
        raise BridgeError("Selected AutoShop window changed before inspection.")
    progress["stage"] = "active_document"
    active = _active_document(driver.a, snapshot)
    progress["stage"] = "dialog_controls"
    dialogs = []
    for dialog in snapshot["dialogs"]:
        progress["dialog_hwnd"] = dialog["hwnd"]
        dialogs.append(_dialog_info(driver.a, dialog))
        progress.pop("dialog_hwnd")
    progress["stage"] = "document_controls"
    documents = _documents(driver.a, snapshot, active)
    for field in ("dirty", "cell_edits"):
        for item in snapshot[field]:
            if "hwnd" in item and sum(bool(driver.a.user.IsChild(d["hwnd"], item["hwnd"])) for d in documents) != 1:
                raise BridgeError("Editor control cannot be attributed to exactly one document.")
    return snapshot, active, documents, dialogs


def _diagnostics(session):
    """Describe observed identities and ownership only. No prompt response is inferred."""
    names = {}
    for doc in session["documents"]:
        caption = doc["title"].rstrip().removesuffix("*").rstrip().casefold()
        names.setdefault(caption, []).append(doc["hwnd"])
    dialogs = []
    for dialog in session["dialogs"]:
        if not dialog["owned_by_window"]:
            ownership = "unverified"
        elif dialog["owner_hwnd"] == session["identity"]["main"]:
            ownership = "direct"
        else:
            ownership = "indirect"
        dialogs.append(dict(hwnd=dialog["hwnd"], ownership=ownership,
                            visible_label_count=len(dialog["visible_labels"]), action_inferred=False))
    return dict(duplicate_document_captions=[dict(caption=caption, handles=handles)
                                            for caption, handles in names.items() if len(handles) > 1],
                dialogs=dialogs, disabled_without_observed_dialog=not session["enabled"] and not dialogs,
                active_document_status="observed" if session["active_document"] else
                "window_disabled" if not session["enabled"] else "no_documents")


def _blockers(snapshot):
    reasons = []
    if snapshot["state"] == "closed":
        reasons.append("project_not_open")
    for field, reason in (("duplicates", "duplicate_project_windows"), ("dirty", "unsaved_documents"),
                          ("cell_edits", "active_cell_edit"), ("dialogs", "visible_dialog")):
        if snapshot[field]:
            reasons.append(reason)
    if not snapshot["enabled"]:
        reasons.append("main_window_disabled")
    return reasons


def read(project, pid=None, *, desktop=None, driver_factory=WindowsProjectDriver):
    """Sample the same bound session twice; return explicit non-ready states."""
    hcp = project_path(Path(project).absolute())
    if pid is not None and not 0 < pid <= 0xFFFFFFFF:
        raise BridgeError("PID must be a positive Windows process ID.")
    base = dict(schema=1, project_file=str(hcp), requested_pid=pid, read_only=True,
                selection="not_observed", windows=[])
    progress = dict(stage="window_enumeration", observation=1)
    try:
        desktop = desktop if desktop is not None else WindowsDesktop()
        windows = _windows(desktop, hcp.parent)
        selected, selection = _select(windows, pid)
        base.update(selection=selection, windows=windows)
        if selected is None:
            progress["observation"] = 2
            if _windows(desktop, hcp.parent) != windows:
                raise BridgeError("AutoShop windows changed between the two observations.")
            return dict(base, status="project_session_observed", project_state="unbound",
                        observation_complete=True, blockers=[selection], session=None)
        if selection == "exact_project":
            progress["stage"] = "project_identity"
            verify_unique_project_hcp(hcp)
        progress["stage"] = "window_binding"
        driver = driver_factory(hcp, selected["pid"])
        first = _observe(driver, selected, progress)
        progress["observation"] = 2
        snapshot, active, documents, dialogs = _observe(driver, selected, progress)
        if selection == "exact_project":
            progress["stage"] = "project_identity"
            verify_unique_project_hcp(hcp)
        progress["stage"] = "session_comparison"
        if first != (snapshot, active, documents, dialogs):
            raise BridgeError("AutoShop session changed between the two observations.")
        progress["stage"] = "window_enumeration"
        if _windows(desktop, hcp.parent) != windows:
            raise BridgeError("AutoShop windows changed between the two observations.")
    except (BridgeError, OSError) as exc:
        progress.update(error_type=type(exc).__name__, winerror=getattr(exc, "winerror", None))
        return dict(base, status="project_session_unavailable", project_state="unknown",
                    observation_complete=False, blockers=["incomplete_session_observation"],
                    session=None, error=str(exc), failure=progress)

    session = dict(identity=snapshot["identity"], snapshot_sha256=snapshot_sha256(snapshot),
                   title=snapshot["title"], enabled=snapshot["enabled"], active_document=active,
                   documents=documents, dirty=snapshot["dirty"], cell_edits=snapshot["cell_edits"],
                   dialogs=dialogs, duplicate_windows=snapshot["duplicates"])
    return dict(base, status="project_session_observed", project_state=snapshot["state"],
                observation_complete=True, blockers=_blockers(snapshot), session=session,
                diagnostics=_diagnostics(session))
