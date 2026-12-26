"""Small X11 adapter. The only executable targets and arguments are defined here."""

from __future__ import annotations

import ast
import html
import os
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from Xlib import X, Xatom, display, error, protocol

from .model import APPS, App, Desktop, Monitor, Name, Rect, Window

LABEL_PROPERTY = "_MCP_CINNAMON_LABEL"
LABEL_PREFIX = "mcp-cinnamon-"


def run(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=4).stdout


def cinnamon(method: str, *args: str) -> list[int]:
    if method not in {"GetMonitors", "GetMonitorWorkRect", "JumpToNewWorkspace"}:
        raise ValueError("Unsupported Cinnamon operation")
    response = run(
        "/usr/bin/gdbus",
        "call",
        "--session",
        "--dest",
        "org.Cinnamon",
        "--object-path",
        "/org/Cinnamon",
        "--method",
        f"org.Cinnamon.{method}",
        *args,
    )
    values = ast.literal_eval(response)
    return list(map(int, values[0])) if values else []


def monitors() -> tuple[Monitor, ...]:
    outputs: dict[tuple[int, int, int, int], tuple[str, bool]] = {}
    for line in run("/usr/bin/xrandr", "--listmonitors").splitlines():
        match = re.match(r"\s*\d+: ([+*]*)(\S+) (\d+)/\d+x(\d+)/\d+([+-]\d+)([+-]\d+)", line)
        if match:
            flags, name, width, height, x, y = match.groups()
            outputs[int(x), int(y), int(width), int(height)] = (name, "*" in flags)
    result = []
    for i in cinnamon("GetMonitors"):
        x, y, w, h = cinnamon("GetMonitorWorkRect", str(i))
        area = Rect(x=x, y=y, width=w, height=h)
        name, primary = next(
            (
                (name, primary)
                for (ox, oy, ow, oh), (name, primary) in outputs.items()
                if ox <= x and oy <= y and x + w <= ox + ow and y + h <= oy + oh
            ),
            (f"monitor-{i}", i == 0),
        )
        result.append(Monitor(name=name, area=area, primary=primary))
    if not result or len({m.name for m in result}) != len(result):
        raise RuntimeError("Cannot identify Cinnamon work areas unambiguously")
    return tuple(result)


@contextmanager
def x11() -> Iterator[Any]:
    if os.getenv("XDG_SESSION_TYPE", "x11") != "x11" or not os.environ.get("DISPLAY"):
        raise RuntimeError("A running Cinnamon X11 session is required")
    try:
        d = display.Display()
    except (error.DisplayError, OSError) as exc:
        raise RuntimeError("Cannot connect to the X11 session") from exc
    try:
        yield d
    finally:
        d.close()


def prop(w: Any, name: str) -> list[int]:
    val = w.get_full_property(w.display.get_atom(name), X.AnyPropertyType)
    return list(map(int, val.value)) if val is not None else []


def safe_token(value: str) -> str:
    # WM_CLASS instances and roles can contain paths. Only persist short identifiers.
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value) else ""


def token_property(w: Any, name: str) -> str:
    value = w.get_full_property(w.display.get_atom(name), X.AnyPropertyType)
    if value is None or value.format != 8 or len(value.value) > 96:
        return ""
    val = bytes(value.value).rstrip(b"\0").decode("ascii", errors="replace")
    return safe_token(val)


def read_window(d: Any, xid: int, screens: tuple[Monitor, ...]) -> Window | None:
    root = d.screen().root
    w = d.create_resource_object("window", xid)
    types = prop(w, "_NET_WM_WINDOW_TYPE")
    if types and types[0] != d.intern_atom("_NET_WM_WINDOW_TYPE_NORMAL"):
        return None
    state = {d.get_atom_name(a).removeprefix("_NET_WM_STATE_") for a in prop(w, "_NET_WM_STATE")}
    ws = prop(w, "_NET_WM_DESKTOP")
    if (
        not ws
        or ws[0] == 0xFFFFFFFF
        or state.intersection({"SKIP_TASKBAR", "STICKY", "FULLSCREEN", "MODAL"})
        or w.get_wm_transient_for()
    ):
        return None
    instance, wm_class = w.get_wm_class() or ("", "")
    wm_class = safe_token(wm_class)
    if not wm_class:
        return None
    instance = safe_token(instance)
    label = token_property(w, LABEL_PROPERTY)
    if not label and wm_class.lower() == "kitty" and instance.startswith(LABEL_PREFIX):
        label = instance.removeprefix(LABEL_PREFIX)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", label):
        label = ""
    geom = w.get_geometry()
    pos = root.translate_coords(w, 0, 0)
    frame = prop(w, "_NET_FRAME_EXTENTS")
    left, right, top, bottom = frame if len(frame) == 4 else (0, 0, 0, 0)
    rect = Rect(
        x=pos.x - left,
        y=pos.y - top,
        width=geom.width + left + right,
        height=geom.height + top + bottom,
    )
    screen = max(screens, key=lambda m: rect.overlap(m.area))
    return Window(
        xid=xid,
        pid=(prop(w, "_NET_WM_PID") or [0])[0],
        wm_class=wm_class,
        instance=instance,
        role=token_property(w, "WM_WINDOW_ROLE"),
        label=label or None,
        workspace=ws[0] + 1,
        monitor=screen.name,
        rect=rect,
        maximized_x="MAXIMIZED_HORZ" in state,
        maximized_y="MAXIMIZED_VERT" in state,
        minimized="HIDDEN" in state,
    )


def inspect() -> Desktop:
    with x11() as d:
        screens = monitors()
        root = d.screen().root
        windows = []
        excluded: list[App] = []
        for xid in sorted(prop(root, "_NET_CLIENT_LIST")):
            try:
                win = read_window(d, xid, screens)
                if not win:
                    # A fullscreen or pinned app is still running. Count it when deciding
                    # whether to relaunch, excluding dialogs, docks and the Nemo desktop.
                    client = d.create_resource_object("window", xid)
                    types = prop(client, "_NET_WM_WINDOW_TYPE")
                    normal = not types or types[0] == d.intern_atom("_NET_WM_WINDOW_TYPE_NORMAL")
                    if normal and not client.get_wm_transient_for():
                        cls = (client.get_wm_class() or ("", ""))[1].lower()
                        excluded.extend(a for a in APPS if a == cls)
            except (error.BadWindow, error.BadDrawable):
                continue  # Closed during inspection.
            if win:
                windows.append(win)
        count = prop(root, "_NET_NUMBER_OF_DESKTOPS")
        current = prop(root, "_NET_CURRENT_DESKTOP")
        if not count or not current:
            raise RuntimeError("Cinnamon workspace information is unavailable")
        return Desktop(
            workspace_count=count[0],
            active_workspace=current[0] + 1,
            monitors=screens,
            windows=tuple(windows),
            excluded_apps=tuple(excluded),
        )


def set_label(window: Window, label: str | None) -> None:
    with x11() as d:
        w = d.create_resource_object("window", window.xid)
        if label:
            valid = TypeAdapter(Name).validate_python(label)
            w.change_property(d.intern_atom(LABEL_PROPERTY), Xatom.STRING, 8, valid.encode("ascii"))
        else:
            w.delete_property(d.intern_atom(LABEL_PROPERTY))
        d.sync()


def focus(win: Window) -> None:
    run("/usr/bin/wmctrl", "-i", "-a", hex(win.xid))


def switch(workspace: int) -> None:
    run("/usr/bin/wmctrl", "-s", str(workspace - 1))


def create_workspace() -> None:
    cinnamon("JumpToNewWorkspace")


def minimize(win: Window, value: bool) -> None:
    with x11() as d:
        w = d.create_resource_object("window", win.xid)
        if value:
            event = protocol.event.ClientMessage(
                window=w, client_type=d.intern_atom("WM_CHANGE_STATE"), data=(32, [3, 0, 0, 0, 0])
            )
            d.screen().root.send_event(
                event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask
            )
        else:
            w.map()
        d.sync()


def set_max(win: Window, x: bool, y: bool, enable: bool) -> None:
    states = ["add" if enable else "remove"]
    if x:
        states.append("maximized_horz")
    if y:
        states.append("maximized_vert")
    if len(states) > 1:
        run("/usr/bin/wmctrl", "-i", "-r", hex(win.xid), "-b", ",".join(states))


def place(start: Window, target: Window, screens: tuple[Monitor, ...]) -> bool:
    """Use EWMH requests, then verify what Muffin accepted, including size hints."""
    with x11() as d:
        current = read_window(d, start.xid, screens)
        if current != start:
            raise RuntimeError("Window changed during restore")
        args = ("/usr/bin/wmctrl", "-i", "-r", hex(start.xid))
        if start.workspace != target.workspace:
            run(*args, "-t", str(target.workspace - 1))
        resize = start.monitor != target.monitor or start.rect != target.rect
        remap = start.minimized and (resize or not target.minimized)
        if remap:
            minimize(start, False)
        if resize:
            set_max(start, start.maximized_x, start.maximized_y, False)
            if start.maximized_x or start.maximized_y:
                time.sleep(0.08)
            frame = prop(d.create_resource_object("window", start.xid), "_NET_FRAME_EXTENTS")
            left, right, top, bottom = frame if len(frame) == 4 else (0, 0, 0, 0)
            rect = target.rect
            width, height = max(1, rect.width - left - right), max(1, rect.height - top - bottom)
            run(*args, "-e", f"1,{rect.x},{rect.y},{width},{height}")
        else:
            set_max(
                start,
                start.maximized_x and not target.maximized_x,
                start.maximized_y and not target.maximized_y,
                False,
            )
        set_max(
            start,
            target.maximized_x and (resize or not start.maximized_x),
            target.maximized_y and (resize or not start.maximized_y),
            True,
        )
        if target.minimized and (remap or not start.minimized):
            minimize(start, True)
        for _ in range(10):
            time.sleep(0.06)
            found = read_window(d, start.xid, screens)
            if found and found.placed(target):
                return True
        return False


def executable(app: App) -> Path | None:
    if app not in APPS:
        raise ValueError("Application is not allowed")
    paths = [Path("/usr/bin") / app]
    if app == "kitty":
        paths.insert(0, Path.home() / ".local/bin/kitty")
    return next((p for p in paths if p.is_file() and os.access(p, os.X_OK)), None)


def launch(app: App, label: str | None = None) -> None:
    path = executable(app)
    if path is None:
        raise RuntimeError(f"{app} is unavailable")
    args = [str(path)]
    if label:
        if app != "kitty":
            raise ValueError("Only Kitty supports named launches")
        args += ["--name", LABEL_PREFIX + TypeAdapter(Name).validate_python(label)]
    # Never inherit the MCP stdio pipes or a caller-selected working directory.
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=Path.home(),
    )


def notify(message: str) -> None:
    if not message.strip() or len(message) > 400 or "\x00" in message:
        raise ValueError("Supply a notification of 1-400 characters")
    run(
        "/usr/bin/notify-send",
        "--app-name=mcp-cinnamon",
        "--",
        "Cinnamon layout",
        html.escape(message),
    )
