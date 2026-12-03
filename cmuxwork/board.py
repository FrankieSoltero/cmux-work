"""Rows of the status board: one per open project, plus the Parked section.

Sources: cmux's workspace tree and sidebar, cmux's Claude session records,
the process table (read once per board), the project registry, and each
project folder's git state and HANDOFF.md modification time.
"""
from dataclasses import dataclass, replace
from pathlib import Path

from cmuxwork import cmux, config, discovery, projects, sessions, workers

NEEDS_INPUT = sessions.NEEDS_INPUT
RUNNING = sessions.RUNNING
IDLE = sessions.IDLE
NO_SESSION = "no_session"
OUTSIDE_CMUX = "outside_cmux"

STATE_ORDER: tuple[str, ...] = (NEEDS_INPUT, RUNNING, IDLE, NO_SESSION, OUTSIDE_CMUX)

# States whose last activity can make a row stale.
_STALE_STATES = (IDLE, OUTSIDE_CMUX)
_SIDEBAR_KEY = "claude_code"
_SIDEBAR_RUNNING = "Running"
# cmux 0.65.2's sidebar line that says what the session is doing:
# `program_status=<program> · <text>`. The generic text says nothing.
_PROGRAM_STATUS_KEY = "program_status"
_PROGRAM_STATUS_SEPARATOR = " · "
_GENERIC_PROGRAM_STATUS = "Working"
# A store entry with no usable `updatedAt` reports 0.0: the time is unknown.
_UNKNOWN_TIME = 0.0


@dataclass(frozen=True)
class SessionInfo:
    """One Claude session of a row's workspace.

    `role` is `workers.MAIN`, a worker name or `workers.OTHER`; `doing` is its
    surface's cleaned title; `last_active` its last event time, None when
    unknown. `pid` lets `status_cli` tell whether it was started with the
    report-in instruction; it never appears in the JSON. `session_id` is the
    cmux session's id and `started_at` its start time (epoch seconds), each
    None when unknown; neither appears in the JSON. Both are defaulted so
    callers that predate them still work.
    """
    role: str
    state: str
    doing: str | None
    last_active: float | None
    pid: int | None
    session_id: str | None = None
    started_at: float | None = None


@dataclass(frozen=True)
class Row:
    project: str
    state: str
    doing: str | None
    last_active: float | None
    branch: str | None
    dirty: int
    handoff_at: float | None
    flags: tuple[str, ...]
    workspace_ref: str | None
    description: str | None
    sessions: tuple[SessionInfo, ...] = ()


@dataclass(frozen=True)
class ParkedRow:
    project: str
    parked_at: float
    handoff_at: float | None
    branch: str | None
    dirty: int


def format_duration(seconds: float) -> str:
    """`Nd Nh` at or above one day, else `Nh Nm` (both floored)."""
    total = max(0, int(seconds))
    if total >= 86400:
        return f"{total // 86400}d {total % 86400 // 3600}h"
    return f"{total // 3600}h {total % 3600 // 60}m"


def _project_of(cwd: Path) -> tuple[str, Path]:
    """(name, folder) for a cwd: its top-level folder under code_root(), else the cwd itself."""
    root = config.code_root()
    try:
        parts = cwd.relative_to(root).parts
    except ValueError:
        parts = ()
    if parts:
        return parts[0], root / parts[0]
    return cwd.name, cwd


def _resolved(path: Path | None) -> Path | None:
    """`path` with symlinks resolved, or None when it is None or cannot be resolved."""
    if path is None:
        return None
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _is_master(cwd: Path | None, master: Path | None) -> bool:
    """True when `cwd` is the Home master agent's folder (`master`, already resolved).

    The master coordinates the projects; it is not one, so it never gets a row.
    Only the folder itself matches: not a sub-folder, not a same-named folder.
    """
    if master is None:
        return False
    resolved = _resolved(cwd)
    return resolved is not None and resolved == master


def _handoff_at(path: Path) -> float | None:
    handoff = discovery.find_handoff(path)
    if handoff is None:
        return None
    try:
        return handoff.stat().st_mtime
    except OSError:
        return None


def _stuck_shell_flag(pids: list[int], table: list[sessions.Proc]) -> str | None:
    """`stuck shell <duration>` for the oldest tool shell past the threshold, or None."""
    ages = [
        shell.elapsed_seconds
        for pid in pids
        for shell in sessions.tool_shells(pid, table)
        if shell.elapsed_seconds > config.STUCK_SHELL_SECONDS
    ]
    return f"stuck shell {format_duration(max(ages))}" if ages else None


def _is_stale(state: str, last_active: float | None, now: float) -> bool:
    return (
        state in _STALE_STATES
        and last_active is not None
        and now - last_active > config.STALE_SECONDS
    )


class _Sidebar:
    """One workspace's sidebar statuses, read from cmux when first asked for and then kept.

    The board makes one per workspace, so a workspace's sidebar is read at
    most once per board, and not at all when nothing needs it. A failed read
    counts as no statuses.
    """

    def __init__(self, workspace_ref: str):
        self._ref = workspace_ref
        self._status: dict[str, str] | None = None

    def status(self) -> dict[str, str]:
        if self._status is None:
            try:
                self._status = cmux.sidebar_status(self._ref)
            except cmux.CmuxError:
                self._status = {}
        return self._status


def _sidebar_says_running(sidebar: _Sidebar) -> bool:
    return sidebar.status().get(_SIDEBAR_KEY) == _SIDEBAR_RUNNING


def _sidebar_doing(sidebar: _Sidebar) -> str | None:
    """The sidebar's program status without its program name, or None when it says nothing.

    Leading marks are dropped (`cmux.strip_leading_marks`). It says nothing
    when the line is missing, has no separator, has no letter or digit after
    it, or only the generic `Working`.
    """
    value = sidebar.status().get(_PROGRAM_STATUS_KEY)
    if value is None:
        return None
    _program, separator, text = value.partition(_PROGRAM_STATUS_SEPARATOR)
    text = cmux.strip_leading_marks(text).strip()
    if not separator or not text or text.casefold() == _GENERIC_PROGRAM_STATUS.casefold():
        return None
    return text


def _first_line(text: str | None) -> str | None:
    """The first line of `text` with a letter or digit, from that character on and stripped.

    None when no line has one: a line of only marks (`---`) says nothing.
    """
    if text is None:
        return None
    lines = (cmux.strip_leading_marks(line).strip() for line in text.splitlines())
    return next((line for line in lines if line), None)


def _doing(workspace: cmux.Workspace, session: sessions.Session, sidebar: _Sidebar | None) -> str | None:
    """What `session` is doing: the first of these that says something, else None.

    1. the cleaned title of its surface;
    2. the sidebar's program status, when `sidebar` is given (only for a
       workspace holding exactly one session, as the sidebar covers the
       whole workspace);
    3. the first line of the last message cmux recorded for the session.

    Sources 2 and 3 are free text that often starts with Markdown marks; the
    marks are dropped, so the text shows cleanly and, as a workspace
    description passed after `--description`, never starts with `-`.

    Claude Code titles a pane only after a person types a prompt, so a session
    driven only by messages from another session has no title that says
    anything. The sidebar is read only when the title says nothing.
    """
    surface = next((s for s in workspace.surfaces if s.id == session.surface_id), None)
    title = cmux.clean_title(surface.title) if surface is not None else None
    if title is not None:
        return title
    if sidebar is not None:
        status = _sidebar_doing(sidebar)
        if status is not None:
            return status
    return _first_line(session.last_body)


def _role_rank(role: str) -> int:
    """MAIN first, then the workers in name order, then OTHER."""
    if role == workers.MAIN:
        return 0
    if role in workers.WORKER_NAMES:
        return 1 + workers.WORKER_NAMES.index(role)
    return 1 + len(workers.WORKER_NAMES)


def _session_infos(
    workspace: cmux.Workspace,
    ws_sessions: list[sessions.Session],
    name: str,
    path: Path,
    sidebar: _Sidebar | None,
) -> tuple[SessionInfo, ...]:
    """The workspace's sessions by role, ties in the workspace's surface order."""
    surface_order = {surface.id: index for index, surface in enumerate(workspace.surfaces)}
    ranked = []
    for session in ws_sessions:
        role = workers.role_of(name, path, session.cwd)
        info = SessionInfo(
            role=role,
            state=session.state,
            doing=_doing(workspace, session, sidebar),
            last_active=None if session.last_event_at == _UNKNOWN_TIME else session.last_event_at,
            pid=session.pid,
            session_id=session.session_id,
            started_at=session.started_at,
        )
        position = surface_order.get(session.surface_id, len(surface_order))
        ranked.append(((_role_rank(role), position), info))
    ranked.sort(key=lambda pair: pair[0])
    return tuple(info for _, info in ranked)


def _counted(count: int, word: str) -> str:
    return f"+{count} {word}" + ("s" if count > 1 else "")


def _extra_session_flags(roles: list[str]) -> list[str]:
    """`+N worker(s)` then `+N tab(s)` for the sessions beyond the row's own.

    Workers are counted on their own; the other extra sessions (a second
    main, or other) are tabs. When every session is a worker, one of them is
    the row's own session and is not counted.
    """
    worker_count = sum(1 for role in roles if role in workers.WORKER_NAMES)
    rest = len(roles) - worker_count
    if rest == 0 and worker_count:
        worker_count -= 1
    extra_tabs = max(0, rest - 1)
    flags = []
    if worker_count:
        flags.append(_counted(worker_count, "worker"))
    if extra_tabs:
        flags.append(_counted(extra_tabs, "tab"))
    return flags


def _workspace_row(
    workspace: cmux.Workspace,
    ws_sessions: list[sessions.Session],
    project: projects.Project | None,
    table: list[sessions.Proc],
    now: float,
) -> Row | None:
    """The row for one open workspace, or None if it is neither a project nor holds a session."""
    if project is None and not ws_sessions:
        return None
    ranked = sorted(ws_sessions, key=lambda s: STATE_ORDER.index(s.state))
    top = ranked[0] if ranked else None

    if project is not None:
        name, path = project.name, project.path
    else:
        name, path = _project_of(top.cwd)

    # The sidebar covers the whole workspace, so it can only stand for a
    # session when the workspace holds exactly one.
    sidebar = _Sidebar(workspace.ref) if len(ws_sessions) == 1 else None
    if top is None:
        state, doing, last_active = NO_SESSION, None, None
    else:
        state = top.state
        # The sidebar label corrects only a session without cmux's own state
        # record (`lifecycle` None): cmux 0.65.2 labels a session blocked on a
        # prompt `Running`. For a session with an `agentLifecycle` the
        # correction is skipped, whatever the value; `state` has already
        # taken the record into account (`sessions._recorded_state`).
        if (state == NEEDS_INPUT and top.lifecycle is None and sidebar is not None
                and _sidebar_says_running(sidebar)):
            state = RUNNING
        doing = _doing(workspace, top, sidebar)
        known = [s.last_event_at for s in ws_sessions if s.last_event_at != _UNKNOWN_TIME]
        last_active = max(known) if known else None

    infos = _session_infos(workspace, ws_sessions, name, path, sidebar)
    if len(infos) == 1:
        # The one session is the row's session, sidebar correction included.
        infos = (replace(infos[0], state=state),)

    flags = []
    if _is_stale(state, last_active, now):
        flags.append("stale")
    stuck = _stuck_shell_flag([s.pid for s in ws_sessions if s.pid is not None], table)
    if stuck:
        flags.append(stuck)
    if project is not None and project.stop_failed_at is not None:
        flags.append("handoff incomplete")
    flags.extend(_extra_session_flags([info.role for info in infos]))

    branch, dirty = discovery.git_info(path)
    return Row(
        project=name,
        state=state,
        doing=doing,
        last_active=last_active,
        branch=branch,
        dirty=dirty,
        handoff_at=_handoff_at(path),
        flags=tuple(flags),
        workspace_ref=workspace.ref,
        description=workspace.description,
        sessions=infos,
    )


def _untracked_row(untracked: sessions.Untracked, table: list[sessions.Proc], now: float) -> Row:
    """The row for a Claude process running outside cmux."""
    if untracked.cwd is None:
        name, path, last_active = f"pid {untracked.pid}", None, None
    else:
        name, path = _project_of(untracked.cwd)
        last_active = discovery.last_transcript_activity(untracked.cwd)

    flags = ["untracked"]
    if _is_stale(OUTSIDE_CMUX, last_active, now):
        flags.append("stale")
    stuck = _stuck_shell_flag([untracked.pid], table)
    if stuck:
        flags.append(stuck)

    branch, dirty = discovery.git_info(path) if path is not None else (None, 0)
    return Row(
        project=name,
        state=OUTSIDE_CMUX,
        doing=None,
        last_active=last_active,
        branch=branch,
        dirty=dirty,
        handoff_at=_handoff_at(path) if path is not None else None,
        flags=tuple(flags),
        workspace_ref=None,
        description=None,
    )


def _parked_row(project: projects.Project) -> ParkedRow:
    branch, dirty = discovery.git_info(project.path)
    return ParkedRow(
        project=project.name,
        parked_at=project.parked_at,
        handoff_at=_handoff_at(project.path),
        branch=branch,
        dirty=dirty,
    )


def build_board(now: float) -> tuple[list[Row], list[ParkedRow]]:
    """Rows for open projects and Claude sessions, and the parked projects.

    Raises `cmux.CmuxError` when the workspace tree cannot be read, and
    `subprocess.CalledProcessError` / `subprocess.TimeoutExpired` when the
    process table cannot be read; the caller reports them.
    """
    workspaces = cmux.tree()
    state = projects.load_state()
    all_sessions = sessions.load_sessions()
    table = sessions.process_table()
    master = _resolved(config.master_dir())

    # The master's session counts toward no workspace, so it neither makes a
    # row of its own nor changes the row of a project it shares a workspace with.
    by_workspace: dict[str, list[sessions.Session]] = {}
    for session in all_sessions:
        if _is_master(session.cwd, master):
            continue
        by_workspace.setdefault(session.workspace_id, []).append(session)

    rows = []
    for workspace in workspaces:
        row = _workspace_row(
            workspace, by_workspace.get(workspace.id, []), state.get(workspace.title), table, now
        )
        if row is not None:
            rows.append(row)

    tracked_pids = {s.pid for s in all_sessions if s.pid is not None}
    rows.extend(
        _untracked_row(u, table, now)
        for u in sessions.untracked_claude(tracked_pids, table)
        if not _is_master(u.cwd, master)
    )
    rows.sort(key=lambda r: (STATE_ORDER.index(r.state), r.project.casefold(), r.project))

    open_titles = {workspace.title for workspace in workspaces}
    parked = [
        _parked_row(project)
        for project in state.values()
        if project.parked_at is not None and project.name not in open_titles
    ]
    parked.sort(key=lambda p: p.parked_at, reverse=True)
    return rows, parked
