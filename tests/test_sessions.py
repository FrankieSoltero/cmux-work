"""Tests for cmuxwork.sessions.

Every test runs against hand-written synthetic fixtures. The real `ps` and
`lsof` are never run (the autouse fixture replaces both seams with functions
that fail the test), and the cmux records directory points at a temp dir.
"""
import base64
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cmuxwork import sessions
from cmuxwork.sessions import Proc

FIXTURES = Path(__file__).parent / "fixtures"


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not run the real ps/lsof")


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("CMUX_WORK_CMUXTERM_DIR", str(tmp_path))
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)


@pytest.fixture
def fixture_ps(monkeypatch):
    text = (FIXTURES / "ps.txt").read_text()
    monkeypatch.setattr(sessions, "run_ps", lambda: text)


def _table():
    return sessions.process_table()


# --- etime -----------------------------------------------------------------


def test_etime_mm_ss():
    assert sessions.parse_etime("01:29") == 89


def test_etime_hh_mm_ss():
    assert sessions.parse_etime("02:00:40") == 7240


def test_etime_days():
    assert sessions.parse_etime("09-18:12:44") == 843164


# --- process table -----------------------------------------------------------


def test_process_table_parses_ps_output(fixture_ps):
    table = _table()
    by_pid = {p.pid: p for p in table}
    assert len(table) == 13
    assert by_pid[1002] == Proc(pid=1002, ppid=800, elapsed_seconds=89, tty="ttys001", command="claude",
                                pgid=1002, tpgid=1002)
    assert by_pid[1].tty is None
    # No controlling terminal: macOS prints tpgid 0, which means "none".
    assert (by_pid[1].pgid, by_pid[1].tpgid) == (1, None)
    # The pane's shell is in its own group while Claude holds the foreground.
    assert (by_pid[800].pgid, by_pid[800].tpgid) == (800, 1002)
    assert by_pid[1].elapsed_seconds == 843164
    assert by_pid[3001].elapsed_seconds == 93784
    assert by_pid[3001].command == "/usr/local/bin/claude --resume sess-synthetic"
    assert by_pid[900].command == "/Applications/Synthetic Editor.app/Contents/MacOS/Electron"


def test_process_table_strips_dev_prefix_and_skips_malformed(monkeypatch):
    text = "  42   1  42  42 00:01 /dev/ttys007 claude\n\nnot a process line\n 43 1 43 43 bad ttys001 x\n"
    monkeypatch.setattr(sessions, "run_ps", lambda: text)
    assert _table() == [Proc(pid=42, ppid=1, elapsed_seconds=1, tty="ttys007", command="claude",
                             pgid=42, tpgid=42)]


def test_proc_group_fields_default_to_none():
    # Constructors written before the group columns existed keep working.
    proc = Proc(7, 1, 5, "ttys001", "vim")
    assert (proc.pgid, proc.tpgid) == (None, None)


@pytest.mark.parametrize("tpgid_text", ["0", "-1"])
def test_process_table_tpgid_without_terminal_is_none(monkeypatch, tpgid_text):
    monkeypatch.setattr(sessions, "run_ps", lambda: f"  9  1  9 {tpgid_text} 00:05 ?? daemon --x\n")
    assert _table() == [Proc(pid=9, ppid=1, elapsed_seconds=5, tty=None, command="daemon --x",
                             pgid=9, tpgid=None)]


def test_process_table_unparseable_group_fields_are_none(monkeypatch):
    # An unreadable group is unknown, not a reason to drop the process: the
    # stop guard must still see it (and counts an unknown group as foreground).
    monkeypatch.setattr(sessions, "run_ps", lambda: " 10 1 x ? 00:05 ttys002 npm run dev\n")
    assert _table() == [Proc(pid=10, ppid=1, elapsed_seconds=5, tty="ttys002",
                             command="npm run dev", pgid=None, tpgid=None)]


def test_run_ps_uses_exact_argv(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="out", stderr="")

    monkeypatch.undo()  # restore the real seams; subprocess.run is faked below
    monkeypatch.setattr(sessions.subprocess, "run", fake_run)
    assert sessions.run_ps() == "out"
    assert calls[0][0] == ["ps", "-Ao", "pid=,ppid=,pgid=,tpgid=,etime=,tty=,command="]
    assert not calls[0][1].get("shell")


def test_ms_run_ps_replaces_undecodable_bytes(monkeypatch):
    # Final review item 14: a command line that is not UTF-8 must not make the
    # process table unreadable. A child prints such a line in place of `ps`.
    import sys
    monkeypatch.undo()  # restore the real seams
    line = b" 10 1 10 10 00:05 ttys002 caf\xe9 --x\n"
    monkeypatch.setattr(sessions, "PS_ARGV",
                        [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({line!r})"])
    assert sessions.process_table() == [Proc(pid=10, ppid=1, elapsed_seconds=5, tty="ttys002",
                                             command="caf\ufffd --x", pgid=10, tpgid=10)]


def test_run_lsof_uses_exact_argv(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="p7\nfcwd\nn/x\n", stderr="")

    monkeypatch.undo()
    monkeypatch.setattr(sessions.subprocess, "run", fake_run)
    assert sessions.run_lsof(7) == "p7\nfcwd\nn/x\n"
    assert calls[0][0] == ["lsof", "-a", "-d", "cwd", "-p", "7", "-Fn"]
    assert not calls[0][1].get("shell")


# --- load_sessions -----------------------------------------------------------

DEAD_PIDS = {1009}


def _at(second: int) -> float:
    return datetime(2026, 11, 30, 10, 0, second, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def records(tmp_path, monkeypatch):
    """Copy the store and events fixtures into the temp cmuxterm dir."""
    shutil.copy(FIXTURES / "hook_sessions.json", tmp_path / "claude-hook-sessions.json")
    shutil.copy(FIXTURES / "events.jsonl", tmp_path / "events.jsonl")
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: pid not in DEAD_PIDS)
    return tmp_path


def _loaded():
    return {s.session_id: s for s in sessions.load_sessions()}


def test_latest_event_stop(records):
    s = _loaded()["sess-idle"]
    assert (s.state, s.last_event_at) == ("idle", _at(11))
    assert s.workspace_id == "WS-0001"
    assert s.surface_id == "SURF-0001"
    assert s.cwd == Path("/synthetic/code/alpha")
    assert s.pid == 1001


def test_latest_event_pretooluse(records):
    s = _loaded()["sess-running"]
    assert (s.state, s.last_event_at) == ("running", _at(12))


def test_permission_request(records):
    s = _loaded()["sess-perm"]
    assert (s.state, s.last_event_at) == ("needs_input", _at(13))


def test_notification_while_running(records):
    s = _loaded()["sess-notify-running"]
    assert (s.state, s.last_event_at) == ("needs_input", _at(14))


def test_notification_while_idle(records):
    s = _loaded()["sess-notify-idle"]
    assert s.state == "idle"


def test_resumed_after_permission(records):
    s = _loaded()["sess-resumed"]
    assert (s.state, s.last_event_at) == ("running", _at(16))


def test_unknown_event_name(records):
    s = _loaded()["sess-unknown"]
    assert (s.state, s.last_event_at) == ("idle", _at(9))


def test_store_entry_without_events(records):
    s = _loaded()["sess-store-only"]
    assert (s.state, s.last_event_at) == ("idle", 1796031234.5)


def test_events_without_store_entry(records):
    assert "sess-ghost" not in _loaded()


def test_dead_pid(records):
    assert "sess-dead" not in _loaded()


def test_store_pid_missing(records):
    s = _loaded()["sess-nopid"]
    assert s.pid is None
    assert s.surface_id is None
    assert (s.state, s.last_event_at) == ("idle", _at(18))


def test_malformed_lines(records):
    # The fixture ends with a truncated Stop for sess-running and a Stop with
    # no payload; both must be skipped, leaving sess-running running.
    loaded = _loaded()
    assert loaded["sess-running"].state == "running"
    assert set(loaded) == {
        "sess-idle", "sess-running", "sess-perm", "sess-notify-running",
        "sess-notify-idle", "sess-resumed", "sess-unknown", "sess-store-only",
        "sess-nopid",
    }


def _event_line(name: str, second: int, session_id: str) -> str:
    return (
        f'{{"name": "{name}", "occurred_at": "2026-11-30T10:01:{second:02d}Z", '
        f'"workspace_id": "WS-0008", "payload": {{"_source": "claude", "session_id": "{session_id}"}}}}\n'
    )


def _only_store_only_events(records, *lines):
    (records / "events.jsonl").write_text("".join(lines))
    return _loaded()["sess-store-only"]


def test_prefixed_event_id_matches(records):
    # cmux writes the store's sessionId with a `claude-` prefix in events.
    s = _only_store_only_events(
        records, _event_line("agent.hook.PreToolUse", 5, "claude-sess-store-only")
    )
    assert (s.state, s.last_event_at) == ("running", _at(0) + 65)


def test_bare_event_id_still_matches(records):
    s = _only_store_only_events(
        records, _event_line("agent.hook.PreToolUse", 6, "sess-store-only")
    )
    assert (s.state, s.last_event_at) == ("running", _at(0) + 66)


def test_other_prefix_does_not_match(records):
    s = _only_store_only_events(
        records,
        _event_line("agent.hook.PreToolUse", 7, "codex-sess-store-only"),
        _event_line("agent.hook.PreToolUse", 8, "claude-claude-sess-store-only"),
        _event_line("agent.hook.PreToolUse", 9, "xsess-store-only"),
    )
    assert (s.state, s.last_event_at) == ("idle", 1796031234.5)


def test_fixture_uses_prefixed_and_bare_ids():
    text = (FIXTURES / "events.jsonl").read_text()
    assert '"session_id": "claude-sess-' in text
    assert '"session_id": "sess-nopid"' in text
    assert '"session_id": "codex-sess-store-only"' in text


# --- cmux 0.65.2 event ids: `cmux-feed-v1:<base64 agent>:<base64 session id>` ---

# The example from Docs/cmux-facts.md: its parts decode to `claude` and
# `11111111-2222-4333-8444-555555555555`.
FEED_EXAMPLE = "cmux-feed-v1:Y2xhdWRl:MTExMTExMTEtMjIyMi00MzMzLTg0NDQtNTU1NTU1NTU1NTU1"
FEED_EXAMPLE_ID = "11111111-2222-4333-8444-555555555555"


def _b64(text: str | bytes, padded: bool = False) -> str:
    raw = text.encode("utf-8") if isinstance(text, str) else text
    encoded = base64.b64encode(raw).decode("ascii")
    return encoded if padded else encoded.rstrip("=")


def _feed_id(session_id: str | bytes, agent: str = "claude", padded: bool = False) -> str:
    return f"cmux-feed-v1:{_b64(agent, padded)}:{_b64(session_id, padded)}"


def test_feed_example_names_its_store_session():
    assert sessions._store_session_id(FEED_EXAMPLE, {FEED_EXAMPLE_ID: None}) == FEED_EXAMPLE_ID


@pytest.mark.parametrize("event_id, expected", [
    ("sess-a", "sess-a"),  # bare id
    ("claude-sess-a", "sess-a"),  # cmux 0.64.4 form
    (_feed_id("sess-a"), "sess-a"),  # cmux 0.65.2 form
    # `sess-ab` needs `==` padding: accepted with it and without it.
    (_feed_id("sess-ab", padded=True), "sess-ab"),
    (_feed_id("sess-ab"), "sess-ab"),
    # `sess-abc` needs one `=`.
    (_feed_id("sess-abc", padded=True), "sess-abc"),
    (_feed_id("sess-abc"), "sess-abc"),
])
def test_store_session_id_reads_every_form(event_id, expected):
    known = {"sess-a": None, "sess-ab": None, "sess-abc": None}

    assert sessions._store_session_id(event_id, known) == expected


def test_feed_id_of_an_unknown_claude_session_names_no_store_session():
    assert sessions._store_session_id(_feed_id("sess-gone"), {"sess-a": None}) is None
    assert sessions.claude_session_id(_feed_id("sess-gone")) == "sess-gone"


@pytest.mark.parametrize("agent", ["codex", "Claude", "claude ", "claudex"])
def test_feed_id_of_another_agent_names_no_session(agent):
    event_id = _feed_id("sess-a", agent=agent)

    assert sessions._store_session_id(event_id, {"sess-a": None}) is None
    assert sessions.claude_session_id(event_id) is None


@pytest.mark.parametrize("event_id", [
    f"cmux-feed-v1:{_b64('claude')}",  # two parts
    f"cmux-feed-v1:{_b64('claude')}:{_b64('sess-a')}:{_b64('sess-a')}",  # four parts
    f"cmux-feed-v1::{_b64('sess-a')}",  # empty agent part
    f"cmux-feed-v1:{_b64('claude')}:",  # empty id part
    f"cmux-feed-v1:{_b64('claude')}:==",  # only padding
    f":{_b64('claude')}:{_b64('sess-a')}",  # empty version part
    f"cmux-feed-v2:{_b64('claude')}:{_b64('sess-a')}",  # another version
    f"cmux-feed-v1:{_b64('claude')}:sess a!",  # not base64
    f"cmux-feed-v1:{_b64('claude')}:c2Vzcy1h-_",  # URL-safe alphabet
    f"cmux-feed-v1:{_b64('claude')}:c",  # a length base64 never has
    f"cmux-feed-v1:{_b64('claude')}:c2Vzé",  # not ASCII
    f"cmux-feed-v1:{_b64('claude')}:{_b64(bytes([0xff, 0xfe, 0x73]))}",  # not UTF-8
    f"cmux-feed-v1:{_b64(bytes([0xff, 0xfe]))}:{_b64('sess-a')}",  # agent not UTF-8
    pytest.param(_feed_id("s" * 1_000_000), id="very-long-id"),
    pytest.param("cmux-feed-v1:" + ":" * 100_000, id="many-separators"),
    pytest.param("", id="empty"),
])
def test_malformed_feed_id_names_no_session_and_does_not_raise(event_id):
    assert sessions._store_session_id(event_id, {"sess-a": None}) is None


def test_long_feed_id_of_claude_is_still_only_an_unknown_session():
    # A very long id decodes; it is simply not a store session.
    assert sessions.claude_session_id(_feed_id("s" * 1_000_000)) == "s" * 1_000_000


@pytest.mark.parametrize("event_id", ["sess-a", "codex-sess-a", "xclaude-sess-a", ""])
def test_claude_session_id_is_none_for_bare_and_other_prefixes(event_id):
    assert sessions.claude_session_id(event_id) is None


def test_claude_session_id_of_the_old_form_is_the_rest_of_the_id():
    assert sessions.claude_session_id("claude-sess-a") == "sess-a"
    assert sessions.claude_session_id("claude-") == ""


def test_feed_events_set_the_session_state(records):
    s = _only_store_only_events(
        records,
        _event_line("agent.hook.UserPromptSubmit", 5, _feed_id("sess-store-only")),
        _event_line("agent.hook.PreToolUse", 6, _feed_id("sess-store-only")),
    )

    assert (s.state, s.last_event_at) == ("running", _at(0) + 66)


def test_feed_events_of_another_agent_do_not_change_the_session(records):
    s = _only_store_only_events(
        records, _event_line("agent.hook.PreToolUse", 5, _feed_id("sess-store-only", agent="codex"))
    )

    assert (s.state, s.last_event_at) == ("idle", 1796031234.5)


def test_log_spanning_the_cmux_update_is_one_session(records):
    # Events before the update use `claude-<id>`, those after it the feed form.
    old, new = "claude-sess-store-only", _feed_id("sess-store-only")
    (records / "events.jsonl").write_text(
        _event_line("agent.hook.PreToolUse", 5, old)
        + _event_line("agent.hook.PermissionRequest", 6, old)
        + _event_line("agent.hook.UserPromptSubmit", 7, new)
    )

    loaded = [s for s in sessions.load_sessions() if s.session_id == "sess-store-only"]

    assert [(s.state, s.last_event_at) for s in loaded] == [("running", _at(0) + 67)]


def test_missing_store_file(records):
    (records / "claude-hook-sessions.json").unlink()
    assert sessions.load_sessions() == []


def test_missing_events_file(records):
    (records / "events.jsonl").unlink()
    assert sessions.load_sessions() == []


def test_events_read_only_from_last_4_mib(records):
    # An early PreToolUse for sess-store-only, then over 4 MiB of other lines:
    # the early event is outside the window and must not be applied.
    early = (
        '{"name": "agent.hook.PreToolUse", "occurred_at": "2026-11-30T10:00:30Z", '
        '"workspace_id": "WS-0008", "payload": {"session_id": "sess-store-only"}}\n'
    )
    filler = '{"name": "agent.hook.Other", "payload": {"session_id": "nobody"}}\n'
    padding = filler * (5 * 1024 * 1024 // len(filler))
    tail = (FIXTURES / "events.jsonl").read_text()
    (records / "events.jsonl").write_text(early + padding + tail)
    loaded = _loaded()
    assert (loaded["sess-store-only"].state, loaded["sess-store-only"].last_event_at) == (
        "idle", 1796031234.5,
    )
    assert loaded["sess-running"].state == "running"



def test_events_discard_first_partial_line(records):
    # The 4 MiB window starts in the middle of a line whose remainder happens
    # to be a valid event; that cut line must be discarded, not applied.
    cut_event = (
        '{"name": "agent.hook.PreToolUse", "occurred_at": "2026-11-30T10:00:30Z", '
        '"workspace_id": "WS-0008", "payload": {"session_id": "sess-store-only"}}\n'
    )
    tail = (FIXTURES / "events.jsonl").read_text()
    window = sessions.EVENTS_TAIL_BYTES
    spaces = window - len(cut_event) - len(tail) - 1
    content = "GARBAGE-PREFIX" + cut_event + " " * spaces + "\n" + tail
    (records / "events.jsonl").write_text(content)
    assert len(content.encode()) - window == len("GARBAGE-PREFIX")
    loaded = _loaded()
    assert (loaded["sess-store-only"].state, loaded["sess-store-only"].last_event_at) == (
        "idle", 1796031234.5,
    )
    assert loaded["sess-running"].state == "running"



def test_unicode_line_separator_inside_a_payload_keeps_the_event(records):
    # JSON encoders leave U+2028, U+2029 and U+0085 unescaped inside strings;
    # only "\n" ends an events line. Splitting on them would drop this
    # UserPromptSubmit and leave a running session showing as idle.
    prompt = (
        '{"name": "agent.hook.UserPromptSubmit", "occurred_at": "2026-11-30T10:01:40Z", '
        '"workspace_id": "WS-0008", "payload": {"session_id": "claude-sess-store-only", '
        '"prompt": "one\u2028two\u2029three\u0085four"}}\n'
    )
    s = _only_store_only_events(records, prompt)
    assert (s.state, s.last_event_at) == ("running", _at(0) + 100)


# --- PermissionRequest phases --------------------------------------------------
# cmux logs each permission request twice under the same name: `phase:
# received` when the dialog appears, then `phase: completed` with a `result`
# when its own hook stops waiting, 120 s later, answered or not. Only the
# first means the session is waiting on the user.

_NO_PHASE = object()
STORE_ONLY_UPDATED_AT = 1796031234.5


def _hook_line(name: str, offset: int, payload_extra: dict | None = None) -> str:
    """One events line for sess-store-only, `offset` seconds after 10:00:00Z."""
    moment = datetime(2026, 11, 30, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=offset)
    payload = {"_source": "claude", "session_id": "claude-sess-store-only"}
    payload.update(payload_extra or {})
    event = {
        "name": name,
        "occurred_at": moment.isoformat().replace("+00:00", "Z"),
        "workspace_id": "WS-0008",
        "payload": payload,
    }
    return json.dumps(event) + "\n"


def _permission_line(offset: int, phase=_NO_PHASE) -> str:
    extra = {"hook_event_name": "PermissionRequest", "tool_name": "Bash"}
    if phase is not _NO_PHASE:
        extra["phase"] = phase
    if phase == "completed":
        extra["result"] = {"status": "timed_out"}
    return _hook_line("agent.hook.PermissionRequest", offset, extra)


def test_permission_request_received_needs_input(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _permission_line(11, "received"),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


def test_permission_request_without_phase_needs_input(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _permission_line(11),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


def test_permission_request_completed_after_stop_stays_idle(records):
    # The live defect: the dialog was answered, the turn ended, then cmux's
    # late `completed` record put the session back to needs_input.
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _permission_line(11, "received"),
        _hook_line("agent.hook.Stop", 25),
        _permission_line(131, "completed"),
    )
    assert (s.state, s.last_event_at) == ("idle", _at(25))


def test_permission_request_completed_after_approval_stays_running(records):
    s = _only_store_only_events(
        records,
        _permission_line(11, "received"),
        _hook_line("agent.hook.PreToolUse", 20),
        _permission_line(131, "completed"),
    )
    assert (s.state, s.last_event_at) == ("running", _at(20))


def test_permission_request_completed_while_dialog_open_still_needs_input(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _permission_line(11, "received"),
        _permission_line(131, "completed"),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


def test_permission_request_completed_as_first_event_has_no_effect(records):
    s = _only_store_only_events(records, _permission_line(131, "completed"))
    assert (s.state, s.last_event_at) == ("idle", STORE_ONLY_UPDATED_AT)


@pytest.mark.parametrize("phase", [5, 1.5, ["received"], {"x": 1}, None, True, ""])
def test_permission_request_phase_of_wrong_type_has_no_effect(records, phase):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _permission_line(11, "received"),
        _hook_line("agent.hook.Stop", 25),
        _permission_line(131, phase),
    )
    assert (s.state, s.last_event_at) == ("idle", _at(25))


@pytest.mark.parametrize("phase", [5, ["received"], None])
def test_permission_request_phase_of_wrong_type_as_first_event(records, phase):
    s = _only_store_only_events(records, _permission_line(131, phase))
    assert (s.state, s.last_event_at) == ("idle", STORE_ONLY_UPDATED_AT)


@pytest.mark.parametrize("payload", ['"received"', '["received"]', "null", "7"])
def test_permission_request_non_dict_payload_still_skipped(records, payload):
    line = (
        '{"name": "agent.hook.PermissionRequest", "occurred_at": "2026-11-30T10:02:11Z", '
        f'"workspace_id": "WS-0008", "payload": {payload}}}\n'
    )
    s = _only_store_only_events(records, _hook_line("agent.hook.PreToolUse", 10), line)
    assert (s.state, s.last_event_at) == ("running", _at(10))


# --- the folder a session was started in (K27) ---------------------------------
# cmux's store entry holds `cwd`, which follows the session's shell tool when
# it runs `cd`, and `launchCommand.workingDirectory`, the folder the session
# was started in, which does not move. Session.cwd is the start folder.

_ABSENT = object()


def _launch_command(working_directory=_ABSENT) -> dict:
    """A `launchCommand` object shaped like cmux's, synthetic values."""
    command = {
        "arguments": ["--session-id", "sess-synthetic", "--permission-mode", "auto"],
        "capturedAt": 1796029000.0,
        "executablePath": "/synthetic/bin/claude",
        "launcher": "claude",
        "source": "terminal",
    }
    if working_directory is not _ABSENT:
        command["workingDirectory"] = working_directory
    return command


def _store_entry(session_id: str, cwd=_ABSENT, launch_command=_ABSENT, pid: int = 2101) -> dict:
    entry = {
        "sessionId": session_id,
        "pid": pid,
        "surfaceId": "SURF-0101",
        "workspaceId": "WS-0101",
        "startedAt": 1796029000.0,
        "updatedAt": 1796030000.0,
        "lastSubtitle": "Completed",
    }
    if cwd is not _ABSENT:
        entry["cwd"] = cwd
    if launch_command is not _ABSENT:
        entry["launchCommand"] = launch_command
    return entry


@pytest.fixture
def write_store(tmp_path, monkeypatch):
    """Write the given entries as cmux's store, with an empty events file."""
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)

    def write(*entries: dict) -> dict[str, sessions.Session]:
        store = {"version": 1, "sessions": {e["sessionId"]: e for e in entries}}
        (tmp_path / "claude-hook-sessions.json").write_text(json.dumps(store))
        (tmp_path / "events.jsonl").write_text("")
        return _loaded()

    return write


def test_ms_cwd_is_the_launch_folder_after_a_cd(write_store):
    # The live defect (W1, K26): the main session ran `cd .git`; the store's
    # `cwd` moved there while its launch folder stayed the project folder.
    loaded = write_store(_store_entry(
        "sess-main",
        cwd="/synthetic/code/scratch/.git",
        launch_command=_launch_command("/synthetic/code/scratch"),
    ))
    assert loaded["sess-main"].cwd == Path("/synthetic/code/scratch")


def test_ms_cwd_without_launch_command_is_the_recorded_cwd(write_store):
    loaded = write_store(_store_entry("sess-old", cwd="/synthetic/code/scratch/src"))
    assert loaded["sess-old"].cwd == Path("/synthetic/code/scratch/src")


@pytest.mark.parametrize("launch_command", ["/synthetic/code/scratch", ["/synthetic/code/scratch"], None])
def test_ms_cwd_launch_command_of_wrong_shape_falls_back(write_store, launch_command):
    loaded = write_store(_store_entry(
        "sess-x", cwd="/synthetic/code/scratch/.git", launch_command=launch_command,
    ))
    assert loaded["sess-x"].cwd == Path("/synthetic/code/scratch/.git")


@pytest.mark.parametrize(
    "working_directory",
    [_ABSENT, 7, 1.5, None, True, ["/synthetic/code/scratch"], {"path": "/x"}, "", "   ", "\t\n",
     "synthetic/code/scratch", "./scratch", "~/scratch"],
)
def test_ms_cwd_unusable_working_directory_falls_back(write_store, working_directory):
    loaded = write_store(_store_entry(
        "sess-x",
        cwd="/synthetic/code/scratch/.git",
        launch_command=_launch_command(working_directory),
    ))
    assert loaded["sess-x"].cwd == Path("/synthetic/code/scratch/.git")


@pytest.mark.parametrize("cwd", [_ABSENT, None, 7, ["/synthetic/code/scratch"]])
def test_ms_launch_folder_kept_when_cwd_is_unusable(write_store, cwd):
    # A live session whose recorded `cwd` is missing or of the wrong type but
    # whose launch folder is usable is a real session: it is kept, at its
    # launch folder.
    loaded = write_store(_store_entry(
        "sess-x", cwd=cwd, launch_command=_launch_command("/synthetic/code/scratch"),
    ))
    assert loaded["sess-x"].cwd == Path("/synthetic/code/scratch")


@pytest.mark.parametrize("working_directory", [_ABSENT, "", "relative/path", None])
def test_ms_entry_without_any_usable_folder_is_still_skipped(write_store, working_directory):
    loaded = write_store(
        _store_entry("sess-x", launch_command=_launch_command(working_directory)),
        _store_entry("sess-y", cwd=None),
        _store_entry("sess-ok", cwd="/synthetic/code/scratch"),
    )
    assert set(loaded) == {"sess-ok"}


def test_ms_launch_folder_does_not_keep_a_dead_session(write_store, monkeypatch):
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: pid != 2109)
    loaded = write_store(
        _store_entry("sess-dead", cwd="/synthetic/code/scratch/.git",
                     launch_command=_launch_command("/synthetic/code/scratch"), pid=2109),
        _store_entry("sess-live", cwd="/synthetic/code/scratch/.git",
                     launch_command=_launch_command("/synthetic/code/scratch")),
    )
    assert set(loaded) == {"sess-live"}


def test_ms_roles_follow_the_launch_folder_not_the_shell(write_store, tmp_path):
    # Through the public functions board, stop and workspace use: a main
    # session that moved into a sub-folder is still `main`, and a worker that
    # moved into a sub-folder of its worktree is still that worker.
    from cmuxwork import workers

    project = tmp_path / "Scratch Project"
    worktree = workers.worktree_path("Scratch Project", project, "w2")
    (project / ".git").mkdir(parents=True)
    (worktree / "src").mkdir(parents=True)

    loaded = write_store(
        _store_entry("sess-main", cwd=str(project / ".git"),
                     launch_command=_launch_command(str(project)), pid=2101),
        _store_entry("sess-w2", cwd=str(worktree / "src"),
                     launch_command=_launch_command(str(worktree)), pid=2102),
    )
    assert workers.role_of("Scratch Project", project, loaded["sess-main"].cwd) == workers.MAIN
    assert workers.role_of("Scratch Project", project, loaded["sess-w2"].cwd) == "w2"


# --- shared event rules and each session's start time ---------------------------
# The work history reads the events file with the same parsing and state rules
# as load_sessions, through their public names, and the dashboard needs each
# session's start time from the store's `startedAt`.


def test_event_rules_have_public_names_bound_to_the_same_functions():
    assert sessions._parse_event is sessions.parse_event
    assert sessions._next_state is sessions.next_state


def test_started_at_from_the_store(write_store):
    loaded = write_store(_store_entry("sess-x", cwd="/synthetic/code/scratch"))
    assert loaded["sess-x"].started_at == 1796029000.0


def test_started_at_from_the_fixture_store(records):
    assert _loaded()["sess-idle"].started_at == 1796029000.0


@pytest.mark.parametrize("started_at", [_ABSENT, True, "x", 0, -5])
def test_started_at_unusable_is_none(write_store, started_at):
    # The store is untrusted file content: a start time that is missing, not a
    # number, or not after the epoch is unknown, and the session is still kept.
    entry = _store_entry("sess-x", cwd="/synthetic/code/scratch")
    del entry["startedAt"]
    if started_at is not _ABSENT:
        entry["startedAt"] = started_at
    loaded = write_store(entry)
    assert loaded["sess-x"].started_at is None


@pytest.mark.parametrize("started_at", [float("inf"), float("-inf"), float("nan")])
def test_started_at_not_finite_is_none(write_store, tmp_path, started_at):
    # Python's json reads `Infinity`, `-Infinity` and `NaN` in the store as
    # floats; none of them is a time, so the start time is unknown.
    entry = _store_entry("sess-x", cwd="/synthetic/code/scratch")
    entry["startedAt"] = started_at
    loaded = write_store(entry)
    assert f'"startedAt": {json.dumps(started_at)}' in (tmp_path / "claude-hook-sessions.json").read_text()
    assert loaded["sess-x"].started_at is None


def test_started_at_too_large_for_a_float_is_none(write_store, tmp_path):
    # Python's json reads a long run of digits as an int that no float can
    # hold; the start time is unknown and the session is still listed.
    entry = _store_entry("sess-x", cwd="/synthetic/code/scratch")
    entry["startedAt"] = 10 ** 400
    loaded = write_store(entry)
    assert '"startedAt": 1' + "0" * 400 + "," in (tmp_path / "claude-hook-sessions.json").read_text()
    assert loaded["sess-x"].started_at is None


def test_session_started_at_defaults_to_none():
    # Constructors written before the start time existed keep working.
    session = sessions.Session("sess-x", "WS-0101", None, Path("/synthetic/code/scratch"), None, "idle", 0.0)
    assert session.started_at is None


# --- every hook event is logged twice: only the first report counts --------------
# cmux logs each hook event under the same name with `payload.phase` "received",
# then again with "completed" when its own hook ends. Only the first is the
# event; one without a phase (older writers) counts as before.

_HOOK_NAMES = [
    "agent.hook.UserPromptSubmit", "agent.hook.PreToolUse", "agent.hook.Stop",
    "agent.hook.Notification", "agent.hook.PermissionRequest", "agent.hook.SessionStart",
]


def test_first_report_rule_has_a_public_name_bound_to_the_same_function():
    assert sessions._is_first_report is sessions.is_first_report


@pytest.mark.parametrize("payload, expected", [
    ({}, True),
    ({"phase": "received"}, True),
    ({"phase": "completed"}, False),
    ({"phase": "Received"}, False),
    ({"phase": ""}, False),
    ({"phase": None}, False),
    ({"phase": 5}, False),
    ({"phase": ["received"]}, False),
])
def test_is_first_report(payload, expected):
    assert sessions.is_first_report(payload) is expected


@pytest.mark.parametrize("name", _HOOK_NAMES)
def test_completed_event_of_any_hook_has_no_effect(records, name):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10, {"phase": "received"}),
        _hook_line(name, 20, {"phase": "completed"}),
    )
    assert (s.state, s.last_event_at) == ("running", _at(10))


# A SessionStart after a tool call has no effect at all, so it is left out
# here; its received and phase-less reports are compared in the session-start
# section.
@pytest.mark.parametrize("name", [n for n in _HOOK_NAMES if n != "agent.hook.SessionStart"])
def test_received_event_of_any_hook_counts_as_before(records, name):
    with_phase = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line(name, 20, {"phase": "received"}),
    )
    without_phase = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line(name, 20),
    )
    assert (with_phase.state, with_phase.last_event_at) == (
        without_phase.state, without_phase.last_event_at,
    )
    assert with_phase.last_event_at == _at(20)


def test_completed_pretooluse_after_a_notification_still_needs_input(records):
    # A case the old rule got wrong (not what the live check saw: there the
    # Notification was the last event): if cmux closes out the tool call
    # that asked for permission after the Notification, that record must not
    # make the session look as if it were running again.
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10, {"phase": "received"}),
        _hook_line("agent.hook.Notification", 11, {"phase": "received"}),
        _hook_line("agent.hook.Notification", 11, {"phase": "completed"}),
        _hook_line("agent.hook.PreToolUse", 12, {"phase": "completed"}),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


@pytest.mark.parametrize("phase", [5, None, ["received"], ""])
def test_pretooluse_with_a_phase_of_the_wrong_type_has_no_effect(records, phase):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line("agent.hook.Notification", 11),
        _hook_line("agent.hook.PreToolUse", 12, {"phase": phase}),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


# --- a session that has started again (`SessionStart`) ---------------------------
# Seen on cmux 0.65.2: a session blocked on a permission prompt, then, when the
# user went back to its pane, `SubagentStop` and `SessionStart` (each received,
# then completed). Whatever the session waited on is gone once it starts again.
# Claude Code also logs a `SessionStart` when it compacts a long conversation in
# the middle of a turn, so a session start ends a wait but does not stop a run.

@pytest.mark.parametrize("payload", [{"phase": "received"}, {}], ids=["received", "no-phase"])
@pytest.mark.parametrize("state, expected", [
    (sessions.RUNNING, None),
    (sessions.NEEDS_INPUT, sessions.IDLE),
    (sessions.IDLE, sessions.IDLE),
])
def test_session_start_ends_a_wait_but_not_a_run(state, expected, payload):
    assert sessions.next_state(state, "agent.hook.SessionStart", payload) == expected


@pytest.mark.parametrize("state", [sessions.RUNNING, sessions.NEEDS_INPUT, sessions.IDLE])
def test_completed_session_start_has_no_effect_in_any_state(state):
    assert sessions.next_state(state, "agent.hook.SessionStart", {"phase": "completed"}) is None


def test_session_start_while_running_leaves_state_and_time(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line("agent.hook.SessionStart", 20),
    )
    assert (s.state, s.last_event_at) == ("running", _at(10))


def test_session_start_while_idle_is_idle_at_its_time(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line("agent.hook.Stop", 12),
        _hook_line("agent.hook.SessionStart", 20),
    )
    assert (s.state, s.last_event_at) == ("idle", _at(20))


# A compaction in the middle of a turn, as measured in the logs: the session's
# tool call just before the session start and its next one seconds after.
_COMPACTION = [
    _hook_line("agent.hook.PreToolUse", 10, {"phase": "received"}),
    _hook_line("agent.hook.PreToolUse", 10, {"phase": "completed"}),
    _hook_line("agent.hook.SessionStart", 11, {"phase": "received"}),
    _hook_line("agent.hook.SessionStart", 11, {"phase": "completed"}),
    _hook_line("agent.hook.PreToolUse", 13, {"phase": "received"}),
    _hook_line("agent.hook.PreToolUse", 13, {"phase": "completed"}),
]


@pytest.mark.parametrize("count, at", [(2, 10), (3, 10), (4, 10), (5, 13), (6, 13)])
def test_compaction_in_the_middle_of_a_turn_reads_running_throughout(records, count, at):
    s = _only_store_only_events(records, *_COMPACTION[:count])
    assert (s.state, s.last_event_at) == ("running", _at(at))


def test_session_start_after_a_notification_is_idle(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10, {"phase": "received"}),
        _hook_line("agent.hook.PreToolUse", 10, {"phase": "completed"}),
        _hook_line("agent.hook.Notification", 11, {"phase": "received"}),
        _hook_line("agent.hook.Notification", 11, {"phase": "completed"}),
        _hook_line("agent.hook.SubagentStop", 40, {"phase": "received"}),
        _hook_line("agent.hook.SubagentStop", 40, {"phase": "completed"}),
        _hook_line("agent.hook.SessionStart", 41, {"phase": "received"}),
        _hook_line("agent.hook.SessionStart", 41, {"phase": "completed"}),
    )
    assert (s.state, s.last_event_at) == ("idle", _at(41))


def test_completed_session_start_alone_has_no_effect(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.PreToolUse", 10),
        _hook_line("agent.hook.Notification", 11),
        _hook_line("agent.hook.SessionStart", 41, {"phase": "completed"}),
    )
    assert (s.state, s.last_event_at) == ("needs_input", _at(11))


def test_session_start_then_a_tool_call_is_running(records):
    s = _only_store_only_events(
        records,
        _hook_line("agent.hook.SessionStart", 10),
        _hook_line("agent.hook.PreToolUse", 20),
    )
    assert (s.state, s.last_event_at) == ("running", _at(20))


# --- cmux's own record of the session's state (`agentLifecycle`) ----------------
# cmux 0.65.2 keeps each session's state in its store entry. Where it says the
# session waits on the user or is running, that decides. Where it says idle, it
# ends a wait but does not stop a run. Anything else (`backgroundWorkPending`
# included) leaves the state the events gave.

# The events in the tail, and the state and time they give on their own.
_TAILS = {
    "no events": ((), ("idle", STORE_ONLY_UPDATED_AT)),
    "running": ((_hook_line("agent.hook.PreToolUse", 10),), ("running", _at(10))),
    "blocked": (
        (_hook_line("agent.hook.PreToolUse", 10), _hook_line("agent.hook.Notification", 11)),
        ("needs_input", _at(11)),
    ),
    "idle": (
        (_hook_line("agent.hook.PreToolUse", 10), _hook_line("agent.hook.Stop", 12)),
        ("idle", _at(12)),
    ),
}


def _with_lifecycle(records, lifecycle, lines):
    """sess-store-only with `agentLifecycle` set to `lifecycle` (unset for _ABSENT) and `lines` as events."""
    path = records / "claude-hook-sessions.json"
    store = json.loads(path.read_text())
    if lifecycle is not _ABSENT:
        store["sessions"]["sess-store-only"]["agentLifecycle"] = lifecycle
    path.write_text(json.dumps(store))
    return _only_store_only_events(records, *lines)


def test_lifecycle_constants():
    assert (sessions.LIFECYCLE_RUNNING, sessions.LIFECYCLE_NEEDS_INPUT, sessions.LIFECYCLE_IDLE) == (
        "running", "needsInput", "idle",
    )


@pytest.mark.parametrize("tail", list(_TAILS))
def test_lifecycle_needs_input_wins_over_the_events(records, tail):
    lines, (_state, at) = _TAILS[tail]
    s = _with_lifecycle(records, "needsInput", lines)
    assert (s.state, s.last_event_at, s.lifecycle) == ("needs_input", at, "needsInput")


@pytest.mark.parametrize("tail", list(_TAILS))
def test_lifecycle_running_wins_over_the_events(records, tail):
    lines, (_state, at) = _TAILS[tail]
    s = _with_lifecycle(records, "running", lines)
    assert (s.state, s.last_event_at, s.lifecycle) == ("running", at, "running")


@pytest.mark.parametrize("tail, expected", [
    ("running", "running"),
    ("blocked", "idle"),
    ("idle", "idle"),
    ("no events", "idle"),
])
def test_lifecycle_idle_ends_a_wait_but_not_a_run(records, tail, expected):
    lines, (_state, at) = _TAILS[tail]
    s = _with_lifecycle(records, "idle", lines)
    assert (s.state, s.last_event_at, s.lifecycle) == (expected, at, "idle")


@pytest.mark.parametrize("tail", list(_TAILS))
def test_lifecycle_background_work_pending_leaves_the_event_state(records, tail):
    # Seen on cmux 0.65.2: the turn has ended, but background agents still make
    # tool calls, logged under the session's id. The events decide.
    lines, expected = _TAILS[tail]
    s = _with_lifecycle(records, "backgroundWorkPending", lines)
    assert (s.state, s.last_event_at, s.lifecycle) == (*expected, "backgroundWorkPending")


@pytest.mark.parametrize("lifecycle", ["", "NeedsInput", "Running", "Idle"])
@pytest.mark.parametrize("tail", list(_TAILS))
def test_other_lifecycle_strings_leave_the_event_state(records, tail, lifecycle):
    lines, expected = _TAILS[tail]
    s = _with_lifecycle(records, lifecycle, lines)
    assert (s.state, s.last_event_at) == expected
    assert s.lifecycle == lifecycle


@pytest.mark.parametrize("lifecycle", [
    _ABSENT, None, 5, 1.5, True, ["needsInput"], {"state": "running"}, ["idle"], {"idle": "idle"},
])
@pytest.mark.parametrize("tail", list(_TAILS))
def test_lifecycle_that_is_not_a_string_is_none_and_leaves_the_event_state(records, tail, lifecycle):
    lines, expected = _TAILS[tail]
    s = _with_lifecycle(records, lifecycle, lines)
    assert (s.state, s.last_event_at) == expected
    assert s.lifecycle is None


def test_fixture_store_has_no_lifecycle(records):
    # The older store shape: every session's state comes from the events alone.
    assert all(s.lifecycle is None for s in sessions.load_sessions())


def test_session_lifecycle_defaults_to_none():
    session = sessions.Session("sess-x", "WS-0101", None, Path("/synthetic/code/scratch"), None, "idle", 0.0)
    assert session.lifecycle is None


# --- the last message cmux recorded for the session (`lastBody`) -----------------
# The board shows it as what the session is doing when nothing better says so.


@pytest.mark.parametrize("body", [
    "Claude needs your permission",
    "Done.\nThe parser now reads both forms.",
    "\n  \nDone after a blank line",
    "  padded  ",
])
def test_last_body_string_with_text_is_kept_as_written(write_store, body):
    entry = _store_entry("sess-x", cwd="/synthetic/code/scratch")
    entry["lastBody"] = body
    assert write_store(entry)["sess-x"].last_body == body


@pytest.mark.parametrize("body", [_ABSENT, None, 5, True, ["Done"], {"text": "Done"}, "", "   ", "\n\t\n"])
def test_last_body_not_a_string_or_blank_is_none(write_store, body):
    entry = _store_entry("sess-x", cwd="/synthetic/code/scratch")
    if body is not _ABSENT:
        entry["lastBody"] = body
    assert write_store(entry)["sess-x"].last_body is None


def test_fixture_store_has_no_last_body(records):
    assert all(s.last_body is None for s in sessions.load_sessions())


def test_session_last_body_defaults_to_none():
    session = sessions.Session("sess-x", "WS-0101", None, Path("/synthetic/code/scratch"), None, "idle", 0.0)
    assert session.last_body is None


# --- pid_alive ---------------------------------------------------------------


def test_pid_alive_signal_zero(monkeypatch):
    sent = []
    monkeypatch.setattr(sessions.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    assert sessions.pid_alive(4242) is True
    assert sent == [(4242, 0)]


def test_pid_alive_missing_process(monkeypatch):
    def gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(sessions.os, "kill", gone)
    assert sessions.pid_alive(4242) is False


def test_pid_alive_permission_error_counts_as_alive(monkeypatch):
    def denied(pid, sig):
        raise PermissionError

    monkeypatch.setattr(sessions.os, "kill", denied)
    assert sessions.pid_alive(4242) is True


# --- tool_shells -------------------------------------------------------------


def test_tool_shell(fixture_ps):
    shells = sessions.tool_shells(1002)
    assert [p.pid for p in shells] == [2001]
    assert "/.claude/shell-snapshots/" in shells[0].command


def test_mcp_server_child(fixture_ps):
    table = _table()
    assert any(p.ppid == 1002 and "mcp-server" in p.command for p in table)
    assert all("mcp-server" not in p.command for p in sessions.tool_shells(1002, table))


def test_tool_shells_uses_given_table():
    # run_ps is forbidden here: passing the table must avoid calling it.
    table = [Proc(5, 4, 10, "ttys002", "/bin/zsh -c source /h/.claude/shell-snapshots/s.sh")]
    assert sessions.tool_shells(4, table) == table
    assert sessions.tool_shells(99, table) == []


# --- untracked_claude --------------------------------------------------------

LSOF_OUT = {
    3001: "p3001\nfcwd\nn/synthetic/code/kilo\n",
    3002: "p3002\nfcwd\nn/synthetic/code/lima\n",
}


@pytest.fixture
def fixture_lsof(monkeypatch):
    monkeypatch.setattr(sessions, "run_lsof", lambda pid: LSOF_OUT.get(pid, ""))


def _untracked(tracked=frozenset({1002})):
    return {u.pid: u for u in sessions.untracked_claude(set(tracked))}


def test_untracked_terminal_session(fixture_ps, fixture_lsof):
    found = _untracked()
    assert found[3001] == sessions.Untracked(
        pid=3001, cwd=Path("/synthetic/code/kilo"), elapsed_seconds=93784
    )


def test_untracked_extension_session(fixture_ps, fixture_lsof):
    found = _untracked()
    assert found[3002] == sessions.Untracked(
        pid=3002, cwd=Path("/synthetic/code/lima"), elapsed_seconds=600
    )


def test_untracked_ignores_non_claude_commands(fixture_ps, fixture_lsof):
    # `vim claude` and `claude-helper` are not Claude sessions.
    assert set(_untracked()) == {3001, 3002}


def test_nested_claude(fixture_ps, fixture_lsof):
    assert 3003 not in _untracked()


def test_tracked_pid(fixture_ps, fixture_lsof):
    assert 1002 not in _untracked()
    assert 1002 in _untracked(tracked=set())


def test_lsof_fails_raises(fixture_ps, monkeypatch):
    def boom(pid):
        raise subprocess.CalledProcessError(1, ["lsof"])

    monkeypatch.setattr(sessions, "run_lsof", boom)
    found = _untracked()
    assert found[3001].cwd is None
    assert found[3001].elapsed_seconds == 93784


def test_lsof_fails_oserror(fixture_ps, monkeypatch):
    def missing(pid):
        raise FileNotFoundError("lsof")

    monkeypatch.setattr(sessions, "run_lsof", missing)
    assert _untracked()[3002].cwd is None


def test_lsof_fails_returns_nothing(fixture_ps, monkeypatch):
    monkeypatch.setattr(sessions, "run_lsof", lambda pid: "")
    found = _untracked()
    assert found[3001].cwd is None
    assert set(found) == {3001, 3002}


# --- untracked_claude: interactive sessions only ------------------------------

EXT_CLAUDE = (
    "/Users/synthetic/.vscode/extensions/anthropic.claude-code-2.1.0-darwin-arm64"
    "/resources/native-binary/claude"
)


def _untracked_in(table):
    return {u.pid for u in sessions.untracked_claude(set(), table)}


def test_chrome_native_host_not_returned(fixture_lsof):
    table = [Proc(4001, 1, 30, None, "/Users/synthetic/.local/bin/claude --chrome-native-host")]
    assert _untracked_in(table) == set()


def test_ttyless_headless_child_not_returned(fixture_lsof):
    table = [
        Proc(4100, 1, 60, None, "node /opt/synthetic/orchestrator.js"),
        Proc(4002, 4100, 30, None,
             "claude --output-format stream-json --verbose --system-prompt synthetic"),
    ]
    assert _untracked_in(table) == set()


def test_extension_session_without_tty_returned(fixture_lsof):
    table = [
        Proc(4200, 1, 60, None, "/Applications/Synthetic Editor.app/Contents/MacOS/Electron"),
        Proc(4003, 4200, 30, None, f"{EXT_CLAUDE} --output-format stream-json"),
    ]
    assert _untracked_in(table) == {4003}


def test_terminal_session_returned(fixture_lsof):
    table = [
        Proc(801, 1, 60, "ttys009", "-zsh"),
        Proc(4004, 801, 30, "ttys009", "claude"),
        Proc(4005, 801, 30, "ttys009", "/usr/local/bin/claude --output-format stream-json"),
    ]
    assert _untracked_in(table) == {4004, 4005}
