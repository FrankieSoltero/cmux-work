"""Tests for cmuxwork.board.

Inputs are plain dataclass instances. The functions board uses from
cmux, sessions, projects and discovery are replaced on those modules, and the
three process seams (cmux.run, sessions.run_ps/run_lsof, discovery.run_git)
fail the test if anything reaches them, so the real cmux, process table, git,
state file and transcripts are never touched.
"""
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from cmuxwork import board, cmux, config, discovery, projects, sessions, status_cli, workers
from cmuxwork.board import ParkedRow, Row, SessionInfo
from cmuxwork.cmux import CmuxError, Surface, Workspace
from cmuxwork.projects import Project
from cmuxwork.sessions import IDLE, NEEDS_INPUT, RUNNING, Proc, Session, Untracked

NOW = 1_800_000_000.0
DAY = 86400.0


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not reach a real process seam")


class Fake:
    """The inputs build_board sees; tests fill these in before calling it."""

    def __init__(self, root: Path):
        self.root = root
        self.workspaces: list[Workspace] = []
        self.sessions: list[Session] = []
        self.table: list[Proc] = []
        self.untracked: list[Untracked] = []
        self.state: dict[str, Project] = {}
        self.sidebar: dict[str, dict[str, str]] = {}
        self.sidebar_error = False
        self.handoffs: dict[Path, Path] = {}
        self.git: dict[Path, tuple[str | None, int]] = {}
        self.activity: dict[Path, float | None] = {}
        self.calls: dict[str, list] = {
            "process_table": [], "untracked_claude": [], "last_transcript_activity": [],
            "sidebar_status": [], "tool_shells": [],
        }

    # -- replacements -------------------------------------------------------
    def tree(self):
        return list(self.workspaces)

    def sidebar_status(self, ref):
        self.calls["sidebar_status"].append(ref)
        if self.sidebar_error:
            raise CmuxError("sidebar-state failed")
        return dict(self.sidebar.get(ref, {}))

    def load_sessions(self):
        return list(self.sessions)

    def process_table(self):
        self.calls["process_table"].append(())
        return self.table

    def tool_shells(self, pid, table=None):
        self.calls["tool_shells"].append((pid, table))
        assert table is self.table, "tool_shells must be given the table read once"
        return [p for p in table if p.ppid == pid and sessions.TOOL_SHELL_MARKER in p.command]

    def untracked_claude(self, tracked_pids, table=None):
        self.calls["untracked_claude"].append((set(tracked_pids), table))
        assert table is self.table, "untracked_claude must be given the table read once"
        return [u for u in self.untracked if u.pid not in tracked_pids]

    def load_state(self):
        return dict(self.state)

    def find_handoff(self, path):
        return self.handoffs.get(path)

    def git_info(self, path):
        return self.git.get(path, (None, 0))

    def last_transcript_activity(self, cwd):
        self.calls["last_transcript_activity"].append(cwd)
        return self.activity.get(cwd)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(root))
    monkeypatch.setenv("CMUX_WORK_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CMUX_WORK_CLAUDE_PROJECTS", str(tmp_path / "claude-projects"))
    monkeypatch.setenv("CMUX_WORK_CMUXTERM_DIR", str(tmp_path / "cmuxterm"))
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)
    monkeypatch.setattr(discovery, "run_git", _forbidden)

    f = Fake(root)
    monkeypatch.setattr(cmux, "tree", f.tree)
    monkeypatch.setattr(cmux, "sidebar_status", f.sidebar_status)
    monkeypatch.setattr(sessions, "load_sessions", f.load_sessions)
    monkeypatch.setattr(sessions, "process_table", f.process_table)
    monkeypatch.setattr(sessions, "tool_shells", f.tool_shells)
    monkeypatch.setattr(sessions, "untracked_claude", f.untracked_claude)
    monkeypatch.setattr(projects, "load_state", f.load_state)
    monkeypatch.setattr(discovery, "find_handoff", f.find_handoff)
    monkeypatch.setattr(discovery, "git_info", f.git_info)
    monkeypatch.setattr(discovery, "last_transcript_activity", f.last_transcript_activity)
    return f


# --- builders ----------------------------------------------------------------


def surf(sid: str, title: str = "zsh", ref: str | None = None) -> Surface:
    return Surface(id=sid, ref=ref or f"surface:{sid}", title=title, tty=None,
                   type="terminal", pane_ref="pane:1")


def ws(title: str, wid: str, *surfaces: Surface, description: str | None = None) -> Workspace:
    return Workspace(id=wid, ref=f"workspace:{wid}", title=title, description=description,
                     pinned=True, surfaces=tuple(surfaces))


def sess(sid: str, wid: str, cwd: Path, *, state: str = IDLE, surface: str | None = None,
         pid: int | None = None, at: float = NOW - 60,
         started_at: float | None = None, lifecycle: str | None = None,
         last_body: str | None = None) -> Session:
    return Session(session_id=sid, workspace_id=wid, surface_id=surface, cwd=cwd, pid=pid,
                   state=state, last_event_at=at, started_at=started_at, lifecycle=lifecycle,
                   last_body=last_body)


def proj(fake: Fake, name: str, *, parked_at=None, stop_failed_at=None) -> Project:
    project = Project(name=name, path=fake.root / name, color="Red",
                      parked_at=parked_at, stop_failed_at=stop_failed_at)
    fake.state[name] = project
    return project


def shell(pid: int, ppid: int, elapsed: int) -> Proc:
    return Proc(pid=pid, ppid=ppid, elapsed_seconds=elapsed, tty=None,
                command=f"/bin/zsh -c source /Users/x/.claude/shell-snapshots/snap-{pid}.sh")


def only_row(fake: Fake) -> Row:
    rows, _ = board.build_board(NOW)
    assert len(rows) == 1, rows
    return rows[0]


# --- exact values --------------------------------------------------------------


def test_state_order_values():
    assert board.STATE_ORDER == ("needs_input", "running", "idle", "no_session", "outside_cmux")


def test_format_duration_days_and_hours():
    assert board.format_duration(843164) == "9d 18h"
    assert board.format_duration(86400) == "1d 0h"


def test_format_duration_hours_and_minutes():
    assert board.format_duration(7240) == "2h 0m"
    assert board.format_duration(86399) == "23h 59m"


def test_row_and_parked_row_are_frozen_with_brief_fields():
    assert list(Row.__dataclass_fields__) == [
        "project", "state", "doing", "last_active", "branch", "dirty", "handoff_at",
        "flags", "workspace_ref", "description", "sessions",
    ]
    assert list(ParkedRow.__dataclass_fields__) == [
        "project", "parked_at", "handoff_at", "branch", "dirty",
    ]
    assert Row.__dataclass_params__.frozen and ParkedRow.__dataclass_params__.frozen


# --- behavior table -------------------------------------------------------------


def test_managed_workspace(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), description="old")]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1")]
    row = only_row(fake)
    assert row.project == "demo_skill"
    assert row.state == "running"
    assert row.workspace_ref == "workspace:W1"
    assert row.description == "old"
    assert row.flags == ()


def test_session_matched_to_tab(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "✳ Fix the parser"), surf("S2", "zsh"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", surface="S1")]
    assert only_row(fake).doing == "Fix the parser"


@pytest.mark.parametrize("surface_id", [None, "S-NOWHERE"])
def test_session_with_no_matching_surface(fake, surface_id):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Fix the parser"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", surface=surface_id)]
    assert only_row(fake).doing is None


def test_two_tabs(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Idle tab"), surf("S2", "Busy tab"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1"),
        sess("b", "W1", fake.root / "demo_skill", state=RUNNING, surface="S2"),
    ]
    row = only_row(fake)
    assert row.state == "running"
    assert row.doing == "Busy tab"
    assert row.flags == ("+1 tab",)


def test_three_tabs_needs_input_wins_and_plural_flag(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "One"), surf("S2", "Two"),
                          surf("S3", "Three"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1"),
        sess("b", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S2"),
        sess("c", "W1", fake.root / "demo_skill", state=IDLE, surface="S3"),
    ]
    row = only_row(fake)
    assert row.state == "needs_input"
    assert row.doing == "Two"
    assert row.flags == ("+2 tabs",)


def test_sidebar_override(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1")]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    assert only_row(fake).state == "running"
    assert fake.calls["sidebar_status"] == ["workspace:W1"]


def test_sidebar_other_value_keeps_needs_input(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1")]
    fake.sidebar = {"workspace:W1": {"claude_code": "Needs input"}}
    assert only_row(fake).state == "needs_input"


def test_sidebar_consulted_only_for_needs_input(fake):
    # The pane's title says something, so the "doing" fallback needs no read either.
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Fix the parser"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1")]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    assert only_row(fake).state == "idle"
    assert fake.calls["sidebar_status"] == []


def test_sidebar_does_not_hide_blocked_tab(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Blocked tab"), surf("S2", "Busy tab"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1"),
        sess("b", "W1", fake.root / "demo_skill", state=RUNNING, surface="S2"),
    ]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    row = only_row(fake)
    assert row.state == "needs_input"
    assert row.doing == "Blocked tab"


def test_sidebar_does_not_override_two_needs_input_tabs(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "One"), surf("S2", "Two"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1"),
        sess("b", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S2"),
    ]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    assert only_row(fake).state == "needs_input"


def test_sidebar_call_fails(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1")]
    fake.sidebar_error = True
    assert only_row(fake).state == "needs_input"
    assert fake.calls["sidebar_status"] == ["workspace:W1"]


# --- a session cmux records the state of (`agentLifecycle`) ------------------------
# cmux 0.65.2 shows `claude_code=Running` in the sidebar for a session that has
# waited on a permission prompt for half an hour, so the sidebar label only
# corrects a session whose store entry carries no state of its own.


@pytest.mark.parametrize("lifecycle", ["needsInput", "idle", "backgroundWorkPending", "running"])
def test_lifecycle_session_needing_input_is_not_turned_running_by_the_sidebar(fake, lifecycle):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Fix the parser"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1",
                          lifecycle=lifecycle)]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    row = only_row(fake)
    assert row.state == "needs_input"
    assert [s.state for s in row.sessions] == ["needs_input"]
    assert fake.calls["sidebar_status"] == []


@pytest.mark.parametrize("state", [RUNNING, IDLE])
def test_lifecycle_session_state_is_final(fake, state):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Fix the parser"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=state, surface="S1",
                          lifecycle="idle")]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    assert only_row(fake).state == state
    assert fake.calls["sidebar_status"] == []


def test_workspace_not_in_state_inside_code_root(fake):
    fake.workspaces = [ws("some tab title", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "sparkUp" / "api", surface="S1")]
    fake.git[fake.root / "sparkUp"] = ("main", 2)
    row = only_row(fake)
    assert row.project == "sparkUp"
    assert row.workspace_ref == "workspace:W1"
    assert (row.branch, row.dirty) == ("main", 2)


def test_workspace_not_in_state_outside_code_root(fake, tmp_path):
    elsewhere = tmp_path / "elsewhere" / "toolbox"
    fake.workspaces = [ws("some tab title", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", elsewhere, surface="S1")]
    assert only_row(fake).project == "toolbox"


def test_workspace_without_session(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Old title"))]
    row = only_row(fake)
    assert row.state == "no_session"
    assert row.doing is None
    assert row.last_active is None
    assert row.workspace_ref == "workspace:W1"


def test_home_and_other_workspaces(fake):
    fake.workspaces = [ws(config.HOME_WORKSPACE, "W0", surf("S0")),
                       ws("scratch", "W9", surf("S9"))]
    rows, parked = board.build_board(NOW)
    assert rows == [] and parked == []


def test_stale(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    at = NOW - config.STALE_SECONDS - 1
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=at)]
    row = only_row(fake)
    assert row.last_active == at
    assert row.flags == ("stale",)


def test_not_stale_at_exactly_stale_seconds(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    at = NOW - config.STALE_SECONDS
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=at)]
    assert only_row(fake).flags == ()


def test_not_stale_when_running(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1",
                          at=NOW - 17 * DAY)]
    row = only_row(fake)
    assert row.state == "running"
    assert "stale" not in row.flags


def test_unknown_activity_time_is_none_and_never_stale(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=0.0)]
    row = only_row(fake)
    assert row.last_active is None
    assert row.flags == ()


def test_last_active_is_newest_known_time_across_tabs(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=NOW - 10 * DAY),
        sess("b", "W1", fake.root / "demo_skill", state=IDLE, surface="S2", at=NOW - 3600),
        sess("c", "W1", fake.root / "demo_skill", state=IDLE, surface=None, at=0.0),
    ]
    row = only_row(fake)
    assert row.last_active == NOW - 3600
    assert row.flags == ("+2 tabs",)


def test_stuck_shell(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1",
                          pid=500)]
    fake.table = [
        shell(601, 500, 843164),
        shell(602, 500, 90000),
        shell(603, 500, 60),
        Proc(pid=604, ppid=500, elapsed_seconds=999999, tty=None, command="/bin/zsh -l"),
    ]
    assert only_row(fake).flags == ("stuck shell 9d 18h",)


def test_no_stuck_shell_at_exactly_threshold(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1",
                          pid=500)]
    fake.table = [shell(601, 500, config.STUCK_SHELL_SECONDS)]
    assert only_row(fake).flags == ()


def test_untracked_session(fake):
    cwd = fake.root / "sparkUp" / "api"
    fake.untracked = [Untracked(pid=700, cwd=cwd, elapsed_seconds=100)]
    fake.activity[cwd] = NOW - 600
    fake.git[fake.root / "sparkUp"] = ("dev", 1)
    row = only_row(fake)
    assert row.project == "sparkUp"
    assert row.state == "outside_cmux"
    assert row.flags == ("untracked",)
    assert row.workspace_ref is None
    assert row.description is None
    assert row.doing is None
    assert row.last_active == NOW - 600
    assert (row.branch, row.dirty) == ("dev", 1)
    assert fake.calls["last_transcript_activity"] == [cwd]


def test_untracked_excludes_cmux_tracked_pids_and_reads_ps_once(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", surface="S1", pid=500),
        sess("b", "W1", fake.root / "demo_skill", surface=None, pid=None),
    ]
    board.build_board(NOW)
    assert len(fake.calls["process_table"]) == 1
    assert [tracked for tracked, _ in fake.calls["untracked_claude"]] == [{500}]


def test_untracked_stale(fake):
    cwd = fake.root / "sparkUp"
    fake.untracked = [Untracked(pid=700, cwd=cwd, elapsed_seconds=100)]
    fake.activity[cwd] = NOW - 4 * DAY
    assert only_row(fake).flags == ("untracked", "stale")


def test_untracked_stuck_shell(fake):
    cwd = fake.root / "sparkUp"
    fake.untracked = [Untracked(pid=700, cwd=cwd, elapsed_seconds=100)]
    fake.table = [shell(701, 700, 2 * 86400 + 3 * 3600)]
    assert only_row(fake).flags == ("untracked", "stuck shell 2d 3h")


def test_untracked_cwd_unknown(fake):
    fake.untracked = [Untracked(pid=700, cwd=None, elapsed_seconds=100)]
    row = only_row(fake)
    assert row.project == "pid 700"
    assert row.branch is None
    assert row.dirty == 0
    assert row.handoff_at is None
    assert row.last_active is None
    assert row.flags == ("untracked",)
    assert fake.calls["last_transcript_activity"] == []


def test_handoff_incomplete(fake):
    proj(fake, "demo_skill", stop_failed_at=NOW - 100)
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", surface="S1")]
    assert only_row(fake).flags == ("handoff incomplete",)


def test_parked(fake, tmp_path):
    project = proj(fake, "ledger-service", parked_at=NOW - 7200)
    handoff = tmp_path / "HANDOFF.md"
    handoff.write_text("x")
    os.utime(handoff, (NOW - 3600, NOW - 3600))
    fake.handoffs[project.path] = handoff
    fake.git[project.path] = ("main", 3)
    rows, parked = board.build_board(NOW)
    assert rows == []
    assert parked == [ParkedRow(project="ledger-service", parked_at=NOW - 7200,
                                handoff_at=NOW - 3600, branch="main", dirty=3)]


def test_registered_project_never_parked_and_closed_is_not_listed(fake):
    proj(fake, "demo_skill")
    rows, parked = board.build_board(NOW)
    assert rows == [] and parked == []


def test_parked_but_reopened(fake):
    proj(fake, "ledger-service", parked_at=NOW - 7200)
    fake.workspaces = [ws("ledger-service", "W1", surf("S1"))]
    rows, parked = board.build_board(NOW)
    assert parked == []
    assert [(r.project, r.state) for r in rows] == [("ledger-service", "no_session")]


def test_row_order(fake):
    for name in ("Zeta", "alpha", "beta", "gamma", "delta"):
        proj(fake, name)
    fake.workspaces = [
        ws("Zeta", "W1", surf("S1")),
        ws("alpha", "W2", surf("S2")),
        ws("beta", "W3", surf("S3")),
        ws("gamma", "W4", surf("S4")),
        ws("delta", "W5", surf("S5")),
    ]
    fake.sessions = [
        sess("z", "W1", fake.root / "Zeta", state=IDLE, surface="S1"),
        sess("a", "W2", fake.root / "alpha", state=IDLE, surface="S2"),
        sess("b", "W3", fake.root / "beta", state=RUNNING, surface="S3"),
        sess("g", "W4", fake.root / "gamma", state=NEEDS_INPUT, surface="S4"),
    ]
    fake.untracked = [Untracked(pid=900, cwd=fake.root / "Echo", elapsed_seconds=1)]
    rows, _ = board.build_board(NOW)
    assert [(r.project, r.state) for r in rows] == [
        ("gamma", "needs_input"),
        ("beta", "running"),
        ("alpha", "idle"),
        ("Zeta", "idle"),
        ("delta", "no_session"),
        ("Echo", "outside_cmux"),
    ]


def test_flag_order_managed(fake):
    proj(fake, "demo_skill", stop_failed_at=NOW - 100)
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"), surf("S3"))]
    old = NOW - 5 * DAY
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", pid=500, at=old),
        sess("b", "W1", fake.root / "demo_skill", state=IDLE, surface="S2", pid=501, at=old),
        sess("c", "W1", fake.root / "demo_skill", state=IDLE, surface="S3", pid=502, at=old),
    ]
    fake.table = [shell(601, 501, 7240 + 86400), shell(602, 502, 843164)]
    assert only_row(fake).flags == ("stale", "stuck shell 9d 18h", "handoff incomplete",
                                    "+2 tabs")


def test_flag_order_untracked(fake):
    cwd = fake.root / "sparkUp"
    fake.untracked = [Untracked(pid=700, cwd=cwd, elapsed_seconds=100)]
    fake.activity[cwd] = NOW - 10 * DAY
    fake.table = [shell(701, 700, 100000)]
    assert only_row(fake).flags == ("untracked", "stale", "stuck shell 1d 3h")


def test_git_and_handoff(fake, tmp_path):
    project = proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    handoff = tmp_path / "HANDOFF.md"
    handoff.write_text("x")
    os.utime(handoff, (NOW - 27 * DAY, NOW - 27 * DAY))
    fake.handoffs[project.path] = handoff
    fake.git[project.path] = ("feat/x", 6)
    row = only_row(fake)
    assert (row.branch, row.dirty, row.handoff_at) == ("feat/x", 6, NOW - 27 * DAY)


def test_git_and_no_handoff(fake):
    project = proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.git[project.path] = (None, 0)
    row = only_row(fake)
    assert (row.branch, row.dirty, row.handoff_at) == (None, 0, None)


def test_parked_order(fake):
    proj(fake, "old", parked_at=NOW - 3 * DAY)
    proj(fake, "newest", parked_at=NOW - 60)
    proj(fake, "middle", parked_at=NOW - DAY)
    _, parked = board.build_board(NOW)
    assert [p.project for p in parked] == ["newest", "middle", "old"]


# --- the Home master agent is not a project ------------------------------------


def test_master_tracked_session_alone_in_home_has_no_row(fake):
    master = config.master_dir()
    fake.workspaces = [ws(config.HOME_WORKSPACE, "W0", surf("S0"), surf("S1", "Master"))]
    fake.sessions = [sess("m", "W0", master, state=RUNNING, surface="S1", pid=800)]
    rows, parked = board.build_board(NOW)
    assert rows == [] and parked == []
    # The master's pid is still cmux-tracked, so it is not reported as untracked.
    assert [tracked for tracked, _ in fake.calls["untracked_claude"]] == [{800}]


def test_master_tracked_session_beside_project_session_leaves_project_alone(fake):
    proj(fake, "demo_skill")
    master = config.master_dir()
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Project tab"), surf("S2", "Master tab"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=NOW - 3600),
        sess("m", "W1", master, state=NEEDS_INPUT, surface="S2", pid=800, at=NOW - 5),
    ]
    fake.table = [shell(801, 800, 843164)]
    row = only_row(fake)
    assert row.project == "demo_skill"
    assert row.state == "idle"
    assert row.doing == "Project tab"
    assert row.last_active == NOW - 3600
    assert row.flags == ()
    assert fake.calls["sidebar_status"] == []


def test_master_untracked_process_has_no_row(fake):
    fake.untracked = [Untracked(pid=700, cwd=config.master_dir(), elapsed_seconds=100)]
    rows, _ = board.build_board(NOW)
    assert rows == []
    assert fake.calls["last_transcript_activity"] == []


@pytest.mark.parametrize("link_side", ["cwd", "master_dir"])
def test_master_folder_matches_through_symlink_and_trailing_slash(fake, monkeypatch, tmp_path,
                                                                  link_side):
    real = config.master_dir()
    real.mkdir(parents=True)
    link = tmp_path / "master-link"
    link.symlink_to(real, target_is_directory=True)
    if link_side == "cwd":
        cwd = Path(f"{link}/")
    else:
        monkeypatch.setenv("CMUX_WORK_MASTER_DIR", f"{link}/")
        cwd = real
    fake.workspaces = [ws(config.HOME_WORKSPACE, "W0", surf("S1"))]
    fake.sessions = [sess("m", "W0", cwd, state=NEEDS_INPUT, surface="S1", pid=800)]
    fake.untracked = [Untracked(pid=700, cwd=cwd, elapsed_seconds=100)]
    rows, _ = board.build_board(NOW)
    assert rows == []


def test_master_sub_folder_is_not_the_master(fake):
    sub = config.master_dir() / "notes"
    fake.workspaces = [ws(config.HOME_WORKSPACE, "W0", surf("S1"))]
    fake.sessions = [sess("m", "W0", sub, state=IDLE, surface="S1")]
    fake.untracked = [Untracked(pid=700, cwd=sub, elapsed_seconds=100)]
    rows, _ = board.build_board(NOW)
    assert sorted((r.project, r.state) for r in rows) == [
        ("notes", "idle"), ("notes", "outside_cmux"),
    ]


def test_same_named_folder_elsewhere_is_not_the_master(fake):
    elsewhere = fake.root / config.master_dir().name
    assert elsewhere != config.master_dir()
    fake.workspaces = [ws("some tab title", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", elsewhere, state=IDLE, surface="S1")]
    fake.untracked = [Untracked(pid=700, cwd=elsewhere, elapsed_seconds=100)]
    rows, _ = board.build_board(NOW)
    assert sorted((r.project, r.state) for r in rows) == [
        ("home-master", "idle"), ("home-master", "outside_cmux"),
    ]


def test_cwd_none_is_never_the_master(fake):
    fake.untracked = [Untracked(pid=700, cwd=None, elapsed_seconds=100)]
    assert only_row(fake).project == "pid 700"


def test_cwd_that_cannot_be_resolved_is_not_the_master(fake, monkeypatch):
    broken = fake.root / "broken"
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == broken:
            raise OSError("no such folder")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    fake.untracked = [Untracked(pid=700, cwd=broken, elapsed_seconds=100)]
    assert only_row(fake).project == "broken"


def test_master_needing_input_never_makes_a_row_needs_input(fake):
    proj(fake, "demo_skill")
    master = config.master_dir()
    fake.workspaces = [
        ws(config.HOME_WORKSPACE, "W0", surf("S0"), surf("S1")),
        ws("demo_skill", "W1", surf("S2")),
    ]
    fake.sessions = [
        sess("m", "W0", master, state=NEEDS_INPUT, surface="S1", pid=800),
        sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S2"),
    ]
    fake.untracked = [Untracked(pid=801, cwd=master, elapsed_seconds=100)]
    rows, _ = board.build_board(NOW)
    assert [(r.project, r.state) for r in rows] == [("demo_skill", "running")]
    assert all(r.state != "needs_input" for r in rows)


def test_process_table_failure_propagates(fake, monkeypatch):
    def boom():
        raise subprocess.CalledProcessError(1, ["ps"])

    monkeypatch.setattr(sessions, "process_table", boom)
    with pytest.raises(subprocess.CalledProcessError):
        board.build_board(NOW)


# --- sessions of a row (multi-session) -----------------------------------------------


def worker_cwd(fake: Fake, project: str, worker: str) -> Path:
    """The working folder of `worker`'s session: its worktree under the project."""
    return fake.root / project / ".claude" / "worktrees" / f"{workers.slug(project)}-{worker}"


def test_ms_session_info_fields_and_row_default():
    assert list(SessionInfo.__dataclass_fields__) == [
        "role", "state", "doing", "last_active", "pid", "session_id", "started_at",
    ]
    assert SessionInfo.__dataclass_params__.frozen
    row = Row(project="p", state="idle", doing=None, last_active=None, branch=None, dirty=0,
              handoff_at=None, flags=(), workspace_ref=None, description=None)
    assert row.sessions == ()


def test_ms_sessions_on_a_row(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "✳ Worker job"), surf("S2", "Main job"))]
    fake.sessions = [
        sess("b", "W1", worker_cwd(fake, "demo_skill", "w1"), state=RUNNING, surface="S1",
             pid=501, at=NOW - 30),
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S2", pid=500,
             at=NOW - 3600),
    ]
    assert only_row(fake).sessions == (
        SessionInfo(role="main", state="idle", doing="Main job", last_active=NOW - 3600,
                    pid=500, session_id="a"),
        SessionInfo(role="w1", state="running", doing="Worker job", last_active=NOW - 30,
                    pid=501, session_id="b"),
    )


def test_ms_session_unknowns_are_none(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Title"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", surface="S-NOWHERE", pid=None,
                          at=0.0)]
    assert only_row(fake).sessions == (
        SessionInfo(role="main", state="idle", doing=None, last_active=None, pid=None,
                    session_id="a"),
    )


def test_ms_sessions_order_main_workers_other_then_surface_order(fake):
    proj(fake, "demo_skill")
    root = fake.root / "demo_skill"
    fake.workspaces = [ws("demo_skill", "W1", *(surf(f"S{i}", f"T{i}") for i in range(1, 7)))]
    fake.sessions = [
        sess("other", "W1", root / "docs", surface="S1"),
        sess("w2", "W1", worker_cwd(fake, "demo_skill", "w2"), surface="S2"),
        sess("main-late", "W1", root, surface="S6"),
        sess("w1", "W1", worker_cwd(fake, "demo_skill", "w1") / "src", surface="S3"),
        sess("main-early", "W1", root, surface="S4"),
        sess("w3", "W1", worker_cwd(fake, "demo_skill", "w3"), surface="S5"),
    ]
    assert [(s.role, s.doing) for s in only_row(fake).sessions] == [
        ("main", "T4"), ("main", "T6"), ("w1", "T3"), ("w2", "T2"), ("w3", "T5"),
        ("other", "T1"),
    ]


def test_ms_row_state_doing_last_active_unchanged(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Main job"), surf("S2", "Asks you"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=IDLE, surface="S1", at=NOW - 10),
        sess("b", "W1", worker_cwd(fake, "demo_skill", "w1"), state=NEEDS_INPUT, surface="S2",
             at=NOW - 3600),
    ]
    row = only_row(fake)
    assert (row.state, row.doing, row.last_active) == ("needs_input", "Asks you", NOW - 10)


@pytest.mark.parametrize("count, flag", [(1, "+1 worker"), (2, "+2 workers"), (3, "+3 workers")])
def test_ms_flag_workers(fake, count, flag):
    proj(fake, "demo_skill")
    names = workers.WORKER_NAMES[:count]
    fake.workspaces = [ws("demo_skill", "W1", surf("S0"), *(surf(n) for n in names))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", surface="S0")] + [
        sess(n, "W1", worker_cwd(fake, "demo_skill", n), surface=n) for n in names
    ]
    assert only_row(fake).flags == (flag,)


def test_ms_flag_other_extras_and_both_workers_first(fake):
    proj(fake, "demo_skill", stop_failed_at=NOW - 100)
    root = fake.root / "demo_skill"
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"), surf("S3"), surf("S4"))]
    fake.sessions = [
        sess("a", "W1", root, surface="S1"),
        sess("b", "W1", root, surface="S2"),
        sess("c", "W1", root / "docs", surface="S3"),
        sess("d", "W1", worker_cwd(fake, "demo_skill", "w1"), surface="S4"),
    ]
    assert only_row(fake).flags == ("handoff incomplete", "+1 worker", "+2 tabs")


def test_ms_flag_one_other_extra_is_a_tab(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", surface="S1"),
        sess("b", "W1", fake.root / "demo_skill" / "docs", surface="S2"),
    ]
    assert only_row(fake).flags == ("+1 tab",)


def test_ms_only_a_worker_is_the_rows_session_and_no_flag(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", "Worker job"))]
    fake.sessions = [sess("a", "W1", worker_cwd(fake, "demo_skill", "w2"), state=RUNNING,
                          surface="S1", pid=7)]
    row = only_row(fake)
    assert (row.state, row.doing, row.flags) == ("running", "Worker job", ())
    assert [s.role for s in row.sessions] == ["w2"]


def test_ms_two_workers_without_main_flag_one_worker(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("a", "W1", worker_cwd(fake, "demo_skill", "w1"), surface="S1"),
        sess("b", "W1", worker_cwd(fake, "demo_skill", "w2"), surface="S2"),
    ]
    assert only_row(fake).flags == ("+1 worker",)


def test_ms_single_session_takes_the_sidebar_override(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT, surface="S1")]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    row = only_row(fake)
    assert row.state == "running"
    assert [s.state for s in row.sessions] == ["running"]


def test_ms_rows_without_sessions(fake):
    proj(fake, "demo_skill")
    proj(fake, "ledger-service", parked_at=NOW - 7200)
    fake.workspaces = [ws("demo_skill", "W1", surf("S1")), ws("ledger-service", "W2", surf("S2"))]
    fake.untracked = [Untracked(pid=700, cwd=fake.root / "sparkUp", elapsed_seconds=100)]
    rows, parked = board.build_board(NOW)
    assert sorted((r.project, r.sessions) for r in rows) == [
        ("demo_skill", ()), ("ledger-service", ()), ("sparkUp", ()),
    ]
    assert parked == []


def test_ms_master_never_in_sessions(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", surface="S1", pid=500),
        sess("m", "W1", config.master_dir(), state=NEEDS_INPUT, surface="S2", pid=800),
    ]
    row = only_row(fake)
    assert [(s.role, s.pid) for s in row.sessions] == [("main", 500)]
    assert row.flags == ()


# --- session identity ----------------------------------------------------------


def test_si_tracked_session_carries_id_and_start(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("sess-a", "W1", fake.root / "demo_skill", surface="S1", started_at=1000.0),
        sess("sess-b", "W1", fake.root / "demo_skill" / "docs", surface="S2"),
    ]
    info = only_row(fake).sessions[0]
    assert (info.session_id, info.started_at) == ("sess-a", 1000.0)


def test_si_single_session_row_keeps_id_and_start(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("sess-a", "W1", fake.root / "demo_skill", state=NEEDS_INPUT,
                          surface="S1", started_at=1000.0)]
    fake.sidebar = {"workspace:W1": {"claude_code": "Running"}}
    (info,) = only_row(fake).sessions
    assert (info.state, info.session_id, info.started_at) == ("running", "sess-a", 1000.0)


def test_si_two_sessions_each_carry_their_own(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"), surf("S2"))]
    fake.sessions = [
        sess("sess-w1", "W1", worker_cwd(fake, "demo_skill", "w1"), surface="S1",
             started_at=2000.0),
        sess("sess-main", "W1", fake.root / "demo_skill", surface="S2", started_at=1000.0),
    ]
    assert [(s.role, s.session_id, s.started_at) for s in only_row(fake).sessions] == [
        ("main", "sess-main", 1000.0), ("w1", "sess-w1", 2000.0),
    ]


def test_si_unknown_start_is_none(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1"))]
    fake.sessions = [sess("sess-a", "W1", fake.root / "demo_skill", surface="S1")]
    (info,) = only_row(fake).sessions
    assert (info.session_id, info.started_at) == ("sess-a", None)


def test_si_old_constructor_defaults_both_to_none():
    info = SessionInfo("main", "idle", "Job", NOW - 60, 500)
    assert (info.session_id, info.started_at) == (None, None)


def test_si_json_session_keys_unchanged():
    info = SessionInfo(role="main", state="idle", doing="Job", last_active=NOW - 60, pid=500,
                       session_id="sess-a", started_at=1000.0)
    row = Row(project="demo_skill", state="idle", doing="Job", last_active=NOW - 60,
              branch=None, dirty=0, handoff_at=None, flags=(), workspace_ref="workspace:W1",
              description=None, sessions=(info, info))
    out = json.loads(status_cli.to_json([row], [], set(), NOW))
    for session in out["rows"][0]["sessions"]:
        assert set(session) == {"role", "state", "doing", "last_active", "instructed",
                                "name_prefix"}


# --- what a session is doing when its pane has no title ---------------------------
# Claude Code titles a pane only after a person types a prompt, so a session
# driven by messages from another session shows `Claude Code`. The board then
# takes the sidebar's program status (one session in the workspace), else the
# first line of the last message cmux recorded for the session.

UNTITLED = "✳ Claude Code"
PROGRAM_STATUS = "claude-code · Parser fix ready for review"


def one_untitled(fake: Fake, *, title: str = UNTITLED, state: str = IDLE,
                 lifecycle: str | None = "idle", last_body: str | None = "Done with the parser",
                 sidebar: dict[str, str] | None = None) -> None:
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", title))]
    fake.sessions = [sess("a", "W1", fake.root / "demo_skill", state=state, surface="S1",
                          lifecycle=lifecycle, last_body=last_body)]
    fake.sidebar = {"workspace:W1": {"program_status": PROGRAM_STATUS} if sidebar is None else sidebar}


def test_doing_title_wins_and_the_sidebar_is_not_read(fake):
    one_untitled(fake, title="✳ Fix the parser", state=NEEDS_INPUT, lifecycle="needsInput")
    row = only_row(fake)
    assert (row.doing, [s.doing for s in row.sessions]) == ("Fix the parser", ["Fix the parser"])
    assert fake.calls["sidebar_status"] == []


def test_doing_program_status_comes_second(fake):
    one_untitled(fake)
    row = only_row(fake)
    assert row.doing == "Parser fix ready for review"
    assert [s.doing for s in row.sessions] == ["Parser fix ready for review"]


def test_doing_last_body_comes_third(fake):
    one_untitled(fake, sidebar={"claude_code": "Idle"})
    assert only_row(fake).doing == "Done with the parser"


def test_doing_is_none_when_nothing_says_anything(fake):
    one_untitled(fake, sidebar={}, last_body=None)
    row = only_row(fake)
    assert (row.doing, [s.doing for s in row.sessions]) == (None, [None])


@pytest.mark.parametrize("title", ["Claude Code", "claude code", "zsh", "~/Desktop/Code"])
def test_doing_falls_back_for_every_title_that_says_nothing(fake, title):
    one_untitled(fake, title=title)
    assert only_row(fake).doing == "Parser fix ready for review"


def test_doing_falls_back_for_a_session_without_a_surface(fake):
    one_untitled(fake, sidebar={})
    fake.sessions = [replace(fake.sessions[0], surface_id="S-NOWHERE")]
    assert only_row(fake).doing == "Done with the parser"


@pytest.mark.parametrize("value", [
    "claude-code",  # no separator
    "claude-code · ",  # nothing after it
    "claude-code ·    ",
    "claude-code · Working",  # the generic word
    "claude-code · working",
    "claude-code ·  WORKING ",
])
def test_doing_program_status_that_says_nothing(fake, value):
    one_untitled(fake, sidebar={"program_status": value})
    assert only_row(fake).doing == "Done with the parser"


def test_doing_program_status_key_missing(fake):
    one_untitled(fake, sidebar={"claude_code": "Running", "other": "x · y"})
    assert only_row(fake).doing == "Done with the parser"


@pytest.mark.parametrize("value, expected", [
    ("claude-code · Parser plan · then docs", "Parser plan · then docs"),
    ("claude-code ·   Parser plan  ", "Parser plan"),
    (" · Parser plan", "Parser plan"),
])
def test_doing_program_status_loses_only_the_program_and_first_separator(fake, value, expected):
    one_untitled(fake, sidebar={"program_status": value})
    assert only_row(fake).doing == expected


def test_doing_program_status_skipped_for_two_sessions(fake):
    proj(fake, "demo_skill")
    fake.workspaces = [ws("demo_skill", "W1", surf("S1", UNTITLED), surf("S2", UNTITLED))]
    fake.sessions = [
        sess("a", "W1", fake.root / "demo_skill", state=RUNNING, surface="S1", lifecycle="running",
             last_body="First session's message"),
        sess("b", "W1", fake.root / "demo_skill" / "docs", surface="S2", lifecycle="idle",
             last_body="Second session's message"),
    ]
    fake.sidebar = {"workspace:W1": {"program_status": PROGRAM_STATUS}}
    row = only_row(fake)
    assert row.doing == "First session's message"
    assert [s.doing for s in row.sessions] == ["First session's message", "Second session's message"]
    assert fake.calls["sidebar_status"] == []


def test_doing_sidebar_failure_falls_to_last_body(fake):
    one_untitled(fake)
    fake.sidebar_error = True
    assert only_row(fake).doing == "Done with the parser"
    assert fake.calls["sidebar_status"] == ["workspace:W1"]


@pytest.mark.parametrize("body, expected", [
    ("\n  \n  Done with the parser  \nSecond line", "Done with the parser"),
    ("One line", "One line"),
    ("First\r\nSecond", "First"),
])
def test_doing_last_body_first_non_blank_line_stripped(fake, body, expected):
    one_untitled(fake, sidebar={}, last_body=body)
    assert only_row(fake).doing == expected


# The fallback texts are free text that often starts with Markdown marks. The
# workspace description is passed to cmux as the value after `--description`,
# where a leading `-` could be read as an option, so leading marks are dropped
# as `cmux.clean_title` drops them from a title.


@pytest.mark.parametrize("body, expected", [
    ("- Fixed the parser", "Fixed the parser"),
    ("## Summary\nThe parser now reads both forms.", "Summary"),
    ("---\n  \n- Real line\nmore", "Real line"),
    ("***\n___\n", None),
    ("> 1. First step", "1. First step"),
])
def test_doing_last_body_loses_leading_marks(fake, body, expected):
    one_untitled(fake, sidebar={}, last_body=body)
    assert only_row(fake).doing == expected


def test_doing_last_body_loses_only_leading_marks_not_later_ones(fake):
    one_untitled(fake, sidebar={}, last_body="**Done** with it")
    assert only_row(fake).doing == "Done** with it"


@pytest.mark.parametrize("value, expected", [
    ("claude-code · - Fixed the parser", "Fixed the parser"),
    ("claude-code · ## Summary", "Summary"),
    ("claude-code · **Done** with it", "Done** with it"),
])
def test_doing_program_status_loses_leading_marks(fake, value, expected):
    one_untitled(fake, sidebar={"program_status": value})
    assert only_row(fake).doing == expected


@pytest.mark.parametrize("value", [
    "claude-code · · …",  # no letter or digit at all
    "claude-code · --",
    "claude-code · - Working",  # the generic word once its mark is gone
    "claude-code · ** working",
])
def test_doing_program_status_of_only_marks_or_the_generic_word_says_nothing(fake, value):
    one_untitled(fake, sidebar={"program_status": value})
    assert only_row(fake).doing == "Done with the parser"


def test_doing_marks_dropped_only_from_fallback_texts_not_from_titles(fake):
    # A title keeps clean_title's own rule; the doing text never starts with `-`.
    one_untitled(fake, title="✳ Fix the parser")
    assert only_row(fake).doing == "Fix the parser"


def test_sidebar_read_once_for_the_legacy_correction_and_the_doing(fake):
    # A cmux without `agentLifecycle`: the state correction and the "doing"
    # fallback both need the sidebar, for the row and for its one session.
    one_untitled(fake, state=NEEDS_INPUT, lifecycle=None,
                 sidebar={"claude_code": "Running", "program_status": PROGRAM_STATUS})
    row = only_row(fake)
    assert (row.state, row.doing) == ("running", "Parser fix ready for review")
    assert [(s.state, s.doing) for s in row.sessions] == [("running", "Parser fix ready for review")]
    assert fake.calls["sidebar_status"] == ["workspace:W1"]


def test_sidebar_read_once_per_workspace_and_only_where_needed(fake):
    for name in ("alpha", "bravo", "charlie"):
        proj(fake, name)
    fake.workspaces = [
        ws("alpha", "W1", surf("S1", UNTITLED)),
        ws("bravo", "W2", surf("S2", "Titled work")),
        ws("charlie", "W3", surf("S3", UNTITLED)),
    ]
    fake.sessions = [
        sess("a", "W1", fake.root / "alpha", state=NEEDS_INPUT, surface="S1", lifecycle="needsInput"),
        sess("b", "W2", fake.root / "bravo", state=NEEDS_INPUT, surface="S2", lifecycle="needsInput"),
        sess("c", "W3", fake.root / "charlie", state=NEEDS_INPUT, surface="S3", lifecycle=None),
    ]
    fake.sidebar = {
        "workspace:W1": {"claude_code": "Running", "program_status": "claude-code · Alpha work"},
        "workspace:W2": {"claude_code": "Running", "program_status": "claude-code · Bravo work"},
        "workspace:W3": {"claude_code": "Running", "program_status": "claude-code · Charlie work"},
    }
    rows, _ = board.build_board(NOW)
    assert sorted((r.project, r.state, r.doing) for r in rows) == [
        ("alpha", "needs_input", "Alpha work"),
        ("bravo", "needs_input", "Titled work"),
        ("charlie", "running", "Charlie work"),
    ]
    assert sorted(fake.calls["sidebar_status"]) == ["workspace:W1", "workspace:W3"]


def test_doing_fallback_reaches_the_json_through_the_existing_fields(fake):
    one_untitled(fake)
    out = json.loads(status_cli.to_json(*board.build_board(NOW), set(), NOW))
    assert out["rows"][0]["doing"] == "Parser fix ready for review"
    assert out["rows"][0]["sessions"][0]["doing"] == "Parser fix ready for review"
