"""Tests for cmuxwork.history: reading cmux's event log.

Every test writes synthetic log lines into the private records folder the
autouse fixture in conftest.py gives each test (`config.cmuxterm_dir()`).
"""
import base64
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


# --- activity cells ------------------------------------------------------------------------

# A cell boundary (a multiple of 300 s since the epoch) for the activity tests.
B = 1_800_000_000.0
TOOL = "agent.hook.PreToolUse"
PROMPT = "agent.hook.UserPromptSubmit"
STOP = "agent.hook.Stop"
PERMISSION = "agent.hook.PermissionRequest"
NOTIFICATION = "agent.hook.Notification"
SESSION_START = "agent.hook.SessionStart"


def _none_cell():
    return history.Cell(history.NO_SESSION_CELL, 0)


def _ev(session_id: str, name: str, at: float, **payload) -> Event:
    return Event(session_id=session_id, name=name, at=at, payload=payload)


def _states(activity, lane: str) -> list[str]:
    return [cell.state for cell in activity.lanes[lane]]


def _calls(activity, lane: str) -> list[int]:
    return [cell.tool_calls for cell in activity.lanes[lane]]


def test_no_session_cell_constant():
    assert history.NO_SESSION_CELL == "none"


def test_cell_grid_ends_in_the_cell_holding_now():
    now = B + 150

    activity = history.build_activity([], {"a": B - 3000}, now, 3)

    assert activity.start == B - 600
    assert activity.start == (now // 300) * 300 - (3 - 1) * 300
    assert len(activity.lanes["a"]) == 3


@pytest.mark.parametrize("asked, used", [(0, 1), (-5, 1), (500, 288)])
def test_cells_out_of_range_are_clamped(asked, used):
    activity = history.build_activity([], {"a": B - 10**6}, B + 1, asked)

    assert len(activity.lanes["a"]) == used
    assert activity.start == B - (used - 1) * 300


def test_lanes_are_the_keys_of_started():
    activity = history.build_activity([_ev("claude-other", TOOL, B)], {"a": B - 900, "b": None}, B + 150, 2)

    assert list(activity.lanes) == ["a", "b"]


def test_prefixed_and_bare_ids_belong_to_their_lane():
    events = [_ev("claude-a", TOOL, B + 10), _ev("b", TOOL, B + 20), _ev("b", TOOL, B + 30)]

    activity = history.build_activity(events, {"a": B - 900, "b": B - 900}, B + 150, 1)

    assert _calls(activity, "a") == [1]
    assert _calls(activity, "b") == [2]


def test_other_ids_are_in_no_lane_and_counted_only_with_the_claude_prefix(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda now: B - 3600)
    events = [_ev("claude-ended", TOOL, B + 10), _ev("codex-x", TOOL, B + 20), _ev("ended", TOOL, B + 30)]

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 1)

    assert list(activity.lanes) == ["a"]
    assert _calls(activity, "a") == [0]
    assert activity.totals.tool_calls == 1


def _feed(session_id: str, agent: str = "claude") -> str:
    """An event id as cmux 0.65.2 writes it: `cmux-feed-v1:<base64 agent>:<base64 id>`."""
    def encode(text: str) -> str:
        return base64.b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")
    return f"cmux-feed-v1:{encode(agent)}:{encode(session_id)}"


def test_feed_ids_belong_to_their_lane():
    events = [_ev(_feed("a"), PROMPT, B + 10), _ev(_feed("a"), TOOL, B + 20)]

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 1)

    assert _calls(activity, "a") == [1]
    assert _states(activity, "a") == [sessions.RUNNING]


def test_feed_id_of_an_ended_claude_session_is_counted_like_the_claude_prefix(monkeypatch):
    def totals(ended):
        events = [_ev(ended, TOOL, B), _ev(ended, PROMPT, B), _ev(ended, PERMISSION, B), _ev(ended, STOP, B + 30)]
        return _totals(monkeypatch, events)

    new, old = totals(_feed("ended")), totals("claude-ended")

    assert new == old
    assert (new.tool_calls, new.prompts, new.waited_seconds) == (1, 1, 30.0)


def test_feed_id_of_another_agent_is_skipped_like_another_prefix(monkeypatch):
    def totals(other):
        events = [_ev(other, TOOL, B), _ev(other, PROMPT, B), _ev(other, PERMISSION, B), _ev(other, STOP, B + 30)]
        return _totals(monkeypatch, events)

    new, old = totals(_feed("x", agent="codex")), totals("codex-x")

    assert new == old
    assert (new.tool_calls, new.prompts, new.waited_seconds) == (0, 0, 0.0)


@pytest.mark.parametrize("bad", [
    "cmux-feed-v1:Y2xhdWRl",
    "cmux-feed-v1:Y2xhdWRl:YQ:YQ",
    "cmux-feed-v1::YQ",
    "cmux-feed-v1:Y2xhdWRl:not base64!",
    "cmux-feed-v1:Y2xhdWRl:__8",  # the URL-safe alphabet, which cmux does not write
    "cmux-feed-v1:Y2xhdWRl://4",  # \xff\xfe: not UTF-8
])
def test_malformed_feed_ids_are_skipped_without_raising(monkeypatch, bad):
    events = [_ev(bad, TOOL, B), _ev(bad, PROMPT, B), _ev(bad, PERMISSION, B), _ev(bad, STOP, B + 30)]

    totals = _totals(monkeypatch, events)

    assert (totals.tool_calls, totals.prompts, totals.waited_seconds) == (0, 0, 0.0)


def test_log_spanning_the_cmux_update_is_one_lane_and_one_session(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda now: B - 3600)
    # Before the update cmux wrote `claude-<id>`, after it the feed form.
    events = [
        _ev("claude-a", TOOL, B + 10),
        _ev("claude-a", PERMISSION, B + 20),
        _ev(_feed("a"), TOOL, B + 50),
        _ev("claude-ended", PERMISSION, B + 60),
        _ev(_feed("ended"), STOP, B + 90),
    ]

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 1)

    assert list(activity.lanes) == ["a"]
    assert _calls(activity, "a") == [2]
    assert _states(activity, "a") == [sessions.RUNNING]
    assert activity.totals.tool_calls == 2
    # Each session's wait closes on its own later event in the other form.
    assert activity.totals.waited_seconds == 30.0 + 30.0


def test_state_rules_are_next_state_applied_in_order():
    events = [
        _ev("claude-a", TOOL, B - 600),  # running
        _ev("claude-a", PERMISSION, B - 590, phase="completed"),  # no effect
        _ev("claude-a", STOP, B - 300),  # idle
        _ev("claude-a", NOTIFICATION, B - 290),  # idle reminder: no effect
        _ev("claude-a", TOOL, B),  # running
        _ev("claude-a", NOTIFICATION, B + 10),  # blocks a running session
    ]

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 3)

    assert _states(activity, "a") == [sessions.RUNNING, sessions.IDLE, sessions.NEEDS_INPUT]


def test_cell_state_is_the_state_covering_the_most_seconds():
    events = [_ev("a", TOOL, B + 100), _ev("a", STOP, B + 290)]

    activity = history.build_activity(events, {"a": B - 900}, B + 400, 2)

    # Cell [B, B+300): idle 100 s, running 190 s, idle 10 s.
    assert _states(activity, "a") == [sessions.RUNNING, sessions.IDLE]


@pytest.mark.parametrize(
    "events, expected",
    [
        ([_ev("a", PERMISSION, B), _ev("a", TOOL, B + 150)], sessions.NEEDS_INPUT),
        ([_ev("a", TOOL, B), _ev("a", PERMISSION, B + 150)], sessions.NEEDS_INPUT),
        ([_ev("a", TOOL, B), _ev("a", STOP, B + 150)], sessions.RUNNING),
        ([_ev("a", TOOL, B + 150)], sessions.RUNNING),
    ],
)
def test_cell_state_ties_prefer_needs_input_then_running(events, expected):
    activity = history.build_activity(events, {"a": B - 900}, B + 450, 2)

    assert _states(activity, "a")[0] == expected


def test_cell_state_counts_only_time_before_now():
    events = [_ev("a", TOOL, B), _ev("a", STOP, B + 100)]

    activity = history.build_activity(events, {"a": B - 900}, B + 120, 1)

    # Running 100 s, idle 20 s before now; the rest of the cell is not yet.
    assert _states(activity, "a") == [sessions.RUNNING]


def test_cell_state_counts_only_time_after_the_session_start():
    events = [_ev("a", TOOL, B + 200)]

    activity = history.build_activity(events, {"a": B + 150}, B + 400, 2)

    # From the start at B+150: idle 50 s, running 100 s.
    assert _states(activity, "a")[0] == sessions.RUNNING


def test_cells_ending_at_or_before_the_start_have_no_session():
    activity = history.build_activity([], {"a": B}, B + 150, 3)

    assert activity.lanes["a"] == (_none_cell(), _none_cell(), history.Cell(sessions.IDLE, 0))


def test_tool_call_before_the_start_is_not_counted_in_a_no_session_cell():
    activity = history.build_activity([_ev("a", TOOL, B - 100)], {"a": B}, B + 150, 2)

    assert activity.lanes["a"][0] == _none_cell()


def test_unknown_start_is_the_first_event_of_the_session():
    events = [_ev("claude-a", TOOL, B - 250), _ev("other", TOOL, B - 800)]

    activity = history.build_activity(events, {"a": None}, B + 150, 3)

    assert activity.lanes["a"][0] == _none_cell()
    assert activity.lanes["a"][1] == history.Cell(sessions.RUNNING, 1)


def test_unknown_start_without_events_has_no_session_cells():
    activity = history.build_activity([_ev("other", TOOL, B)], {"a": None}, B + 150, 3)

    assert activity.lanes["a"] == (_none_cell(),) * 3


def test_session_without_events_is_idle():
    activity = history.build_activity([], {"a": B - 900}, B + 150, 2)

    assert activity.lanes["a"] == (history.Cell(sessions.IDLE, 0),) * 2


def test_tool_calls_are_counted_per_cell_whatever_the_state():
    events = [
        _ev("a", TOOL, B - 600),  # first cell, at its start
        _ev("a", STOP, B - 599),
        _ev("a", TOOL, B - 300),  # second cell, not the first: cell ends are exclusive
        _ev("a", PERMISSION, B - 299),
        _ev("a", TOOL, B + 299),
    ]

    activity = history.build_activity(events, {"a": B - 900}, B + 299, 3)

    assert _states(activity, "a")[0] == sessions.IDLE
    assert _calls(activity, "a") == [1, 1, 1]


def test_cell_starting_at_now_takes_the_state_at_now():
    events = [_ev("a", PERMISSION, B - 200)]

    activity = history.build_activity(events, {"a": B - 900}, B, 2)

    assert _states(activity, "a") == [sessions.NEEDS_INPUT, sessions.NEEDS_INPUT]


# --- totals ----------------------------------------------------------------------------------------


def _totals(monkeypatch, events, started=None, now=B + 3000, midnight=B - 3600):
    monkeypatch.setattr(history, "local_midnight", lambda moment: midnight)
    return history.build_activity(events, {"a": B - 7200} if started is None else started, now, 4).totals


def test_totals_since_midnight_when_logs_start_before_it(monkeypatch):
    totals = _totals(monkeypatch, [_ev("x", STOP, B - 5000)])

    assert (totals.since, totals.partial) == (B - 3600, False)


def test_totals_since_first_event_when_logs_start_after_midnight(monkeypatch):
    totals = _totals(monkeypatch, [_ev("x", STOP, B - 100), _ev("x", STOP, B - 1000)])

    assert (totals.since, totals.partial) == (B - 1000, True)


def test_totals_since_midnight_without_events(monkeypatch):
    totals = _totals(monkeypatch, [])

    assert totals == history.Totals(since=B - 3600, partial=False, tool_calls=0, prompts=0,
                                    waited_seconds=0.0, longest_wait_seconds=0.0)


def test_totals_count_tool_calls_and_prompts_from_since(monkeypatch):
    events = [
        _ev("claude-a", TOOL, B - 4000),  # before midnight
        _ev("claude-a", PROMPT, B - 4000),
        _ev("claude-a", TOOL, B - 3600),  # at midnight
        _ev("a", TOOL, B),
        _ev("claude-ended", TOOL, B),
        _ev("claude-ended", PROMPT, B),
        _ev("a", PROMPT, B),
        _ev("codex-x", TOOL, B),
        _ev("codex-x", PROMPT, B),
        _ev("a", STOP, B),
    ]

    totals = _totals(monkeypatch, events)

    assert (totals.tool_calls, totals.prompts) == (3, 2)


def test_a_wait_runs_to_the_next_event_that_changes_state(monkeypatch):
    events = [_ev("claude-a", TOOL, B), _ev("claude-a", PERMISSION, B + 10), _ev("claude-a", TOOL, B + 70)]

    totals = _totals(monkeypatch, events)

    assert (totals.waited_seconds, totals.longest_wait_seconds) == (60.0, 60.0)


def test_permission_completed_does_not_shorten_a_wait(monkeypatch):
    events = [
        _ev("claude-a", PERMISSION, B, phase="received"),
        _ev("claude-a", PERMISSION, B + 120, phase="completed"),
        _ev("claude-a", NOTIFICATION, B + 130),
        _ev("claude-a", PERMISSION, B + 140, phase="received"),
        _ev("claude-a", STOP, B + 200),
    ]

    totals = _totals(monkeypatch, events)

    assert (totals.waited_seconds, totals.longest_wait_seconds) == (200.0, 200.0)


def test_waits_of_ended_sessions_count_when_closed(monkeypatch):
    events = [_ev("claude-ended", PERMISSION, B), _ev("claude-ended", STOP, B + 30)]

    totals = _totals(monkeypatch, events)

    assert totals.waited_seconds == 30.0


def test_waits_of_non_claude_ids_are_not_counted(monkeypatch):
    events = [_ev("codex-x", TOOL, B), _ev("codex-x", PERMISSION, B), _ev("codex-x", STOP, B + 30)]

    totals = _totals(monkeypatch, events)

    assert totals.waited_seconds == 0.0


def test_wait_is_clipped_to_since(monkeypatch):
    events = [_ev("claude-a", PERMISSION, B - 3700), _ev("claude-a", STOP, B - 3500)]

    totals = _totals(monkeypatch, events)

    assert totals.waited_seconds == 100.0


def test_open_wait_of_a_live_session_runs_to_now(monkeypatch):
    events = [_ev("claude-a", PERMISSION, B + 2900)]

    totals = _totals(monkeypatch, events, now=B + 3000)

    assert totals.waited_seconds == 100.0


def test_open_wait_of_an_ended_session_is_not_counted(monkeypatch):
    events = [_ev("claude-ended", PERMISSION, B + 2900)]

    totals = _totals(monkeypatch, events, now=B + 3000)

    assert totals.waited_seconds == 0.0


def test_wait_sums_and_longest(monkeypatch):
    events = [
        _ev("claude-a", PERMISSION, B),
        _ev("claude-a", TOOL, B + 40),
        _ev("claude-b", TOOL, B + 50),
        _ev("claude-b", NOTIFICATION, B + 60),
        _ev("b", PROMPT, B + 150),
        _ev("claude-a", PERMISSION, B + 2990),
    ]

    totals = _totals(monkeypatch, events, started={"a": B - 7200, "b": B - 7200}, now=B + 3000)

    assert totals.waited_seconds == 40.0 + 90.0 + 10.0
    assert totals.longest_wait_seconds == 90.0


# A session blocked on a prompt that starts again (as seen on cmux 0.65.2 when
# the user went back to its pane) no longer waits from its `SessionStart` on.
_RESTARTED = [
    _ev("claude-a", TOOL, B - 300, phase="received"),
    _ev("claude-a", NOTIFICATION, B - 290, phase="received"),
    _ev("claude-a", NOTIFICATION, B - 290, phase="completed"),
    _ev("claude-a", SESSION_START, B + 10, phase="received"),
    _ev("claude-a", SESSION_START, B + 10, phase="completed"),
]


@pytest.mark.parametrize("now", [B + 20, B + 3000])
def test_a_wait_ends_at_a_session_start(monkeypatch, now):
    totals = _totals(monkeypatch, _RESTARTED, now=now)

    # From the Notification at B-290 to the SessionStart at B+10, however late now is.
    assert (totals.waited_seconds, totals.longest_wait_seconds) == (300.0, 300.0)


def test_lane_shows_no_wait_after_a_session_start():
    activity = history.build_activity(_RESTARTED, {"a": B - 900}, B + 450, 3)

    # Cell [B-300, B): waiting 290 s. Cell [B, B+300): waiting 10 s, idle 290 s.
    assert _states(activity, "a") == [sessions.NEEDS_INPUT, sessions.IDLE, sessions.IDLE]


# Claude Code also logs a `SessionStart` when it compacts a long conversation in
# the middle of a turn: the session keeps running through it.
_RUN = [
    _ev("claude-a", TOOL, B - 300, phase="received"),
    _ev("claude-a", TOOL, B - 300, phase="completed"),
    _ev("claude-a", TOOL, B - 100, phase="received"),
    _ev("claude-a", TOOL, B - 100, phase="completed"),
    _ev("claude-a", STOP, B + 200, phase="received"),
]
_COMPACTION = [
    _ev("claude-a", SESSION_START, B - 299, phase="received"),
    _ev("claude-a", SESSION_START, B - 299, phase="completed"),
]


def test_session_start_in_the_middle_of_a_run_opens_no_idle_gap(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)
    with_start = history.build_activity(_RUN[:2] + _COMPACTION + _RUN[2:], {"a": B - 900}, B + 450, 3)
    without = history.build_activity(_RUN, {"a": B - 900}, B + 450, 3)

    # Cell [B-300, B) is running all through; with an idle gap from B-299 to
    # B-100 it would read idle.
    assert _states(with_start, "a") == [sessions.RUNNING, sessions.RUNNING, sessions.IDLE]
    assert with_start.lanes == without.lanes
    assert with_start.totals == without.totals


# --- each hook event is logged twice -----------------------------------------------------------------
# cmux logs every hook event under the same name with `phase` "received", then
# again with "completed" when its own hook ends. Only the first report is a
# tool call or a prompt; a line without a phase counts as before.


def _twice(session_id: str, name: str, at: float, closed_at: float | None = None) -> list[Event]:
    """One hook event as cmux 0.65.2 logs it: received, then completed."""
    return [_ev(session_id, name, at, phase="received"),
            _ev(session_id, name, at if closed_at is None else closed_at, phase="completed")]


def test_received_and_completed_tool_calls_and_prompts_are_counted_once(monkeypatch):
    events = [
        *_twice("claude-a", PROMPT, B + 10),
        *_twice("claude-a", TOOL, B + 20),
        *_twice("claude-a", TOOL, B + 30, closed_at=B + 330),  # closed in the next cell
        *_twice("claude-ended", PROMPT, B + 40),
        *_twice("claude-ended", TOOL, B + 50),
        *_twice("claude-a", STOP, B + 60),
    ]
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)

    activity = history.build_activity(events, {"a": B - 900}, B + 450, 2)

    assert (activity.totals.tool_calls, activity.totals.prompts) == (3, 2)
    assert _calls(activity, "a") == [2, 0]


@pytest.mark.parametrize("phase", ["completed", "Received", "", None, 5, ["received"]])
def test_tool_call_or_prompt_reported_with_any_other_phase_is_not_counted(monkeypatch, phase):
    events = [_ev("claude-a", TOOL, B, phase=phase), _ev("claude-a", PROMPT, B, phase=phase)]
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 1)

    assert (activity.totals.tool_calls, activity.totals.prompts) == (0, 0)
    assert _calls(activity, "a") == [0]


def test_lines_without_a_phase_are_still_counted(monkeypatch):
    events = [_ev("claude-a", PROMPT, B), _ev("claude-a", TOOL, B + 10), _ev("claude-a", TOOL, B + 20)]
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)

    activity = history.build_activity(events, {"a": B - 900}, B + 150, 1)

    assert (activity.totals.tool_calls, activity.totals.prompts) == (2, 1)
    assert _calls(activity, "a") == [2]


def test_mixed_log_keeps_its_other_figures(monkeypatch):
    # Older lines without a phase, then lines that come in pairs. Adding the
    # "completed" half of each pair changes nothing at all.
    received = [
        _ev("claude-a", PROMPT, B),
        _ev("claude-a", TOOL, B + 10),
        _ev("claude-a", PERMISSION, B + 20),
        _ev("claude-a", TOOL, B + 80, phase="received"),
        _ev("claude-a", NOTIFICATION, B + 90, phase="received"),
        _ev("claude-a", STOP, B + 320, phase="received"),
        _ev("claude-b", PROMPT, B + 330, phase="received"),
    ]
    paired = received[:3] + [
        received[3], _ev("claude-a", TOOL, B + 85, phase="completed"),
        received[4], _ev("claude-a", NOTIFICATION, B + 90, phase="completed"),
        received[5], _ev("claude-a", STOP, B + 320, phase="completed"),
        received[6], _ev("claude-b", PROMPT, B + 330, phase="completed"),
    ]
    started = {"a": B - 900, "b": B - 900}
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)

    activity = history.build_activity(paired, started, B + 450, 2)

    assert activity == history.build_activity(received, started, B + 450, 2)
    assert (activity.totals.tool_calls, activity.totals.prompts) == (2, 2)
    # Waits: B+20..B+80 (permission), then B+90..B+320 (notification).
    assert (activity.totals.waited_seconds, activity.totals.longest_wait_seconds) == (290.0, 230.0)
    assert _states(activity, "a") == [sessions.NEEDS_INPUT, sessions.IDLE]
    assert _states(activity, "b") == [sessions.IDLE, sessions.RUNNING]


def test_poll_of_a_paired_log_counts_each_tool_call_once():
    _current().write_text(
        _line("claude-a", 1, phase="received") + _line("claude-a", 1, phase="completed")
        + _line("claude-a", 2, phase="received") + _line("claude-a", 2, phase="completed")
    )
    at = datetime(2026, 11, 30, 10, 0, 1, tzinfo=timezone.utc).timestamp()

    activity = history.Reader().activity({"a": None}, at + 60, 1)

    assert activity.lanes["a"] == (history.Cell(sessions.RUNNING, 2),)
    assert activity.totals.tool_calls == 2


# --- awkward input ---------------------------------------------------------------------------------


def test_out_of_order_and_extreme_times_do_not_raise(monkeypatch):
    monkeypatch.setattr(history, "local_midnight", lambda moment: B - 3600)
    events = [
        _ev("claude-a", PERMISSION, B + 100),
        _ev("claude-a", STOP, B + 50),  # earlier than the wait's start: counts as zero
        _ev("claude-a", TOOL, -1e300),
        _ev("claude-a", PERMISSION, 1e300),
        _ev("claude-a", TOOL, 0.0),
        _ev("claude-a", NOTIFICATION, B + 10),
    ]

    activity = history.build_activity(events, {"a": B - 900, "b": -1e300, "c": 1e300}, B + 150, 3)

    assert all(len(lane) == 3 for lane in activity.lanes.values())
    assert activity.lanes["c"] == (_none_cell(),) * 3
    assert activity.totals.partial is False
    # The wait from 1e300 ends at 0.0: negative, so zero. The last one is open
    # from B+10 to now.
    assert activity.totals.waited_seconds == 140.0


def test_out_of_order_events_do_not_count_a_cell_twice():
    events = [_ev("a", PERMISSION, B), _ev("a", STOP, B + 100), _ev("a", TOOL, B + 50)]

    activity = history.build_activity(events, {"a": B - 900}, B + 180, 1)

    # needs_input covers B..B+100. The step back to B+50 does not give
    # B+50..B+100 to running a second time: running has 80 s, not 130 s.
    assert _states(activity, "a") == [sessions.NEEDS_INPUT]


def test_build_activity_reads_no_files(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a file was opened")

    monkeypatch.setattr(history, "open", refuse, raising=False)

    activity = history.build_activity([_ev("a", TOOL, B)], {"a": B - 900}, B + 150, 2)

    assert _calls(activity, "a") == [0, 1]


# --- reader -------------------------------------------------------------------------------------------


def test_reader_activity_is_none_when_the_log_cannot_be_read():
    assert history.Reader().activity({"a": None}, NOW, 3) is None


def test_reader_activity_builds_from_polled_events():
    _current().write_text(_line("claude-a", 1) + _line("claude-a", 2))
    at = datetime(2026, 11, 30, 10, 0, 1, tzinfo=timezone.utc).timestamp()

    activity = history.Reader().activity({"a": None}, at + 60, 1)

    assert activity.lanes["a"] == (history.Cell(sessions.RUNNING, 2),)
    assert activity.totals.tool_calls == 2
