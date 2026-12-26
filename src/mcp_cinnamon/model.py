"""Serializable, title-free desktop model and deterministic layout planning."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

type Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")]
type App = Literal["firefox-nightly", "kitty", "nemo", "chatgpt", "tidal-hifi"]
APPS: tuple[App, ...] = ("firefox-nightly", "kitty", "nemo", "chatgpt", "tidal-hifi")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Rect(Model):
    x: int
    y: int
    width: int = Field(ge=1)
    height: int = Field(ge=1)

    def overlap(self, other: Rect) -> int:
        w = min(self.x + self.width, other.x + other.width) - max(self.x, other.x)
        h = min(self.y + self.height, other.y + other.height) - max(self.y, other.y)
        return max(0, w) * max(0, h)

    def fit(self, old: Rect, new: Rect) -> Rect:
        """Preserve relative placement inside usable areas, including panel offsets."""
        sx, sy = new.width / old.width, new.height / old.height
        width = min(new.width, max(1, round(self.width * sx)))
        height = min(new.height, max(1, round(self.height * sy)))
        return Rect(
            x=new.x + min(new.width - width, max(0, round((self.x - old.x) * sx))),
            y=new.y + min(new.height - height, max(0, round((self.y - old.y) * sy))),
            width=width,
            height=height,
        )


class Monitor(Model):
    name: str
    area: Rect
    primary: bool = False


class Window(Model):
    xid: int = Field(gt=0)
    pid: int = Field(ge=0)
    wm_class: str
    instance: str = ""
    role: str = ""
    label: Name | None = None
    workspace: int = Field(ge=1)
    monitor: str
    rect: Rect
    maximized_x: bool = False
    maximized_y: bool = False
    minimized: bool = False

    @property
    def app(self) -> App | None:
        return next((a for a in APPS if self.wm_class.lower() == a), None)

    @property
    def key(self) -> tuple[str, ...]:
        if self.label:
            return self.wm_class, "label", self.label
        return self.wm_class, "role", self.role, self.instance

    def same_live_window(self, other: Window) -> bool:
        return (self.xid, self.pid, self.key) == (other.xid, other.pid, other.key)

    def placed(self, other: Window) -> bool:
        return (
            self.workspace == other.workspace
            and self.monitor == other.monitor
            and self.minimized == other.minimized
            and self.maximized_x == other.maximized_x
            and self.maximized_y == other.maximized_y
            and (
                self.maximized_x
                or (
                    abs(self.rect.x - other.rect.x) <= 2
                    and abs(self.rect.width - other.rect.width) <= 2
                )
            )
            and (
                self.maximized_y
                or (
                    abs(self.rect.y - other.rect.y) <= 2
                    and abs(self.rect.height - other.rect.height) <= 2
                )
            )
        )


class Desktop(Model):
    workspace_count: int = Field(ge=1)
    active_workspace: int = Field(ge=1)
    monitors: tuple[Monitor, ...] = Field(min_length=1)
    windows: tuple[Window, ...]
    excluded_apps: tuple[App, ...] = ()

    def window(self, xid: int) -> Window:
        for w in self.windows:
            if w.xid == xid:
                return w
        raise ValueError("No eligible window with that XID")

    def monitor(self, name: str) -> Monitor:
        for m in self.monitors:
            if m.name == name:
                return m
        raise ValueError("Unknown monitor")

    @property
    def primary(self) -> Monitor:
        return next((m for m in self.monitors if m.primary), self.monitors[0])


class Snapshot(Model):
    schema_version: Literal[1] = 1
    name: Name
    revision: int = Field(ge=1)
    timestamp: str
    desktop: Desktop


class Change(Model):
    current: Window
    target: Window
    fallback: bool


class Plan(Model):
    revision: int
    changes: tuple[Change, ...]
    unchanged: tuple[int, ...]
    skipped: tuple[str, ...]
    launch_candidates: tuple[tuple[App, str | None], ...]
    plan_id: str


def plan(saved: Snapshot, live: Desktop, *, undo: bool = False) -> Plan:
    """Never guess which of two same-role windows owns a saved placement."""
    old = saved.desktop
    counts = Counter(w.key for w in old.windows)
    moves: list[Change] = []
    unchanged: list[int] = []
    skipped: list[str] = []
    for s in old.windows:
        matches = [w for w in live.windows if (s.same_live_window(w) if undo else w.key == s.key)]
        reason = f"{s.wm_class}/{s.label or s.role or s.instance or '-'}"
        if (not undo and counts[s.key] > 1) or len(matches) > 1:
            skipped.append(f"{reason}: ambiguous")
        elif not matches:
            skipped.append(f"{reason}: missing")
        elif s.workspace > live.workspace_count:
            skipped.append(f"{reason}: workspace {s.workspace} unavailable")
        else:
            current = matches[0]
            new = next((m for m in live.monitors if m.name == s.monitor), live.primary)
            rect = s.rect.fit(old.monitor(s.monitor).area, new.area)
            target = s.model_copy(
                update={"xid": current.xid, "pid": current.pid, "rect": rect, "monitor": new.name}
            )
            if current.placed(target):
                unchanged.append(current.xid)
            else:
                moves.append(Change(current=current, target=target, fallback=new.name != s.monitor))
    launches: list[tuple[App, str | None]] = []
    if not undo:
        for app in APPS:
            original = [w for w in old.windows if w.app == app]
            present = [w for w in live.windows if w.app == app]
            running = len(present) + live.excluded_apps.count(app)
            if not original:
                continue
            if app == "kitty":
                labels = [
                    w.label
                    for w in original
                    if w.label and not any(v.label == w.label for v in present)
                ]
                deficit = max(0, len(original) - running)
                launches.extend((app, label) for label in labels[:deficit])
                launches.extend((app, None) for _ in range(deficit - len(labels)))
            elif running == 0:
                launches.append((app, None))
    raw = json.dumps([saved.model_dump(), live.model_dump(), undo], sort_keys=True)
    return Plan(
        revision=saved.revision,
        changes=tuple(moves),
        unchanged=tuple(unchanged),
        skipped=tuple(skipped),
        launch_candidates=tuple(launches),
        plan_id=hashlib.sha256(raw.encode()).hexdigest(),
    )
