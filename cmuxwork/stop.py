"""Stop a project: hand off, exit Claude, park and close its workspace.

This is the only code that types into a live Claude session, and it types
only the handoff command (`config.handoff_command()`) and `EXIT_COMMAND`. It
never sends a signal and never runs git: the only way it ends a process is by
closing the workspace (or, for `stop_worker`, one worker's pane), which is
why every guard below must pass (or be forced, for running work) first.
Nothing is deleted: a worker's worktree, its branch and its files stay.
"""
import dataclasses
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cmuxwork import cmux, config, discovery, projects, sessions, workers
from cmuxwork.cmux import Surface, Workspace
from cmuxwork.config import (
    EXIT_COMMAND,
    EXIT_WAIT_SECONDS,
    HANDOFF_TIMEOUT_SECONDS,
    IDLE_WAIT_TIMEOUT_SECONDS,
    POLL_INTERVAL_SECONDS,
)
from cmuxwork.sessions import Proc, Session


@dataclass(frozen=True)
class StopOutcome:
    """How a stop ended.

    `result` is one of: `parked`, `worker_stopped`, `not_a_project`,
    `not_open`, `ambiguous_title`, `no_session`, `no_such_worker`,
    `unmatched_session`, `busy_timeout`, `handoff_timeout`,
    `session_changed`, `running_work`, `exit_failed`, `running_after_exit`.
    """

    result: str
    running: tuple[Proc, ...] = ()


_SHELLS = {"zsh", "bash", "fish", "sh", "login"}
_INTERACTIVE_SHELLS = {"zsh", "bash", "fish", "sh"}


def _command_name(command: str) -> str:
    """Basename of the command's first token, without a login shell's leading `-`."""
    tokens = command.split(None, 1)
    if not tokens:
        return ""
    return Path(tokens[0].removeprefix("-")).name.removeprefix("-")


def _interactive_shell(on_tty: list[Proc]) -> Proc | None:
    """The tty's interactive shell, when the process table identifies exactly one.

    That shell is named zsh/bash/fish/sh and its parent is `login` or is not
    on the tty. It must have a known process group and tty foreground group,
    or it cannot tell a prompt from a running command.
    """
    by_pid = {proc.pid: proc for proc in on_tty}
    candidates = [
        proc
        for proc in on_tty
        if _command_name(proc.command) in _INTERACTIVE_SHELLS
        and (proc.ppid not in by_pid or _command_name(by_pid[proc.ppid].command) == "login")
    ]
    if len(candidates) != 1:
        return None
    shell = candidates[0]
    if shell.pgid is None or shell.tpgid is None:
        return None
    return shell


def _in_foreground(proc: Proc) -> bool:
    """Whether the process is in its tty's foreground group; an unknown group counts as yes."""
    return proc.pgid is None or proc.tpgid is None or proc.pgid == proc.tpgid


def _tty_foreground(on_tty: list[Proc], own_pids: set[int]) -> list[Proc]:
    """The work running in the foreground of one tty.

    A process outside the tty's foreground group (cmux's `&!` git watcher and
    prompt probes, any `&` job) is not counted. When the interactive shell
    holds the foreground, it is at its prompt and nothing is counted: `$(…)`
    subshells of its prompt hook run in its group. Otherwise every process
    of the foreground group is counted, shells included (`bash deploy.sh`).
    When the shell cannot be identified, the foreground group is counted
    without plain shell names, so the doubt falls on reporting work.
    """
    shell = _interactive_shell(on_tty)
    if shell is None:
        return [
            proc
            for proc in on_tty
            if _in_foreground(proc)
            and _command_name(proc.command) not in _SHELLS
            and proc.pid not in own_pids
        ]
    return [
        proc
        for proc in on_tty
        if proc.pid != shell.pid
        and proc.pid not in own_pids
        and _in_foreground(proc)
        and (proc.pgid is None or proc.tpgid is None or proc.tpgid != shell.pgid)
    ]


def _terminal_ttys(workspace: Workspace, exempt_surface_ids: set[str]) -> list[str]:
    return [
        surface.tty
        for surface in workspace.surfaces
        if surface.type == "terminal" and surface.tty and surface.id not in exempt_surface_ids
    ]


def foreground_commands(
    workspace: Workspace, claude_surface_ids: set[str], table: list[Proc], own_pids: set[int]
) -> list[Proc]:
    """Foreground work on the ttys of the workspace's non-Claude terminals, own pids aside."""
    return [
        proc
        for tty in _terminal_ttys(workspace, claude_surface_ids)
        for proc in _tty_foreground([p for p in table if p.tty == tty], own_pids)
    ]


def _own_pids(table: list[Proc]) -> set[int]:
    """This process, every ancestor and every descendant of it in the process table.

    Descendants matter because the `ps` this command runs lists itself as our
    child on the shell pane's tty when `stop` is typed in that pane.
    """
    parents = {proc.pid: proc.ppid for proc in table}
    me = os.getpid()
    own = {me}
    pid = me
    while pid in parents and parents[pid] not in own:
        pid = parents[pid]
        own.add(pid)
    children: dict[int, list[int]] = {}
    for proc in table:
        children.setdefault(proc.ppid, []).append(proc.pid)
    pending = [me]
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in own:
                own.add(child)
                pending.append(child)
    return own


def _running_work(workspace: Workspace, tabs: list[tuple[Session, Surface]]) -> tuple[Proc, ...]:
    """Work that closing the workspace would end: Claude tool shells and busy panes."""
    table = sessions.process_table()
    own = _own_pids(table)
    found: list[Proc] = []
    for session, _ in tabs:
        if session.pid is not None:
            found += sessions.tool_shells(session.pid, table)
    found += foreground_commands(workspace, {surface.id for _, surface in tabs}, table, own)
    unique: dict[int, Proc] = {}
    for proc in found:
        if proc.pid not in own:
            unique.setdefault(proc.pid, proc)
    return tuple(unique.values())


def _final_scan(workspace: Workspace) -> tuple[tuple[Proc, ...], tuple[Proc, ...]]:
    """(every `claude`, the foreground work) on every terminal tty of the workspace.

    After the exit phase no surface is exempt: a former Claude tab is an
    ordinary shell, and a `claude` started anywhere before its hook registers
    it is invisible to `load_sessions`. A `claude` is looked for in every
    process group, so a surviving one is caught even when it is not in the
    foreground. Own pids are left out of both.
    """
    table = sessions.process_table()
    own = _own_pids(table)
    ttys = set(_terminal_ttys(workspace, set()))
    claudes = {
        proc.pid: proc
        for proc in table
        if proc.tty in ttys and proc.pid not in own and _command_name(proc.command) == "claude"
    }
    unique: dict[int, Proc] = {}
    for proc in foreground_commands(workspace, set(), table, own):
        unique.setdefault(proc.pid, proc)
    return tuple(claudes.values()), tuple(unique.values())


def _has_new_session(workspace_id: str, handed_off: dict[str, float], live: list[Session]) -> bool:
    """Whether a Claude session in the workspace was never handed off."""
    return any(s.workspace_id == workspace_id and s.session_id not in handed_off for s in live)


def _announce(running: tuple[Proc, ...], announced: set[int], out: Callable[[str], None]) -> None:
    """Print the `Closing will end` line for each process not announced yet.

    The command line comes from whatever program runs there, so every
    non-printable character in it is shown as `?`: printed raw, an escape or
    newline could drive the user's terminal.
    """
    for proc in running:
        if proc.pid in announced:
            continue
        announced.add(proc.pid)
        command = _shown(proc.command[:80])
        out(f"Closing will end: {proc.pid}  {_duration(proc.elapsed_seconds)}  {command}")


def _shown(text: str) -> str:
    """`text` with every non-printable character shown as `?`.

    Printed raw, an escape or newline in a command line or a folder name could
    drive the user's terminal.
    """
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def _duration(seconds: int) -> str:
    """`Nd Nh` from one day up, else `Nh Nm`."""
    if seconds >= 86400:
        return f"{seconds // 86400}d {seconds % 86400 // 3600}h"
    return f"{seconds // 3600}h {seconds % 3600 // 60}m"


def _wait_for_exit(pid: int, now: Callable[[], float], sleep: Callable[[float], None]) -> bool:
    """Whether `pid` ended within EXIT_WAIT_SECONDS, checked once a second."""
    started = now()
    while sessions.pid_alive(pid):
        if now() - started >= EXIT_WAIT_SECONDS:
            return False
        sleep(1)
    return True


def _claude_on_tty(surface: Surface, table: list[Proc]) -> bool:
    """Whether a `claude` process runs on the surface's tty (a tty-less surface cannot tell)."""
    if not surface.tty:
        return False
    return any(p.tty == surface.tty and _command_name(p.command) == "claude" for p in table)


def _safe_to_type(session: Session, surface: Surface) -> bool:
    """For a pid-less tab, a fresh process table must still show claude on its tty.

    A tab with a known pid is vouched for by `load_sessions`, which drops dead pids.
    """
    return session.pid is not None or _claude_on_tty(surface, sessions.process_table())


def _claude_tabs(workspace: Workspace) -> list[tuple[Session, Surface]] | str:
    """The workspace's Claude sessions paired with their surfaces, in surface order.

    Returns an outcome name instead when the sessions cannot be acted on safely.
    """
    in_workspace = [s for s in sessions.load_sessions() if s.workspace_id == workspace.id]
    if not in_workspace:
        return "no_session"
    order = {surface.id: index for index, surface in enumerate(workspace.surfaces)}
    table: list[Proc] | None = None

    def matched(session: Session) -> bool:
        nonlocal table
        if session.surface_id not in order:
            return False
        if session.pid is not None:
            return True
        # No pid means cmux lists the session whether or not Claude still
        # runs there, so the tab must show a `claude` process on its tty.
        if table is None:
            table = sessions.process_table()
        return _claude_on_tty(workspace.surfaces[order[session.surface_id]], table)

    if not all(matched(s) for s in in_workspace):
        return "unmatched_session" if len(in_workspace) >= 2 else "no_session"
    in_workspace.sort(key=lambda s: order[s.surface_id])
    return [(s, workspace.surfaces[order[s.surface_id]]) for s in in_workspace]


def _current(session_id: str) -> Session | None:
    """The session as cmux reports it right now (re-read on every call)."""
    return next((s for s in sessions.load_sessions() if s.session_id == session_id), None)


def _wait_until_idle(
    session_id: str, now: Callable[[], float], sleep: Callable[[float], None]
) -> bool:
    """Whether the session became idle within IDLE_WAIT_TIMEOUT_SECONDS.

    `needs_input` is not idle: typing into a prompt would answer it. A session
    that has vanished is not idle either, so nothing is ever typed into it.
    """
    started = now()
    while True:
        session = _current(session_id)
        if session is not None and session.state == sessions.IDLE:
            return True
        if now() - started >= IDLE_WAIT_TIMEOUT_SECONDS:
            return False
        sleep(POLL_INTERVAL_SECONDS)


def _handoff_landed(session_id: str, folder: Path, t0: float) -> Session | None:
    """The session as it stood when the handoff landed, or None if it has not.

    Landed means the handoff file was rewritten after t0 and Claude went idle
    again after t0. The idle state alone is not enough: before Claude picks
    the command up, the session still shows the idle it had when it was sent.
    """
    session = _current(session_id)
    if session is None or session.state != sessions.IDLE or session.last_event_at <= t0:
        return None
    handoff = discovery.find_handoff(folder)
    if handoff is None:
        return None
    try:
        rewritten = handoff.stat().st_mtime > t0
    except OSError:
        return None
    return session if rewritten else None


def _wait_for_handoff(
    session_id: str,
    folder: Path,
    t0: float,
    now: Callable[[], float],
    sleep: Callable[[float], None],
) -> Session | None:
    """The landed session, or None if the handoff did not land within HANDOFF_TIMEOUT_SECONDS."""
    while True:
        sleep(POLL_INTERVAL_SECONDS)
        landed = _handoff_landed(session_id, folder, t0)
        if landed is not None:
            return landed
        if now() - t0 >= HANDOFF_TIMEOUT_SECONDS:
            return None


def _unchanged(tab: Session, landed_event_at: float, live: list[Session]) -> bool:
    """Whether the tab is still exactly as its handoff left it: same place, idle, no new turn."""
    current = next((s for s in live if s.session_id == tab.session_id), None)
    return (
        current is not None
        and current.state == sessions.IDLE
        and current.surface_id == tab.surface_id
        and current.workspace_id == tab.workspace_id
        and current.last_event_at == landed_event_at
    )


def _handoff_folder(project: projects.Project, session: Session) -> Path:
    """Where the session writes its handoff: a worker's worktree top, else the project folder.

    A worker's recorded working folder can be a sub-folder of its worktree;
    the handoff is written at the worktree's top (K24).
    """
    role = workers.role_of(project.name, project.path, session.cwd)
    if role in workers.WORKER_NAMES:
        return workers.worktree_path(project.name, project.path, role)
    return project.path


def _hand_off(
    session: Session,
    surface: Surface,
    folder: Path,
    command: str,
    now: Callable[[], float],
    sleep: Callable[[float], None],
    recheck: Callable[[], Surface | str] | None = None,
) -> Session | str:
    """Wait for idle, type the handoff `command`, wait for it to land in `folder`.

    `recheck`, when given, runs once right before typing and returns the
    surface as it is now (typed into by its current ref) or an outcome name.
    Returns the landed session, or the outcome name of the guard that failed:
    `busy_timeout` and `session_changed` before anything is typed,
    `handoff_timeout` after.
    """
    if not _wait_until_idle(session.session_id, now, sleep):
        return "busy_timeout"
    if recheck is not None:
        rechecked = recheck()
        if isinstance(rechecked, str):
            return rechecked
        surface = rechecked
    if not _safe_to_type(session, surface):
        return "session_changed"
    t0 = now()
    cmux.send_text(surface.ref, command)
    cmux.send_key(surface.ref, "enter")
    landed = _wait_for_handoff(session.session_id, folder, t0, now, sleep)
    if landed is None:
        return "handoff_timeout"
    return landed


def _exit_tab(
    session: Session,
    surface: Surface,
    landed_event_at: float,
    now: Callable[[], float],
    sleep: Callable[[float], None],
) -> str | None:
    """Type /exit into a handed-off tab and confirm Claude left; an outcome name if not.

    Nothing else is typed and no other key is pressed after /exit.
    """
    # Checked again right before typing: a turn or a prompt may have
    # started since, and /exit must never land mid-turn or in a dialog.
    if not _unchanged(session, landed_event_at, sessions.load_sessions()):
        return "session_changed"
    if not _safe_to_type(session, surface):
        return "session_changed"
    cmux.send_text(surface.ref, EXIT_COMMAND)
    cmux.send_key(surface.ref, "enter")
    if session.pid is None:
        sleep(EXIT_WAIT_SECONDS)
        # No pid to poll, so confirm on the tty: a /exit queued behind a
        # turn leaves Claude running, and the close would end it mid-turn.
        if _claude_on_tty(surface, sessions.process_table()):
            return "exit_failed"
    elif not _wait_for_exit(session.pid, now, sleep):
        return "exit_failed"
    return None


def stop_project(
    name: str,
    *,
    force: bool = False,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> StopOutcome:
    """Hand off every Claude tab of project `name`, exit Claude, park and close.

    The first guard that fails ends the run with the workspace left open.
    Raises `config.ConfigError`, before anything is read or sent, when the
    configured handoff command is invalid.
    """
    command = config.handoff_command()
    project = projects.load_state().get(name)
    if project is None:
        return StopOutcome(result="not_a_project")
    # Every workspace with the title: with two, there is no telling which one
    # the user means, so nothing is read from sessions or sent.
    titled = [w for w in cmux.tree() if w.title == name]
    if not titled:
        return StopOutcome(result="not_open")
    if len(titled) > 1:
        return StopOutcome(result="ambiguous_title")
    workspace = titled[0]
    tabs = _claude_tabs(workspace)
    if isinstance(tabs, str):
        return StopOutcome(result=tabs)

    landed_event_at: dict[str, float] = {}
    for session, surface in tabs:
        landed = _hand_off(
            session, surface, _handoff_folder(project, session), command, now, sleep)
        if isinstance(landed, str):
            if landed == "handoff_timeout":
                projects.update_project(name, stop_failed_at=now())
            return StopOutcome(result=landed)
        landed_event_at[session.session_id] = landed.last_event_at

    # Re-read the workspace: panes opened during the handoff must be guarded too.
    workspace = next((w for w in cmux.tree() if w.id == workspace.id), None)
    if workspace is None:
        return StopOutcome(result="not_open")
    # Every tab must still be as its handoff left it, and no Claude session
    # may have appeared that was never handed off. `force` does not bypass this.
    live = sessions.load_sessions()
    if any(not _unchanged(s, landed_event_at[s.session_id], live) for s, _ in tabs):
        return StopOutcome(result="session_changed")
    if _has_new_session(workspace.id, landed_event_at, live):
        return StopOutcome(result="session_changed")
    running = _running_work(workspace, tabs)
    if running and not force:
        return StopOutcome(result="running_work", running=running)
    announced: set[int] = set()
    _announce(running, announced, out)

    for session, surface in tabs:
        failed = _exit_tab(session, surface, landed_event_at[session.session_id], now, sleep)
        if failed is not None:
            return StopOutcome(result=failed)

    # Final gate: the exit phase takes at least EXIT_WAIT_SECONDS per tab, and
    # anything started in the workspace meanwhile would end with the close.
    if _has_new_session(workspace.id, landed_event_at, sessions.load_sessions()):
        return StopOutcome(result="session_changed")
    workspace = next((w for w in cmux.tree() if w.id == workspace.id), None)
    if workspace is None:
        return StopOutcome(result="not_open")
    # Every terminal is scanned now, former Claude tabs included. A live
    # `claude` is refused whatever `force` says: closing would end it.
    claudes, running = _final_scan(workspace)
    if claudes:
        handed_off_ttys = {
            surface.tty
            for surface in workspace.surfaces
            if surface.tty and surface.id in {tab_surface.id for _, tab_surface in tabs}
        }
        if any(proc.tty in handed_off_ttys for proc in claudes):
            return StopOutcome(result="exit_failed")
        return StopOutcome(result="session_changed")
    if running and not force:
        # Claude has exited by now, so a rerun cannot hand off again: this is
        # not the forceable `running_work` of the check before /exit.
        return StopOutcome(result="running_after_exit", running=running)
    _announce(running, announced, out)

    # Recorded before the close: this command may be running inside the
    # workspace it closes, and would end with it.
    projects.update_project(name, parked_at=now(), stop_failed_at=None)
    out(f"Parked {_shown(name)}")
    cmux.close_workspace(workspace.ref)
    return StopOutcome(result="parked")


def _worker_tab(
    workspace: Workspace, project: projects.Project, worker: str
) -> tuple[Session, Surface] | str:
    """The workspace's one session of `worker`, paired with its terminal surface.

    Only cmux-tracked sessions on a terminal surface of this workspace count;
    a pid-less one counts only while a `claude` runs on its tty (cmux keeps
    listing it after Claude left). Returns `no_such_worker` for none and
    `unmatched_session` for two or more.
    """
    terminals = {s.id: s for s in workspace.surfaces if s.type == "terminal"}
    table: list[Proc] | None = None
    found: list[tuple[Session, Surface]] = []
    for session in sessions.load_sessions():
        if session.workspace_id != workspace.id or session.surface_id not in terminals:
            continue
        if workers.role_of(project.name, project.path, session.cwd) != worker:
            continue
        surface = terminals[session.surface_id]
        if session.pid is None:
            if table is None:
                table = sessions.process_table()
            if not _claude_on_tty(surface, table):
                continue
        found.append((session, surface))
    if not found:
        return "no_such_worker"
    if len(found) > 1:
        return "unmatched_session"
    return found[0]


def _with_only(workspace: Workspace, surface: Surface) -> Workspace:
    """The workspace as if `surface` were its only surface (scans look at that tty alone)."""
    return dataclasses.replace(workspace, surfaces=(surface,))


def _fresh_pane(workspace_id: str, surface: Surface) -> tuple[Workspace, Surface] | str:
    """The workspace and the worker's surface re-read from a fresh tree.

    `not_open` when the workspace is gone; `session_changed` when the pane is
    no longer a terminal of it on the same tty (closed or moved).
    """
    workspace = next((w for w in cmux.tree() if w.id == workspace_id), None)
    if workspace is None:
        return "not_open"
    fresh = next(
        (
            s
            for s in workspace.surfaces
            if s.id == surface.id and s.type == "terminal" and s.tty == surface.tty
        ),
        None,
    )
    if fresh is None:
        return "session_changed"
    return workspace, fresh


def stop_worker(
    name: str,
    worker: str,
    *,
    force: bool = False,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> StopOutcome:
    """Hand off worker `worker` of project `name`, exit its Claude, close its pane.

    The same guards as `stop_project`, applied to that one session and its
    surface: other panes are neither typed into, checked nor closed. The
    workspace stays open, the project is not parked, and the worker's
    worktree, branch and files are kept. The first guard that fails ends the
    run with the pane left open. Raises `config.ConfigError`, before
    anything is read or sent, when the configured handoff command is invalid.
    """
    command = config.handoff_command()
    project = projects.load_state().get(name)
    if project is None:
        return StopOutcome(result="not_a_project")
    titled = [w for w in cmux.tree() if w.title == name]
    if not titled:
        return StopOutcome(result="not_open")
    if len(titled) > 1:
        return StopOutcome(result="ambiguous_title")
    workspace = titled[0]
    tab = _worker_tab(workspace, project, worker)
    if isinstance(tab, str):
        return StopOutcome(result=tab)
    session, surface = tab

    def pane_now() -> Surface | str:
        # The idle wait can be long: the pane must still be there, unmoved,
        # before anything is typed into it.
        pane = _fresh_pane(workspace.id, surface)
        if pane == "not_open":
            return "session_changed"
        return pane if isinstance(pane, str) else pane[1]

    landed = _hand_off(
        session, surface, _handoff_folder(project, session), command, now, sleep,
        recheck=pane_now)
    if isinstance(landed, str):
        return StopOutcome(result=landed)
    landed_event_at = landed.last_event_at

    pane = _fresh_pane(workspace.id, surface)
    if isinstance(pane, str):
        return StopOutcome(result=pane)
    workspace, surface = pane
    if not _unchanged(session, landed_event_at, sessions.load_sessions()):
        return StopOutcome(result="session_changed")
    running = _running_work(_with_only(workspace, surface), [(session, surface)])
    if running and not force:
        return StopOutcome(result="running_work", running=running)
    announced: set[int] = set()
    _announce(running, announced, out)

    failed = _exit_tab(session, surface, landed_event_at, now, sleep)
    if failed is not None:
        return StopOutcome(result=failed)

    # Final check of that pane alone, from a fresh tree. A live `claude` on
    # its tty is refused whatever `force` says: closing would end it.
    pane = _fresh_pane(workspace.id, surface)
    if isinstance(pane, str):
        return StopOutcome(result=pane)
    workspace, surface = pane
    claudes, running = _final_scan(_with_only(workspace, surface))
    if claudes:
        return StopOutcome(result="exit_failed")
    if running and not force:
        return StopOutcome(result="running_after_exit", running=running)
    _announce(running, announced, out)
    cmux.close_surface(workspace.ref, surface.ref)
    return StopOutcome(result="worker_stopped")
