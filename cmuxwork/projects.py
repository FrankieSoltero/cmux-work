"""Project registry: the JSON state file listing projects, colours and parking."""
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from cmuxwork import config

STATE_VERSION = 1

HOME_COLOR = "Charcoal"  # reserved for the Home workspace; never assigned to a project
COLOR_ORDER = [
    "Orange", "Teal", "Magenta", "Amber", "Aqua", "Indigo", "Olive", "Rose",
    "Navy", "Brown", "Crimson", "Red", "Green", "Purple", "Blue",
]

_NEW_FOLDER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9 _.-]{0,63}")


@dataclass
class Project:
    name: str
    path: Path
    color: str
    parked_at: float | None = None
    stop_failed_at: float | None = None


def _is_timestamp(value: object) -> bool:
    return value is None or (isinstance(value, (int, float)) and not isinstance(value, bool))


def _parse_state(raw: bytes) -> dict[str, Project]:
    """Parse the state file; raise ValueError if it is not the expected shape."""
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise ValueError("unexpected top-level shape or version")
    entries = data.get("projects")
    if not isinstance(entries, dict):
        raise ValueError("'projects' is not an object")
    result: dict[str, Project] = {}
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(f"entry {name!r} is not an object")
        path, color = entry.get("path"), entry.get("color")
        if not isinstance(path, str) or not path or not isinstance(color, str):
            raise ValueError(f"entry {name!r} has a bad path or color")
        if "parked_at" not in entry or "stop_failed_at" not in entry:
            raise ValueError(f"entry {name!r} is missing a timestamp field")
        parked_at, stop_failed_at = entry["parked_at"], entry["stop_failed_at"]
        if not (_is_timestamp(parked_at) and _is_timestamp(stop_failed_at)):
            raise ValueError(f"entry {name!r} has a bad timestamp")
        result[name] = Project(
            name=name,
            path=Path(path),
            color=color,
            parked_at=None if parked_at is None else float(parked_at),
            stop_failed_at=None if stop_failed_at is None else float(stop_failed_at),
        )
    return result


def load_state() -> dict[str, Project]:
    """Load all projects. A missing file is empty; a corrupt one is set aside."""
    path = config.state_file()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        return _parse_state(raw)
    except ValueError:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        moved = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        os.rename(path, moved)
        print(f"cmux-work: warning: state file {path} was unreadable; moved it to {moved}",
              file=sys.stderr)
        return {}


def save_state(projects: dict[str, Project]) -> None:
    """Write all projects atomically: temp file in the same directory, then os.replace."""
    path = config.state_file()
    parent = path.parent
    if not parent.is_dir():
        parent.mkdir(mode=0o700, parents=True)
        parent.chmod(0o700)  # mkdir's mode is masked by the umask
    payload = {
        "version": STATE_VERSION,
        "projects": {
            name: {
                "path": str(p.path),
                "color": p.color,
                "parked_at": p.parked_at,
                "stop_failed_at": p.stop_failed_at,
            }
            for name, p in projects.items()
        },
    }
    fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def next_color(used: Iterable[str]) -> str:
    """First colour in COLOR_ORDER not in `used`; COLOR_ORDER[0] once all are used."""
    taken = set(used)
    for color in COLOR_ORDER:
        if color not in taken:
            return color
    return COLOR_ORDER[0]


def ensure_project(name: str, path: Path) -> Project:
    """Return the registered project, registering it with a colour if it is new."""
    state = load_state()
    if name in state:
        return state[name]
    color = next_color(p.color for p in state.values())
    project = Project(name=name, path=Path(path), color=color)
    state[name] = project
    save_state(state)
    return project


def update_project(
    name: str,
    *,
    parked_at: float | None | type(...) = ...,
    stop_failed_at: float | None | type(...) = ...,
) -> Project:
    """Change a project's timestamps and save. `...` leaves a field as is; None clears it."""
    state = load_state()
    if name not in state:
        raise ValueError(f"unknown project: {name!r}")
    project = state[name]
    if parked_at is not ...:
        project.parked_at = parked_at
    if stop_failed_at is not ...:
        project.stop_failed_at = stop_failed_at
    save_state(state)
    return project


def forget_project(name: str) -> bool:
    """Remove a project from the state file. Returns False if it was not there."""
    state = load_state()
    if name not in state:
        return False
    del state[name]
    save_state(state)
    return True


def resolve_project(name: str) -> Path:
    """Return code_root()/name if it is an existing folder directly inside code_root().

    Raises ValueError (one-line message) for empty names, "." and "..", names
    containing a path separator, names starting with `-` (the name is passed as
    the value of a cmux option, where it could be read as an option itself),
    anything that is not a directory, and symlinks that lead outside code_root().
    """
    if not name or name in (".", "..") or "/" in name or "\0" in name or name.startswith("-"):
        raise ValueError(f"not a project folder name: {name!r}")
    root = config.code_root()
    candidate = root / name
    if not candidate.is_dir():
        raise ValueError(f"no folder named {name!r} in {str(root)!r}")
    real_root = root.resolve()
    real = candidate.resolve()
    if real == real_root or not real.is_relative_to(real_root):
        raise ValueError(f"folder {name!r} leads outside {str(root)!r}")
    return candidate


def validate_new_folder_name(name: str) -> str:
    """Return `name` unchanged if it is safe for a new folder under code_root().

    Allowed: ASCII letters, digits, space, '_', '.', '-'; 1-64 characters; must
    start with a letter, digit or '_'; must not end with a space or a dot.
    """
    if not _NEW_FOLDER_NAME.fullmatch(name) or name.endswith((" ", ".")):
        raise ValueError(
            f"invalid folder name {name!r}: use 1-64 letters, digits, spaces, '_', '.' or '-',"
            " starting with a letter, digit or '_' and not ending with a space or '.'"
        )
    return name
