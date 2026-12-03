"""Tests for cmuxwork.watch.

`board.build_board` is replaced on the board module that watch reads it from,
and the process seams (cmux.run, sessions.run_ps/run_lsof, discovery.run_git)
and every cmux call that changes something fail the test if reached, so the
real cmux, process table, git and user files are never touched. The clock and
sleep go through `watch._now` / `watch._sleep`, so no test waits.
"""
import io
import json
import subprocess

import pytest

from cmuxwork import board, cmux, config, discovery, sessions, watch
from cmuxwork.board import Row
from cmuxwork.cmux import CmuxError

NOW = 1_800_000_000.0
INTERVAL = config.WATCH_EVENTS_INTERVAL_SECONDS
WRITES = ("send_text", "send_key", "close_workspace", "workspace_action", "select_workspace")
BOARD_ERRORS = [
    CmuxError("cmux is not running"),
    subprocess.CalledProcessError(1, ["ps"]),
    subprocess.TimeoutExpired(["ps"], 10),
    OSError("ps not found"),
]


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not reach a real process seam")


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch):
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)
    monkeypatch.setattr(discovery, "run_git", _forbidden)
    monkeypatch.setattr(board, "build_board", _forbidden)
    for name in WRITES:
        monkeypatch.setattr(cmux, name, _forbidden)


def row(project: str = "alpha", **overrides) -> Row:
    values = dict(
        project=project, state=board.IDLE, doing=None, last_active=NOW - 120, branch="main",
        dirty=0, handoff_at=None, flags=(), workspace_ref=f"workspace:{project}",
        description=None,
    )
    values.update(overrides)
    return Row(**values)


def blocked(project: str) -> Row:
    return row(project, state=board.NEEDS_INPUT)


def lines(*texts: str) -> str:
    return "".join(f"{text}\n" for text in texts)


class FlushRecorder(io.StringIO):
    """A stdout that remembers what had been written at the last flush."""

    def __init__(self):
        super().__init__()
        self.flushed = ""

    def flush(self):
        super().flush()
        self.flushed = self.getvalue()


class Driver:
    """Scripted board results, a fixed clock, and a sleep that ends the loop."""

    def __init__(self):
        self.results: list = []          # lists of rows, or exceptions, one per poll
        self.board_calls: list[float] = []
        self.sleeps: list[float] = []
        self.max_sleeps = 1              # the sleep after this many raises KeyboardInterrupt
        self.stdout: FlushRecorder | None = None
        self.unflushed_at_sleep: list[str] = []

    def build_board(self, now):
        self.board_calls.append(now)
        result = self.results[len(self.board_calls) - 1]
        if isinstance(result, BaseException):
            raise result
        return result, []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if self.stdout is not None:
            self.unflushed_at_sleep.append(self.stdout.getvalue()[len(self.stdout.flushed):])
        if len(self.sleeps) >= self.max_sleeps:
            raise KeyboardInterrupt


@pytest.fixture
def driver(monkeypatch):
    d = Driver()
    monkeypatch.setattr(board, "build_board", d.build_board)
    monkeypatch.setattr(watch, "_now", lambda: NOW)
    monkeypatch.setattr(watch, "_sleep", d.sleep)
    return d


# --- blocked_projects ----------------------------------------------------------


def test_blocked_set():
    rows = [
        blocked("alpha"),
        row("beta", state=board.RUNNING),
        row("gamma", state=board.IDLE),
        row("delta", state=board.NO_SESSION),
        blocked("epsilon"),
        row("zeta", state=board.NEEDS_INPUT, workspace_ref=None),
    ]
    assert watch.blocked_projects(rows) == {"alpha", "epsilon"}


def test_not_in_cmux():
    rows = [row("alpha", state=board.OUTSIDE_CMUX, workspace_ref=None)]
    assert watch.blocked_projects(rows) == set()


# --- transitions ---------------------------------------------------------------


def test_transitions_becomes_blocked():
    assert watch.transitions(set(), {"alpha"}) == ["needs-input alpha"]


def test_transitions_stops_being_blocked():
    assert watch.transitions({"alpha"}, set()) == ["resolved alpha"]


def test_transitions_no_change():
    assert watch.transitions({"alpha"}, {"alpha"}) == []


def test_transitions_ordering():
    assert watch.transitions({"bravo", "delta", "xray"}, {"xray", "charlie", "alpha"}) == [
        "resolved bravo", "resolved delta", "needs-input alpha", "needs-input charlie",
    ]


def test_transitions_cleaning():
    assert watch.transitions({"old\x07one"}, {"bad\x1b[2Jname\n"}) == [
        "resolved old?one", "needs-input bad?[2Jname?",
    ]


# --- cmd_watch, streaming ------------------------------------------------------


def test_start_up(driver, capsys):
    driver.results = [[blocked("zeta"), row("mid", state=board.RUNNING), blocked("alpha")]]
    assert watch.cmd_watch() == 0
    out = capsys.readouterr()
    assert out.out == lines("needs-input alpha", "needs-input zeta")
    assert out.err == ""


def test_becomes_blocked(driver, capsys):
    driver.results = [[row("alpha")], [blocked("alpha")]]
    driver.max_sleeps = 2
    assert watch.cmd_watch() == 0
    assert capsys.readouterr().out == lines("needs-input alpha")


def test_stops_being_blocked(driver, capsys):
    driver.results = [[blocked("alpha")], [row("alpha", state=board.RUNNING)]]
    driver.max_sleeps = 2
    assert watch.cmd_watch() == 0
    assert capsys.readouterr().out == lines("needs-input alpha", "resolved alpha")


def test_no_change(driver, capsys):
    driver.results = [[blocked("alpha")]] * 3
    driver.max_sleeps = 3
    assert watch.cmd_watch() == 0
    assert capsys.readouterr().out == lines("needs-input alpha")
    assert len(driver.board_calls) == 3


def test_ordering(driver, capsys):
    driver.results = [
        [blocked("bravo"), blocked("delta"), blocked("xray")],
        [blocked("xray"), blocked("charlie"), blocked("alpha")],
    ]
    driver.max_sleeps = 2
    assert watch.cmd_watch() == 0
    assert capsys.readouterr().out == lines(
        "needs-input bravo", "needs-input delta", "needs-input xray",
        "resolved bravo", "resolved delta", "needs-input alpha", "needs-input charlie",
    )


def test_interval(driver):
    driver.results = [[], [], []]
    driver.max_sleeps = 3
    assert watch.cmd_watch() == 0
    assert driver.sleeps == [INTERVAL] * 3
    assert driver.board_calls == [NOW] * 3


def test_flushed(driver, monkeypatch):
    stdout = FlushRecorder()
    monkeypatch.setattr("sys.stdout", stdout)
    driver.stdout = stdout
    driver.results = [[blocked("alpha")], [blocked("beta")]]
    driver.max_sleeps = 2
    assert watch.cmd_watch() == 0
    assert stdout.getvalue() == lines("needs-input alpha", "resolved alpha", "needs-input beta")
    assert driver.unflushed_at_sleep == ["", ""]


def test_cleaning(driver, capsys):
    driver.results = [[blocked("bad\x1b[2Jname\n")]]
    assert watch.cmd_watch() == 0
    out = capsys.readouterr().out
    assert out == lines("needs-input bad?[2Jname?")
    assert "\x1b" not in out


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_poll_error(driver, capsys, error):
    driver.results = [[blocked("alpha")], error, [blocked("alpha"), blocked("beta")]]
    driver.max_sleeps = 3
    assert watch.cmd_watch() == 0
    out = capsys.readouterr()
    assert out.err == f"cmux-work watch: {error}\n"
    # The set from before the error is kept: alpha is not announced again.
    assert out.out == lines("needs-input alpha", "needs-input beta")
    assert driver.sleeps == [INTERVAL] * 3


def test_poll_error_same_message_printed_once(driver, capsys):
    driver.results = [
        OSError("gone"), OSError("gone"), OSError("down"), [], OSError("down"), OSError("down"),
    ]
    driver.max_sleeps = 6
    assert watch.cmd_watch() == 0
    out = capsys.readouterr()
    assert out.err == lines("cmux-work watch: gone", "cmux-work watch: down",
                            "cmux-work watch: down")
    assert out.out == ""


def test_poll_error_text_is_cleaned(driver, capsys):
    driver.results = [OSError("ps \x1b[31m gone\n")]
    assert watch.cmd_watch() == 0
    assert capsys.readouterr().err == "cmux-work watch: ps ?[31m gone?\n"


@pytest.mark.parametrize("where", ["sleep", "build_board"])
def test_ctrl_c(driver, capsys, where):
    driver.results = [[blocked("alpha")]] if where == "sleep" else [KeyboardInterrupt()]
    assert watch.cmd_watch() == 0
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("wait", [False, True])
def test_read_only(driver, monkeypatch, wait):
    called = []
    for name in WRITES:
        monkeypatch.setattr(cmux, name, lambda *a, _n=name, **k: called.append(_n))
    driver.results = [[blocked("alpha")], OSError("gone"), [], [blocked("beta")]]
    driver.max_sleeps = 4
    assert watch.cmd_watch(wait) == 0
    assert called == []


# --- cmd_watch --wait ------------------------------------------------------------


def test_wait_baseline_is_silent_even_when_blocked(driver, capsys):
    driver.results = [[blocked("alpha"), blocked("beta")]]
    assert watch.cmd_watch(wait=True) == 0          # ended by Ctrl-C in the first sleep
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == ""


def test_wait_unchanged_prints_nothing_and_keeps_polling(driver, capsys):
    driver.results = [[blocked("alpha")], [blocked("alpha"), row("beta")], [blocked("alpha")],
                      [blocked("alpha")]]
    driver.max_sleeps = 4
    assert watch.cmd_watch(wait=True) == 0
    assert capsys.readouterr().out == ""
    assert len(driver.board_calls) == 4
    assert driver.sleeps == [INTERVAL] * 4


def test_wait_first_change_prints_and_exits(driver, capsys):
    baseline = [blocked("bravo"), blocked("delta"), blocked("xray")]
    driver.results = [
        baseline, baseline, [blocked("xray"), blocked("charlie"), blocked("alpha")],
        [],  # never reached: the watcher has exited
    ]
    driver.max_sleeps = 10
    assert watch.cmd_watch(wait=True) == 0
    out = capsys.readouterr()
    assert out.out == lines(
        "resolved bravo", "resolved delta", "needs-input alpha", "needs-input charlie",
    )
    assert out.err == ""
    assert len(driver.board_calls) == 3
    assert driver.sleeps == [INTERVAL] * 2


def test_wait_change_lines_are_flushed(driver, monkeypatch):
    stdout = FlushRecorder()
    monkeypatch.setattr("sys.stdout", stdout)
    driver.results = [[], [blocked("alpha")]]
    driver.max_sleeps = 10
    assert watch.cmd_watch(wait=True) == 0
    assert stdout.getvalue() == lines("needs-input alpha")
    assert stdout.flushed == stdout.getvalue()


def test_wait_change_text_is_cleaned(driver, capsys):
    driver.results = [[], [blocked("bad\x1bname")]]
    driver.max_sleeps = 10
    assert watch.cmd_watch(wait=True) == 0
    assert capsys.readouterr().out == lines("needs-input bad?name")


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_wait_poll_error(driver, capsys, error):
    driver.results = [[blocked("alpha")], error, error, [blocked("alpha")],
                      [blocked("alpha"), blocked("beta")]]
    driver.max_sleeps = 10
    assert watch.cmd_watch(wait=True) == 0
    out = capsys.readouterr()
    assert out.err == f"cmux-work watch: {error}\n"
    # The baseline is kept through the errors: only beta is new.
    assert out.out == lines("needs-input beta")
    assert len(driver.board_calls) == 5


def test_wait_failing_first_poll_takes_baseline_from_first_success(driver, capsys):
    driver.results = [OSError("gone"), [blocked("alpha")], [blocked("alpha")], []]
    driver.max_sleeps = 10
    assert watch.cmd_watch(wait=True) == 0
    out = capsys.readouterr()
    assert out.err == "cmux-work watch: gone\n"
    assert out.out == lines("resolved alpha")
    assert len(driver.board_calls) == 4


# --- end to end: the blocked session of the cmux 0.65.2 check ------------------------
# The real board over a synthetic store and event log. The session has waited on
# a permission prompt; cmux's store says `needsInput` while the sidebar label
# still says `Running`. It must be reported blocked.

_REAL_BUILD_BOARD = board.build_board
_BLOCKED_ID = "sess-synthetic-blocked"


def _blocked_event(name: str, second: int, phase: str) -> str:
    return json.dumps({
        "name": name,
        "occurred_at": f"2026-11-30T10:00:{second:02d}Z",
        "workspace_id": "WS-0001",
        "payload": {"_source": "claude", "session_id": f"claude-{_BLOCKED_ID}", "phase": phase},
    }) + "\n"


@pytest.fixture
def blocked_live(monkeypatch):
    """The store and log of a session blocked on a permission prompt, and a fake cmux."""
    project = config.code_root() / "demo_project"
    folder = config.cmuxterm_dir()
    folder.mkdir(parents=True, exist_ok=True)
    entry = {
        "sessionId": _BLOCKED_ID, "pid": 4242, "surfaceId": "SURF-0001", "workspaceId": "WS-0001",
        "cwd": str(project), "startedAt": 1796029000.0, "updatedAt": 1796030000.0,
        "agentLifecycle": "needsInput", "hookEventName": "Notification",
        "lastBody": "Claude needs your permission", "lastSubtitle": "Permission",
    }
    (folder / sessions.STORE_FILE).write_text(json.dumps({"version": 1, "sessions": {_BLOCKED_ID: entry}}))
    surface = cmux.Surface(id="SURF-0001", ref="surface:1", title="Claude Code", tty=None,
                           type="terminal", pane_ref="pane:1")
    workspace = cmux.Workspace(id="WS-0001", ref="workspace:1", title="demo_project",
                               description=None, pinned=True, surfaces=(surface,))
    monkeypatch.setattr(board, "build_board", _REAL_BUILD_BOARD)
    monkeypatch.setattr(cmux, "tree", lambda: [workspace])
    monkeypatch.setattr(cmux, "sidebar_status", lambda ref: {
        "program_status": "claude-code · Parser fix ready for review", "claude_code": "Running",
    })
    monkeypatch.setattr(sessions, "pid_alive", lambda pid: True)
    monkeypatch.setattr(sessions, "process_table", lambda: [])
    monkeypatch.setattr(discovery, "git_info", lambda path: (None, 0))
    return folder / sessions.EVENTS_FILE


@pytest.mark.parametrize("in_tail", [True, False], ids=["events-in-tail", "events-gone"])
def test_blocked_session_the_sidebar_calls_running_is_needs_input(blocked_live, in_tail):
    events = (
        _blocked_event("agent.hook.PreToolUse", 1, "received")
        + _blocked_event("agent.hook.Notification", 2, "received")
        + _blocked_event("agent.hook.Notification", 2, "completed")
    )
    blocked_live.write_text(events if in_tail else "")

    rows, _parked = board.build_board(NOW)

    assert [(r.project, r.state) for r in rows] == [("demo_project", board.NEEDS_INPUT)]
    assert watch.blocked_projects(rows) == {"demo_project"}


# --- end to end: the same session after it has started again -----------------------
# Seen on cmux 0.65.2: the user went back to the blocked session's pane; the log
# got `SubagentStop` and `SessionStart`, the store entry then said `idle` with
# `hookEventName` `SessionStart` and no `lastBody`, and the sidebar said `Idle`.

_LIFECYCLE_ABSENT = object()


@pytest.mark.parametrize("lifecycle", ["idle", _LIFECYCLE_ABSENT], ids=["store-idle", "no-lifecycle"])
def test_blocked_session_that_has_started_again_is_idle(blocked_live, monkeypatch, lifecycle):
    store_path = blocked_live.with_name(sessions.STORE_FILE)
    store = json.loads(store_path.read_text())
    entry = store["sessions"][_BLOCKED_ID]
    entry["hookEventName"] = "SessionStart"
    for key in ("agentLifecycle", "lastBody", "lastSubtitle"):
        entry.pop(key)
    if lifecycle is not _LIFECYCLE_ABSENT:
        entry["agentLifecycle"] = lifecycle
    store_path.write_text(json.dumps(store))
    monkeypatch.setattr(cmux, "sidebar_status", lambda ref: {"claude_code": "Idle"})
    blocked_live.write_text(
        _blocked_event("agent.hook.PreToolUse", 1, "received")
        + _blocked_event("agent.hook.PreToolUse", 1, "completed")
        + _blocked_event("agent.hook.Notification", 2, "received")
        + _blocked_event("agent.hook.Notification", 2, "completed")
        + _blocked_event("agent.hook.SubagentStop", 40, "received")
        + _blocked_event("agent.hook.SubagentStop", 40, "completed")
        + _blocked_event("agent.hook.SessionStart", 41, "received")
        + _blocked_event("agent.hook.SessionStart", 41, "completed")
    )

    rows, _parked = board.build_board(NOW)

    assert [(r.project, r.state) for r in rows] == [("demo_project", board.IDLE)]
    assert watch.blocked_projects(rows) == set()


@pytest.mark.parametrize("where", ["sleep", "build_board"])
def test_wait_ctrl_c(driver, capsys, where):
    driver.results = [[blocked("alpha")]] if where == "sleep" else [KeyboardInterrupt()]
    assert watch.cmd_watch(wait=True) == 0
    out = capsys.readouterr()
    assert "Traceback" not in out.err
    assert out.out == ""
