"""Shared actions for stdio tools, login restore, and the CLI."""

from __future__ import annotations

import secrets
import subprocess
import time
from datetime import UTC, datetime
from typing import Any

from Xlib.error import XError

from . import desktop as desk
from . import storage
from .model import APPS, App, Desktop, Model, Name, Plan, Rect, Snapshot, Window, plan

type Result = dict[str, Any]
FAILURES = (OSError, RuntimeError, ValueError, subprocess.SubprocessError, XError)


def inspect_desktop() -> Result:
    """Return workspace, monitor and normal-window state. Never reads window titles."""
    return desk.inspect().model_dump(mode="json")


def list_windows() -> list[Result]:
    """List moveable windows by XID, class, role, label and geometry."""
    return [w.model_dump(mode="json") for w in desk.inspect().windows]


def list_workspaces() -> list[Result]:
    """List workspaces numbered from 1, with active status and window counts."""
    s = desk.inspect()
    return [
        {
            "workspace": i,
            "active": i == s.active_workspace,
            "windows": sum(w.workspace == i for w in s.windows),
        }
        for i in range(1, s.workspace_count + 1)
    ]


def list_monitors() -> list[Result]:
    """List monitor names and usable work areas, excluding Cinnamon panels."""
    return [m.model_dump() for m in desk.monitors()]


def list_applications() -> list[Result]:
    """Discover which of the five supported applications can be launched."""
    return [{"id": a, "available": desk.executable(a) is not None} for a in APPS]


def launch_application(app: App, label: Name | None = None) -> Result:
    """Open an allowlisted application without arguments. Kitty accepts an optional role label."""
    with storage.locked():
        if label and any(w.label == label for w in desk.inspect().windows):
            raise ValueError("A window already has this label")
        desk.launch(app, label)
    return {"requested": app, "label": label}


def label_window(xid: int, label: Name | None) -> Result:
    """Set or remove an explicit local label before capture. Never changes the title."""
    with storage.locked():
        state = desk.inspect()
        win = state.window(xid)
        if label and any(w.xid != xid and w.label == label for w in state.windows):
            raise ValueError("A window already has this label")
        desk.set_label(win, label)
        return desk.inspect().window(xid).model_dump()


def focus_window(xid: int) -> Result:
    """Activate an eligible window, switching workspaces if necessary."""
    with storage.locked():
        desk.focus(desk.inspect().window(xid))
    return {"requested": xid}


def switch_workspace(workspace: int) -> Result:
    """Activate an existing workspace by one-based number."""
    with storage.locked():
        if not 1 <= workspace <= desk.inspect().workspace_count:
            raise ValueError("Unknown workspace")
        desk.switch(workspace)
    return {"requested": workspace}


def create_workspace() -> Result:
    """Create and activate a new Cinnamon workspace. Never removes a workspace."""
    with storage.locked():
        old = desk.inspect()
        if old.workspace_count >= 32:
            raise ValueError("Workspace limit reached")
        desk.create_workspace()
        current = desk.inspect()
        if current.workspace_count <= old.workspace_count:
            raise RuntimeError("Cinnamon did not create the workspace")
    return {"count": current.workspace_count, "active": current.active_workspace}


def _place(state: Desktop, w: Window, **updates: Any) -> Result:
    target = w.model_copy(update=updates)
    ok = target == w or desk.place(w, target, state.monitors)
    current = desk.inspect().window(w.xid)
    return {"verified": ok, "window": current.model_dump()}


def move_to_workspace(xid: int, workspace: int) -> Result:
    """Send a window to an existing workspace without requesting focus."""
    with storage.locked():
        state = desk.inspect()
        if not 1 <= workspace <= state.workspace_count:
            raise ValueError("Unknown workspace")
        return _place(state, state.window(xid), workspace=workspace)


def move_window(xid: int, x: int, y: int, monitor: str | None = None) -> Result:
    """Move to a monitor-relative pixel offset. Unmaximize and clamp to its usable work area."""
    with storage.locked():
        state = desk.inspect()
        w = state.window(xid)
        dest = state.monitor(monitor or w.monitor)
        area = dest.area
        proposed = w.rect.model_copy(update={"x": area.x + x, "y": area.y + y})
        return _place(
            state,
            w,
            monitor=dest.name,
            rect=proposed.fit(area, area),
            maximized_x=False,
            maximized_y=False,
        )


def resize_window(xid: int, width: int, height: int) -> Result:
    """Resize a window in pixels, unmaximize and keep it within its current monitor."""
    with storage.locked():
        state = desk.inspect()
        w = state.window(xid)
        area = state.monitor(w.monitor).area
        proposed = Rect(x=w.rect.x, y=w.rect.y, width=width, height=height)
        return _place(state, w, rect=proposed.fit(area, area), maximized_x=False, maximized_y=False)


def maximize_window(xid: int, enabled: bool = True) -> Result:
    """Set or clear horizontal and vertical maximization."""
    with storage.locked():
        state = desk.inspect()
        # The WM chooses the normal bounds on unmaximize. Verify the flags, not those bounds.
        win = state.window(xid)
        if win.maximized_x == win.maximized_y == enabled:
            return {"verified": True, "window": win.model_dump()}
        desk.set_max(win, True, True, enabled)
        for _ in range(8):
            time.sleep(0.06)
            current = desk.inspect().window(xid)
            if current.maximized_x == current.maximized_y == enabled:
                return {"verified": True, "window": current.model_dump()}
        return {"verified": False, "window": current.model_dump()}


def minimize_window(xid: int, enabled: bool = True) -> Result:
    """Minimize or unminimize a normal window."""
    with storage.locked():
        state = desk.inspect()
        return _place(state, state.window(xid), minimized=enabled)


def send_notification(message: str) -> Result:
    """Send a plain-text Cinnamon desktop notification of up to 400 characters."""
    desk.notify(message)
    return {"sent": True}


def save_layout(name: Name) -> Result:
    """Save a named revision. This does not enable login restore or replace its pinned revision."""
    return capture(name, enable_login=False)


def capture(name: str, *, enable_login: bool) -> Result:
    with storage.locked():
        saved = storage.capture(name, desk.inspect(), enable_login=enable_login)
        report = plan(saved, saved.desktop)
    return {
        "name": name,
        "revision": saved.revision,
        "windows": len(saved.desktop.windows),
        "skipped": report.skipped,
        "login_pinned": enable_login,
    }


def list_layouts() -> Result:
    """List named layouts and revisions, including the pinned autostart revision if enabled."""
    login = storage.login()
    return {"layouts": storage.layouts(), "login": login.model_dump() if login else None}


def preview_layout(name: Name, revision: int | None = None) -> Result:
    """Plan changes and report ambiguities. Launch candidates are only used by login restore."""
    return plan(storage.load(name, revision), desk.inspect()).model_dump(mode="json")


def _apply(p: Plan, live: Desktop, *, undo: bool = False) -> Result:
    undo_file = storage.root() / "undo.json"
    if p.changes and not undo:
        before = live.model_copy(update={"windows": tuple(c.current for c in p.changes)})
        saved = Snapshot(
            name="undo", revision=1, timestamp=datetime.now(UTC).isoformat(), desktop=before
        )
        storage.write(undo_file, saved)
    moved: list[int] = []
    failed: list[Result] = []
    for change in p.changes:
        try:
            if desk.place(change.current, change.target, live.monitors):
                moved.append(change.current.xid)
            else:
                failed.append(
                    {
                        "xid": change.current.xid,
                        "reason": "window manager adjusted or refused placement",
                    }
                )
        except FAILURES as exc:
            failed.append({"xid": change.current.xid, "reason": type(exc).__name__})
    if undo and not failed and not p.skipped:
        undo_file.unlink(missing_ok=True)
    return {
        "revision": p.revision,
        "moved": moved,
        "unchanged": p.unchanged,
        "fallback_monitors": [c.current.xid for c in p.changes if c.fallback],
        "skipped": p.skipped,
        "failed": failed,
    }


def restore_layout(name: Name, plan_id: str, revision: int | None = None) -> Result:
    """Apply a matching preview to existing windows. Reject stale plans. Does not launch or close apps."""
    with storage.locked():
        live = desk.inspect()
        p = plan(storage.load(name, revision), live)
        if not secrets.compare_digest(p.plan_id, plan_id):
            raise ValueError("Desktop or layout changed. Preview again before applying.")
        return _apply(p, live)


def undo_layout() -> Result:
    """Restore positions before the last layout change, only for the original live windows."""
    with storage.locked():
        undo_file = storage.root() / "undo.json"
        if not undo_file.exists():
            raise ValueError("No prior placement to undo")
        saved = Snapshot.model_validate_json(undo_file.read_bytes())
        live = desk.inspect()
        return _apply(plan(saved, live, undo=True), live, undo=True)


def restore_login() -> Result:
    """Called by XDG autostart. No arguments or executable paths are read from snapshots."""
    cfg = storage.login()
    if not cfg:
        return {"enabled": False}
    with storage.locked():
        saved = storage.load(cfg.name, cfg.revision)
        # Give native session restore and normal XDG applications a head start.
        time.sleep(8)
        for i in range(12):
            try:
                live = desk.inspect()
                break
            except FAILURES:
                if i == 11:
                    raise
                time.sleep(1)
        candidates = plan(saved, live).launch_candidates
        if len(candidates) > 16:
            raise ValueError("Too many automatic launches requested")
        launched: list[str] = []
        errors: list[str] = []
        for app, label in candidates:
            try:
                if (app, label) in plan(saved, desk.inspect()).launch_candidates:
                    desk.launch(app, label)
                    launched.append(app)
            except FAILURES:
                errors.append(app)
        if launched:
            for _ in range(20):
                time.sleep(1)
                if not plan(saved, desk.inspect()).launch_candidates:
                    break
            time.sleep(1)
        live = desk.inspect()
        final = plan(saved, live)
        result = _apply(final, live)
        result.update(
            enabled=True,
            launched=launched,
            launch_failed=errors,
            still_missing=[app for app, label in final.launch_candidates],
        )
        storage.write(storage.root() / "last-login.json", LoginReport(result=result))
        return result


class LoginReport(Model):
    result: Result
