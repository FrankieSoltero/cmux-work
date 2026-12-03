"""Today's work history, from the hook events in cmux's event log.

The log is read in full once and after that only the bytes appended since the
last read. When cmux rotates the log (the current file is replaced) or the
file shrinks, everything kept is dropped and both files are read again from
the start. Events live in memory only; nothing is written.

`build_activity` turns the kept events into one lane of 5-minute cells per
live session and the day's totals.
"""
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from cmuxwork import sessions
from cmuxwork.config import cmuxterm_dir

# cmux renames a full events.jsonl to events.jsonl.1 and starts a new one.
ROTATED_SUFFIX = ".1"
CELL_SECONDS = 300
MAX_CELLS = 288

HOOK_PREFIX = "agent.hook."
_HOOK_PREFIX_BYTES = HOOK_PREFIX.encode("utf-8")
# The payload key `sessions.next_state` and `sessions.is_first_report` read.
PHASE_KEY = sessions.PHASE_KEY

TOOL_EVENT = "agent.hook.PreToolUse"
PROMPT_EVENT = "agent.hook.UserPromptSubmit"

# The state of a cell that ends at or before its session started.
NO_SESSION_CELL = "none"
# When two states fill a cell equally, the first of these wins.
_STATE_PRIORITY = (sessions.NEEDS_INPUT, sessions.RUNNING, sessions.IDLE)


@dataclass(frozen=True)
class Event:
    session_id: str
    name: str
    at: float
    # Only `phase` is kept (`{}` when the line had none), for
    # `sessions.next_state`; prompts, tool input and every other payload
    # field are dropped as the line is read.
    payload: dict


@dataclass(frozen=True)
class Cell:
    # One of the three session states, or NO_SESSION_CELL.
    state: str
    tool_calls: int


@dataclass(frozen=True)
class Totals:
    # The totals count events at or after `since`: local midnight, or the
    # first logged event when the logs start later (then `partial` is True).
    since: float
    partial: bool
    tool_calls: int
    prompts: int
    waited_seconds: float
    longest_wait_seconds: float


@dataclass(frozen=True)
class Activity:
    # The start time of the first cell; every lane has the same cell count.
    start: float
    lanes: dict[str, tuple[Cell, ...]]
    totals: Totals


def local_midnight(now: float) -> float:
    """The start of `now`'s local day, as epoch seconds (test seam)."""
    moment = datetime.fromtimestamp(now)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _event(raw: bytes) -> Event | None:
    """The hook event on one log line, or None for any other or unusable line."""
    # Cheap test before JSON parsing: most lines are not hook events.
    if _HOOK_PREFIX_BYTES not in raw:
        return None
    try:
        parsed = sessions.parse_event(raw.decode("utf-8", errors="replace"))
    except RecursionError:
        # json.loads raises this, not ValueError, on very deeply nested input;
        # left uncaught, the same line would stop every later poll.
        return None
    if parsed is None:
        return None
    session_id, name, at, payload = parsed
    if not name.startswith(HOOK_PREFIX):
        return None
    kept = {PHASE_KEY: payload[PHASE_KEY]} if PHASE_KEY in payload else {}
    return Event(session_id=session_id, name=name, at=at, payload=kept)


def _read_events(handle, events: list[Event]) -> int:
    """Append the events on each whole line from `handle`'s position on.

    Returns the number of bytes consumed. The file is read line by line, and
    only "\\n" ends a line (binary iteration splits on nothing else), so a
    U+2028 inside a JSON string does not cut an event in two. A last line
    without "\\n" may still be being written: it is left unconsumed for the
    next read.
    """
    consumed = 0
    for raw in handle:
        if not raw.endswith(b"\n"):
            break
        consumed += len(raw)
        event = _event(raw)
        if event is not None:
            events.append(event)
    return consumed


class Reader:
    """Hook events from cmux's event log, kept between polls and read incrementally."""

    def __init__(self) -> None:
        self._events: list[Event] = []
        # (st_dev, st_ino) of the current log file at the last read, and the
        # byte offset read up to; None means the next poll reads from the start.
        self._identity: tuple[int, int] | None = None
        self._offset = 0

    def _reset(self) -> None:
        self._events = []
        self._identity = None
        self._offset = 0

    def poll(self, now: float) -> list[Event] | None:
        """Every kept event in read order, after reading what is new.

        Returns None when the current log file cannot be read; the next
        successful poll then reads both files from the start. Events older
        than both the start of the 24-hour window and local midnight are
        dropped.
        """
        current = cmuxterm_dir() / sessions.EVENTS_FILE
        try:
            with open(current, "rb") as handle:
                info = os.fstat(handle.fileno())
                identity = (info.st_dev, info.st_ino)
                if identity != self._identity or info.st_size < self._offset:
                    self._reset()
                    self._events = self._read_rotated(current.with_name(current.name + ROTATED_SUFFIX))
                    self._identity = identity
                handle.seek(self._offset)
                self._offset += _read_events(handle, self._events)
        except OSError:
            self._reset()
            return None
        cutoff = min(now - MAX_CELLS * CELL_SECONDS, local_midnight(now))
        self._events = [event for event in self._events if event.at >= cutoff]
        return list(self._events)

    def activity(self, started: Mapping[str, float | None], now: float, cells: int) -> Activity | None:
        """`build_activity` over the events read by `poll`; None when `poll` fails."""
        events = self.poll(now)
        if events is None:
            return None
        return build_activity(events, started, now, cells)

    @staticmethod
    def _read_rotated(path) -> list[Event]:
        """The events of the rotated log file; none when it is missing or unreadable.

        The partial-line rule applies here too, on purpose: a rotated file
        whose last line lacks a newline loses that one line.
        """
        events: list[Event] = []
        try:
            with open(path, "rb") as handle:
                _read_events(handle, events)
        except OSError:
            return []
        return events


class _Lane:
    """What one live session's events say about its cells, gathered in one pass."""

    def __init__(self) -> None:
        # (state, time) for the idle state every session starts in, then for
        # each event that changed the state, in list order.
        self.changes: list[tuple[str, float]] = [(sessions.IDLE, -math.inf)]
        self.tool_times: list[float] = []
        self.first_at: float | None = None


def _clipped(begin: float, end: float, since: float, now: float) -> float:
    """Seconds of [begin, end] inside [since, now]; zero when none or negative."""
    return max(0.0, min(end, now) - max(begin, since))


def _majority(seconds: list[float], fallback: str) -> str:
    """The state with the most seconds, ties to the earlier in `_STATE_PRIORITY`.

    `fallback` is used when no state has any time in the cell: when none of
    the cell lies between the session's start and now. That happens to the
    last cell when `now` is exactly its start, or when the session starts
    inside it at or after `now`.
    """
    best, best_seconds = fallback, 0.0
    for state, amount in zip(_STATE_PRIORITY, seconds):
        if amount > best_seconds:
            best, best_seconds = state, amount
    return best


def _lane_cells(lane: _Lane, lane_start: float | None, grid_start: float, cells: int, now: float) -> tuple[Cell, ...]:
    """One session's cells, from its state changes and tool-call times."""
    if lane_start is None:
        return (Cell(NO_SESSION_CELL, 0),) * cells
    grid_end = grid_start + cells * CELL_SECONDS
    # Only time at or after the session's start and before now is weighed.
    low = max(lane_start, grid_start)
    high = min(now, grid_end)
    # The state in effect at this instant decides the last cell when none of
    # it lies before now.
    probe = max(grid_end - CELL_SECONDS, lane_start)
    probe_state = sessions.IDLE
    seconds = [[0.0] * len(_STATE_PRIORITY) for _ in range(cells)]
    covered = -math.inf
    changes = lane.changes
    for position, (state, begin) in enumerate(changes):
        end = changes[position + 1][1] if position + 1 < len(changes) else math.inf
        # With events out of time order a state can begin before the previous
        # one ended. Time already given to an earlier state keeps it, so no
        # second counts twice and the work stays proportional to the cells.
        begin = max(begin, covered)
        if end <= begin:
            continue
        covered = end
        if begin <= probe < end:
            probe_state = state
        lo, hi = max(begin, low), min(end, high)
        if lo >= hi:
            continue
        rank = _STATE_PRIORITY.index(state)
        index = int((lo - grid_start) // CELL_SECONDS)
        while index < cells:
            cell_start = grid_start + index * CELL_SECONDS
            if cell_start >= hi:
                break
            seconds[index][rank] += min(hi, cell_start + CELL_SECONDS) - max(lo, cell_start)
            index += 1

    calls = [0] * cells
    for at in lane.tool_times:
        offset = at - grid_start
        if 0 <= offset < cells * CELL_SECONDS:
            calls[min(cells - 1, int(offset // CELL_SECONDS))] += 1

    result = []
    for index in range(cells):
        if grid_start + (index + 1) * CELL_SECONDS <= lane_start:
            result.append(Cell(NO_SESSION_CELL, 0))
        else:
            result.append(Cell(_majority(seconds[index], probe_state), calls[index]))
    return tuple(result)


def build_activity(events: list[Event], started: Mapping[str, float | None], now: float, cells: int) -> Activity:
    """Each live session's cells and the day's totals, from the kept events.

    `started` maps each live session's store id (without `claude-`) to its
    start time, or None when unknown (then its first event is its start).
    Events are taken in list order, as `sessions.load_sessions` takes them,
    and each session's state follows `sessions.next_state` from idle. An
    event id that names no key of `started` is in no lane, and counts in the
    totals only when it names a Claude session (a Claude session that ended):
    `claude-<id>`, or cmux 0.65.2's `cmux-feed-v1:` form with agent `claude`.
    A tool call or prompt counts once, on its first report (`phase` absent or
    "received", see `sessions.is_first_report`), not again when cmux logs it
    as completed.
    A wait runs from entering needs_input to the session's next event that
    changes its state; one still open at the end runs to `now` for a live
    session and is dropped for an ended one. Pure: no files, no clock.
    """
    cells = max(1, min(MAX_CELLS, cells))
    grid_start = float((math.floor(now / CELL_SECONDS) - (cells - 1)) * CELL_SECONDS)

    midnight = local_midnight(now)
    first = min((event.at for event in events), default=None)
    since = midnight if first is None else max(midnight, first)
    partial = first is not None and first > midnight

    lanes = {key: _Lane() for key in started}
    states: dict[str, str] = {}
    wait_starts: dict[str, float] = {}
    waits: list[float] = []
    tool_calls = prompts = 0
    for event in events:
        # The same id matching as load_sessions: the store id, bare or in
        # either form cmux writes for a Claude session.
        lane_id = sessions._store_session_id(event.session_id, started)
        if lane_id is None:
            # A Claude session that has ended is keyed by its bare id, so a
            # log spanning the cmux 0.65.2 update counts it once; the bare id
            # is no key of `started`, or it would have a lane. Another
            # agent's event, or a malformed id, is skipped.
            key = sessions.claude_session_id(event.session_id)
            if key is None:
                continue
        else:
            key = lane_id
        # cmux logs each hook event twice (received, then completed): only the
        # first report is a tool call or a prompt.
        first_report = sessions.is_first_report(event.payload)
        if event.at >= since and first_report:
            if event.name == TOOL_EVENT:
                tool_calls += 1
            elif event.name == PROMPT_EVENT:
                prompts += 1
        lane = None if lane_id is None else lanes[lane_id]
        if lane is not None:
            if lane.first_at is None or event.at < lane.first_at:
                lane.first_at = event.at
            if event.name == TOOL_EVENT and first_report:
                lane.tool_times.append(event.at)

        old = states.get(key, sessions.IDLE)
        new = sessions.next_state(old, event.name, event.payload)
        if new is None or new == old:
            # No change: a wait goes on through a repeated block or any
            # hook's "completed" event.
            continue
        states[key] = new
        if old == sessions.NEEDS_INPUT:
            waits.append(_clipped(wait_starts.pop(key), event.at, since, now))
        if new == sessions.NEEDS_INPUT:
            wait_starts[key] = event.at
        if lane is not None:
            lane.changes.append((new, event.at))

    for key, began in wait_starts.items():
        if key in started:
            waits.append(_clipped(began, now, since, now))

    activity_lanes = {}
    for key, lane in lanes.items():
        lane_start = started[key] if started[key] is not None else lane.first_at
        activity_lanes[key] = _lane_cells(lane, lane_start, grid_start, cells, now)

    totals = Totals(
        since=since,
        partial=partial,
        tool_calls=tool_calls,
        prompts=prompts,
        waited_seconds=math.fsum(waits),
        longest_wait_seconds=max(waits, default=0.0),
    )
    return Activity(start=grid_start, lanes=activity_lanes, totals=totals)
