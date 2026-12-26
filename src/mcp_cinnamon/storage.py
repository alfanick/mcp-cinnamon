"""User-private, versioned snapshots. Serialize CLI and MCP writes across processes."""

import fcntl
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field, TypeAdapter

from .model import Desktop, Model, Name, Snapshot


class Login(Model):
    name: Name
    revision: int = Field(ge=1)


def root() -> Path:
    state = os.getenv("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local/state"
    return base / "mcp-cinnamon"


@contextmanager
def locked() -> Iterator[None]:
    path = root()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise PermissionError(f"Expected a private directory owned by you: {path}")
    with (path / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another desktop change is in progress") from exc
        yield


def write(path: Path, value: Model) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(value.model_dump_json(indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def directory(name: str) -> Path:
    valid = TypeAdapter(Name).validate_python(name)
    return root() / "layouts" / valid


def revisions(name: str) -> list[int]:
    return sorted(int(p.stem) for p in directory(name).glob("*.json") if p.stem.isdecimal())


def layouts() -> dict[str, list[int]]:
    return {p.name: revisions(p.name) for p in sorted((root() / "layouts").glob("*")) if p.is_dir()}


def load(name: str, revision: int | None = None) -> Snapshot:
    numbers = revisions(name)
    if not numbers or revision is not None and revision not in numbers:
        raise ValueError("Unknown layout or revision")
    version = revision if revision is not None else numbers[-1]
    saved = Snapshot.model_validate_json((directory(name) / f"{version}.json").read_bytes())
    if saved.name != name or saved.revision != version:
        raise ValueError("Layout revision mismatch")
    return saved


def capture(name: str, desktop: Desktop, *, enable_login: bool = False) -> Snapshot:
    if not desktop.windows:
        raise ValueError("No eligible windows to capture")
    path = directory(name)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    version = max(revisions(name), default=0) + 1
    saved = Snapshot(
        name=name, revision=version, timestamp=datetime.now(UTC).isoformat(), desktop=desktop
    )
    write(path / f"{version}.json", saved)
    if enable_login:
        write(root() / "login.json", Login(name=name, revision=version))
    return saved


def login() -> Login | None:
    path = root() / "login.json"
    return Login.model_validate_json(path.read_bytes()) if path.exists() else None
