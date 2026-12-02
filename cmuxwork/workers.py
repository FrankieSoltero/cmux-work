"""Worker sessions of a project: names, roles and the worktrees it keeps.

A project runs one main session plus up to MAX_WORKERS workers. Each worker
works in a git worktree that cmux-work creates and owns (decision K16) at
`<project>/.claude/worktrees/<slug>-<worker>` on branch
`worktree-<slug>-<worker>`, the layout Claude Code itself uses.

This module is pure apart from read-only git calls through
`discovery.run_git`: it runs no cmux command, types nothing and changes
nothing on disk.
"""
import re
from dataclasses import dataclass
from pathlib import Path

from cmuxwork import discovery

MAX_WORKERS = 3
WORKER_NAMES = ("w1", "w2", "w3")
MAIN = "main"
OTHER = "other"
WORKTREES_DIR = ".claude/worktrees"

_BRANCH_PREFIX = "worktree-"
_NOT_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Kept:
    """A worker worktree the project keeps.

    `path` is the path exactly as `git worktree list --porcelain` prints it;
    callers that compare paths must resolve both sides.
    """

    worker: str
    path: Path
    branch: str | None
    dirty: int


def slug(project_name: str) -> str:
    """The name lower-cased, runs outside `a-z0-9` as one `-`, ends trimmed.

    Raises ValueError when nothing is left.
    """
    result = _NOT_SLUG.sub("-", project_name.lower()).strip("-")
    if not result:
        raise ValueError(f"project name {project_name!r} has no letters or digits")
    return result


def worktree_name(project_name: str, worker: str) -> str:
    """`<slug>-<worker>`, for example `sparkup-w1`; ValueError for a bad worker."""
    if worker not in WORKER_NAMES:
        raise ValueError(f"not a worker name: {worker!r}")
    return slug(project_name) + "-" + worker


def branch_name(worktree_name: str) -> str:
    """The branch of a worktree with this name: `worktree-<name>` (K2, K16)."""
    return _BRANCH_PREFIX + worktree_name


def worktree_path(project_name: str, project_path: Path, worker: str) -> Path:
    """`<project>/.claude/worktrees/<worktree name>`; ValueError for a bad worker."""
    return Path(project_path) / WORKTREES_DIR / worktree_name(project_name, worker)


def _resolved(path) -> Path | None:
    """`path` resolved (symlinks and `..` followed), or None when it cannot be."""
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def _worker_paths(project_name: str, project_path: Path) -> dict[Path, str]:
    """Resolved worktree path → worker name; empty when the name has no slug."""
    if not isinstance(project_name, str):
        return {}
    try:
        paths = {name: worktree_path(project_name, project_path, name) for name in WORKER_NAMES}
    except ValueError:
        return {}
    resolved = {name: _resolved(path) for name, path in paths.items()}
    return {path: name for name, path in resolved.items() if path is not None}


def role_of(project_name: str, project_path: Path, cwd: Path | None) -> str:
    """MAIN, a worker name, or OTHER for a session whose working folder is `cwd`.

    MAIN when `cwd` resolves to the project folder; worker `wN` when it is that
    worker's worktree folder or anywhere beneath it; OTHER otherwise,
    including `None` and paths that cannot be resolved. Never raises.
    """
    if cwd is None:
        return OTHER
    here = _resolved(cwd)
    project = _resolved(project_path)
    if here is None or project is None:
        return OTHER
    if here == project:
        return MAIN
    by_path = _worker_paths(project_name, project)
    for folder in (here, *here.parents):
        if folder in by_path:
            return by_path[folder]
    return OTHER


def _worktree_entries(listing: str) -> list[tuple[str, str | None, bool]]:
    """(path, short branch or None, prunable) per `git worktree list --porcelain` entry."""
    entries = []
    path = branch = None
    prunable = False
    for line in [*listing.splitlines(), ""]:
        if not line:
            if path is not None:
                entries.append((path, branch, prunable))
            path = branch = None
            prunable = False
        elif line == "prunable" or line.startswith("prunable "):
            prunable = True
        elif line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("branch "):
            branch = line[len("branch "):].removeprefix("refs/heads/")
    return entries


def kept_worktrees(project_name: str, project_path: Path) -> list[Kept]:
    """The worker worktrees the project keeps, sorted by worker.

    Read-only: runs `git worktree list --porcelain` in the project, then
    `discovery.git_info` in each worker worktree for its dirty count. Only
    entries whose path is exactly a worker's worktree path count; the main
    worktree and any other worktree are left out, and so is an entry whose
    folder is gone (git marks it `prunable`, or the folder does not exist yet
    git has not noticed; K18). `[]` when not a repo or the project name has
    no slug.
    """
    listing = discovery.run_git(Path(project_path), ["worktree", "list", "--porcelain"])
    if listing is None:
        return []
    by_path = _worker_paths(project_name, project_path)
    kept = []
    for path, branch, prunable in _worktree_entries(listing):
        worker = by_path.get(_resolved(path))
        if worker is None or prunable or not Path(path).is_dir():
            continue
        _, dirty = discovery.git_info(Path(path))
        kept.append(Kept(worker=worker, path=Path(path), branch=branch, dirty=dirty))
    return sorted(kept, key=lambda k: k.worker)


def next_free(running_roles: set[str]) -> str | None:
    """The first worker name not in `running_roles`, or None when all are taken."""
    return next((name for name in WORKER_NAMES if name not in running_roles), None)
