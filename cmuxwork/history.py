"""Today's work history, from the hook events in cmux's event log.

The log is read in full once and after that only the bytes appended since the
last read. When cmux rotates the log (the current file is replaced) or the
file shrinks, everything kept is dropped and both files are read again from
the start. Events live in memory only; nothing is written.
"""
import os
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
PHASE_KEY = "phase"


@dataclass(frozen=True)
class Event:
    session_id: str
    name: str
    at: float
    # Only `phase` is kept (`{}` when the line had none), for
    # `sessions.next_state`; prompts, tool input and every other payload
    # field are dropped as the line is read.
    payload: dict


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
