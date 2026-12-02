"""Project discovery: folders with Claude history, handoff lookup, git info.

Privacy: from a transcript line only the `cwd` field is used, and from a
transcript file only its modification time. Nothing else is read or kept.
"""
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cmuxwork import config

_NEWEST_FILES = 3
_MAX_LINES = 40
_GIT_TIMEOUT_SECONDS = 5
_HANDOFF = "HANDOFF.md"
_DOCS_DIRS = ("docs", "Docs")
# `git status` otherwise takes .git/index.lock and may rewrite the index,
# which can collide with a `git commit` made in the project at the same time.
_NO_OPTIONAL_LOCKS = ("--no-optional-locks",)


@dataclass(frozen=True)
class Candidate:
    name: str
    path: Path
    sessions: int
    last_used: float | None
    has_history: bool


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _first_cwd(path: Path) -> str | None:
    """The first string `cwd` in the first _MAX_LINES lines of a transcript."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= _MAX_LINES:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("cwd"), str):
                    return obj["cwd"]
    except OSError:
        return None
    return None


def _scan_history() -> list[tuple[Path, int, float]]:
    """(cwd, session count, newest mtime) for each transcript directory with a cwd."""
    try:
        dirs = [d for d in config.claude_projects_dir().iterdir() if d.is_dir()]
    except OSError:
        return []
    found = []
    for d in dirs:
        timed = [(m, f) for f in d.glob("*.jsonl") if (m := _mtime(f)) is not None]
        if not timed:
            continue
        timed.sort(key=lambda mf: mf[0], reverse=True)
        cwd = next((c for _, f in timed[:_NEWEST_FILES] if (c := _first_cwd(f))), None)
        if cwd is None:
            continue
        found.append((Path(cwd), len(timed), timed[0][0]))
    return found


def _top_folder(root: Path, cwd: Path) -> str | None:
    """Name of the folder directly under `root` that contains `cwd`, or None."""
    try:
        rel = cwd.relative_to(root)
    except ValueError:
        return None
    return rel.parts[0] if rel.parts else None


def list_candidates() -> list[Candidate]:
    """History folders by last use (newest first), then other folders by name."""
    root = config.code_root()
    history: dict[str, tuple[int, float]] = {}
    for cwd, sessions, last in _scan_history():
        name = _top_folder(root, cwd)
        if name is None:
            continue
        prev_sessions, prev_last = history.get(name, (0, last))
        history[name] = (prev_sessions + sessions, max(prev_last, last))

    with_history = [
        Candidate(name, root / name, sessions, last, True)
        for name, (sessions, last) in history.items()
        if (root / name).is_dir()
    ]
    with_history.sort(key=lambda c: c.last_used, reverse=True)

    try:
        entries = list(root.iterdir())
    except OSError:
        entries = []
    without_history = [
        Candidate(p.name, p, 0, None, False)
        for p in entries
        if p.is_dir() and not p.name.startswith(".") and p.name not in history
    ]
    without_history.sort(key=lambda c: c.name.casefold())
    return with_history + without_history


def last_transcript_activity(cwd: Path) -> float | None:
    """Newest transcript mtime for the project folder containing `cwd`.

    Inside the code root, the project folder is the top-level folder holding
    `cwd` and any transcript at or below it counts. Elsewhere (or at the root
    itself) only transcripts whose cwd is exactly `cwd` count.
    """
    root = config.code_root()
    name = _top_folder(root, cwd)
    newest = None
    for tcwd, _, last in _scan_history():
        if name is not None:
            match = _top_folder(root, tcwd) == name
        else:
            match = tcwd == cwd
        if match and (newest is None or last > newest):
            newest = last
    return newest


def _exact_names(path: Path) -> set[str]:
    # Listing gives the on-disk spelling, so `docs` and `Docs` stay distinct
    # on case-insensitive file systems.
    try:
        return set(os.listdir(path))
    except OSError:
        return set()


def find_handoff(path: Path) -> Path | None:
    """`<path>/HANDOFF.md`, else `<path>/docs/HANDOFF.md` or `<path>/Docs/HANDOFF.md`."""
    names = _exact_names(path)
    if _HANDOFF in names and (path / _HANDOFF).is_file():
        return path / _HANDOFF
    for sub in _DOCS_DIRS:
        if sub in names and _HANDOFF in _exact_names(path / sub):
            candidate = path / sub / _HANDOFF
            if candidate.is_file():
                return candidate
    return None


def run_git(path: Path, args: list[str], *, git_options: tuple[str, ...] = ()) -> str | None:
    """Run a read-only git command in `path`; stdout, or None on any failure.

    `git_options` are git's own options, placed before `-C`. Output that is
    not valid UTF-8 is decoded with replacement characters, never an error.
    """
    argv = ["git", *git_options, "-C", str(path), *args]
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def git_info(path: Path) -> tuple[str | None, int]:
    """(current branch, number of dirty files); (None, 0) when not a repo."""
    branch = run_git(path, ["branch", "--show-current"])
    if branch is None:
        return None, 0
    status = run_git(path, ["status", "--porcelain"], git_options=_NO_OPTIONAL_LOCKS) or ""
    return branch.strip() or None, len(status.splitlines())
