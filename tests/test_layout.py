"""Offline tests, using synthetic window identities and a private state directory."""

import asyncio
import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, cast

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from mcp_cinnamon import desktop, service, storage
from mcp_cinnamon.model import App, Desktop, Monitor, Rect, Snapshot, Window, plan

A = Monitor(name="first", primary=True, area=Rect(x=0, y=20, width=1000, height=750))
B = Monitor(name="extra", area=Rect(x=1000, y=0, width=1800, height=1000))
BOX = Rect(x=1100, y=200, width=900, height=600)
KITTY = Window(xid=5, pid=15, wm_class="kitty", workspace=1, monitor=B.name, rect=BOX)
FF = Window(xid=6, pid=45, wm_class="firefox-nightly", workspace=2, monitor=A.name, rect=A.area)
MOV = KITTY.model_copy(update={"workspace": 2, "xid": 105, "pid": 888})


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("DISPLAY", raising=False)


def screen(*windows: Window) -> Desktop:
    return Desktop(workspace_count=2, active_workspace=1, monitors=(A, B), windows=windows)


def saved(*windows: Window) -> Snapshot:
    return Snapshot(name="work", revision=1, timestamp="fixture", desktop=screen(*windows))


def test_fallback_and_scaling() -> None:
    live = screen(MOV).model_copy(update={"monitors": (A,)})
    p = plan(saved(KITTY), live)
    assert len(p.changes) == 1
    move = p.changes[0]
    assert move.fallback and move.target.xid == MOV.xid
    assert move.target.rect == Rect(x=56, y=170, width=500, height=450)
    assert move.target.monitor == "first"
    assert plan(saved(KITTY), live.model_copy(update={"windows": (move.target,)})).changes == ()


def test_panel_and_offscreen() -> None:
    large = Rect(x=-900, y=1000, width=2000, height=1999)
    assert large.fit(A.area, A.area) == A.area
    assert A.area.fit(A.area, A.area) == A.area


def test_ambiguity_on_either_side_skips_and_misses_are_reported() -> None:
    for snapshot, current in [
        (saved(KITTY, MOV), screen(KITTY)),
        (saved(KITTY), screen(KITTY, MOV)),
    ]:
        p = plan(snapshot, current)
        assert p.skipped and "ambiguous" in p.skipped[0]
        assert not p.changes
    assert "missing" in plan(saved(FF), screen()).skipped[0]
    workspace = screen(FF).model_copy(update={"workspace_count": 1})
    assert "workspace 2 unavailable" in plan(saved(FF), workspace).skipped[0]


def test_label_and_role_disambiguate() -> None:
    w1 = KITTY.model_copy(update={"label": "left"})
    w2 = MOV.model_copy(update={"label": "right"})
    v1 = w1.model_copy(update={"workspace": 2, "instance": "mcp-cinnamon-left"})
    v2 = w2.model_copy(update={"workspace": 1, "instance": "mcp-cinnamon-right"})
    p = plan(saved(w1, w2), screen(v2, v1))
    assert [(c.current.label, c.target.workspace) for c in p.changes] == [("left", 1), ("right", 2)]
    other = FF.model_copy(update={"xid": 7, "role": "additional"})
    assert not plan(saved(FF, other), screen(FF, other)).skipped


def test_login_candidates_and_exact_match() -> None:
    not_approved = KITTY.model_copy(update={"wm_class": "kitty-untrusted"})
    labeled = KITTY.model_copy(update={"label": "docs"})
    p = plan(saved(labeled, FF, not_approved), screen())
    assert p.launch_candidates == (("firefox-nightly", None), ("kitty", "docs"))
    assert not plan(saved(FF, FF), screen(FF)).launch_candidates
    assert plan(saved(KITTY, MOV), screen(KITTY)).launch_candidates == (("kitty", None),)
    assert not plan(saved(FF, KITTY), screen(), undo=True).launch_candidates
    with pytest.raises(ValueError):
        desktop.executable(cast(App, "/bin/sh"))
    assert desktop.safe_token("path/to/private") == ""
    assert desktop.safe_token("name (~/file)") == ""
    assert desktop.safe_token("a-role.21") == "a-role.21"


def test_no_command_injection(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def spawn(args: list[str], **kw: Any) -> None:
        assert "shell" not in kw and kw["stdin"] == subprocess.DEVNULL
        calls.append(args)

    monkeypatch.setattr(desktop, "executable", lambda app: Path("/usr/bin") / app)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    desktop.launch("kitty", "role1")
    with pytest.raises(ValueError):
        desktop.launch("kitty", "--config")
    with pytest.raises(ValueError):
        desktop.launch("firefox-nightly", "foo")
    assert calls == [["/usr/bin/kitty", "--name", "mcp-cinnamon-role1"]]


@pytest.mark.parametrize(
    "bad", ["../oops", ".", "..", "layout/escape", "a b", "", "/tmp/test", "x" * 49]
)
def test_invalid_layout_names(bad: str) -> None:
    with pytest.raises(ValidationError):
        storage.load(bad)


def test_revision_history_pinned_login_and_permissions() -> None:
    assert service.restore_login() == {"enabled": False}
    assert not storage.root().exists()
    with storage.locked():
        with pytest.raises(RuntimeError), storage.locked():
            pass
        storage.capture("work", screen(KITTY), enable_login=True)
        storage.capture("work", screen(MOV))
    assert service.list_layouts() == {
        "layouts": {"work": [1, 2]},
        "login": {"name": "work", "revision": 1},
    }
    assert storage.load("work", 1).desktop == screen(KITTY)
    assert storage.load("work").desktop == screen(MOV)
    assert stat.S_IMODE(storage.root().stat().st_mode) == 0o700
    assert stat.S_IMODE((storage.directory("work") / "1.json").stat().st_mode) == 0o600
    with pytest.raises(ValueError):
        storage.load("work", 3)


def test_preview_guard_and_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    state = screen(KITTY)
    monkeypatch.setattr(desktop, "inspect", lambda: state)

    def place(start: Window, target: Window, monitors: tuple[Monitor, ...]) -> bool:
        nonlocal state
        assert start == state.windows[0]
        state = screen(target)
        return True

    monkeypatch.setattr(desktop, "place", place)
    service.save_layout("work")
    p = service.preview_layout("work")
    state = screen(MOV)
    with pytest.raises(ValueError, match="changed"):
        service.restore_layout("work", p["plan_id"])
    p = service.preview_layout("work")
    assert service.restore_layout("work", p["plan_id"])["moved"] == [MOV.xid]
    again = service.preview_layout("work")
    assert not service.restore_layout("work", again["plan_id"])["moved"]
    assert service.undo_layout()["moved"] == [MOV.xid]
    assert state == screen(MOV)
    with pytest.raises(ValueError):
        service.undo_layout()
    assert not plan(saved(MOV), screen(KITTY), undo=True).changes
    changed = MOV.model_copy(update={"pid": 1111})
    assert not plan(saved(MOV), screen(changed), undo=True).changes


def test_login_only_launches_missing_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    launched = []
    state = screen(FF)
    monkeypatch.setattr(time, "sleep", lambda duration: None)
    monkeypatch.setattr(desktop, "inspect", lambda: state)

    def launch(app: App, label: str | None = None) -> None:
        nonlocal state
        launched.append((app, label))
        state = screen(FF, KITTY)

    monkeypatch.setattr(desktop, "launch", launch)
    with storage.locked():
        storage.capture("work", screen(FF, KITTY), enable_login=True)
    report = service.restore_login()
    assert report["enabled"] and not report["failed"]
    assert launched == [("kitty", None)]
    assert not service.restore_login()["launched"]


def test_stdio_and_annotations() -> None:
    async def check() -> None:
        params = StdioServerParameters(command="mcp-cinnamon", env={**os.environ, "DISPLAY": ""})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 21
            assert (
                tools["inspect_desktop"].annotations
                and tools["inspect_desktop"].annotations.readOnlyHint
            )
            assert (
                tools["restore_layout"].annotations
                and not tools["restore_layout"].annotations.readOnlyHint
            )
            assert not (await client.call_tool("list_layouts", {})).isError
            assert (await client.call_tool("launch_application", {"app": "sh"})).isError
            assert (await client.call_tool("save_layout", {"name": "../../evil"})).isError

    asyncio.run(check())


def test_excluded_windows_prevent_duplicate_login_launches() -> None:
    current = screen().model_copy(update={"excluded_apps": ("kitty", "firefox-nightly")})
    p = plan(saved(FF, KITTY), current)
    assert not p.launch_candidates
    assert len(p.skipped) == 2
    assert not p.changes


def test_detect_launch_without_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda duration: None)
    monkeypatch.setattr(desktop, "inspect", lambda: screen())
    monkeypatch.setattr(desktop, "launch", lambda app, label: None)
    with storage.locked():
        storage.capture("baseline", screen(FF), enable_login=True)
    report = service.restore_login()
    assert report["launched"] == ["firefox-nightly"]
    assert report["still_missing"] == ["firefox-nightly"]
