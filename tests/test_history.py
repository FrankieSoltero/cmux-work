"""Tests for cmuxwork.history: reading cmux's event log.

Every test writes synthetic log lines into the private records folder the
autouse fixture in conftest.py gives each test (`config.cmuxterm_dir()`).
"""
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cmuxwork import history, sessions
from cmuxwork.config import cmuxterm_dir
from cmuxwork.history import Event

# Noon UTC on the day the synthetic events happen: every event below is kept.
NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def _current() -> Path:
    folder = cmuxterm_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / sessions.EVENTS_FILE


def _rotated() -> Path:
    return _current().with_name(sessions.EVENTS_FILE + history.ROTATED_SUFFIX)


def _line(session_id: str, second: int = 0, name: str = "agent.hook.PreToolUse", **payload) -> str:
    """One log line shaped like cmux's, ending in a newline."""
    event = {
        "name": name,
        "occurred_at": f"2026-11-30T10:00:{second:02d}Z",
        "workspace_id": "WS-0001",
        "payload": {"_source": "claude", "session_id": session_id, **payload},
    }
    return json.dumps(event, ensure_ascii=False) + "\n"


def _append(path: Path, text: str) -> None:
    with path.open("ab") as handle:
        handle.write(text.encode("utf-8"))


def _ids(events) -> list[str]:
    return [event.session_id for event in events]


def test_constants():
    assert history.ROTATED_SUFFIX == ".1"
    assert history.CELL_SECONDS == 300
    assert history.MAX_CELLS == 288


# --- files read ----------------------------------------------------------------


def test_reads_rotated_file_first_then_current_file_in_file_order():
    _rotated().write_text(_line("old-1", 1) + _line("old-2", 2))
    _current().write_text(_line("new-1", 3) + _line("new-2", 4))

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["old-1", "old-2", "new-1", "new-2"]


def test_missing_rotated_file_is_not_an_error():
    _current().write_text(_line("only", 1))

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["only"]


def test_missing_current_file_returns_none():
    _rotated().write_text(_line("old", 1))

    assert history.Reader().poll(NOW) is None


def test_unreadable_current_file_returns_none_then_rereads_both_files(monkeypatch):
    _rotated().write_text(_line("old-a", 1))
    _current().write_text(_line("new-a", 2))
    reader = history.Reader()
    assert _ids(reader.poll(NOW)) == ["old-a", "new-a"]

    real_open = open

    def refuse_current(path, *args, **kwargs):
        if Path(path) == _current():
            raise PermissionError("unreadable")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(history, "open", refuse_current, raising=False)
    assert reader.poll(NOW) is None
    monkeypatch.undo()

    # Same file identity and size, new content: only a read from the start sees it.
    _rotated().write_text(_line("old-b", 1))
    _current().write_text(_line("new-b", 2))
    assert _ids(reader.poll(NOW)) == ["old-b", "new-b"]


# --- kept lines --------------------------------------------------------------------


def test_keeps_only_hook_lines_that_parse_event_accepts():
    _current().write_text(
        _line("hook", 1, name="agent.hook.Stop")
        + _line("other", 2, name="agent.session.started", note="agent.hook. in text")
        + json.dumps({"name": "agent.hook.Stop", "occurred_at": "2026-11-30T10:00:03Z",
                      "payload": {"phase": "received"}}) + "\n"
    )

    events = history.Reader().poll(NOW)

    assert events == [Event(session_id="hook", name="agent.hook.Stop",
                            at=datetime(2026, 11, 30, 10, 0, 1, tzinfo=timezone.utc).timestamp(),
                            payload={})]


def test_payload_keeps_only_the_phase_key():
    _current().write_text(
        _line("with-phase", 1, name="agent.hook.PermissionRequest", phase="completed", result="ok")
        + _line("without-phase", 2, name="agent.hook.PermissionRequest", result="ok")
    )

    events = history.Reader().poll(NOW)

    assert [event.payload for event in events] == [{"phase": "completed"}, {}]


@pytest.mark.parametrize(
    "bad",
    [
        "not json at all agent.hook.Stop",
        json.dumps(["agent.hook.Stop", "claude-x"]),
        json.dumps({"name": "agent.hook.Stop", "occurred_at": "2026-11-30T10:00:01Z", "payload": "claude-x"}),
        json.dumps({"name": "agent.hook.Stop", "occurred_at": "2026-11-30T10:00:01Z"}),
        json.dumps({"name": "agent.hook.Stop", "occurred_at": "yesterday", "payload": {"session_id": "claude-x"}}),
        json.dumps({"name": "agent.hook.Stop", "occurred_at": 5, "payload": {"session_id": "claude-x"}}),
    ],
)
def test_malformed_line_is_skipped(bad):
    _current().write_text(_line("before", 1) + bad + "\n" + _line("after", 2))

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["before", "after"]


def test_line_too_deeply_nested_to_parse_is_skipped():
    # json.loads raises RecursionError, not ValueError, on nesting this deep.
    deep = '{"name": "agent.hook.Stop", "payload": ' + "[" * 200_000 + "]" * 200_000 + "}"
    _current().write_text(_line("before", 1) + deep + "\n" + _line("after", 2))
    reader = history.Reader()

    assert _ids(reader.poll(NOW)) == ["before", "after"]
    assert _ids(reader.poll(NOW)) == ["before", "after"]


def test_line_separator_inside_a_string_does_not_split_the_line():
    _current().write_text(_line("sep", 1, prompt="one\u2028two\u2029three\u0085four") + _line("next", 2))

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["sep", "next"]


def test_private_payload_text_is_not_kept():
    _current().write_text(
        _line("private", 1, phase="received", prompt="SECRET-PROMPT-TEXT",
              tool_input={"command": "SECRET-TOOL-INPUT"})
    )
    reader = history.Reader()

    events = reader.poll(NOW)

    assert _ids(events) == ["private"]
    kept = repr(vars(reader)) + repr(events) + repr([vars(event) for event in events])
    assert "SECRET-PROMPT-TEXT" not in kept
    assert "SECRET-TOOL-INPUT" not in kept
    assert "WS-0001" not in kept


# --- incremental read ----------------------------------------------------------------


def test_second_poll_reads_only_appended_bytes():
    path = _current()
    path.write_text(_line("first", 1) + _line("second", 2))
    reader = history.Reader()
    assert _ids(reader.poll(NOW)) == ["first", "second"]

    # Overwrite the bytes already read, in place: a re-read would lose both events.
    size = path.stat().st_size
    with path.open("r+b") as handle:
        handle.write(b"x" * (size - 1) + b"\n")
    _append(path, _line("third", 3))

    assert _ids(reader.poll(NOW)) == ["first", "second", "third"]


def test_partial_last_line_is_read_once_when_completed():
    path = _current()
    whole = _line("partial", 2)
    path.write_text(_line("done", 1) + whole[:20])
    reader = history.Reader()
    assert _ids(reader.poll(NOW)) == ["done"]
    assert _ids(reader.poll(NOW)) == ["done"]

    _append(path, whole[20:])

    assert _ids(reader.poll(NOW)) == ["done", "partial"]
    assert _ids(reader.poll(NOW)) == ["done", "partial"]


def test_rotation_drops_kept_events_and_rereads_both_files():
    current = _current()
    current.write_text(_line("a", 1))
    reader = history.Reader()
    assert _ids(reader.poll(NOW)) == ["a"]

    os.replace(current, _rotated())
    current.write_text(_line("b", 2))

    assert _ids(reader.poll(NOW)) == ["a", "b"]


def test_truncation_drops_kept_events_and_rereads_both_files():
    _rotated().write_text(_line("old", 1))
    current = _current()
    current.write_text(_line("long-session-name", 2) + _line("more", 3))
    reader = history.Reader()
    assert _ids(reader.poll(NOW)) == ["old", "long-session-name", "more"]

    identity = (current.stat().st_dev, current.stat().st_ino)
    with current.open("r+b") as handle:
        handle.truncate(0)
        handle.write(_line("c", 4).encode("utf-8"))
    assert (current.stat().st_dev, current.stat().st_ino) == identity

    assert _ids(reader.poll(NOW)) == ["old", "c"]


# --- how files are opened and read ------------------------------------------------------


class _SpyFile:
    """A real binary file that records how it is read and refuses whole-file reads."""

    def __init__(self, handle, calls):
        self._handle = handle
        self._calls = calls

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()

    def __iter__(self):
        return self

    def __next__(self):
        self._calls.append("next")
        return next(self._handle)

    def readline(self, *args):
        self._calls.append("readline")
        return self._handle.readline(*args)

    def read(self, *args):
        raise AssertionError("a whole-file read")

    def readlines(self, *args):
        raise AssertionError("a whole-file read")

    def __getattr__(self, name):
        return getattr(self._handle, name)


def _spy_open(monkeypatch):
    modes: list[str] = []
    calls: list[str] = []
    real_open = open

    def spy(path, mode="r", *args, **kwargs):
        modes.append(mode)
        return _SpyFile(real_open(path, mode, *args, **kwargs), calls)

    monkeypatch.setattr(history, "open", spy, raising=False)
    return modes, calls


def _refuse(*_args, **_kwargs):
    raise AssertionError("a whole-file read")


def test_files_are_read_line_by_line(monkeypatch):
    _rotated().write_text(_line("old", 1))
    _current().write_text(_line("a", 2) + _line("b", 3))
    _modes, calls = _spy_open(monkeypatch)
    monkeypatch.setattr(Path, "read_bytes", _refuse)
    monkeypatch.setattr(Path, "read_text", _refuse)

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["old", "a", "b"]
    assert calls


def test_files_are_opened_in_binary_read_mode(monkeypatch):
    _rotated().write_text(_line("old", 1))
    _current().write_text(_line("a", 2))
    modes, _calls = _spy_open(monkeypatch)
    reader = history.Reader()

    reader.poll(NOW)
    _append(_current(), _line("b", 3))
    reader.poll(NOW)

    assert modes and set(modes) == {"rb"}


def test_read_only_files_on_disk_are_read():
    _rotated().write_text(_line("old", 1))
    _current().write_text(_line("new", 2))
    for path in (_rotated(), _current()):
        path.chmod(stat.S_IRUSR)

    events = history.Reader().poll(NOW)

    assert _ids(events) == ["old", "new"]


# --- pruning -----------------------------------------------------------------------------

AT = datetime(2026, 11, 30, 10, 0, 1, tzinfo=timezone.utc).timestamp()
WINDOW = history.MAX_CELLS * history.CELL_SECONDS


def test_event_older_than_window_and_midnight_is_dropped_at_next_poll(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda now: now - 3600)
    _current().write_text(_line("old", 1))
    reader = history.Reader()
    assert _ids(reader.poll(AT + 10)) == ["old"]

    assert reader.poll(AT + WINDOW + 10) == []
    assert "'old'" not in repr(vars(reader))


def test_event_newer_than_midnight_but_older_than_window_is_kept(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda now: AT - 5)
    _current().write_text(_line("kept", 1))

    assert _ids(history.Reader().poll(AT + WINDOW + 10)) == ["kept"]


def test_event_newer_than_window_but_older_than_midnight_is_kept(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda now: AT + 60)
    _current().write_text(_line("kept", 1))

    assert _ids(history.Reader().poll(AT + 120)) == ["kept"]


def test_local_midnight_is_the_start_of_the_local_day():
    afternoon = datetime(2026, 12, 2, 15, 30, 45).timestamp()

    assert history.local_midnight(afternoon) == datetime(2026, 12, 2).timestamp()
