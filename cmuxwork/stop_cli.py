"""`cmux-work stop [<project>] [--force] [--worker <name>]` and `cmux-work forget <project>`.

The command layer over `stop.stop_project` and `stop.stop_worker`: it picks
the project (named, the current workspace's, or chosen from a numbered
list), turns the stop outcome into a message and an exit code, and closes
the temporary launcher workspace only after a successful project stop or a
cancelled choice, so that any other message stays readable. After a project
is parked it lists the worker worktrees the project keeps.
"""
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from cmuxwork import cmux, config, projects, stop, workers
from cmuxwork.config import (
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_OK,
    EXIT_USAGE,
    HANDOFF_TIMEOUT_SECONDS,
    IDLE_WAIT_TIMEOUT_SECONDS,
)
from cmuxwork.sessions import Proc

PROMPT = "Stop which project? "
_REPLACEMENT = "?"
# What reading cmux, the process table or the state file can raise. CmuxError
# is also turned into one line by cli.main, but its text comes from cmux and
# is cleaned here before printing.
_ERRORS = (cmux.CmuxError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError)
# An invalid handoff command in the config file: a stop refuses before any cmux call.
_STOP_ERRORS = (*_ERRORS, config.ConfigError)


def _clean(text: str) -> str:
    """`text` with every non-printable character replaced by `?`.

    Project names, process command lines and error text come from outside the
    program; printed raw, an escape or newline in them could drive the terminal.
    """
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in text)


def _error(message: str) -> None:
    print(message, file=sys.stderr)


def _home_short(path: Path) -> str:
    """`path` with the home folder written as `~`."""
    try:
        relative = Path(path).relative_to(Path.home())
    except (ValueError, RuntimeError):
        return str(path)
    return "~" if relative == Path(".") else f"~/{relative}"


def _print_kept(name: str) -> None:
    """One `kept <worker>: …` line per worker worktree the project keeps.

    Prints nothing when the worktrees cannot be listed. Without a
    `.claude/worktrees` folder no worker worktree can exist, so git is not run.
    """
    try:
        project = projects.load_state().get(name)
        if project is None or not (Path(project.path) / workers.WORKTREES_DIR).is_dir():
            return
        kept = workers.kept_worktrees(project.name, project.path)
    except (OSError, subprocess.SubprocessError, ValueError):
        return
    for entry in kept:
        branch = _clean(entry.branch) if entry.branch else "detached"
        print(
            f"kept {_clean(entry.worker)}: {_clean(_home_short(entry.path))}"
            f" (branch {branch}, {entry.dirty} uncommitted)"
        )


def _duration(seconds: int) -> str:
    """`Nd Nh` from one day up, else `Nh Nm` (as stop.py prints it)."""
    if seconds >= 86400:
        return f"{seconds // 86400}d {seconds % 86400 // 3600}h"
    return f"{seconds // 3600}h {seconds % 3600 // 60}m"


def open_projects() -> list[str]:
    """State projects that have an open workspace, in sidebar order."""
    known = projects.load_state()
    names: list[str] = []
    for workspace in cmux.tree():
        if workspace.title in known and workspace.title not in names:
            names.append(workspace.title)
    return names


def current_project() -> str | None:
    """The project whose workspace this command runs in, or None."""
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID")
    if not workspace_id:
        return None
    workspace = next((w for w in cmux.tree() if w.id == workspace_id), None)
    if workspace is None or workspace.title not in projects.load_state():
        return None
    return workspace.title


def choose_project(
    names: list[str],
    *,
    read: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> str | None:
    """Ask for one of `names` by number; None when cancelled (empty, `q` or end of input)."""
    for number, name in enumerate(names, start=1):
        out(f"{number}) {_clean(name)}")
    while True:
        try:
            answer = read(PROMPT).strip()
        except EOFError:
            return None
        if answer in ("", "q"):
            return None
        if answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]
        out(f"Enter a number from 1 to {len(names)}, or q to cancel")


_RERUN_PROJECT = "Handoff is written. Stop that work, or rerun with --force."
_AFTER_EXIT_PROJECT = (
    "The workspace is still open and the project is not parked; stop that work and close"
    " the workspace by hand.")
# A single-worker stop speaks about the worker's pane, never the workspace
# (K23): closing the workspace would end the main session and other workers.
_AFTER_EXIT_WORKER = (
    "Its pane is still open; stop that work and close that pane by hand"
    " (the workspace and its other sessions stay open).")


def _rerun_worker(shown: str, worker: str) -> str:
    # Quoted so the line is a command the user can copy, even for a name with a space.
    return (f"Handoff is written. Stop that work, or rerun cmux-work stop {shlex.quote(shown)}"
            f" --worker {worker} --force.")


def _running_lines(name: str, running: tuple[Proc, ...], last: str = _RERUN_PROJECT) -> list[str]:
    return [
        f"{name} still has work running:",
        *(f"{p.pid}  {_duration(p.elapsed_seconds)}  {_clean(p.command)}" for p in running),
        last,
    ]


def _after_exit_lines(
    name: str, running: tuple[Proc, ...], last: str = _AFTER_EXIT_PROJECT
) -> list[str]:
    # Claude has exited, so a rerun would find no session: no --force advice.
    return [
        f"{name}: Claude has exited, but work is still running:",
        *(f"{p.pid}  {_duration(p.elapsed_seconds)}  {_clean(p.command)}" for p in running),
        last,
    ]


def _report(name: str, outcome: stop.StopOutcome, worker: str | None = None) -> int:
    """Print the outcome's message and return its exit code.

    With `worker`, the messages name `<project> (worker <worker>)` where they
    name the project (the workspace title stays the project's name), and
    speak about the worker's pane instead of the workspace (K23).
    """
    shown = _clean(name)
    who = shown if worker is None else f"{shown} (worker {_clean(worker)})"
    still_open = "the workspace is still open" if worker is None else "its pane is still open"
    result = outcome.result
    if result == "parked":
        _print_kept(name)
        cmux.close_ephemeral_launcher()
        return EXIT_OK
    messages = {
        "not_open": (EXIT_FAIL, f"{who} is not open"),
        "not_a_project": (
            EXIT_FAIL, f"{who} is not a cmux-work project; open it with cmux-work first"),
        "no_session": (
            EXIT_BLOCKED,
            f"No Claude session in {who} to hand off; close the workspace by hand"),
        "unmatched_session": (
            EXIT_BLOCKED,
            f"{who} has a Claude session that cannot be matched to a tab; nothing was sent"
            if worker is None else
            f"{who}: more than one Claude session is working in its worktree; nothing was sent"),
        "busy_timeout": (
            EXIT_BLOCKED,
            f"{who} did not become idle within {IDLE_WAIT_TIMEOUT_SECONDS // 60} minutes;"
            " nothing was sent"),
        "handoff_timeout": (
            EXIT_BLOCKED,
            f"{who}: HANDOFF.md was not rewritten within {HANDOFF_TIMEOUT_SECONDS // 60}"
            f" minutes; {still_open}"),
        "session_changed": (
            EXIT_BLOCKED,
            f"{who}: a Claude session became active again after its handoff, or a new one"
            f" appeared; {still_open}"),
        "exit_failed": (
            EXIT_FAIL, f"Claude did not exit in {who}; {still_open}"),
        "ambiguous_title": (
            EXIT_BLOCKED,
            f"{who}: more than one workspace is titled {shown}; nothing was sent"),
    }
    if result in ("running_work", "running_after_exit"):
        if result == "running_work":
            last = _RERUN_PROJECT if worker is None else _rerun_worker(shown, _clean(worker))
            lines = _running_lines(who, outcome.running, last)
        else:
            last = _AFTER_EXIT_PROJECT if worker is None else _AFTER_EXIT_WORKER
            lines = _after_exit_lines(who, outcome.running, last)
        for line in lines:
            _error(line)
        return EXIT_BLOCKED
    code, message = messages.get(
        result, (EXIT_FAIL, f"{who}: stop ended with an unexpected result: {_clean(result)}"))
    _error(message)
    return code


def _report_worker(name: str, worker: str, outcome: stop.StopOutcome) -> int:
    """Print a worker stop's message and return its exit code; the launcher stays open."""
    shown = _clean(name)
    if outcome.result == "worker_stopped":
        line = f"Stopped {_clean(worker)} in {shown}; its worktree is kept"
        try:
            project = projects.load_state().get(name)
            if project is not None:
                path = workers.worktree_path(project.name, project.path, worker)
                line += f" at {_clean(_home_short(path))}"
        except (OSError, ValueError):
            pass
        print(line)
        return EXIT_OK
    if outcome.result == "no_such_worker":
        _error(f"{shown} has no worker {_clean(worker)} running; nothing was sent")
        return EXIT_FAIL
    return _report(name, outcome, worker)


def _stop(project: str | None, force: bool, worker: str | None) -> int:
    if worker is not None:
        if project is None:
            _error("Name a project: cmux-work stop <project> --worker <name>")
            return EXIT_USAGE
        return _report_worker(project, worker, stop.stop_worker(project, worker, force=force))
    name = project if project is not None else current_project()
    if name is None:
        if not sys.stdin.isatty():
            _error("Name a project: cmux-work stop <project>")
            return EXIT_USAGE
        names = open_projects()
        if not names:
            _error("No projects are open")
            return EXIT_FAIL
        name = choose_project(names)
        if name is None:
            cmux.close_ephemeral_launcher()
            return EXIT_OK
    return _report(name, stop.stop_project(name, force=force))


def cmd_stop(project: str | None, force: bool, worker: str | None = None) -> int:
    """Stop `project`, the current workspace's project, or one chosen from a list.

    With `worker`, stop only that worker of the named `project`; its worktree is kept.
    """
    try:
        return _stop(project, force, worker)
    except _STOP_ERRORS as exc:
        _error(f"cmux-work: {_clean(str(exc))}")
        return EXIT_FAIL


def _forget(project: str) -> int:
    shown = _clean(project)
    if project not in projects.load_state():
        _error(f"{shown} is not a known project")
        return EXIT_FAIL
    if cmux.find_workspace(project) is not None:
        _error(f"{shown} is open; stop it first")
        return EXIT_USAGE
    if not projects.forget_project(project):
        _error(f"{shown} is not a known project")
        return EXIT_FAIL
    print(f"Forgot {shown} (nothing on disk was changed)")
    return EXIT_OK


def cmd_forget(project: str) -> int:
    """Remove a parked project from the state file; nothing on disk is touched."""
    try:
        return _forget(project)
    except _ERRORS as exc:
        _error(f"cmux-work: {_clean(str(exc))}")
        return EXIT_FAIL
