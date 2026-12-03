"""Tests for cmuxwork.status_cli.

`board.build_board` and `cmux.workspace_action` are replaced on the modules
status_cli imports, and the three process seams (cmux.run,
sessions.run_ps/run_lsof, discovery.run_git) fail the test if anything reaches
them, so the real cmux, process table, git and user files are never touched.
The clock and sleep go through `status_cli._now` / `status_cli._sleep`.
"""
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from cmuxwork import board, cmux, config, dashboard, discovery, history, sessions, status_cli
from cmuxwork.board import ParkedRow, Row, SessionInfo
from cmuxwork.cmux import CmuxError

NOW = 1_800_000_000.0
DAY = 86400.0
YELLOW = status_cli._YELLOW
BLUE = status_cli._BLUE
RESET = status_cli._RESET
COLUMNS = ["Project", "State", "Doing", "Last active", "Branch", "Handoff", "Flags"]
LEGEND = (
    "stale        idle for more than 3 days\n"
    "stuck shell  a background command running for more than 24 hours\n"
    "untracked    a Claude session running outside cmux"
)


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not reach a real process seam")


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch):
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)
    monkeypatch.setattr(discovery, "run_git", _forbidden)
    monkeypatch.setattr(board, "build_board", _forbidden)
    monkeypatch.setattr(cmux, "workspace_action", _forbidden)
    monkeypatch.delenv("NO_COLOR", raising=False)


def row(project: str = "alpha", **overrides) -> Row:
    values = dict(
        project=project, state="idle", doing=None, last_active=NOW - 120, branch="main",
        dirty=0, handoff_at=None, flags=(), workspace_ref=f"workspace:{project}",
        description=None,
    )
    values.update(overrides)
    return Row(**values)


def parked_row(project: str = "zeta", **overrides) -> ParkedRow:
    values = dict(project=project, parked_at=NOW - 2 * DAY, handoff_at=None, branch="main",
                  dirty=0)
    values.update(overrides)
    return ParkedRow(**values)


def cells(text: str, first: str) -> list[str]:
    """The cells of the table line whose first cell is `first`."""
    for line in text.splitlines():
        parts = re.split(r" {2,}", line.strip())
        if parts[0] == first:
            return parts
    raise AssertionError(f"no line for {first!r} in:\n{text}")


def cell(rows: list[Row], column: str, project: str = "alpha") -> str:
    text = status_cli.render(rows, [], NOW, color=False, watching=False)
    return cells(text, project)[COLUMNS.index(column)]


# --- format_age --------------------------------------------------------------


@pytest.mark.parametrize("seconds, expected", [
    (0, "now"), (59.9, "now"), (60, "1 min ago"), (720, "12 min ago"), (3599, "59 min ago"),
    (3600, "1 h ago"), (86399, "23 h ago"), (86400, "1 d ago"), (27 * DAY + 5, "27 d ago"),
])
def test_format_age(seconds, expected):
    assert status_cli.format_age(seconds) == expected


# --- table layout -------------------------------------------------------------


def test_header_row():
    text = status_cli.render([row()], [], NOW, color=False, watching=False)
    first = text.splitlines()[0]
    assert re.split(r" {2,}", first.strip()) == COLUMNS


def test_column_layout():
    rows = [row("a", doing="short"), row("a-much-longer-name", doing="a longer doing text")]
    text = status_cli.render(rows, [], NOW, color=False, watching=False)
    lines = text.splitlines()[:3]
    # The Project column is as wide as its widest cell, then two spaces.
    assert lines[0].index("State") == len("a-much-longer-name") + 2
    # Every column starts at the same offset on every line, after two spaces.
    for name in ("State", "Doing", "Last active", "Branch", "Handoff", "Flags"):
        offset = lines[0].index(name)
        for line in lines[1:]:
            assert line[offset - 2:offset] == "  "
            assert line[offset] != " "
    assert cells(text, "a")[:3] == ["a", "idle", "short"]
    assert cells(text, "a-much-longer-name")[:3] == ["a-much-longer-name", "idle",
                                                       "a longer doing text"]


@pytest.mark.parametrize("state, label", [
    ("needs_input", "needs input"), ("running", "running"), ("idle", "idle"),
    ("no_session", "no session"), ("outside_cmux", "outside cmux"),
])
def test_state_labels(state, label):
    assert cell([row(state=state)], "State") == label


def test_doing_none():
    assert cell([row(doing=None)], "Doing") == "—"


def test_doing_long():
    title = "x" * 20 + "y" * 40
    assert cell([row(doing=title)], "Doing") == title[:39] + "…"
    assert cell([row(doing="z" * 40)], "Doing") == "z" * 40


def test_last_active_running_row():
    assert cell([row(state="running", last_active=NOW - 5000)], "Last active") == "now"


def test_last_active_idle_row():
    assert cell([row(state="idle", last_active=NOW - 720)], "Last active") == "12 min ago"


def test_last_active_unknown():
    assert cell([row(state="idle", last_active=None)], "Last active") == "—"


@pytest.mark.parametrize("branch, dirty, expected", [
    (None, 0, "—"), ("main", 0, "main"), ("main", 6, "main +6 uncommitted"),
    ("main", 1, "main +1 uncommitted"),
])
def test_branch_cell(branch, dirty, expected):
    assert cell([row(branch=branch, dirty=dirty)], "Branch") == expected


@pytest.mark.parametrize("handoff_at, expected", [
    (None, "none"), (NOW - 3600, "today"), (NOW - 27 * DAY, "27 days old"),
    (NOW - DAY, "1 day old"),
])
def test_handoff_cell(handoff_at, expected):
    assert cell([row(handoff_at=handoff_at)], "Handoff") == expected


def test_flags_cell():
    assert cell([row(flags=())], "Flags") == "none"
    assert cell([row(flags=("stale", "stuck shell 1d 2h"))], "Flags") == "stale, stuck shell 1d 2h"


def test_parked_section():
    rows = [row()]
    parked = [parked_row("zeta", parked_at=NOW - 720, handoff_at=NOW - 3600, branch="dev",
                         dirty=2),
              parked_row("omega", parked_at=NOW - 2 * DAY, handoff_at=None, branch=None)]
    text = status_cli.render(rows, parked, NOW, color=False, watching=False)
    lines = text.splitlines()
    assert "Parked" in lines
    after = lines[lines.index("Parked") + 1:]
    assert re.split(r" {2,}", after[0].strip()) == ["Project", "Stopped", "Handoff", "Branch"]
    assert cells(text, "zeta") == ["zeta", "12 min ago", "today", "dev +2 uncommitted"]
    assert cells(text, "omega") == ["omega", "2 d ago", "none", "—"]
    # The parked rows come after the heading, not in the main table.
    assert lines.index("Parked") < next(i for i, l in enumerate(lines) if l.startswith("zeta"))


def test_parked_section_absent_when_none_parked():
    text = status_cli.render([row()], [], NOW, color=False, watching=False)
    assert "Parked" not in text.splitlines()


def test_legend():
    text = status_cli.render([row()], [], NOW, color=False, watching=False)
    assert LEGEND in text
    assert text.rstrip("\n").endswith(LEGEND)


def test_empty():
    text = status_cli.render([], [], NOW, color=False, watching=False)
    assert text.strip() == "No projects open."
    assert "Project" not in text


def test_only_parked_still_prints_table_header():
    text = status_cli.render([], [parked_row()], NOW, color=False, watching=False)
    assert re.split(r" {2,}", text.splitlines()[0].strip()) == COLUMNS
    assert "Parked" in text.splitlines()


def test_render_watch_header():
    text = status_cli.render([row()], [], NOW, color=False, watching=True)
    import time
    expected = time.strftime("%H:%M", time.localtime(NOW))
    assert text.splitlines()[0] == f"work-status  updated {expected}  refreshes every 10 s"
    assert re.split(r" {2,}", text.splitlines()[2].strip()) == COLUMNS


def test_colour_state_and_flags_cells_only():
    rows = [row("a", state="needs_input", flags=("stale",)), row("b", state="running"),
            row("c", state="idle")]
    text = status_cli.render(rows, [], NOW, color=True, watching=False)
    assert f"{YELLOW}needs input{RESET}" in text
    assert f"{BLUE}running{RESET}" in text
    assert f"{YELLOW}stale{RESET}" in text
    assert f"{YELLOW}none" not in text
    plain = status_cli.render(rows, [], NOW, color=False, watching=False)
    # Padding is computed from the uncoloured text.
    assert visible(text) == plain


def test_no_theme_colour_in_a_coloured_board():
    rows = [row("a", state="needs_input", flags=("stale",)), row("b", state="running"),
            row("c", state="idle")]
    for watching in (False, True):
        for width in (40, None):
            text = status_cli.render(rows, [parked_row()], NOW, color=True, watching=watching,
                                     width=width)
            sequences = re.findall(r"\x1b\[[0-9;]*m", text)
            assert text.count("\x1b") == len(sequences)
            assert set(sequences) == {YELLOW, BLUE, RESET}
            for sequence in (YELLOW, BLUE):
                match = re.fullmatch(r"\x1b\[38;5;(\d+)m", sequence)
                assert match and 16 <= int(match[1]) <= 255, repr(sequence)


def test_render_without_colour_has_no_escape():
    rows = [row("a", state="needs_input", flags=("stale",)), row("b", state="running")]
    assert "\x1b" not in status_cli.render(rows, [], NOW, color=False, watching=True)


# --- description sync ----------------------------------------------------------


@pytest.fixture
def actions(monkeypatch):
    """Recorded cmux.workspace_action calls; refs listed in `fail` raise CmuxError."""
    calls: list[tuple] = []
    fail: set[str] = set()

    def workspace_action(ref, action, *, title=None, color=None, description=None):
        calls.append((ref, action, {"title": title, "color": color,
                                    "description": description}))
        if ref in fail:
            raise CmuxError(f"workspace-action failed for {ref}")

    monkeypatch.setattr(cmux, "workspace_action", workspace_action)
    return calls, fail


def test_description_sync(actions):
    calls, _ = actions
    status_cli.sync_descriptions([row("alpha", doing="X", description="old",
                                      workspace_ref="workspace:7")])
    assert calls == [("workspace:7", "set-description",
                      {"title": None, "color": None, "description": "X"})]


@pytest.mark.parametrize("overrides", [
    dict(doing=None, description="old"),
    dict(doing="X", description="X"),
    dict(doing="X", description="old", workspace_ref=None),
])
def test_sync_nothing_to_do(actions, overrides):
    calls, _ = actions
    status_cli.sync_descriptions([row("alpha", **overrides)])
    assert calls == []


def test_sync_failure(actions):
    calls, fail = actions
    fail.add("workspace:a")
    status_cli.sync_descriptions([
        row("a", doing="one", workspace_ref="workspace:a"),
        row("b", doing="two", workspace_ref="workspace:b"),
    ])
    assert [(ref, kw["description"]) for ref, _, kw in calls] == [
        ("workspace:a", "one"), ("workspace:b", "two")]


# --- main ------------------------------------------------------------------------

BOARD_ERRORS = [
    CmuxError("cmux is not running"),
    subprocess.CalledProcessError(1, ["ps"]),
    subprocess.TimeoutExpired(["ps"], 10),
    OSError("ps not found"),
]


class TTY(io.StringIO):
    def isatty(self):
        return True


class Driver:
    """Scripted board results, a fixed clock, and a sleep that ends the watch loop."""

    def __init__(self):
        self.results: list = []          # (rows, parked) tuples or exceptions, one per cycle
        self.board_calls: list[float] = []
        self.sleeps: list[float] = []
        self.synced: list[list[Row]] = []
        self.max_sleeps = 1              # the sleep after this many raises KeyboardInterrupt

    def build_board(self, now):
        self.board_calls.append(now)
        result = self.results[len(self.board_calls) - 1]
        if isinstance(result, BaseException):
            raise result
        return result

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if len(self.sleeps) >= self.max_sleeps:
            raise KeyboardInterrupt

    def sync(self, rows):
        self.synced.append(rows)


@pytest.fixture
def driver(monkeypatch):
    d = Driver()
    monkeypatch.setattr(board, "build_board", d.build_board)
    monkeypatch.setattr(status_cli, "_now", lambda: NOW)
    monkeypatch.setattr(status_cli, "_sleep", d.sleep)
    monkeypatch.setattr(status_cli, "sync_descriptions", d.sync)
    return d


def test_one_shot(driver, capsys):
    driver.results = [([row(doing="X")], [])]
    assert status_cli.main([]) == 0
    out = capsys.readouterr()
    assert out.out == status_cli.render([row(doing="X")], [], NOW, color=False, watching=False)
    assert out.err == ""
    assert driver.board_calls == [NOW]
    assert driver.synced == []
    assert driver.sleeps == []


def test_watch(driver, monkeypatch):
    stdout = TTY()
    monkeypatch.setattr("sys.stdout", stdout)
    rows = [row(doing="X")]
    driver.results = [(rows, []), (rows, [])]
    driver.max_sleeps = 2
    assert status_cli.main(["--watch"]) == 0
    table = status_cli.render(rows, [], NOW, color=True, watching=True)
    assert table.startswith("work-status  updated ")
    assert stdout.getvalue() == ("\x1b[2J\x1b[H" + table) * 2
    assert driver.synced == [rows, rows]
    assert driver.sleeps == [config.WATCH_INTERVAL_SECONDS] * 2


def test_watch_not_a_tty_separates_cycles_with_blank_line(driver, capsys):
    rows = [row(state="running", doing="X")]
    driver.results = [(rows, []), (rows, [])]
    driver.max_sleeps = 2
    assert status_cli.main(["--watch"]) == 0
    table = status_cli.render(rows, [], NOW, color=False, watching=True)
    assert capsys.readouterr().out == table + "\n" + table


@pytest.mark.parametrize("where", ["sleep", "build_board"])
def test_watch_ctrl_c(driver, capsys, where):
    if where == "sleep":
        driver.results = [([row()], [])]
    else:
        driver.results = [KeyboardInterrupt()]
    assert status_cli.main(["--watch"]) == 0
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_watch_cycle_error(driver, capsys, error):
    rows = [row(doing="X")]
    driver.results = [error, (rows, [])]
    driver.max_sleeps = 2
    assert status_cli.main(["--watch"]) == 0
    out = capsys.readouterr()
    assert out.err == f"work-status: {error}\n"
    assert "Project" in out.out          # the loop went on to a good cycle
    assert driver.synced == [rows]
    assert driver.sleeps == [config.WATCH_INTERVAL_SECONDS] * 2


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_one_shot_cmux_unreachable(driver, capsys, error):
    driver.results = [error]
    assert status_cli.main([]) == 1
    out = capsys.readouterr()
    assert out.err == f"work-status: {error}\n"
    assert out.out == ""


@pytest.mark.parametrize("argv", [[], ["--watch"]])
def test_error_text_is_cleaned(driver, capsys, argv):
    driver.results = [OSError("ps \x1b[31m gone\n"), ([row()], [])]
    driver.max_sleeps = 1
    status_cli.main(argv)
    assert capsys.readouterr().err == "work-status: ps ?[31m gone?\n"


def test_one_shot_ctrl_c_is_not_swallowed(driver):
    driver.results = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        status_cli.main([])


@pytest.mark.parametrize("argv", [[], ["--watch"]])
def test_no_colour(driver, monkeypatch, capsys, argv):
    rows = [row("a", state="needs_input", flags=("stale",)), row("b", state="running")]
    driver.results = [(rows, [])]
    # stdout is not a tty (captured): no escapes at all.
    assert status_cli.main(argv) == 0
    assert "\x1b" not in capsys.readouterr().out
    # A tty with NO_COLOR set: no escapes either.
    stdout = TTY()
    monkeypatch.setattr("sys.stdout", stdout)
    monkeypatch.setenv("NO_COLOR", "1")
    driver.results.append((rows, []))
    driver.max_sleeps = 2
    assert status_cli.main(argv) == 0
    assert "\x1b" not in stdout.getvalue()


def test_colour_on_a_tty(driver, monkeypatch):
    stdout = TTY()
    monkeypatch.setattr("sys.stdout", stdout)
    driver.results = [([row(state="needs_input")], [])]
    assert status_cli.main([]) == 0
    assert f"{YELLOW}needs input{RESET}" in stdout.getvalue()


@pytest.mark.parametrize("argv", [["--bogus"], ["--no-sync"], ["--watch", "--no-sync"],
                                  ["extra"]])
def test_unknown_flag(driver, capsys, argv):
    assert status_cli.main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("work-status: ")
    assert driver.board_calls == []


# --- non-printable characters in external text ------------------------------------

DIRTY = ["\x1b", "\x07", "\r", "\n", "\t", "\x00", " "]
OWN_COLOURS = (YELLOW, BLUE, RESET)


@pytest.mark.parametrize("raw, expected", [
    ("ab\x1b[2Jcd", "ab?[2Jcd"), ("a\nb", "a?b"), ("a\tb", "a?b"), ("plain — ok…", "plain — ok…"),
])
def test_clean_replaces_non_printable(raw, expected):
    assert status_cli._clean(raw) == expected


@pytest.mark.parametrize("bad", ["\x1b[2J", "\n", "\t"])
@pytest.mark.parametrize("column, overrides, expected", [
    ("Project", lambda b: dict(project=f"pr{b}oj"), "pr{}oj"),
    ("Doing", lambda b: dict(doing=f"do{b}ing"), "do{}ing"),
    ("Branch", lambda b: dict(branch=f"br{b}anch"), "br{}anch"),
    ("Flags", lambda b: dict(flags=(f"st{b}ale", f"x{b}")), "st{}ale, x{}"),
])
def test_non_printable_replaced_in_each_main_field(bad, column, overrides, expected):
    replaced = status_cli._clean(bad)
    want = expected.replace("{}", replaced)
    values = dict(project="alpha")
    values.update(overrides(bad))
    text = status_cli.render([row(**values)], [], NOW, color=False, watching=False)
    first = status_cli._clean(values["project"])
    assert cells(text, first)[COLUMNS.index(column)] == want


@pytest.mark.parametrize("bad", ["\x1b[2J", "\n", "\t"])
def test_non_printable_replaced_in_parked_fields(bad):
    text = status_cli.render([row()], [parked_row(f"pa{bad}rk", branch=f"br{bad}anch")],
                             NOW, color=False, watching=False)
    replaced = status_cli._clean(bad)
    parts = cells(text, f"pa{replaced}rk")
    assert parts[0] == f"pa{replaced}rk"
    assert parts[3] == f"br{replaced}anch"


def test_doing_is_cleaned_before_truncation():
    doing = "x" * 38 + "\x1b\x1b\x1b"
    assert cell([row(doing=doing)], "Doing") == "x" * 38 + "?" + "…"


def _rows_with(text: str) -> tuple[list[Row], list[ParkedRow]]:
    rows = [row(f"p{text}a", state="needs_input", doing=f"d{text}o", branch=f"b{text}r",
                flags=(f"f{text}1", f"stale{text}")),
            row(f"q{text}b", state="running", doing=None, branch=None, flags=(f"g{text}",))]
    parked = [parked_row(f"z{text}z", branch=f"m{text}n")]
    return rows, parked


def _unexpected(text: str) -> list[str]:
    return [ch for ch in text if ch != "\n" and not ch.isprintable()]


@pytest.mark.parametrize("bad", DIRTY + ["".join(DIRTY)], ids=repr)
@pytest.mark.parametrize("watching", [False, True])
def test_render_has_only_printable_text_and_its_own_lines(bad, watching):
    rows, parked = _rows_with(bad)
    clean_rows, clean_parked = _rows_with("?" * len(bad))
    text = status_cli.render(rows, parked, NOW, color=False, watching=watching)
    clean = status_cli.render(clean_rows, clean_parked, NOW, color=False, watching=watching)
    assert _unexpected(text) == []
    assert len(text.split("\n")) == len(clean.split("\n"))
    assert text == clean


@pytest.mark.parametrize("bad", DIRTY + ["".join(DIRTY)], ids=repr)
def test_render_in_colour_has_only_its_own_escapes(bad):
    rows, parked = _rows_with(bad)
    clean_rows, clean_parked = _rows_with("?" * len(bad))
    text = status_cli.render(rows, parked, NOW, color=True, watching=True)
    clean = status_cli.render(clean_rows, clean_parked, NOW, color=True, watching=True)
    for sequence in OWN_COLOURS:
        text = text.replace(sequence, "")
        clean = clean.replace(sequence, "")
    assert _unexpected(text) == []
    assert len(text.split("\n")) == len(clean.split("\n"))


def test_sync_sends_cleaned_doing(actions):
    calls, _ = actions
    status_cli.sync_descriptions([row("alpha", doing="a\x1b[2Jb\n", description="old",
                                      workspace_ref="workspace:7")])
    assert calls == [("workspace:7", "set-description",
                      {"title": None, "color": None, "description": "a?[2Jb?"})]


def test_sync_compares_cleaned_doing(actions):
    calls, _ = actions
    status_cli.sync_descriptions([row("alpha", doing="a\x1bb", description="a?b",
                                      workspace_ref="workspace:7")])
    assert calls == []


# --- --json ---------------------------------------------------------------------------

INSTRUCTED_COMMAND = (
    "claude --append-system-prompt-file "
    f"/somewhere/cmuxwork/prompts/{config.PROJECT_INSTRUCTION_FILE}"
)


def workspace(ref: str, wid: str | None = None) -> cmux.Workspace:
    return cmux.Workspace(id=wid or f"id-{ref}", ref=ref, title=ref, description=None,
                          pinned=False, surfaces=())


def session(workspace_id: str, pid: int | None) -> sessions.Session:
    return sessions.Session(session_id=f"s-{workspace_id}-{pid}", workspace_id=workspace_id,
                            surface_id=None, cwd=Path("/tmp/x"), pid=pid, state="idle",
                            last_event_at=NOW)


def proc(pid: int, command: str) -> sessions.Proc:
    return sessions.Proc(pid=pid, ppid=1, elapsed_seconds=10, tty="ttys001", command=command)


class Sources:
    """Scripted results for cmux.tree, sessions.load_sessions and sessions.process_table."""

    def __init__(self):
        self.workspaces: list = []
        self.sessions: list = []
        self.table: list = []
        self.errors: dict[str, BaseException] = {}

    def _get(self, name, value):
        if name in self.errors:
            raise self.errors[name]
        return value

    def tree(self):
        return self._get("tree", self.workspaces)

    def load_sessions(self):
        return self._get("load_sessions", self.sessions)

    def process_table(self):
        return self._get("process_table", self.table)


@pytest.fixture
def sources(monkeypatch):
    s = Sources()
    monkeypatch.setattr(cmux, "tree", s.tree)
    monkeypatch.setattr(sessions, "load_sessions", s.load_sessions)
    monkeypatch.setattr(sessions, "process_table", s.process_table)
    return s


def test_instructed_refs(sources):
    sources.workspaces = [workspace("workspace:1"), workspace("workspace:2")]
    sources.sessions = [session("id-workspace:1", 101), session("id-workspace:2", 102)]
    sources.table = [proc(101, INSTRUCTED_COMMAND), proc(102, "claude")]
    assert status_cli.instructed_refs() == {"workspace:1"}


def test_instructed_refs_resume_command(sources):
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-workspace:1", 101)]
    sources.table = [proc(101, "claude --resume abc " + INSTRUCTED_COMMAND.removeprefix("claude "))]
    assert status_cli.instructed_refs() == {"workspace:1"}


@pytest.mark.parametrize("pid, table", [
    (101, [proc(101, "claude")]),                     # a plain claude
    (None, [proc(101, INSTRUCTED_COMMAND)]),          # no pid recorded
    (101, [proc(999, INSTRUCTED_COMMAND)]),           # pid not in the process table
], ids=["plain", "pid-none", "pid-missing"])
def test_not_instructed(sources, pid, table):
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-workspace:1", pid)]
    sources.table = table
    assert status_cli.instructed_refs() == set()


def test_instructed_refs_session_outside_any_workspace(sources):
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-gone", 101)]
    sources.table = [proc(101, INSTRUCTED_COMMAND)]
    assert status_cli.instructed_refs() == set()


EXACT_ROW = Row(project="sparkUp", state="idle", doing="Tidy the demo notes",
                last_active=1796089000.0, branch="main", dirty=3, handoff_at=1796080000.0,
                flags=("+1 tab",), workspace_ref="workspace:3", description="old text")
EXACT_PARKED = ParkedRow(project="demo_skill", parked_at=1796070000.0,
                         handoff_at=1796069000.0, branch="main", dirty=0)
EXACT_JSON = (
    '{"generated_at": 1796090000.0, "rows": [{"project": "sparkUp", "state": "idle", '
    '"doing": "Tidy the demo notes", "last_active": 1796089000.0, "branch": "main", '
    '"dirty": 3, "handoff_at": 1796080000.0, "flags": ["+1 tab"], "in_cmux": true, '
    '"instructed": true, "sessions": []}], "parked": [{"project": "demo_skill", '
    '"parked_at": 1796070000.0, '
    '"handoff_at": 1796069000.0, "branch": "main", "dirty": 0}]}'
)


def test_json_exact_shape_and_key_order():
    text = status_cli.to_json([EXACT_ROW], [EXACT_PARKED], {"workspace:3"}, 1796090000.0)
    assert text == EXACT_JSON


@pytest.mark.parametrize("state", ["needs_input", "running", "idle", "no_session",
                                   "outside_cmux"])
def test_json_row_fields(state):
    r = row("alpha", state=state, flags=("stale", "stuck shell 1d 2h"),
            workspace_ref="workspace:1")
    out = json.loads(status_cli.to_json([r], [], set(), NOW))["rows"][0]
    assert list(out) == ["project", "state", "doing", "last_active", "branch", "dirty",
                         "handoff_at", "flags", "in_cmux", "instructed", "sessions"]
    assert out["state"] == state
    assert out["flags"] == ["stale", "stuck shell 1d 2h"]
    assert out["in_cmux"] is True
    assert out["instructed"] is False


def test_json_row_outside_cmux_not_in_cmux():
    r = row("pid 5", state="outside_cmux", workspace_ref=None)
    out = json.loads(status_cli.to_json([r], [], {"workspace:1"}, NOW))["rows"][0]
    assert out["in_cmux"] is False
    assert out["instructed"] is False


def test_json_instructed_follows_set():
    rows = [row("a", workspace_ref="workspace:1"), row("b", workspace_ref="workspace:2")]
    out = json.loads(status_cli.to_json(rows, [], {"workspace:2"}, NOW))["rows"]
    assert [(r["project"], r["instructed"]) for r in out] == [("a", False), ("b", True)]


def test_json_unknown_values_are_null():
    r = row(doing=None, last_active=None, branch=None, handoff_at=None)
    text = status_cli.to_json([r], [parked_row(handoff_at=None, branch=None)], set(), NOW)
    out = json.loads(text)
    assert [out["rows"][0][k] for k in ("doing", "last_active", "branch", "handoff_at")] == [
        None] * 4
    assert out["parked"][0]["handoff_at"] is None
    assert out["parked"][0]["branch"] is None
    assert '"doing": null' in text


def test_json_parked_fields():
    p = parked_row("zeta", parked_at=NOW - 720, handoff_at=NOW - 3600, branch="dev", dirty=2)
    out = json.loads(status_cli.to_json([], [p], set(), NOW))["parked"]
    assert out == [{"project": "zeta", "parked_at": NOW - 720, "handoff_at": NOW - 3600,
                    "branch": "dev", "dirty": 2}]


def test_json_empty():
    assert status_cli.to_json([], [], set(), NOW) == (
        '{"generated_at": 1800000000.0, "rows": [], "parked": []}')


@pytest.mark.parametrize("bad", ["\x1b[2J", "\n", "\t", "\x00"])
def test_json_cleaning(bad):
    r = row(f"pr{bad}oj", doing=f"do{bad}ing", branch=f"br{bad}anch", flags=(f"st{bad}ale",))
    p = parked_row(f"pa{bad}rk", branch=f"m{bad}n")
    out = json.loads(status_cli.to_json([r], [p], set(), NOW))
    q = status_cli._clean(bad)
    assert out["rows"][0]["project"] == f"pr{q}oj"
    assert out["rows"][0]["doing"] == f"do{q}ing"
    assert out["rows"][0]["branch"] == f"br{q}anch"
    assert out["rows"][0]["flags"] == [f"st{q}ale"]
    assert out["parked"][0]["project"] == f"pa{q}rk"
    assert out["parked"][0]["branch"] == f"m{q}n"


def test_json_ascii_only():
    r = row("café", doing="Fix — memory… ✓", branch="ñ")
    text = status_cli.to_json([r], [parked_row("über")], set(), NOW)
    assert all(ord(ch) <= 0x7F for ch in text)
    assert "\\u2014" in text
    out = json.loads(text)
    assert out["rows"][0]["doing"] == "Fix — memory… ✓"
    assert out["parked"][0]["project"] == "über"


def test_json_no_ids():
    r = row(workspace_ref="workspace:9", description="secret description")
    text = status_cli.to_json([r], [parked_row()], {"workspace:9"}, NOW)
    out = json.loads(text)
    for entry in out["rows"] + out["parked"]:
        assert "workspace_ref" not in entry
        assert "description" not in entry
    assert "workspace:9" not in text
    assert "secret description" not in text


def test_json_output(driver, sources, capsys):
    rows = [row("a", doing="X", workspace_ref="workspace:1"),
            row("b", workspace_ref="workspace:2")]
    parked = [parked_row()]
    driver.results = [(rows, parked)]
    sources.workspaces = [workspace("workspace:1"), workspace("workspace:2")]
    sources.sessions = [session("id-workspace:1", 101), session("id-workspace:2", 102)]
    sources.table = [proc(101, INSTRUCTED_COMMAND), proc(102, "claude")]
    assert status_cli.main(["--json"]) == 0
    out = capsys.readouterr()
    assert out.out == status_cli.to_json(rows, parked, {"workspace:1"}, NOW) + "\n"
    assert out.out.count("\n") == 1
    assert out.err == ""
    assert driver.synced == []
    assert driver.board_calls == [NOW]
    assert [r["instructed"] for r in json.loads(out.out)["rows"]] == [True, False]


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
@pytest.mark.parametrize("where", ["build_board", "tree", "load_sessions", "process_table"])
def test_json_board_error(driver, sources, capsys, error, where):
    if where == "build_board":
        driver.results = [error]
    else:
        driver.results = [([row()], [])]
        sources.errors[where] = error
    assert status_cli.main(["--json"]) == 1
    out = capsys.readouterr()
    assert out.err == f"work-status: {status_cli._clean(str(error))}\n"
    assert out.out == ""


@pytest.mark.parametrize("argv", [["--json", "--watch"], ["--watch", "--json"]])
def test_json_with_watch(driver, sources, capsys, argv):
    assert status_cli.main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("work-status: ")
    assert err.rstrip("\n").endswith(status_cli.USAGE)
    assert driver.board_calls == []


def test_usage_text():
    assert status_cli.USAGE == "usage: work-status [--watch | --json | --dash]"


# --- --json: each session of a row (multi-session) -----------------------------------


def info(role: str = "main", **overrides) -> SessionInfo:
    values = dict(role=role, state="idle", doing=None, last_active=None, pid=None)
    values.update(overrides)
    return SessionInfo(**values)


def json_sessions(r: Row, instructed=frozenset()) -> list[dict]:
    return json.loads(status_cli.to_json([r], [], set(instructed), NOW))["rows"][0]["sessions"]


def test_ms_json_sessions_exact_shape_and_key_order():
    r = row("My_App", sessions=(
        info("main", state="needs_input", doing="Asks you", last_active=NOW - 60, pid=101),
        info("w2", state="running", doing="Builds", last_active=None, pid=102),
    ))
    text = status_cli.to_json([r], [], {101}, NOW)
    out = json.loads(text)["rows"][0]
    assert list(out)[-1] == "sessions"
    assert text.endswith(
        '"sessions": [{"role": "main", "state": "needs_input", "doing": "Asks you", '
        f'"last_active": {NOW - 60}, "instructed": true, "name_prefix": "my-app-"}}, '
        '{"role": "w2", "state": "running", "doing": "Builds", "last_active": null, '
        '"instructed": false, "name_prefix": "my-app-w2-"}]}], "parked": []}'
    )


@pytest.mark.parametrize("pid, instructed, expected", [
    (101, {101}, True),
    (None, {101}, False),
    (102, {101}, False),
    (101, {"workspace:alpha"}, False),
], ids=["instructed", "pid-none", "pid-not-instructed", "row-ref-only"])
def test_ms_json_session_instructed(pid, instructed, expected):
    assert json_sessions(row(sessions=(info(pid=pid),)), instructed)[0]["instructed"] is expected


@pytest.mark.parametrize("project, role, prefix", [
    ("My_App", "main", "my-app-"),
    ("My_App", "w2", "my-app-w2-"),
    ("My_App", "other", None),
    ("demo_skill", "w1", "demo-skill-w1-"),
    ("___", "main", None),
    ("___", "w1", None),
])
def test_ms_json_name_prefix(project, role, prefix):
    assert json_sessions(row(project, sessions=(info(role),)))[0]["name_prefix"] == prefix


def test_ms_json_rows_without_sessions():
    rows = [row("a", state="no_session", workspace_ref="workspace:1"),
            row("pid 5", state="outside_cmux", workspace_ref=None)]
    out = json.loads(status_cli.to_json(rows, [parked_row()], set(), NOW))
    assert [(r["sessions"], r["instructed"]) for r in out["rows"]] == [([], False), ([], False)]
    assert "sessions" not in out["parked"][0]


def test_ms_json_row_instructed_is_any_session(driver, sources, capsys):
    """K1: the row's flag is true when ANY session of the workspace is instructed."""
    r = row("a", workspace_ref="workspace:1",
            sessions=(info("main", pid=101), info("w1", pid=102), info("w2", pid=103),
                      info("other", pid=None)))
    driver.results = [([r], [])]
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-workspace:1", pid) for pid in (101, 102, 103)]
    sources.table = [proc(101, "claude"), proc(102, INSTRUCTED_COMMAND)]
    assert status_cli.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)["rows"][0]
    assert out["instructed"] is True
    assert [s["instructed"] for s in out["sessions"]] == [False, True, False, False]


def test_ms_json_reads_the_process_table_once(driver, sources, monkeypatch, capsys):
    r = row("a", workspace_ref="workspace:1", sessions=(info(pid=101), info("w1", pid=102)))
    driver.results = [([r], [])]
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-workspace:1", 101), session("id-workspace:1", 102)]
    sources.table = [proc(101, INSTRUCTED_COMMAND), proc(102, INSTRUCTED_COMMAND)]
    reads = []

    def process_table():
        reads.append(())
        return sources.table

    monkeypatch.setattr(sessions, "process_table", process_table)
    assert status_cli.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)["rows"][0]
    assert [s["instructed"] for s in out["sessions"]] == [True, True]
    assert len(reads) == 1


def test_ms_instructed_refs_uses_a_given_table(sources):
    sources.workspaces = [workspace("workspace:1")]
    sources.sessions = [session("id-workspace:1", 101)]
    sources.errors["process_table"] = AssertionError("the given table must be used")
    assert status_cli.instructed_refs([proc(101, INSTRUCTED_COMMAND)]) == {"workspace:1"}


@pytest.mark.parametrize("bad", ["\x1b[2J", "\n", "\t", "\x00"])
def test_ms_json_session_cleaning_ascii_and_no_ids(bad):
    r = row(workspace_ref="workspace:9", sessions=(
        info(doing=f"do{bad}ing — ✓", pid=4242),
    ))
    text = status_cli.to_json([r], [], {4242, "workspace:9"}, NOW)
    assert all(ord(ch) <= 0x7F for ch in text)
    assert json_sessions(r)[0]["doing"] == f"do{status_cli._clean(bad)}ing — ✓"
    assert "4242" not in text
    assert "workspace:9" not in text
    assert "pid" not in json_sessions(r)[0]


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_ms_json_error_with_sessions(driver, sources, capsys, error):
    driver.results = [([row(sessions=(info(pid=101),))], [])]
    sources.errors["process_table"] = error
    assert status_cli.main(["--json"]) == 1
    out = capsys.readouterr()
    assert out.err == f"work-status: {status_cli._clean(str(error))}\n"
    assert out.out == ""


def test_ms_text_board_shows_worker_flag():
    rows = [row(flags=("stale", "+2 workers", "+1 tab"), sessions=(info(), info("w1")))]
    assert cell(rows, "Flags") == "stale, +2 workers, +1 tab"


# --- fit to the terminal width ------------------------------------------------------
# Every test below is named `test_fit_...`; the width is passed to `render` or given
# through the `status_cli._width` seam, never read from the real terminal.

GOLDEN_ROWS = [
    row("alpha", state="needs_input", doing="Write the quarterly report for the finance team",
        branch="feature/long-branch-name", dirty=3, handoff_at=NOW - 2 * DAY,
        flags=("stale", "stuck shell 1d 2h")),
    row("beta-project", state="running", doing=None, last_active=None, branch=None),
]
GOLDEN_PARKED = [parked_row("zeta", parked_at=NOW - 720, handoff_at=NOW - 3600, branch="dev",
                            dirty=2)]
# `render(GOLDEN_ROWS, GOLDEN_PARKED, NOW, color=True, watching=False)` as printed before
# the board learned to fit a width.
GOLDEN = (
    "Project       State        Doing                                     Last active  "
    "Branch                                   Handoff     Flags\n"
    f"alpha         {YELLOW}needs input{RESET}  Write the quarterly report for the fina…  "
    "2 min ago    feature/long-branch-name +3 uncommitted  2 days old  "
    f"{YELLOW}stale, stuck shell 1d 2h{RESET}\n"
    f"beta-project  {BLUE}running{RESET}      —                                         "
    "now          —                                        none        none\n"
    "\n"
    "Parked\n"
    "Project  Stopped     Handoff  Branch\n"
    "zeta     12 min ago  today    dev +2 uncommitted\n"
    "\n"
    "stale        idle for more than 3 days\n"
    "stuck shell  a background command running for more than 24 hours\n"
    "untracked    a Claude session running outside cmux\n"
)


@pytest.mark.parametrize("color", [False, True])
@pytest.mark.parametrize("watching", [False, True])
def test_fit_no_width_is_the_default(color, watching):
    board_args = (GOLDEN_ROWS, GOLDEN_PARKED, NOW)
    assert (status_cli.render(*board_args, color=color, watching=watching, width=None)
            == status_cli.render(*board_args, color=color, watching=watching))


def test_fit_width_is_keyword_only_and_inert_when_the_board_fits():
    wide = status_cli.render(GOLDEN_ROWS, GOLDEN_PARKED, NOW, color=True, watching=False,
                             width=500)
    assert wide == GOLDEN
    with pytest.raises(TypeError):
        status_cli.render(GOLDEN_ROWS, GOLDEN_PARKED, NOW, True, False, 500)


def test_fit_no_width_output_unchanged():
    assert status_cli.render(GOLDEN_ROWS, GOLDEN_PARKED, NOW, color=True, watching=False,
                             width=None) == GOLDEN


class SizedTTY(TTY):
    def fileno(self):
        return 1


def test_fit_width_seam_terminal(monkeypatch):
    asked = []

    def get_terminal_size(fd):
        asked.append(fd)
        return status_cli.os.terminal_size((81, 24))

    monkeypatch.setattr("sys.stdout", SizedTTY())
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._width() == 81
    assert asked == [1]


def test_fit_width_seam_not_a_terminal(monkeypatch):
    def get_terminal_size(*_args):
        raise AssertionError("the size must not be asked for when stdout is not a terminal")

    piped = io.StringIO()
    piped.fileno = lambda: 1           # a real descriptor, but not a terminal
    monkeypatch.setattr("sys.stdout", piped)
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._width() is None


@pytest.mark.parametrize("error", [OSError("no size"), ValueError("bad fd")], ids=type)
def test_fit_width_seam_size_unreadable(monkeypatch, error):
    def get_terminal_size(*_args):
        raise error

    monkeypatch.setattr("sys.stdout", SizedTTY())
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._width() is None


def test_fit_width_seam_fileno_unsupported(monkeypatch):
    # A terminal-like stdout without a file descriptor (io.UnsupportedOperation).
    monkeypatch.setattr("sys.stdout", TTY())
    assert status_cli._width() is None


def test_fit_constants():
    assert status_cli.DOING_MIN == 12
    assert status_cli.PROJECT_MIN == 12
    assert status_cli.MIN_WIDTH == 30
    assert status_cli.ELLIPSIS == "…"
    assert status_cli.NARROW_NOTE == "narrow view: {names} hidden"


EXAMPLE_DOING = "Write the quarterly report for the finance team"
EXAMPLE_HEADER = "Project  State  Doing         Last active  Flags"   # Branch, Handoff hidden
LONG_PROJECT = "a-very-long-project-name"                         # 24 characters


def example(**overrides) -> list[Row]:
    """The plan's one-row example: alpha, idle, a 47-character Doing, 2 min ago, main."""
    return [row("alpha", doing=EXAMPLE_DOING, **overrides)]


def visible(line: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", line)


def fitted(rows, width, parked=(), *, color=False, watching=False) -> str:
    return status_cli.render(rows, list(parked), NOW, color=color, watching=watching,
                             width=width)


def main_table(text: str) -> list[str]:
    """The main table's lines (header first) of a board rendered with watching=False."""
    return text.split("\n\n")[0].split("\n")


def without(*hidden: str) -> list[str]:
    return [name for name in COLUMNS if name not in hidden]


@pytest.mark.parametrize("width, shown, doing, header_length", [
    (None, without(), "Write the quarterly report for the fina…", 93),
    (93, without(), "Write the quarterly report for the fina…", 93),
    (140, without(), "Write the quarterly report for the fina…", 93),
    (80, without(), "Write the quarterly report…", 80),
    (60, without("Branch"), "Write the quar…", 60),
    (50, without("Branch", "Handoff"), "Write the qua…", 50),
    (40, None, "Write the q…", 40),
    (20, None, "Write the q…", 30),
])
def test_fit_exact_values(width, shown, doing, header_length):
    table = main_table(fitted(example(), width))
    header = table[0]
    assert len(header) == header_length
    if shown is None:     # cut at the edge: Branch and Handoff hidden, then the line is cut
        assert header == EXAMPLE_HEADER[:header_length - 1] + "…"
        assert table[1].startswith(f"alpha    idle   {doing}")
    else:
        assert re.split(r" {2,}", header) == shown
        assert cells("\n".join(table), "alpha")[2] == doing
    assert all(len(line) <= header_length for line in table)


def test_fit_table_unchanged_when_it_fits():
    assert fitted(example(), 93) == fitted(example(), None)
    widest = max(len(visible(line)) for line in GOLDEN.split("\n"))
    assert fitted(GOLDEN_ROWS, widest, GOLDEN_PARKED, color=True) == GOLDEN
    assert fitted(GOLDEN_ROWS, widest - 1, GOLDEN_PARKED, color=True) != GOLDEN


@pytest.mark.parametrize("width", [1, 20, 29])
@pytest.mark.parametrize("watching", [False, True])
def test_fit_below_min_width_is_min_width(width, watching):
    for rows, parked in ((example(), []), (GOLDEN_ROWS, GOLDEN_PARKED)):
        assert (fitted(rows, width, parked, watching=watching)
                == fitted(rows, status_cli.MIN_WIDTH, parked, watching=watching))


def test_fit_step1_shortens_doing():
    text = fitted(example(), 80)
    table = main_table(text)
    assert re.split(r" {2,}", table[0]) == COLUMNS
    assert cells(text, "alpha")[2] == "Write the quarterly report…"
    # Doing is exactly as wide as the room left: 80 - (7+5+11+6+7+5) - 6 gaps of 2.
    assert table[0].index("Last active") - table[0].index("Doing") == 27 + 2
    assert all(len(line) <= 80 for line in table)


def test_fit_step2_hides_branch():
    text = fitted(example(), 60)
    table = main_table(text)
    assert re.split(r" {2,}", table[0]) == without("Branch")
    assert "main" not in table[1]
    assert cells(text, "alpha")[2] == "Write the quar…"
    assert table[0].index("Last active") - table[0].index("Doing") == 15 + 2
    assert all(len(line) <= 60 for line in table)


def test_fit_step3_hides_handoff():
    text = fitted(example(), 50)
    table = main_table(text)
    assert re.split(r" {2,}", table[0]) == without("Branch", "Handoff")
    assert cells(text, "alpha") == ["alpha", "idle", "Write the qua…", "2 min ago", "none"]
    assert all(len(line) <= 50 for line in table)


def test_fit_step4_shortens_project():
    # Both hidden and Doing at 12 still leave 53 > 60 - 7 of room: the name gives way.
    text = fitted([row(LONG_PROJECT, doing=EXAMPLE_DOING)], 60)
    table = main_table(text)
    assert re.split(r" {2,}", table[0]) == without("Branch", "Handoff")
    assert cells(text, "a-very-long-projec…") == [
        "a-very-long-projec…", "idle", "Write the q…", "2 min ago", "none"]
    assert len(table[0]) == 60                      # fits exactly, nothing cut
    assert not any(line.endswith("…") for line in table)


def test_fit_step5_cuts_lines():
    table = main_table(fitted(example(), 40))
    assert len(EXAMPLE_HEADER) == 48
    assert table[0] == EXAMPLE_HEADER[:39] + "…"
    assert table[1] == "alpha    idle   Write the q…  2 min ago…"
    assert [len(line) for line in table] == [40, 40]


@pytest.mark.parametrize("doing, column", [
    (EXAMPLE_DOING, 12),     # longest text 40: the floor is DOING_MIN
    ("abcdefgh", 8),         # longest text 8: the floor is 8, the text is never cut
    ("ab", 5),               # never narrower than the word "Doing"
    (None, 5),
])
def test_fit_doing_floor(doing, column):
    # Both hidden, Doing at its floor, the long name shortened: Doing cannot shrink further.
    header, line = main_table(fitted([row(LONG_PROJECT, doing=doing)], 47))
    assert "Handoff" not in header
    assert header.index("Last active") - header.index("Doing") == column + 2
    expected = {EXAMPLE_DOING: "Write the q…", None: "—"}.get(doing, doing)
    assert re.split(r" {2,}", line)[2] == expected


@pytest.mark.parametrize("project, shown", [
    (LONG_PROJECT, "a-very-long…"),   # longest name 24: cut, but not below PROJECT_MIN
    ("abcdefghij", "abcdefghij"),     # longest name 10: never cut
    ("ab", "ab"),                     # the column stays as wide as the word "Project"
])
def test_fit_project_floor(project, shown):
    text = fitted([row(project, doing=EXAMPLE_DOING)], 40)
    header = main_table(text)[0]
    assert header.index("State") == max(len(shown), len("Project")) + 2
    assert cells(text, shown)[0] == shown


def test_fit_doing_never_wider_than_needed():
    branch = "feature/" + "x" * 40
    text = fitted([row(doing="short task", branch=branch)], 80)
    header = main_table(text)[0]
    assert "Branch" not in header                   # Branch gave way ...
    assert header.index("Last active") - header.index("Doing") == len("short task") + 2
    long_doing = "y" * 60
    text = fitted([row(doing=long_doing, branch="x" * 100)], 140)
    header = main_table(text)[0]
    assert "Branch" not in header
    assert header.index("Last active") - header.index("Doing") == status_cli.DOING_MAX + 2
    assert cells(text, "alpha")[2] == "y" * 39 + "…"


def _header_is_one_of(header: str, allowed: list[list[str]]) -> bool:
    if not header.endswith("…"):
        return re.split(r" {2,}", header.strip()) in allowed
    words = re.split(r" {2,}", header[:-1].rstrip())
    return any(names[:len(words) - 1] == words[:-1]
               and names[len(words) - 1].startswith(words[-1]) for names in allowed)


def test_fit_never_dropped():
    allowed = [without(), without("Branch"), without("Branch", "Handoff")]
    boards = [example(), GOLDEN_ROWS, [row(LONG_PROJECT, doing=EXAMPLE_DOING,
                                            flags=("stale", "stuck shell 1d 2h"))]]
    for rows in boards:
        for width in range(20, 141):
            header = main_table(fitted(rows, width))[0]
            assert _header_is_one_of(header, allowed), (width, header)
            if not header.endswith("…"):
                words = re.split(r" {2,}", header)
                assert [w for w in words if w in ("Project", "State", "Last active",
                                                  "Flags")] == [
                    "Project", "State", "Last active", "Flags"]


def test_fit_colour_cut_keeps_reset():
    rows = example(state="needs_input", flags=("stale", "stuck shell 1d 2h"))
    table = main_table(fitted(rows, 60, color=True))
    line = next(l for l in table if l.startswith("alpha"))
    assert len(visible(line)) == 60
    assert visible(line).endswith("  stale, stu…")
    assert f"{YELLOW}needs input{RESET}" in line
    assert line.endswith(f"{YELLOW}stale, stu…{RESET}")
    assert all(len(visible(l)) <= 60 for l in table)


def test_fit_several_rows_share_doing_width():
    rows = [row("alpha", doing=EXAMPLE_DOING), row("beta", doing="Fix the login bug"),
            row("gamma", doing="ab")]
    text = fitted(rows, 80)
    table = main_table(text)
    assert [cells(text, p)[2] for p in ("alpha", "beta", "gamma")] == [
        "Write the quarterly report…", "Fix the login bug", "ab"]
    column = table[0].index("Last active")
    assert all(line.index("2 min ago") == column for line in table[1:])
    assert all(len(line) <= 80 for line in table)


@pytest.mark.parametrize("doing, width", [
    ("abcdefgh", 55),   # hiding Branch leaves 10 for Doing: its floor is 8, so Handoff stays
    ("ab", 52),         # hiding Branch leaves 7: its floor is 5 ("Doing"), so Handoff stays
])
def test_fit_doing_floor_decides_which_columns_hide(doing, width):
    text = fitted([row(doing=doing)], width)
    assert fitted([row(doing=doing)], width + 20) != text        # the full table is too long
    header = main_table(text)[0]
    assert re.split(r" {2,}", header) == without("Branch")
    assert cells(text, "alpha")[2] == doing


LONG_BRANCH = "feature/" + "x" * 30     # 38 characters


def blocks_of(text: str) -> list[str]:
    return text.rstrip("\n").split("\n\n")


def parked_block(text: str) -> list[str]:
    return next(b for b in blocks_of(text) if b.startswith("Parked\n")).split("\n")


def notes(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.startswith("narrow view:")]


def test_fit_parked_unchanged_when_it_fits():
    parked = [parked_row(branch=LONG_BRANCH)]        # parked table: 7+7+7+38 + 3 gaps = 65
    assert parked_block(fitted([row()], 65, parked)) == parked_block(fitted([row()], None, parked))
    assert parked_block(fitted([row()], 65, parked))[1].split() == [
        "Project", "Stopped", "Handoff", "Branch"]


def test_fit_parked_hides_branch():
    block = parked_block(fitted([row()], 60, [parked_row(branch=LONG_BRANCH)]))
    assert re.split(r" {2,}", block[1]) == ["Project", "Stopped", "Handoff"]
    assert re.split(r" {2,}", block[2]) == ["zeta", "2 d ago", "none"]


def test_fit_parked_hides_handoff():
    # Without Branch: 30+7+7 + 2 gaps = 48 > 40; without Handoff too: 39.
    block = parked_block(fitted([row()], 40, [parked_row("p" * 30, branch=LONG_BRANCH)]))
    assert re.split(r" {2,}", block[1]) == ["Project", "Stopped"]
    assert re.split(r" {2,}", block[2]) == ["p" * 30, "2 d ago"]


def test_fit_parked_cut():
    # Even Project and Stopped alone take 50+7 + 2 = 59 > 40.
    block = parked_block(fitted([row()], 40, [parked_row("p" * 50, branch=LONG_BRANCH)]))
    assert block[1] == ("Project".ljust(50) + "  Stopped")[:39] + "…"
    assert block[2] == "p" * 39 + "…"
    assert all(len(line) <= 40 for line in block)


def test_fit_parked_is_independent():
    # The main table fits at 60 (58 long), the parked one hides Branch.
    text = fitted([row()], 60, [parked_row(branch=LONG_BRANCH)])
    assert main_table(text) == main_table(fitted([row()], None, [parked_row(branch=LONG_BRANCH)]))
    assert "Branch" not in parked_block(text)[1]
    # The reverse: the main table hides Branch, the parked one is untouched.
    text = fitted(example(), 60, [parked_row()])
    assert "Branch" not in main_table(text)[0]
    assert parked_block(text) == parked_block(fitted(example(), None, [parked_row()]))
    assert parked_block(text)[1].split() == ["Project", "Stopped", "Handoff", "Branch"]


@pytest.mark.parametrize("width, note", [
    (60, "narrow view: Branch hidden"),
    (50, "narrow view: Branch, Handoff hidden"),
    (40, "narrow view: Branch, Handoff hidden"),
])
def test_fit_note_names_hidden_columns(width, note):
    assert notes(fitted(example(), width)) == [note]
    # Its own block, directly after the main table, before Parked and the legend.
    blocks = blocks_of(fitted(example(), width, [parked_row()], watching=True))
    assert blocks[2] == note
    assert blocks[1].startswith("Project")
    assert blocks[3].startswith("Parked\n")
    assert blocks[4] == "\n".join(status_cli._cut(line, width) for line in status_cli.LEGEND)


def test_fit_note_names_each_hidden_column_once():
    # Only the parked table hides a column.
    text = fitted([row()], 60, [parked_row(branch=LONG_BRANCH)])
    assert notes(text) == ["narrow view: Branch hidden"]
    assert blocks_of(text)[1] == "narrow view: Branch hidden"
    # Both tables hide Branch; only the main one hides Handoff.
    text = fitted(example(), 50, [parked_row(branch=LONG_BRANCH + "y" * 20)])
    assert "Branch" not in parked_block(text)[1] and "Handoff" in parked_block(text)[1]
    assert notes(text) == ["narrow view: Branch, Handoff hidden"]
    # Only the parked table hides Handoff as well as Branch.
    text = fitted([row()], 60, [parked_row("p" * 50, branch=LONG_BRANCH)])
    assert "Branch" in main_table(text)[0]
    assert notes(text) == ["narrow view: Branch, Handoff hidden"]


@pytest.mark.parametrize("rows, width", [
    (example(), None),
    (example(), 93),
    (example(), 80),          # Doing shortened only
    ([row()], 58),            # the table fits; only the legend is cut
])
def test_fit_no_note_when_nothing_hidden(rows, width):
    text = fitted(rows, width, [parked_row()])
    assert notes(text) == []
    assert not any(line.startswith("narrow") for line in text.split("\n"))


def test_fit_legend_cut_exact():
    text = fitted(example(), 40)
    legend = "stuck shell  a background command running for more than 24 hours"
    assert legend[:39] + "…" in text.split("\n")
    assert "stale        idle for more than 3 days" in text.split("\n")   # 38: fits


def test_fit_other_lines_cut(monkeypatch):
    header = status_cli._watch_header(NOW)
    text = fitted(example(), 30, watching=True)
    lines = text.split("\n")
    assert len(header) > 30
    assert lines[0] == header[:29] + "…"
    assert "narrow view: Branch, Handoff hidden"[:29] + "…" in lines
    assert all(len(line) <= 30 for line in lines)
    monkeypatch.setattr(status_cli, "EMPTY", "No projects open. " + "e" * 40)
    monkeypatch.setattr(status_cli, "PARKED_HEADING", "Parked " + "h" * 40)
    assert fitted([], 40).split("\n") == [status_cli.EMPTY[:39] + "…", ""]
    assert ("Parked " + "h" * 40)[:39] + "…" in fitted([row()], 40, [parked_row()]).split("\n")
    # Without a width nothing is cut.
    assert fitted([], None).split("\n") == [status_cli.EMPTY, ""]


_ALPHABET = "abcdefghijklmnopqrstuvwxyz ABCXYZ0123456789-_/.:+é—…\x1b[\n\t"
_STATES = ["needs_input", "running", "idle", "no_session", "outside_cmux"]


def _random_text(rng) -> str:
    return "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(1, 60)))


def _random_board(rng) -> tuple[list[Row], list[ParkedRow]]:
    def maybe(value):
        return rng.choice([None, value])

    rows = [row(_random_text(rng), state=rng.choice(_STATES), doing=maybe(_random_text(rng)),
                last_active=maybe(NOW - rng.randint(0, 40 * int(DAY))),
                branch=maybe(_random_text(rng)), dirty=rng.choice([0, 0, 3, 120]),
                handoff_at=maybe(NOW - rng.randint(0, 40 * int(DAY))),
                flags=tuple(_random_text(rng) for _ in range(rng.choice([0, 0, 1, 3]))))
            for _ in range(rng.randint(0, 6))]
    parked = [parked_row(_random_text(rng), parked_at=NOW - rng.randint(0, 40 * int(DAY)),
                         handoff_at=maybe(NOW - DAY), branch=maybe(_random_text(rng)),
                         dirty=rng.choice([0, 7]))
              for _ in range(rng.randint(0, 6))]
    return rows, parked


def test_fit_every_line_fits():
    import random
    for seed in range(24):
        rows, parked = _random_board(random.Random(seed))
        for color in (False, True):
            for watching in (False, True):
                for width in range(20, 141):
                    text = status_cli.render(rows, parked, NOW, color=color,
                                             watching=watching, width=width)
                    limit = max(width, status_cli.MIN_WIDTH)
                    for line in text.split("\n"):
                        assert len(visible(line)) <= limit, (seed, color, watching, width, line)
                        assert "\x1b" not in visible(line)


class Widths:
    """A scripted `_width` seam: returns the given widths in turn and counts the calls."""

    def __init__(self, *widths):
        self.widths = list(widths)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.widths[self.calls - 1]


def test_fit_one_shot_uses_the_width(driver, monkeypatch, capsys):
    widths = Widths(50)
    monkeypatch.setattr(status_cli, "_width", widths)
    driver.results = [(example(), [parked_row()])]
    assert status_cli.main([]) == 0
    out = capsys.readouterr().out
    assert out == fitted(example(), 50, [parked_row()])
    assert out != fitted(example(), None, [parked_row()])
    assert widths.calls == 1


def test_fit_one_shot_piped_is_unchanged(driver, capsys):
    # The real seam: captured stdout is not a terminal, so nothing is shrunk.
    driver.results = [(example(), [parked_row()])]
    assert status_cli.main([]) == 0
    assert capsys.readouterr().out == status_cli.render(example(), [parked_row()], NOW,
                                                        color=False, watching=False)


def test_fit_watch_reads_the_width_on_every_redraw(driver, monkeypatch, capsys):
    widths = Widths(80, 50)
    monkeypatch.setattr(status_cli, "_width", widths)
    driver.results = [(example(), []), (example(), [])]
    driver.max_sleeps = 2
    assert status_cli.main(["--watch"]) == 0
    assert capsys.readouterr().out == (fitted(example(), 80, watching=True) + "\n"
                                       + fitted(example(), 50, watching=True))
    assert widths.calls == 2


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_fit_watch_board_error_needs_no_width(driver, monkeypatch, capsys, error):
    widths = Widths(50)
    monkeypatch.setattr(status_cli, "_width", widths)
    driver.results = [error, (example(), [])]
    driver.max_sleeps = 2
    assert status_cli.main(["--watch"]) == 0
    out = capsys.readouterr()
    assert out.err == f"work-status: {error}\n"
    assert out.out == fitted(example(), 50, watching=True)
    assert widths.calls == 1


def test_fit_json_does_not_read_the_width(driver, sources, monkeypatch, capsys):
    def no_width():
        raise AssertionError("--json must not read the terminal width")

    monkeypatch.setattr(status_cli, "_width", no_width)
    rows = [row("alpha", doing=EXAMPLE_DOING * 3, branch=LONG_BRANCH)]
    driver.results = [(rows, [parked_row(branch=LONG_BRANCH)])]
    assert status_cli.main(["--json"]) == 0
    assert capsys.readouterr().out == status_cli.to_json(
        rows, [parked_row(branch=LONG_BRANCH)], set(), NOW) + "\n"


def test_fit_watch_syncs_the_full_rows(driver, monkeypatch, capsys):
    monkeypatch.setattr(status_cli, "_width", Widths(30))
    rows = example()
    driver.results = [(rows, [])]
    assert status_cli.main(["--watch"]) == 0
    assert "Write the q…" in capsys.readouterr().out
    assert driver.synced == [rows]
    assert driver.synced[0][0].doing == EXAMPLE_DOING


# --- --dash: the dashboard mode ---------------------------------------------------------

REPO = Path(__file__).resolve().parent.parent
TWO_FLAGS = ("work-status: give at most one of --watch, --json, --dash\n"
             "usage: work-status [--watch | --json | --dash]\n")


def dash_rows() -> list[Row]:
    """Two rows whose sessions carry ids and start times; one session has no id."""
    return [
        row("alpha", state="running", doing="Write the report", sessions=(
            info(state="running", doing="Write the report", session_id="s1",
                 started_at=NOW - 3600),
            info("w1", session_id=None, started_at=NOW - 60),
        )),
        row("beta", state="needs_input", flags=("stale",), sessions=(
            info(state="needs_input", session_id="s3", started_at=None),
        )),
    ]


DASH_STARTED = {"s1": NOW - 3600, "s3": None}


class FakeReader:
    """Stands in for `history.Reader`: records each construction and each `activity` call.

    `activity` answers None when `unavailable` is set, else a real `Activity`
    built from no events, so no event log is ever read.
    """

    made: list = []
    unavailable = False

    def __init__(self):
        self.calls: list[tuple[dict, float, int]] = []
        FakeReader.made.append(self)

    def activity(self, started, now, cells):
        self.calls.append((dict(started), now, cells))
        if FakeReader.unavailable:
            return None
        return history.build_activity([], started, now, cells)


@pytest.fixture
def readers(monkeypatch):
    monkeypatch.setattr(FakeReader, "made", [])
    monkeypatch.setattr(FakeReader, "unavailable", False)
    monkeypatch.setattr(history, "Reader", FakeReader)
    return FakeReader.made


class Renders:
    """Stands in for `dashboard.render`: records its arguments, returns `draw N` lines."""

    def __init__(self, events=None):
        self.calls: list[tuple[tuple, dict]] = []
        self.events = events

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.events is not None:
            self.events.append(("render", kwargs))
        return f"draw {len(self.calls)}\n"


@pytest.fixture
def renders(monkeypatch):
    r = Renders()
    monkeypatch.setattr(dashboard, "render", r)
    return r


def test_dash_flag():
    assert status_cli._DASH_FLAG == "--dash"


def test_dash_dispatch(driver, monkeypatch):
    calls = []
    monkeypatch.setattr(status_cli, "_dash", lambda: calls.append("dash") or 7)
    assert status_cli.main(["--dash"]) == 7
    assert calls == ["dash"]
    assert driver.board_calls == []


@pytest.mark.parametrize("argv", [
    ["--watch", "--json"], ["--json", "--watch"], ["--watch", "--dash"],
    ["--dash", "--watch"], ["--json", "--dash"], ["--dash", "--json"],
    ["--watch", "--json", "--dash"], ["--dash", "--dash"],
])
def test_dash_two_flags(driver, capsys, argv):
    assert status_cli.main(argv) == config.EXIT_USAGE
    out = capsys.readouterr()
    assert out.err == TWO_FLAGS
    assert out.out == ""
    assert driver.board_calls == []


@pytest.mark.parametrize("argv", [["--x"], ["--dash", "--x"]])
def test_dash_unknown_flag(driver, capsys, argv):
    assert status_cli.main(argv) == config.EXIT_USAGE
    assert capsys.readouterr().err == (
        "work-status: unknown argument --x\nusage: work-status [--watch | --json | --dash]\n")


def test_dash_lazy_import(tmp_path):
    # A fresh interpreter: the test process has already imported both modules.
    # The cmux guard in conftest does not reach this subprocess. It is safe
    # because `build_board` and `sync_descriptions` are replaced below; if
    # `_dash` ever gains another cmux call, this test would reach the real cmux.
    code = (
        "import sys\n"
        "from cmuxwork import board, status_cli\n"
        "lazy = ('cmuxwork.dashboard', 'cmuxwork.history')\n"
        "print([m for m in lazy if m in sys.modules], file=sys.stderr)\n"
        "board.build_board = lambda now: ([], [])\n"
        "status_cli.sync_descriptions = lambda rows: None\n"
        "def stop(seconds):\n"
        "    raise KeyboardInterrupt\n"
        "status_cli._sleep = stop\n"
        "code = status_cli._dash()\n"
        "print([m for m in lazy if m in sys.modules], code, file=sys.stderr)\n"
    )
    # A private, empty records folder: the real event log is never read.
    env = {**os.environ, "CMUX_WORK_CMUXTERM_DIR": str(tmp_path / "cmuxterm")}
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == [
        "[]", "['cmuxwork.dashboard', 'cmuxwork.history'] 0"]
    assert "No projects open." in result.stdout          # _dash drew the dashboard


def test_dash_one_reader(driver, readers, renders, capsys):
    driver.results = [(dash_rows(), [])] * 3
    driver.max_sleeps = 3
    assert status_cli._dash() == config.EXIT_OK
    assert len(readers) == 1
    assert len(readers[0].calls) == 3
    assert len(renders.calls) == 3


def test_dash_each_refresh(driver, readers, monkeypatch):
    events: list = []

    class Screen(TTY):
        def write(self, text):
            events.append(("write", text))
            return super().write(text)

        def flush(self):
            events.append(("flush",))

    def sleep(seconds):
        events.append(("sleep", seconds))
        driver.sleep(seconds)

    rows, parked = dash_rows(), [parked_row()]
    driver.results = [(rows, parked)]
    render = Renders(events)
    monkeypatch.setattr(dashboard, "render", render)
    monkeypatch.setattr("sys.stdout", Screen())
    monkeypatch.setattr(status_cli, "_use_colour", lambda: True)
    monkeypatch.setattr(status_cli, "_width", lambda: 81)
    monkeypatch.setattr(status_cli, "_height", lambda: 40)
    monkeypatch.setattr(status_cli, "sync_descriptions", lambda r: events.append(("sync", r)))
    monkeypatch.setattr(status_cli, "_sleep", sleep)
    assert status_cli._dash() == config.EXIT_OK

    assert readers[0].calls == [(DASH_STARTED, NOW, dashboard.lane_cells(81))]
    (args, kwargs), = render.calls
    assert args[0] is rows and args[1] is parked and args[3] == NOW
    assert args[2] == history.build_activity([], DASH_STARTED, NOW, dashboard.lane_cells(81))
    assert kwargs == {"color": True, "width": 81, "height": 40}
    assert events == [
        ("render", kwargs),
        ("write", status_cli._CLEAR_SCREEN),
        ("write", "draw 1\n"),
        ("flush",),
        ("sync", rows),
        ("sleep", config.WATCH_INTERVAL_SECONDS),
    ]


@pytest.mark.parametrize("colour, expected", [
    (True, "\x1b[2J\x1b[Hdraw 1\n\x1b[2J\x1b[Hdraw 2\n"),
    (False, "draw 1\n\ndraw 2\n"),
])
def test_dash_screen_clearing(driver, readers, renders, monkeypatch, colour, expected):
    stdout = TTY()
    monkeypatch.setattr("sys.stdout", stdout)
    monkeypatch.setattr(status_cli, "_use_colour", lambda: colour)
    driver.results = [(dash_rows(), []), (dash_rows(), [])]
    driver.max_sleeps = 2
    assert status_cli._dash() == config.EXIT_OK
    assert stdout.getvalue() == expected
    assert [kwargs["color"] for _, kwargs in renders.calls] == [colour, colour]


@pytest.mark.parametrize("error", BOARD_ERRORS, ids=type)
def test_dash_board_error(driver, readers, renders, capsys, error):
    rows = dash_rows()
    driver.results = [error, (rows, [])]
    driver.max_sleeps = 2
    assert status_cli._dash() == config.EXIT_OK
    out = capsys.readouterr()
    assert out.err == f"work-status: {error}\n"
    assert out.out == "draw 1\n"                 # only the good refresh drew
    assert len(renders.calls) == 1
    assert len(readers[0].calls) == 1
    assert driver.synced == [rows]
    assert driver.sleeps == [config.WATCH_INTERVAL_SECONDS] * 2


def test_dash_history_unavailable(driver, readers, monkeypatch, capsys):
    monkeypatch.setattr(FakeReader, "unavailable", True)
    rows = dash_rows()
    driver.results = [(rows, [])]
    assert status_cli._dash() == config.EXIT_OK
    out = capsys.readouterr().out
    assert out == dashboard.render(rows, [], None, NOW, color=False, width=None, height=None)
    assert "activity unavailable" in out
    assert driver.synced == [rows]


@pytest.mark.parametrize("where", ["sleep", "build_board"])
def test_dash_ctrl_c(driver, readers, renders, capsys, where):
    driver.results = [(dash_rows(), [])] if where == "sleep" else [KeyboardInterrupt()]
    assert status_cli._dash() == config.EXIT_OK
    assert "Traceback" not in capsys.readouterr().err


def test_dash_reads_the_size_on_every_refresh(driver, readers, renders, monkeypatch, capsys):
    widths, heights = Widths(80, 50), Widths(40, 20)
    monkeypatch.setattr(status_cli, "_width", widths)
    monkeypatch.setattr(status_cli, "_height", heights)
    driver.results = [(dash_rows(), []), (dash_rows(), [])]
    driver.max_sleeps = 2
    assert status_cli._dash() == config.EXIT_OK
    assert [(k["width"], k["height"]) for _, k in renders.calls] == [(80, 40), (50, 20)]
    assert [cells for _, _, cells in readers[0].calls] == [
        dashboard.lane_cells(80), dashboard.lane_cells(50)]
    assert (widths.calls, heights.calls) == (2, 2)


def test_dash_piped_run(driver, readers, capsys):
    # The real seams and the real dashboard: captured stdout is not a terminal.
    driver.results = [(dash_rows(), [parked_row()])]
    assert status_cli._dash() == config.EXIT_OK
    out = capsys.readouterr().out
    assert "alpha" in out and "beta" in out
    assert "\x1b" not in out
    assert out.endswith("\n")


def test_dash_leaves_watch_alone(driver, readers, capsys):
    rows = dash_rows()
    driver.results = [(rows, [])]
    assert status_cli.main(["--watch"]) == 0
    assert capsys.readouterr().out == status_cli.render(rows, [], NOW, color=False,
                                                        watching=True)
    assert readers == []


def test_height_seam_terminal(monkeypatch):
    asked = []

    def get_terminal_size(fd):
        asked.append(fd)
        return status_cli.os.terminal_size((81, 24))

    monkeypatch.setattr("sys.stdout", SizedTTY())
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._height() == 24
    assert asked == [1]


def test_height_seam_not_a_terminal(monkeypatch):
    def get_terminal_size(*_args):
        raise AssertionError("the size must not be asked for when stdout is not a terminal")

    piped = io.StringIO()
    piped.fileno = lambda: 1           # a real descriptor, but not a terminal
    monkeypatch.setattr("sys.stdout", piped)
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._height() is None


@pytest.mark.parametrize("error", [OSError("no size"), ValueError("bad fd")], ids=type)
def test_height_seam_size_unreadable(monkeypatch, error):
    def get_terminal_size(*_args):
        raise error

    monkeypatch.setattr("sys.stdout", SizedTTY())
    monkeypatch.setattr(status_cli.os, "get_terminal_size", get_terminal_size)
    assert status_cli._height() is None


def test_height_seam_fileno_unsupported(monkeypatch):
    monkeypatch.setattr("sys.stdout", TTY())
    assert status_cli._height() is None


@pytest.mark.parametrize("lines", [0, -1])
def test_height_seam_no_rows_is_none(monkeypatch, lines):
    monkeypatch.setattr("sys.stdout", SizedTTY())
    monkeypatch.setattr(status_cli.os, "get_terminal_size",
                        lambda fd: status_cli.os.terminal_size((81, lines)))
    assert status_cli._height() is None
