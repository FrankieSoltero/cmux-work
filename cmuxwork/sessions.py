"""Live Claude sessions and their state, from cmux's records and the process table."""
import base64
import json
import math
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cmuxwork.config import cmuxterm_dir

RUNNING = "running"
NEEDS_INPUT = "needs_input"
IDLE = "idle"

STORE_FILE = "claude-hook-sessions.json"
EVENTS_FILE = "events.jsonl"
EVENTS_TAIL_BYTES = 4 * 1024 * 1024
EVENT_ID_PREFIX = "claude-"
# cmux 0.65.2 writes an event's session id as
# `cmux-feed-v1:<base64 of the agent name>:<base64 of the session id>`
# instead of `claude-<session id>`. See `_claude_session_id`.
FEED_ID_PREFIX = "cmux-feed-v1"
FEED_ID_SEPARATOR = ":"
FEED_ID_PARTS = 3
CLAUDE_AGENT = "claude"

# Hook events whose effect does not depend on the current state.
EVENT_STATES = {
    "agent.hook.UserPromptSubmit": RUNNING,
    "agent.hook.PreToolUse": RUNNING,
    "agent.hook.Stop": IDLE,
    "agent.hook.PermissionRequest": NEEDS_INPUT,
}
NOTIFICATION_EVENT = "agent.hook.Notification"
SESSION_START_EVENT = "agent.hook.SessionStart"

# cmux logs every hook event twice under the same name: with `payload.phase`
# "received" when the hook fires, and again with "completed" when its own hook
# ends (for most hooks in the same second; for a permission request about
# 120 s later, whether or not the dialog was answered). Only the first report
# is the event; an event without a `phase` (older writers) counts as received.
PHASE_KEY = "phase"
RECEIVED_PHASE = "received"

# cmux 0.65.2 keeps its own record of each session's state in the store entry's
# `agentLifecycle`; `_recorded_state` says how it combines with the state the
# events gave. See `load_sessions`.
LIFECYCLE_KEY = "agentLifecycle"
LIFECYCLE_RUNNING = "running"
LIFECYCLE_NEEDS_INPUT = "needsInput"
LIFECYCLE_IDLE = "idle"
# The text of the last message cmux showed for the session (a notification, or
# the start of the message that ended a turn); absent until a turn has ended.
LAST_BODY_KEY = "lastBody"

PS_ARGV = ["ps", "-Ao", "pid=,ppid=,pgid=,tpgid=,etime=,tty=,command="]
TOOL_SHELL_MARKER = "/.claude/shell-snapshots/"
EXTENSION_MARKER = "anthropic.claude-code"
SUBPROCESS_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Session:
    session_id: str
    workspace_id: str
    surface_id: str | None
    # The folder the session was started in (cmux's
    # `launchCommand.workingDirectory`), which does not move when the
    # session's shell tool runs `cd`; the store's recorded `cwd` only when
    # the entry has no usable launch folder. See `_session_folder`.
    cwd: Path
    pid: int | None
    state: str
    last_event_at: float
    # When the session started (the store's `startedAt`, epoch seconds), or
    # None when the store has no usable value. See `_started_at`. Defaulted
    # so callers that predate it still work.
    started_at: float | None = None
    # cmux's own record of the session's state (the store's `agentLifecycle`)
    # when it is a string, else None (a cmux that writes no `agentLifecycle`).
    # When it is a string, `state` already takes it into account and the
    # board's sidebar correction does not apply. Defaulted like `started_at`.
    lifecycle: str | None = None
    # The store's `lastBody` when it is a string with a non-blank character,
    # else None; kept as written. The board shows its first line as what the
    # session is doing when nothing better says so. Defaulted like `started_at`.
    last_body: str | None = None


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    elapsed_seconds: int
    tty: str | None
    command: str
    # Process group, and the foreground process group of the controlling
    # terminal. None when `ps` gave no usable value (no controlling terminal,
    # or a field that does not parse); the stop guard treats None as
    # foreground. Defaulted so callers that predate these columns still work.
    pgid: int | None = None
    tpgid: int | None = None


@dataclass(frozen=True)
class Untracked:
    pid: int
    cwd: Path | None
    elapsed_seconds: int


def run_ps() -> str:
    """The process table as `ps` prints it (test seam).

    A command line that is not valid UTF-8 is decoded with replacement
    characters rather than making the whole table unreadable.
    """
    result = subprocess.run(
        PS_ARGV, capture_output=True, text=True, errors="replace", check=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )
    return result.stdout


def run_lsof(pid: int) -> str:
    """`lsof` field output for the working directory of `pid` (test seam).

    lsof exits non-zero when the process is gone; the empty output that
    comes with it is the caller's signal, so the exit status is not checked.
    """
    result = subprocess.run(
        ["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"],
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )
    return result.stdout


def parse_etime(text: str) -> int:
    """Seconds from a `ps` elapsed time: `[[dd-]hh:]mm:ss`. Raises ValueError."""
    days = 0
    rest = text.strip()
    if "-" in rest:
        day_text, rest = rest.split("-", 1)
        days = int(day_text)
    parts = [int(p) for p in rest.split(":")]
    if not 2 <= len(parts) <= 3 or any(p < 0 for p in parts) or days < 0:
        raise ValueError(f"bad etime: {text!r}")
    if len(parts) == 2:
        parts.insert(0, 0)
    hours, minutes, seconds = parts
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def _parse_tty(text: str) -> str | None:
    if text in ("??", "-", ""):
        return None
    return text.removeprefix("/dev/")


def _parse_group(text: str) -> int | None:
    """A process group id, or None when `ps` gave no usable one.

    macOS prints a tpgid of `0` (or `-1`) for a process without a controlling
    terminal; no real process group has an id below 1.
    """
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


def process_table() -> list[Proc]:
    """Every process from `run_ps()`.

    Lines whose pid, ppid or elapsed time do not parse are skipped; an
    unusable process group field is kept as None.
    """
    table = []
    for line in run_ps().splitlines():
        fields = line.split(None, 6)
        if len(fields) != 7:
            continue
        pid_text, ppid_text, pgid_text, tpgid_text, etime_text, tty_text, command = fields
        try:
            proc = Proc(
                pid=int(pid_text),
                ppid=int(ppid_text),
                elapsed_seconds=parse_etime(etime_text),
                tty=_parse_tty(tty_text),
                command=command,
                pgid=_parse_group(pgid_text),
                tpgid=_parse_group(tpgid_text),
            )
        except ValueError:
            continue
        table.append(proc)
    return table


def pid_alive(pid: int) -> bool:
    """Whether `pid` exists. Signal 0 checks existence and delivers nothing."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_store(path: Path) -> dict[str, dict]:
    """The `sessions` mapping of cmux's hook-session store, or {} if unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    store = data.get("sessions") if isinstance(data, dict) else None
    return store if isinstance(store, dict) else {}


def _read_event_lines(path: Path) -> list[str]:
    """The last EVENTS_TAIL_BYTES of the events file as whole lines, in file order."""
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - EVENTS_TAIL_BYTES)
        handle.seek(start)
        data = handle.read()
    # Only "\n" ends a line. str.splitlines() would also split on U+2028,
    # U+2029 and U+0085, which JSON encoders leave unescaped inside strings,
    # and so drop an event whose prompt text contains one.
    lines = data.decode("utf-8", errors="replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the text after the final newline
    if start > 0 and lines:
        lines = lines[1:]  # the first line was cut by the seek
    return lines


def _as_float(value: object) -> float:
    """A store timestamp as epoch seconds; 0.0 when absent or not a number."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _started_at(value: object) -> float | None:
    """A store `startedAt` as epoch seconds, or None when it is not a positive finite number.

    Python's json reads `Infinity` and `NaN` as floats; neither is a time. It
    also reads a long run of digits as an int too large for any float, which
    is not a time either and must not stop the session from being listed.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if seconds > 0 and math.isfinite(seconds) else None


def _parse_time(text: object) -> float | None:
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _parse_event(line: str) -> tuple[str, str, float, dict] | None:
    """(session_id, name, occurred_at, payload) from one events line, or None if unusable."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    session_id = payload.get("session_id")
    name = event.get("name")
    occurred_at = _parse_time(event.get("occurred_at"))
    if not isinstance(session_id, str) or not isinstance(name, str) or occurred_at is None:
        return None
    return session_id, name, occurred_at, payload


def _is_first_report(payload: dict) -> bool:
    """Whether an event's payload is the hook's first report, not cmux closing it out.

    Any phase other than "received" (including a value of the wrong type) is
    cmux's second record of an event already counted.
    """
    phase = payload.get(PHASE_KEY, RECEIVED_PHASE)
    return isinstance(phase, str) and phase == RECEIVED_PHASE


def _next_state(state: str, name: str, payload: dict) -> str | None:
    """The state after event `name`, or None when the event has no effect."""
    if not _is_first_report(payload):
        return None
    if name == NOTIFICATION_EVENT:
        # Claude's idle reminder is also a Notification; only a running
        # session is blocked by one.
        return NEEDS_INPUT if state in (RUNNING, NEEDS_INPUT) else None
    if name == SESSION_START_EVENT:
        # A session that has just started, or started again, waits on nothing
        # (cmux 0.65.2 logs one when the user goes back to a session blocked on
        # a prompt), so a session start ends a wait. It does not stop a run:
        # Claude Code also logs one when it compacts a long conversation in the
        # middle of a turn. The cost: a session left reading `running` that
        # then starts again stays `running` until its next Stop.
        return IDLE if state in (NEEDS_INPUT, IDLE) else None
    return EVENT_STATES.get(name)


# Public names for the event rules, so the work history reads the events file
# exactly as load_sessions does instead of keeping a copy of the rules.
parse_event = _parse_event
next_state = _next_state
is_first_report = _is_first_report


def _decode_feed_part(text: str) -> str | None:
    """One base64 part of a `cmux-feed-v1` event id as text, or None.

    The part is standard base64 whose `=` padding may be there or not. It is
    untrusted file content: anything that is not base64 of UTF-8 text gives
    None, never an exception.
    """
    unpadded = text.rstrip("=")
    if not unpadded:
        return None
    try:
        raw = base64.b64decode(unpadded + "=" * (-len(unpadded) % 4), validate=True)
        # binascii.Error (not base64), UnicodeDecodeError (not UTF-8) and
        # the ValueError for non-ASCII text are all ValueErrors.
        return raw.decode("utf-8")
    except ValueError:
        return None


def _claude_session_id(event_id: str) -> str | None:
    """The Claude session id an event's `payload.session_id` names, or None.

    Up to cmux 0.64.4 the event id is `claude-<id>`; cmux 0.65.2 writes
    `cmux-feed-v1:<base64 "claude">:<base64 id>`. A log that spans the update
    holds both forms for the same session. Another agent's id (`codex-<id>`,
    or another agent name in the feed form), a bare id and a malformed one
    give None. Whether the session is in the store is not checked here.
    """
    if event_id.startswith(EVENT_ID_PREFIX):
        return event_id.removeprefix(EVENT_ID_PREFIX)
    parts = event_id.split(FEED_ID_SEPARATOR, FEED_ID_PARTS)
    if len(parts) != FEED_ID_PARTS or parts[0] != FEED_ID_PREFIX:
        return None
    if _decode_feed_part(parts[1]) != CLAUDE_AGENT:
        return None
    return _decode_feed_part(parts[2])


def _store_session_id(event_id: str, known: dict[str, object]) -> str | None:
    """The store sessionId an event's `payload.session_id` refers to, if any.

    The event id is the store's sessionId itself, or names a Claude session
    in either form cmux writes (see `_claude_session_id`) whose id is a key
    of `known`. Any other id is another agent's or a session cmux no longer
    keeps.
    """
    if event_id in known:
        return event_id
    claude_id = _claude_session_id(event_id)
    if claude_id is not None and claude_id in known:
        return claude_id
    return None


# Public name for the event id rule, so the work history counts a Claude
# session that has ended under one id whichever form cmux wrote it in.
claude_session_id = _claude_session_id


def _session_folder(entry: dict) -> str | None:
    """The folder a store entry's session was started in, or None if unknown.

    cmux records two folders: `cwd`, which follows the session's shell tool
    when it runs `cd`, and `launchCommand.workingDirectory`, where the session
    was started, which does not change (decision K27). The launch folder is
    used when it is a non-blank absolute path; otherwise the recorded `cwd`
    when it is a string (older cmux versions, entries without a launch
    command). The entry is untrusted file content: no shape of it raises.
    """
    launch = entry.get("launchCommand")
    if isinstance(launch, dict):
        folder = launch.get("workingDirectory")
        if isinstance(folder, str) and folder.strip() and Path(folder).is_absolute():
            return folder
    cwd = entry.get("cwd")
    return cwd if isinstance(cwd, str) else None


def _lifecycle(entry: dict) -> str | None:
    """The store entry's `agentLifecycle` when it is a string, else None."""
    value = entry.get(LIFECYCLE_KEY)
    return value if isinstance(value, str) else None


def _recorded_state(lifecycle: str | None, state: str) -> str:
    """The session's state once cmux's own record `lifecycle` is applied to `state`, the events' state.

        agentLifecycle      events gave     result
        needsInput          any             needs_input
        running             any             running
        idle                needs_input     idle
        idle                running, idle   what the events gave
        anything else       any             what the events gave

    The events can be out of the log's tail, and an answered prompt leaves no
    event that ends the wait, so `needsInput` and `running` decide. `idle` ends
    a wait but does not stop a run, like a session start (see `_next_state`).
    `backgroundWorkPending` is written when the turn has ended while background
    agents still make tool calls, which are logged under the session's id, so
    the events are the better record. None (no usable value) and any other
    string leave the events' state too.
    """
    if lifecycle == LIFECYCLE_NEEDS_INPUT:
        return NEEDS_INPUT
    if lifecycle == LIFECYCLE_RUNNING:
        return RUNNING
    if lifecycle == LIFECYCLE_IDLE and state == NEEDS_INPUT:
        return IDLE
    return state


def _last_body(entry: dict) -> str | None:
    """The store entry's `lastBody` when it is a string with a non-blank character, else None."""
    value = entry.get(LAST_BODY_KEY)
    return value if isinstance(value, str) and value.strip() else None


def load_sessions() -> list[Session]:
    """Live Claude sessions cmux knows about, each with its current state.

    A session is listed when it is in cmux's store with a known folder (see
    `_session_folder`) and its pid (if recorded) is alive. Its state starts as idle at the store's `updatedAt` and follows
    each of its events in file order. Then cmux's own record is applied
    (`_recorded_state`): `needsInput` and `running` decide, as the events can
    be out of the log's tail and an answered prompt leaves no event that ends
    the wait; `idle` ends a wait but does not stop a run; any other value
    leaves the events' state. The time of the last event is kept either way.
    Missing records mean no sessions.
    """
    root = cmuxterm_dir()
    store = _read_store(root / STORE_FILE)
    try:
        lines = _read_event_lines(root / EVENTS_FILE)
    except OSError:
        return []

    status: dict[str, tuple[str, float]] = {}
    for session_id, entry in store.items():
        if isinstance(entry, dict):
            status[session_id] = (IDLE, _as_float(entry.get("updatedAt")))

    for line in lines:
        event = _parse_event(line)
        if event is None:
            continue
        event_id, name, occurred_at, payload = event
        session_id = _store_session_id(event_id, status)
        if session_id is None:
            continue
        state = _next_state(status[session_id][0], name, payload)
        if state is not None:
            status[session_id] = (state, occurred_at)

    result = []
    for session_id, (state, last_event_at) in status.items():
        entry = store[session_id]
        pid = entry.get("pid")
        workspace_id = entry.get("workspaceId")
        cwd = _session_folder(entry)
        if not isinstance(workspace_id, str) or cwd is None:
            continue
        if pid is not None and (not isinstance(pid, int) or not pid_alive(pid)):
            continue
        surface_id = entry.get("surfaceId")
        lifecycle = _lifecycle(entry)
        result.append(
            Session(
                session_id=session_id,
                workspace_id=workspace_id,
                surface_id=surface_id if isinstance(surface_id, str) else None,
                cwd=Path(cwd),
                pid=pid,
                state=_recorded_state(lifecycle, state),
                last_event_at=last_event_at,
                started_at=_started_at(entry.get("startedAt")),
                lifecycle=lifecycle,
                last_body=_last_body(entry),
            )
        )
    return result


def tool_shells(pid: int, table: list[Proc] | None = None) -> list[Proc]:
    """Shells Claude's Bash tool started under `pid` (they source a shell snapshot)."""
    if table is None:
        table = process_table()
    return [p for p in table if p.ppid == pid and TOOL_SHELL_MARKER in p.command]


def _is_claude(proc: Proc) -> bool:
    """Whether the process's first argv token is a `claude` executable."""
    tokens = proc.command.split(None, 1)
    return bool(tokens) and Path(tokens[0]).name == "claude"


def _is_interactive(proc: Proc) -> bool:
    """Whether a `claude` process is an interactive session.

    Terminal sessions have a tty. The IDE extension's session has none but
    runs the extension's bundled binary. Other tty-less `claude` processes
    (the browser extension's native host, headless children of other
    programs) are not sessions.
    """
    return proc.tty is not None or EXTENSION_MARKER in proc.command.split(None, 1)[0]


def _lsof_cwd(pid: int) -> Path | None:
    """The working directory of `pid` from `run_lsof`, or None if unavailable."""
    try:
        output = run_lsof(pid)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in output.splitlines():
        if line.startswith("n") and len(line) > 1:
            return Path(line[1:])
    return None


def untracked_claude(tracked_pids: set[int], table: list[Proc] | None = None) -> list[Untracked]:
    """Top-level Claude processes that cmux is not tracking, with their cwd.

    A `claude` whose parent is also `claude` is a subprocess of a session
    already counted through its parent, so it is skipped, as is any
    `claude` process that is not an interactive session (see _is_interactive).
    """
    if table is None:
        table = process_table()
    claude_pids = {p.pid for p in table if _is_claude(p)}
    return [
        Untracked(pid=p.pid, cwd=_lsof_cwd(p.pid), elapsed_seconds=p.elapsed_seconds)
        for p in table
        if p.pid in claude_pids
        and p.ppid not in claude_pids
        and p.pid not in tracked_pids
        and _is_interactive(p)
    ]
