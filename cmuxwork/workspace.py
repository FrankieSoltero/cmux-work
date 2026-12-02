"""Create or focus a project's cmux workspace and the pinned Home workspace.

A command inside a layout surface never runs on the installed cmux
(`Docs/cmux-facts.md`, D1), so layouts carry no `command` keys: the command
is typed into the new workspace's first surface after it is created.
"""
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cmuxwork import cmux, config, discovery, projects, sessions, stop, workers
from cmuxwork.cmux import CmuxError, Workspace

PROJECT_LAYOUT: dict = {
    "direction": "horizontal",
    "split": 0.6,
    "children": [
        {"pane": {"surfaces": [{"type": "terminal"}]}},
        {"pane": {"surfaces": [{"type": "terminal"}]}},
    ],
}
HOME_LAYOUT: dict = {
    "direction": "horizontal",
    "split": 0.5,
    "children": [
        {"pane": {"surfaces": [{"type": "terminal"}]}},
        {"pane": {"surfaces": [{"type": "terminal"}]}},
    ],
}

_RESUME_ID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_CLAUDE_COMMAND = "claude"
# Spec Revision 4: every session cmux-work starts opens in auto mode.
_AUTO_MODE = "--permission-mode auto"
_HOME_COMMAND = "work-status --watch"
_MASTER_START_PROMPT = "Start up."
# Decision C17: the master's rules are its folder's project settings, not a
# `--settings` flag, which would replace the one cmux's `claude` wrapper adds.
_MASTER_PROJECT_SETTINGS = ".claude/settings.json"
# A new pane's shell starts only once its workspace is shown
# (`Docs/master-agent-facts.md`, P7): wait for its tty before typing.
_SURFACE_READY_TRIES = 20
_SURFACE_READY_INTERVAL = 0.5
_sleep = time.sleep  # test seam: tests replace it so they do no real waiting
_MASTER_NOT_STARTED = "the master was not started — close that pane and run cmux-work home again"
_FIRST_START_HINT = (
    'First start: in the master pane choose "Yes, I trust this folder" (Down, then Enter)'
)
# The two-row grid of worker panes: the pane each worker's split starts from
# and the direction (`_worker_pane`).
_MAIN_PANE = "main session"
_SHELL_PANE = "shell"
_GRID = {"w1": (_MAIN_PANE, "down"), "w2": (_SHELL_PANE, "down"), "w3": (_SHELL_PANE, "right")}


def _printable(text: object) -> str:
    """`text` as a string with every non-printable character replaced by `?`."""
    return "".join(char if char.isprintable() else "?" for char in str(text))


def _checked_path(path: Path, what: str, *, must_exist: bool = True) -> str:
    """`path` as text, refused (ValueError naming `what`) when unsafe to type or missing.

    Unsafe means a backslash or a non-printable character, which `cmux.send_text`
    would refuse or the terminal would turn into keys.
    """
    text = str(path)
    if "\\" in text or not text.isprintable():
        raise ValueError(f"unsafe path for the {what}: {_printable(text)}")
    if must_exist and not path.is_file():
        raise ValueError(f"{what} is missing: {text}")
    return text


def _instruction_file() -> str:
    """The project-session instruction file's path, checked safe to type and present.

    Fails closed (spec decision C3): a session started without the instruction
    would have no limit on what it does at the master's word.
    """
    return _checked_path(
        config.prompts_dir() / config.PROJECT_INSTRUCTION_FILE, "project-session instruction file"
    )


def project_command(resume: str | None) -> str:
    """The command that starts a project's Claude session with the report-in instruction.

    `claude --permission-mode auto [--resume <id>] --append-system-prompt-file
    <instruction file>`. Raises ValueError for a malformed id, an unsafe path or
    a missing file.
    """
    start = f"{_CLAUDE_COMMAND} {_AUTO_MODE}"
    if resume is not None:
        if not _RESUME_ID.fullmatch(resume):
            raise ValueError(f"invalid session id for --resume: {resume!r}")
        start = f"{start} --resume {resume}"
    return f"{start} --append-system-prompt-file {shlex.quote(_instruction_file())}"


def master_command() -> str:
    """The command that starts the Home master agent in its own folder.

    `cd <master folder> && claude --permission-mode auto
    --append-system-prompt-file <instruction> 'Start up.'`, with no `--model`
    flag (same model as the user's other sessions) and no `--settings` flag
    (decision C17: the rules go into the master folder instead, see
    `_write_master_settings`). Raises ValueError for an unsafe or relative
    master folder, an unsafe path or a missing instruction or settings file;
    makes no cmux call.
    """
    folder = _checked_path(config.master_dir(), "master folder", must_exist=False)
    if not Path(folder).is_absolute():
        # The folder is created from this process's folder but the typed `cd`
        # runs in the pane's, so a relative path would name two places.
        raise ValueError(f"the master folder must be an absolute path: {folder}")
    prompts = config.prompts_dir()
    instruction = _checked_path(prompts / config.MASTER_INSTRUCTION_FILE, "master instruction file")
    # Not named in the command, but copied into the master folder before a pane is made.
    _checked_path(prompts / config.MASTER_SETTINGS_FILE, "master settings file")
    return (
        f"cd {shlex.quote(folder)} && {_CLAUDE_COMMAND} {_AUTO_MODE} "
        f"--append-system-prompt-file {shlex.quote(instruction)} "
        f"{shlex.quote(_MASTER_START_PROMPT)}"
    )


def _make_master_folder() -> None:
    """Create the master's folder (mode 0700, parents as needed) if it is missing."""
    folder = config.master_dir()
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(
            f"cannot create the master folder {_printable(folder)}: {exc.strerror or exc}"
        ) from None


def _read_master_settings() -> bytes:
    """The packaged master settings file's bytes; a one-line ValueError if unreadable.

    Read before the master folder is made, so a failure here leaves no folder
    behind to hide the first-start hint (decision C14).
    """
    source = config.prompts_dir() / config.MASTER_SETTINGS_FILE
    try:
        return source.read_bytes()
    except OSError as exc:
        raise ValueError(_printable(
            f"cannot read the master settings file {source}: {exc.strerror or exc}"
        )) from None


def _write_master_settings(content: bytes) -> None:
    """Write the master's rules as the master folder's project settings (decision C17).

    `<master folder>/.claude/settings.json` becomes exactly `content`, replacing
    any older copy; `.claude` is created with mode 0700 and the file has mode
    0600. Claude Code reads it because the master runs in that folder. The
    write is atomic: a private temporary file in `.claude` is written, flushed
    to disk and renamed over the target, so the target is always either the
    old copy or the new one, and a symlink there is replaced, not followed.
    Any failure removes the temporary file and is a one-line ValueError.
    """
    target = config.master_dir() / _MASTER_PROJECT_SETTINGS
    temporary = None
    try:
        target.parent.mkdir(mode=0o700, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=target.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    except OSError as exc:
        raise ValueError(_printable(
            f"cannot write the master's settings to {target}: {exc.strerror or exc}"
        )) from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass  # the write already failed and says so; nothing more to report


def refuse_reserved(name: str) -> None:
    """Raise ValueError when `name` would collide with the Home master agent or the board.

    A project named exactly `Home` (case-sensitive) would get a workspace that
    `cmux-work home` takes for the board's.
    """
    if name.lower().replace("_", "-").startswith(config.MASTER_NAME_PREFIX):
        raise ValueError(f"'{name}' is reserved for the Home master agent")
    if name == config.HOME_WORKSPACE:
        raise ValueError(f"'{name}' is reserved for the board's workspace")


def _start_command(created: Workspace, command: str) -> None:
    """Type `command` and Enter into the workspace's first (left) surface."""
    if not created.surfaces:
        raise CmuxError(f"cmux workspace {created.title!r} has no terminal to start {command!r} in")
    _type_command(created.surfaces[0].ref, command)


def _type_command(surface_ref: str, command: str) -> None:
    """Type `command` and Enter into one surface."""
    cmux.send_text(surface_ref, command)
    cmux.send_key(surface_ref, "enter")


def _terminals(found: Workspace) -> list[cmux.Surface]:
    return [surface for surface in found.surfaces if surface.type == "terminal"]


def _wait_for_tty(workspace_ref: str, surface_ref: str, *, pane: str = "the master pane",
                  not_started: str = _MASTER_NOT_STARTED) -> str:
    """Poll the tree until `surface_ref` in `workspace_ref` has a tty and return that tty.

    A surface listed only in another workspace (or no longer listed) is not ready.
    CmuxError if it never is: the error names `pane` and ends with `not_started`
    (the recovery to take).
    """
    for attempt in range(_SURFACE_READY_TRIES):
        if attempt:
            _sleep(_SURFACE_READY_INTERVAL)
        for found in cmux.tree():
            if found.ref != workspace_ref:
                continue
            for surface in found.surfaces:
                if surface.ref == surface_ref and surface.tty:
                    return surface.tty
    waited = (_SURFACE_READY_TRIES - 1) * _SURFACE_READY_INTERVAL
    raise CmuxError(f"{pane} {surface_ref} had no terminal after {waited:g}s; {not_started}")


def _apply_actions(created: Workspace, actions: list[tuple[str, dict]]) -> None:
    """Run each workspace action; failures leave the workspace as is and warn once."""
    failures = []
    for action, options in actions:
        try:
            cmux.workspace_action(created.ref, action, **options)
        except CmuxError as exc:
            failures.append(f"{action} failed ({exc})")
    if failures:
        warning = f"{created.title}: {'; '.join(failures)}"
        print(f"cmux-work: warning: {_printable(warning)}", file=sys.stderr)


def open_project(name: str, *, resume: str | None = None) -> tuple[Workspace, bool]:
    """Focus the project's workspace if it is open, else create it and start Claude.

    Returns the workspace and True when it was created, False when focused.
    The name, `resume` and the instruction file are validated first, before any
    cmux call; `resume` is ignored when the workspace is already open.
    """
    refuse_reserved(name)
    command = project_command(resume)
    path = projects.resolve_project(name)
    existing = cmux.find_workspace(name)
    if existing is not None:
        cmux.select_workspace(existing.ref)
        return existing, False
    project = projects.ensure_project(name, path)
    created = cmux.new_workspace(name, path, PROJECT_LAYOUT)
    _start_command(created, command)
    _apply_actions(created, [("pin", {}), ("set-color", {"color": project.color})])
    projects.update_project(name, parked_at=None, stop_failed_at=None)
    return created, True


def open_home() -> tuple[Workspace, bool, bool]:
    """Open Home with the board (left) and the master agent (right).

    No Home: create it with both panes, pinned and coloured at the top. A Home
    with one terminal (the board): add the master pane by a split. A Home with
    two or more terminals: focus it only. Returns the workspace, whether it was
    created and whether the master pane was added.

    Focusing needs no master files (decision C13). Before a pane is made, the
    master command is built, its folder created and its settings written, so
    a broken install fails first. A failure after the master pane exists
    names the recovery: close that pane and run `cmux-work home` again.
    """
    existing = cmux.find_workspace(config.HOME_WORKSPACE)
    if existing is not None:
        terminals = _terminals(existing)
        if not terminals:
            raise CmuxError(f"cmux workspace {existing.title!r} has no terminal pane")
        if len(terminals) >= 2:
            cmux.select_workspace(existing.ref)
            return existing, False, False
        master = master_command()
        settings = _read_master_settings()
        _make_master_folder()
        _write_master_settings(settings)
        split = cmux.new_split(existing.ref, terminals[0].ref)
        try:
            cmux.select_workspace(existing.ref)
        except CmuxError as exc:
            raise CmuxError(
                f"cannot show Home after adding the master pane {split.ref} ({exc}); "
                f"{_MASTER_NOT_STARTED}"
            ) from None
        _wait_for_tty(existing.ref, split.ref)
        _type_command(split.ref, master)
        return existing, False, True
    master = master_command()
    settings = _read_master_settings()
    _make_master_folder()
    _write_master_settings(settings)
    created = cmux.new_workspace(config.HOME_WORKSPACE, config.code_root(), HOME_LAYOUT)
    terminals = _terminals(created)
    if len(terminals) < 2:
        raise CmuxError(
            f"cmux workspace {created.title!r} has {len(terminals)} terminal panes, expected 2"
        )
    actions = [("pin", {}), ("set-color", {"color": projects.HOME_COLOR}), ("move-top", {})]
    _type_command(terminals[0].ref, _HOME_COMMAND)
    try:
        _wait_for_tty(created.ref, terminals[1].ref)
    except CmuxError:
        # Later runs only focus a two-pane Home, so finish setting it up now.
        _apply_actions(created, actions)
        raise
    _type_command(terminals[1].ref, master)
    _apply_actions(created, actions)
    return created, True, True


def _report(opened: tuple[Workspace, bool], notes: tuple[str, ...] = ()) -> int:
    workspace, created = opened
    print(f"{'Opened' if created else 'Focused'} {_printable(workspace.title)}")
    for note in notes:
        print(note)
    cmux.close_ephemeral_launcher()
    return config.EXIT_OK


def _kept_note(name: str) -> tuple[str, ...]:
    """The line naming the project's kept worker worktrees, or none.

    Called only after `open_project` succeeded for `name`, so resolving it
    again returns the path that open used. A project that cannot be resolved
    again or listed prints no line: the open has already succeeded.
    """
    try:
        kept = workers.kept_worktrees(name, projects.resolve_project(name))
    except (OSError, subprocess.SubprocessError, ValueError):
        return ()
    if not kept:
        return ()
    noun = "worktree" if len(kept) == 1 else "worktrees"
    names = ", ".join(k.worker for k in kept)
    return (_printable(
        f"{len(kept)} worker {noun} kept: {names} (bring one back with cmux-work add {name})"
    ),)


def cmd_open(project: str, resume: str | None) -> int:
    """`cmux-work <project> [--resume <id>]`; names kept worker worktrees, starts none."""
    try:
        opened = open_project(project, resume=resume)
    except (ValueError, CmuxError) as exc:
        print(f"cmux-work: {_printable(exc)}", file=sys.stderr)
        return config.EXIT_FAIL
    # Only a newly opened workspace: in an open one the kept worktrees may be
    # its running workers, and "bring one back" would start another worker.
    return _report(opened, _kept_note(project) if opened[1] else ())


def cmd_home() -> int:
    """`cmux-work home`."""
    try:
        # Decision C14: a master folder new to this run means Claude Code will
        # ask, once, whether to trust it.
        first_start = not config.master_dir().exists()
        home, created, master_added = open_home()
    except (ValueError, CmuxError) as exc:
        print(f"cmux-work: {_printable(exc)}", file=sys.stderr)
        return config.EXIT_FAIL
    notes = []
    if master_added and not created:
        notes.append("Added the master pane")
    if master_added and first_start:
        notes.append(_FIRST_START_HINT)
    return _report((home, created), tuple(notes))


# --- cmux-work add: one more worker session in its own worktree (K16-K22) ---

_GIT_TIMEOUT_SECONDS = 60
# K22: `worktree add` checks out the whole project and runs its checkout hooks.
# Below the master's 600000 ms Bash tool timeout, so this message comes first.
_WORKTREE_ADD_TIMEOUT_SECONDS = 540
# K22: variables that would point git at another repository than `-C` names.
_GIT_REPO_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
# K20: polls for the worker's `claude` process after Enter, `_SURFACE_READY_INTERVAL` apart.
_WORKER_START_TRIES = 30
# K17: git answers this probe path to say whether worker worktrees are ignored.
_IGNORE_PROBE = workers.WORKTREES_DIR + "/x"
_IGNORE_LINE = workers.WORKTREES_DIR + "/"


class _GitTimeout(ValueError):
    """A git command of `add` ran past its timeout."""


def worker_command(project_path: Path, project_name: str, worker: str) -> str:
    """The command that starts `worker` of a project in its worktree (decision K16).

    `cd <worktree> && claude --permission-mode auto --append-system-prompt-file
    <instruction file>`, with no `--worktree`. Raises ValueError for an unsafe
    or relative worktree path, an unsafe instruction path or a missing
    instruction file; makes no cmux call.
    """
    folder = _checked_path(
        workers.worktree_path(project_name, project_path, worker), "worker worktree",
        must_exist=False,
    )
    if not Path(folder).is_absolute():
        raise ValueError(f"the worker worktree must be an absolute path: {folder}")
    return (
        f"cd {shlex.quote(folder)} && {_CLAUDE_COMMAND} {_AUTO_MODE} "
        f"--append-system-prompt-file {shlex.quote(_instruction_file())}"
    )


def _git_what(args: list[str]) -> str:
    """The git command named in `args`, for messages: `worktree add`, `show-ref`, ..."""
    return " ".join(arg for arg in args[:2] if not arg.startswith("-"))


def _git(
    path: Path, args: list[str], *, timeout: float = _GIT_TIMEOUT_SECONDS
) -> tuple[int, str, str]:
    """Run `git -C <path> <args>`; (exit code, stdout, stderr). The seam for add's git commands.

    Unlike `discovery.run_git` it keeps the exit code, which K17 needs to tell
    "no" (exit 1) from a failure. The child's environment lacks GIT_DIR,
    GIT_WORK_TREE and GIT_INDEX_FILE (K22). A timeout is a `_GitTimeout`, a git
    that cannot be started a ValueError; both one line.
    """
    env = {key: value for key, value in os.environ.items() if key not in _GIT_REPO_VARIABLES}
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args],
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise _GitTimeout(_printable(
            f"git {_git_what(args)} timed out after {timeout:g}s in {path}"
        )) from None
    except OSError as exc:
        raise ValueError(f"cannot run git: {exc.strerror or exc}") from None
    return result.returncode, result.stdout, result.stderr


def _git_failure(path: Path, args: list[str], code: int, stderr: str) -> ValueError:
    """A one-line error for a failed git command: git's `fatal:` line, else its first line.

    `git worktree add` prints `Preparing worktree ...` before its `fatal:` line
    (`Docs/worker-facts.md`, C8), so the `fatal:`/`error:` line is preferred.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    detail = next(
        (line for line in lines if line.startswith(("fatal:", "error:"))),
        lines[0] if lines else f"exit code {code}",
    )
    return ValueError(_printable(f"git {_git_what(args)} failed in {path}: {detail}"))


def _git_checked(path: Path, args: list[str], ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
    """Run git; (exit code, stdout) when the code is in `ok`, else a one-line ValueError."""
    code, out, err = _git(path, args, timeout=_GIT_TIMEOUT_SECONDS)
    if code not in ok:
        raise _git_failure(path, args, code, err)
    return code, out


def _check_repository(name: str, path: Path) -> None:
    """Refuse unless `path` is the top folder of a git repository (K21)."""
    code, out, _ = _git(path, ["rev-parse", "--is-inside-work-tree"], timeout=_GIT_TIMEOUT_SECONDS)
    if code != 0 or out.strip() != "true":
        raise ValueError(f"{name} is not a git repository; workers need one")
    code, out, _ = _git(path, ["rev-parse", "--show-toplevel"], timeout=_GIT_TIMEOUT_SECONDS)
    if code != 0 or not out.strip() or not _same_path(out.strip(), path):
        raise ValueError(f"{name} is not the top folder of its git repository; workers need that")


def _taken_workers(
    name: str, path: Path, live: list[sessions.Session], tracked: set[int],
    workspaces: list[Workspace],
) -> set[str]:
    """Roles of all live tracked sessions plus those of untracked Claude processes (K20).

    A tracked session counts in whichever workspace it runs. A pid-less record
    counts only while a `claude` runs on its terminal surface's tty, the check
    `stop._worker_tab` makes (cmux keeps listing it after Claude left). A
    worker that has just started is not yet in cmux's store, but its `claude`
    process already runs in its worktree, so it still holds its name.
    """
    try:
        table = sessions.process_table()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(_printable(f"cannot read the process table: {exc}")) from None
    terminals = {
        (found.id, surface.id): surface
        for found in workspaces
        for surface in found.surfaces
        if surface.type == "terminal"
    }
    taken = set()
    for session in live:
        if session.pid is None:
            surface = terminals.get((session.workspace_id, session.surface_id))
            if surface is None or not stop._claude_on_tty(surface, table):
                continue
        taken.add(workers.role_of(name, path, session.cwd))
    for untracked in sessions.untracked_claude(tracked, table):
        taken.add(workers.role_of(name, path, untracked.cwd))
    return taken


def _ignore_worktrees(path: Path) -> None:
    """Make sure the project's git ignores `.claude/worktrees/` (decision K17).

    Already ignored: nothing is written. Not ignored: the line is appended to
    the file `git rev-parse --git-path info/exclude` names (resolved against
    the project when relative), creating its `info` folder and the file when
    missing and starting on a new line. The file is only ever appended to.
    """
    code, _ = _git_checked(path, ["check-ignore", "-q", _IGNORE_PROBE], ok=(0, 1))
    if code == 0:
        return
    args = ["rev-parse", "--git-path", "info/exclude"]
    _, out = _git_checked(path, args)
    if not out.strip():
        raise _git_failure(path, args, 0, "")
    exclude = Path(out.strip())
    if not exclude.is_absolute():
        exclude = path / exclude
    try:
        exclude.parent.mkdir(exist_ok=True)
        existing = exclude.read_bytes() if exclude.exists() else b""
        with exclude.open("a", encoding="utf-8") as handle:
            if existing and not existing.endswith(b"\n"):
                handle.write("\n")
            handle.write(_IGNORE_LINE + "\n")
    except OSError as exc:
        raise ValueError(_printable(
            f"cannot add {_IGNORE_LINE} to {exclude}: {exc.strerror or exc}"
        )) from None


def _same_path(listed: str, path: Path) -> bool:
    return os.path.realpath(listed) == os.path.realpath(path)


def _check_inside(path: Path, worktree: Path) -> None:
    """Refuse a worktree path a symbolic link could send outside the project (K19)."""
    for link in (path / ".claude", path / workers.WORKTREES_DIR, worktree):
        if link.is_symlink():
            raise ValueError(f"{link} is a symbolic link; workers need a real folder there")
    parent = Path(os.path.realpath(worktree.parent))
    if not parent.is_relative_to(Path(os.path.realpath(path))):
        raise ValueError(f"{worktree} is not inside {path}; workers need their worktree there")


def _listed_entry(listing: str, worktree: Path) -> list[str] | None:
    """The lines of the `git worktree list --porcelain` entry for `worktree`, or None."""
    for block in listing.split("\n\n"):
        lines = [line for line in block.splitlines() if line]
        if lines and lines[0].startswith("worktree ") and _same_path(
            lines[0][len("worktree "):], worktree
        ):
            return lines
    return None


def _prepare_worktree(name: str, path: Path, worktree: Path, branch: str) -> None:
    """Reuse the worker's worktree, or create it (decisions K16-K19, K22).

    First the path must really lie inside the project (K19). Then, from one
    `git worktree list --porcelain`: a listed, usable worktree (a folder with
    its `.git`, not marked `locked` or `prunable`) is reused and no other git command
    runs; any other listed state, or something at the path that git does not
    list, is a one-line ValueError and nothing is touched. Otherwise the
    worktree folder is ignored and then created on a new branch, or on the
    branch when it already exists. Nothing is ever removed.
    """
    _check_inside(path, worktree)
    _, listing = _git_checked(path, ["worktree", "list", "--porcelain"])
    entry = _listed_entry(listing, worktree)
    if entry is not None:
        look = f"look at it before running cmux-work add {name} again"
        if any(line.startswith("locked") for line in entry):
            # git locks a worktree while `worktree add` is still creating it.
            raise ValueError(
                f"{worktree} is locked (git may still be creating it, or it was locked by "
                f"hand); {look}"
            )
        if not os.path.lexists(worktree):
            raise ValueError(
                f"{worktree} is registered as a worktree but its folder is missing; "
                f'run "git worktree prune" in {path} and try again'
            )
        if not worktree.is_dir():
            raise ValueError(
                f"{worktree} is registered as a worktree but is a file, not a folder; {look}"
            )
        if any(line.startswith("prunable") for line in entry) or not os.path.lexists(
            worktree / ".git"
        ):
            raise ValueError(
                f"{worktree} is registered as a worktree but its folder is not a usable "
                f"worktree; {look}"
            )
        return
    if os.path.lexists(worktree):
        raise ValueError(f"{worktree} exists but is not a git worktree of {name}")
    _ignore_worktrees(path)
    code, _ = _git_checked(
        path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], ok=(0, 1)
    )
    args = ["worktree", "add", str(worktree)] + ([branch] if code == 0 else ["-b", branch])
    try:
        code, _, err = _git(path, args, timeout=_WORKTREE_ADD_TIMEOUT_SECONDS)
    except _GitTimeout:
        raise ValueError(
            f"git worktree add timed out after {_WORKTREE_ADD_TIMEOUT_SECONDS}s; the worktree "
            f"at {worktree} may be partly created and registered: look at it before running "
            f"cmux-work add {name} again"
        ) from None
    if code != 0:
        raise _git_failure(path, args, code, err)


def _worker_not_started(name: str, worker: str, worktree: Path, pane: str | None) -> str:
    close = f"close the empty pane {pane}; " if pane else ""
    return (
        f"{worker} was not started — {close}its worktree {worktree} is kept and running "
        f"cmux-work add {name} again will reuse it"
    )


def _reselect(previous: Workspace) -> None:
    """Select `previous` again; a failure is a warning, never an error."""
    try:
        cmux.select_workspace(previous.ref)
    except CmuxError as exc:
        print(
            f"cmux-work: warning: {_printable(f'cannot select {previous.ref} again ({exc})')}",
            file=sys.stderr,
        )


def _runs_claude(proc: sessions.Proc) -> bool:
    tokens = proc.command.split(None, 1)
    return bool(tokens) and Path(tokens[0]).name == _CLAUDE_COMMAND


def _wait_for_claude(tty: str) -> bool:
    """Poll the process table until a `claude` process runs on `tty` (K20); False if none does.

    A process table that cannot be read counts as "not yet".
    """
    for attempt in range(_WORKER_START_TRIES):
        if attempt:
            _sleep(_SURFACE_READY_INTERVAL)
        try:
            table = sessions.process_table()
        except (OSError, subprocess.SubprocessError):
            continue
        if any(proc.tty == tty and _runs_claude(proc) for proc in table):
            return True
    return False


def _shell_pane(
    terminals: dict[str, cmux.Surface], live: list[sessions.Session],
) -> cmux.Surface | None:
    """The first terminal, in cmux's order, with no Claude session running in it; None if none.

    A terminal holds a session when a live tracked session is on it or a
    `claude` process runs on its tty. The process table is read only when a
    terminal with no tracked session has a tty to check; if it cannot be read,
    only tracked sessions count.
    """
    held = {session.surface_id for session in live}
    free = [surface for surface in terminals.values() if surface.id not in held]
    if any(surface.tty for surface in free):
        try:
            table = sessions.process_table()
        except (OSError, subprocess.SubprocessError):
            table = []
        free = [surface for surface in free if not stop._claude_on_tty(surface, table)]
    return free[0] if free else None


def _worker_pane(
    name: str, path: Path, worker: str, terminals: dict[str, cmux.Surface],
    live: list[sessions.Session], on_terminals: list[sessions.Session],
) -> tuple[cmux.Surface, str]:
    """The pane to split for `worker` and the direction, so workers form a two-row grid.

    `w1` goes below the main session's pane (the first, if there are two),
    `w2` below the shell pane and `w3` beside it. When that pane is not
    there, the new pane goes to the right of the session whose terminal comes
    last. `on_terminals` is not empty.
    """
    order = {surface_id: index for index, surface_id in enumerate(terminals)}
    target, direction = _GRID.get(worker, (None, "right"))
    pane = None
    if target == _MAIN_PANE:
        mains = [s for s in on_terminals if workers.role_of(name, path, s.cwd) == workers.MAIN]
        if mains:
            pane = terminals[min(mains, key=lambda s: order[s.surface_id]).surface_id]
    elif target == _SHELL_PANE:
        pane = _shell_pane(terminals, live)
    if pane is not None:
        return pane, direction
    last = max(on_terminals, key=lambda s: order[s.surface_id])
    return terminals[last.surface_id], "right"


def _start_worker(
    name: str, found: Workspace, beside: cmux.Surface, direction: str,
    previous: Workspace | None, worker: str, worktree: Path, command: str,
) -> bool:
    """Split `beside` in `direction`, show the workspace, wait for the tty, type `command`, Enter.

    Then waits for the worker's `claude` process on the new tty and returns
    whether it was seen (K20). The previously selected workspace is selected
    again afterwards, also when a step fails. A failure leaves the worktree in
    place and says how to recover.
    """
    try:
        split = cmux.new_split(found.ref, beside.ref, direction)
    except CmuxError as exc:
        raise CmuxError(
            f"cannot add a pane for {worker} in {name} ({exc}); {worker} was not started — "
            f"a pane may have been added: close it if it is empty; its worktree {worktree} is "
            f"kept and running cmux-work add {name} again will reuse it"
        ) from None
    not_started = _worker_not_started(name, worker, worktree, split.ref)
    try:
        if not found.selected:
            try:
                cmux.select_workspace(found.ref)
            except CmuxError as exc:
                raise CmuxError(
                    f"cannot show {name} after adding the {worker} pane {split.ref} ({exc}); "
                    f"{not_started}"
                ) from None
        tty = _wait_for_tty(found.ref, split.ref, pane=f"the {worker} pane",
                            not_started=not_started)
        try:
            cmux.send_text(split.ref, command)
        except CmuxError as exc:
            raise CmuxError(
                f"cannot type the {worker} command into {split.ref} ({exc}); {not_started}"
            ) from None
        try:
            cmux.send_key(split.ref, "enter")
        except CmuxError as exc:
            # The pane is not empty: it holds the command, and Enter there starts the worker.
            raise CmuxError(
                f"cannot press Enter in {split.ref} ({exc}); {worker} was not started — its "
                f"pane {split.ref} holds the command: press Enter there to start it, or close "
                f"the pane; its worktree {worktree} is kept"
            ) from None
        return _wait_for_claude(tty)
    finally:
        if previous is not None:
            _reselect(previous)


def _add(name: str) -> tuple[str, str, bool]:
    """`add_worker`'s work; also returns whether the worker's process was seen."""
    refuse_reserved(name)
    path = projects.resolve_project(name)
    workspaces = cmux.tree()
    matches = [found for found in workspaces if found.title == name]
    if not matches:
        raise ValueError(f"{name} is not open; open it first with cmux-work {name}")
    if len(matches) > 1:
        raise ValueError(f"{name} is open in more than one workspace")
    found = matches[0]
    _check_repository(name, path)
    terminals = {surface.id: surface for surface in _terminals(found)}
    order = {surface_id: index for index, surface_id in enumerate(terminals)}
    live = sessions.load_sessions()
    in_workspace = [s for s in live if s.workspace_id == found.id]
    on_terminals = [s for s in in_workspace if s.surface_id in order]
    if not on_terminals:
        raise ValueError(f"{name} has no Claude session; open it first with cmux-work {name}")
    tracked = {s.pid for s in live if s.pid is not None}
    worker = workers.next_free(_taken_workers(name, path, live, tracked, workspaces))
    if worker is None:
        raise ValueError(f"{name} already has {workers.MAX_WORKERS} workers")
    command = worker_command(path, name, worker)
    worktree = workers.worktree_path(name, path, worker)
    branch = workers.branch_name(workers.worktree_name(name, worker))
    _prepare_worktree(name, path, worktree, branch)
    beside, direction = _worker_pane(name, path, worker, terminals, live, on_terminals)
    previous = None
    if not found.selected:
        previous = next((w for w in workspaces if w.selected and w.ref != found.ref), None)
    started = _start_worker(
        name, found, beside, direction, previous, worker, worktree, command
    )
    return worker, branch, started


def _warn_not_started(worker: str) -> None:
    print(f"cmux-work: {worker} has not started yet; look at its pane", file=sys.stderr)


def add_worker(name: str) -> tuple[str, str]:
    """Add one worker session to an open git project; returns (worker, branch).

    Every refusal is a one-line ValueError raised before anything is created:
    not a project; not open, or open in two workspaces (K9); not a git
    repository, or not its top folder (K21); no Claude session on a terminal
    of its workspace; three workers already hold names, counting Claude
    processes cmux does not track yet (K20); an unsafe path or missing
    instruction file. Then the worktree is checked to lie inside the project
    and reused or created (K16-K19, K22), still before any pane; then a pane
    is split for the two-row grid (`w1` below the main session, `w2` below
    the shell pane, `w3` beside it; right of the session whose terminal comes
    last when that pane is not there, see `_worker_pane`), the workspace is
    shown (K4), the worker command is typed into the new pane
    only, and `add` waits for the worker's `claude` process (K20; a warning on
    stderr if it is not seen) before the previously selected workspace is
    selected again.
    """
    worker, branch, started = _add(name)
    if not started:
        _warn_not_started(worker)
    return worker, branch


def cmd_add(project: str) -> int:
    """`cmux-work add <project>`."""
    try:
        worker, branch, started = _add(project)
    except (ValueError, CmuxError) as exc:
        print(f"cmux-work: {_printable(exc)}", file=sys.stderr)
        return config.EXIT_FAIL
    worktree = workers.worktree_name(project, worker)
    print(_printable(f"Added {worker} to {project} (worktree {worktree}, branch {branch})"))
    if not started:
        _warn_not_started(worker)
    cmux.close_ephemeral_launcher()
    return config.EXIT_OK
