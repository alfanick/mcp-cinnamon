"""CLI companion for named Cinnamon layouts."""

import argparse
import json
import sys

from . import service, storage
from .model import Desktop, Monitor, Rect, Snapshot, Window, plan


def self_test() -> service.Result:
    from .server import build

    build()
    r = Rect(x=0, y=0, width=100, height=100)
    w = Window(xid=1, pid=1, wm_class="kitty", workspace=1, monitor="main", rect=r)
    s = Desktop(
        workspace_count=2,
        active_workspace=1,
        monitors=(Monitor(name="main", area=r),),
        windows=(w,),
    )
    saved = Snapshot(name="test", revision=1, timestamp="offline", desktop=s)
    roundtrip = Snapshot.model_validate_json(saved.model_dump_json())
    if plan(roundtrip, s).unchanged != (1,):
        raise RuntimeError("Planner self-test failed")
    return {"ok": True, "mode": "offline"}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cinnamon X11 layouts. No subcommand serves MCP over stdio."
    )
    parser.add_argument(
        "--self-test", action="store_true", help="Offline, non-mutating package check"
    )
    sub = parser.add_subparsers(dest="command")
    for name in ("serve", "status", "list", "undo", "restore-login", "disable-login"):
        sub.add_parser(name)
    capture = sub.add_parser("capture")
    capture.add_argument("name")
    capture.add_argument(
        "--enable-login", action="store_true", help="Pin this revision for XDG login restore"
    )
    for name in ("preview", "restore"):
        p = sub.add_parser(name)
        p.add_argument("name")
        p.add_argument("--revision", type=int)
    args = parser.parse_args()
    try:
        if args.self_test:
            result = self_test()
        elif args.command in (None, "serve"):
            from .server import build

            build().run(transport="stdio")
            return
        elif args.command == "status":
            result = service.inspect_desktop() | service.list_layouts()
        elif args.command == "capture":
            result = service.capture(args.name, enable_login=args.enable_login)
        elif args.command == "list":
            result = service.list_layouts()
        elif args.command == "preview":
            result = service.preview_layout(args.name, args.revision)
        elif args.command == "restore":
            preview = service.preview_layout(args.name, args.revision)
            result = service.restore_layout(args.name, preview["plan_id"], args.revision)
        elif args.command == "undo":
            result = service.undo_layout()
        elif args.command == "restore-login":
            result = service.restore_login()
        else:
            with storage.locked():
                (storage.root() / "login.json").unlink(missing_ok=True)
            result = {"enabled": False}
        print(json.dumps(result, indent=2))
        if any(result.get(k) for k in ("failed", "launch_failed", "still_missing")):
            raise SystemExit(1)
    except service.FAILURES as exc:
        print(f"mcp-cinnamon: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
