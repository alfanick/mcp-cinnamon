"""Integration on a disposable Xvfb display only, never the desktop in use."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from Xlib import X, Xatom, display

from mcp_cinnamon import desktop, service
from mcp_cinnamon.model import Monitor, Rect


@pytest.mark.skipif(os.getenv("MCP_CINNAMON_X11_TEST") != "1", reason="run inside xvfb-run")
def test_move_restore_undo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = display.Display()
    root = d.screen().root
    assert "xvfb-run" in os.environ.get("XAUTHORITY", "")
    assert not root.get_full_property(d.intern_atom("_NET_SUPPORTING_WM_CHECK"), X.AnyPropertyType)
    command = shutil.which("openbox")
    assert command
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    geom = root.get_geometry()
    monitor = Monitor(
        name="test", primary=True, area=Rect(x=0, y=0, width=geom.width, height=geom.height)
    )
    monkeypatch.setattr(desktop, "monitors", lambda: (monitor,))
    env = os.environ.copy()
    env.update(
        HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path), DBUS_SESSION_BUS_ADDRESS="disabled:"
    )
    with subprocess.Popen([command, "--sm-disable"], env=env, stdin=subprocess.DEVNULL) as wm:
        try:
            for _ in range(100):
                if root.get_full_property(
                    d.intern_atom("_NET_NUMBER_OF_DESKTOPS"), X.AnyPropertyType
                ):
                    break
                time.sleep(0.05)
            windows = []
            for i, app in enumerate(("kitty", "kitty", "firefox-nightly")):
                w = root.create_window(
                    50 + i * 30, 60, 300, 150, 0, X.CopyFromParent, X.InputOutput, X.CopyFromParent
                )
                w.set_wm_class(app, app)
                w.set_wm_name("NEVER-STORE-THIS")
                w.change_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [os.getpid()])
                w.map()
                windows.append(w)
            d.sync()
            for _ in range(60):
                if len(desktop.inspect().windows) == 3:
                    break
                time.sleep(0.05)
            first, second, firefox = windows
            assert len(desktop.inspect().windows) == 3
            assert service.label_window(first.id, "one")["label"] == "one"
            assert service.label_window(second.id, "two")["label"] == "two"
            assert service.move_to_workspace(firefox.id, 2)["verified"]
            assert service.save_layout("work")["skipped"] == ()
            assert "NEVER-STORE-THIS" not in str(service.inspect_desktop())
            assert service.move_window(first.id, 150, 160)["verified"]
            assert service.resize_window(first.id, 355, 188)["verified"]
            assert service.move_to_workspace(second.id, 2)["verified"]
            p = service.preview_layout("work")
            assert len(p["changes"]) == 2
            result = service.restore_layout("work", p["plan_id"])
            assert not result["failed"]
            assert service.preview_layout("work")["changes"] == []
            assert not service.undo_layout()["failed"]
            assert len(service.preview_layout("work")["changes"]) == 2
            assert service.maximize_window(first.id)["verified"]
            assert service.maximize_window(first.id, False)["verified"]
            assert service.minimize_window(first.id)["verified"]
            assert service.minimize_window(first.id, False)["verified"]
        finally:
            d.close()
            wm.terminate()
            wm.wait(timeout=5)
