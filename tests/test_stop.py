"""Tests for cmuxwork.stop.

Nothing here runs the real cmux, `ps`, git, or touches the real state file:
every function of `cmux`, `sessions` and `projects` that the stop sequence
calls is replaced by a fake that acts on an in-memory `World`, the three
process seams fail the test if reached, and the project folder (with its
HANDOFF.md) is a pytest temp directory whose mtimes are set with os.utime.

Time is a fake clock: `world.now()` reads it and `world.sleep(n)` advances it
and fires any scheduled change that has come due, so no test waits.
"""
import dataclasses
import json
import os
import subprocess
from pathlib import Path

import pytest

from cmuxwork import cmux, config, discovery, projects, sessions, stop
from cmuxwork.cmux import CmuxError, Surface, Workspace
from cmuxwork.config import (
    DEFAULT_HANDOFF_COMMAND,
    EXIT_COMMAND,
    EXIT_WAIT_SECONDS,
    HANDOFF_TIMEOUT_SECONDS,
    IDLE_WAIT_TIMEOUT_SECONDS,
    POLL_INTERVAL_SECONDS,
)
from cmuxwork.projects import Project
from cmuxwork.sessions import IDLE, NEEDS_INPUT, RUNNING, Proc, Session
from cmuxwork.stop import StopOutcome, foreground_commands, stop_project

NAME = "demo"
T_START = 1_000_000.0
OLD_EVENT = T_START - 1000
CLAUDE_PID = 4242
SECOND_PID = 4343
WS_ID = "WS-ID"
WS_REF = "workspace:7"
CLAUDE_SURFACE = Surface("SURF-1", "surface:3", "Claude Code", "ttys001", "terminal", "pane:1")
SHELL_SURFACE = Surface("SURF-2", "surface:4", "zsh", "ttys002", "terminal", "pane:2")
SECOND_CLAUDE_SURFACE = Surface("SURF-3", "surface:5", "Claude Code", "ttys003", "terminal", "pane:1")
# The handoff text a config file sets in the tests that write one.
CONFIGURED_HANDOFF = "/my:handoff"
ALLOWED_TEXTS = {DEFAULT_HANDOFF_COMMAND, CONFIGURED_HANDOFF, EXIT_COMMAND}
MAX_SLEEPS = 10_000

ALL_SENT_TEXTS: list[str] = []


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not run cmux, ps, lsof, git or send a signal")


class World:
    """The fake cmux, Claude sessions, process table, state file and clock."""

    def __init__(self, project_dir: Path):
        self.clock = T_START
        self.project_dir = project_dir
        self.state = {NAME: Project(name=NAME, path=project_dir, color="Orange")}
        self.workspaces = [
            Workspace(WS_ID, WS_REF, NAME, None, True, (CLAUDE_SURFACE, SHELL_SURFACE))
        ]
        self.sessions: dict[str, Session] = {}
        self.alive: set[int] = set()
        self.table: list[Proc] = []
        self.calls: list[tuple] = []
        self.timers: list[tuple[float, object]] = []
        self.typed: dict[str, str] = {}
        # Per surface ref: how Claude reacts to the handoff command.
        self.handoff_behavior: dict[str, str] = {}
        # The text Claude treats as the handoff command (the configured one).
        self.handoff_text = DEFAULT_HANDOFF_COMMAND
        # Per surface ref: whether Claude exits after /exit.
        self.exits: dict[str, bool] = {}
        self.close_error: Exception | None = None
        self.send_error: Exception | None = None
        self.sleeps = 0
        # Called on every process_table() read: lets a test change a session
        # between the handoffs and the exit phase, where nothing sleeps.
        self.on_process_table = None

    # --- helpers for building a scenario ---------------------------------

    def add_session(self, session_id, surface_id, *, pid=CLAUDE_PID, state=IDLE,
                    last_event_at=OLD_EVENT, workspace_id=WS_ID):
        self.sessions[session_id] = Session(
            session_id=session_id,
            workspace_id=workspace_id,
            surface_id=surface_id,
            cwd=self.project_dir,
            pid=pid,
            state=state,
            last_event_at=last_event_at,
        )
        if pid is not None:
            self.alive.add(pid)

    def set_state(self, session_id, state, last_event_at=None):
        session = self.sessions[session_id]
        self.sessions[session_id] = dataclasses.replace(
            session,
            state=state,
            last_event_at=self.clock if last_event_at is None else last_event_at,
        )

    def after(self, seconds, change):
        self.timers.append((self.clock + seconds, change))

    def write_handoff(self, mtime):
        path = self.project_dir / "HANDOFF.md"
        path.write_text("handoff\n")
        os.utime(path, (mtime, mtime))

    def session_on(self, surface_ref):
        surface_id = next(
            s.id for w in self.workspaces for s in w.surfaces if s.ref == surface_ref
        )
        return next(s for s in self.sessions.values() if s.surface_id == surface_id)

    def actions(self):
        """The calls that change something or reach the user, in order."""
        kinds = {"send_text", "send_key", "close_workspace", "update_project", "out"}
        return [c for c in self.calls if c[0] in kinds]

    def of_kind(self, kind):
        return [c for c in self.calls if c[0] == kind]

    def sent(self):
        return [c for c in self.calls if c[0] in ("send_text", "send_key")]

    # --- fakes ----------------------------------------------------------

    def now(self):
        self.calls.append(("now",))
        return self.clock

    def sleep(self, seconds):
        self.sleeps += 1
        if self.sleeps > MAX_SLEEPS:
            raise AssertionError("stop_project slept too many times")
        self.calls.append(("sleep", seconds))
        self.clock += seconds
        due = [t for t in self.timers if t[0] <= self.clock]
        self.timers = [t for t in self.timers if t[0] > self.clock]
        for _, change in sorted(due, key=lambda t: t[0]):
            change()

    def out(self, text):
        self.calls.append(("out", text))

    def tree(self):
        self.calls.append(("tree",))
        return list(self.workspaces)

    def load_sessions(self):
        self.calls.append(("load_sessions",))
        return [s for s in self.sessions.values() if s.pid is None or s.pid in self.alive]

    def process_table(self):
        self.calls.append(("process_table",))
        if self.on_process_table is not None:
            self.on_process_table()
        return list(self.table)

    def pid_alive(self, pid):
        self.calls.append(("pid_alive", pid))
        return pid in self.alive

    def load_state(self):
        self.calls.append(("load_state",))
        return {name: dataclasses.replace(p) for name, p in self.state.items()}

    def update_project(self, name, **changes):
        self.calls.append(("update_project", name, changes))
        if name not in self.state:
            raise ValueError(f"unknown project: {name!r}")
        self.state[name] = dataclasses.replace(self.state[name], **changes)
        return self.state[name]

    def close_workspace(self, ref):
        self.calls.append(("close_workspace", ref))
        if self.close_error is not None:
            raise self.close_error
        self.workspaces = [w for w in self.workspaces if w.ref != ref]

    def close_surface(self, workspace_ref, surface_ref):
        self.calls.append(("close_surface", workspace_ref, surface_ref))
        self.workspaces = [
            dataclasses.replace(w, surfaces=tuple(s for s in w.surfaces if s.ref != surface_ref))
            if w.ref == workspace_ref else w
            for w in self.workspaces
        ]

    def send_text(self, surface_ref, text):
        self.calls.append(("send_text", surface_ref, text))
        ALL_SENT_TEXTS.append(text)
        if self.send_error is not None:
            raise self.send_error
        self.typed[surface_ref] = text

    def send_key(self, surface_ref, key):
        self.calls.append(("send_key", surface_ref, key))
        if key != "enter":
            return
        text = self.typed.pop(surface_ref, None)
        if text == self.handoff_text:
            self._react_to_handoff(surface_ref)
        elif text == EXIT_COMMAND:
            self._react_to_exit(surface_ref)

    def _react_to_handoff(self, surface_ref):
        session = self.session_on(surface_ref)
        sid = session.session_id
        behavior = self.handoff_behavior.get(surface_ref, "lands")
        if behavior == "idle_no_event":
            # Claude never picks the command up: the old idle stays, the file changes.
            self.after(3, lambda: self.write_handoff(self.clock))
            return
        self.set_state(sid, RUNNING)
        if behavior == "never":
            return

        def finish():
            self.set_state(sid, IDLE)
            if behavior == "lands":
                self.write_handoff(self.clock)
            elif behavior == "old_file":
                self.write_handoff(T_START - 100)
            elif behavior == "lands_in_cwd":
                # A worker writes its handoff in its own folder (its worktree).
                path = self.sessions[sid].cwd / "HANDOFF.md"
                path.write_text("handoff\n")
                os.utime(path, (self.clock, self.clock))

        self.after(3, finish)

    def _react_to_exit(self, surface_ref):
        session = self.session_on(surface_ref)
        if not self.exits.get(surface_ref, True):
            return
        pid = session.pid
        tty = next(s.tty for w in self.workspaces for s in w.surfaces if s.ref == surface_ref)

        def leave():
            # Claude's process ends and its `claude` row leaves the tab's tty.
            if pid is not None:
                self.alive.discard(pid)
            self.table = [
                p for p in self.table
                if not (p.tty == tty and Path(p.command.split()[0]).name == "claude")
            ]

        self.after(2, leave)


@pytest.fixture
def world(monkeypatch, tmp_path):
    project_dir = tmp_path / NAME
    project_dir.mkdir()
    w = World(project_dir)
    monkeypatch.setenv("CMUX_WORK_STATE_FILE", str(tmp_path / "state" / "projects.json"))
    monkeypatch.setenv("CMUX_WORK_CMUXTERM_DIR", str(tmp_path / "cmuxterm"))
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)
    monkeypatch.setattr(discovery, "run_git", _forbidden)
    monkeypatch.setattr(os, "kill", _forbidden)
    monkeypatch.setattr(os, "killpg", _forbidden)
    monkeypatch.setattr(subprocess, "run", _forbidden)
    monkeypatch.setattr(subprocess, "Popen", _forbidden)
    monkeypatch.setattr(cmux, "tree", w.tree)
    monkeypatch.setattr(cmux, "send_text", w.send_text)
    monkeypatch.setattr(cmux, "send_key", w.send_key)
    monkeypatch.setattr(cmux, "close_workspace", w.close_workspace)
    monkeypatch.setattr(sessions, "load_sessions", w.load_sessions)
    monkeypatch.setattr(sessions, "process_table", w.process_table)
    monkeypatch.setattr(sessions, "pid_alive", w.pid_alive)
    monkeypatch.setattr(projects, "load_state", w.load_state)
    monkeypatch.setattr(projects, "update_project", w.update_project)
    yield w
    # Suite-wide privacy rule: nothing but the two commands is ever typed.
    for call in w.of_kind("send_text"):
        assert call[2] in ALLOWED_TEXTS


def run_stop(world, **kwargs):
    return stop_project(NAME, now=world.now, sleep=world.sleep, out=world.out, **kwargs)


def assert_nothing_sent_or_closed(world):
    assert world.of_kind("send_text") == []
    assert world.of_kind("send_key") == []
    assert world.of_kind("close_workspace") == []


def assert_open_and_not_parked(world):
    assert world.of_kind("close_workspace") == []
    assert world.state[NAME].parked_at is None


def handoff_sends(ref, text=DEFAULT_HANDOFF_COMMAND):
    return [("send_text", ref, text), ("send_key", ref, "enter")]


def exit_sends(ref):
    return [("send_text", ref, EXIT_COMMAND), ("send_key", ref, "enter")]


# --- owner decision 1: unknown project ---------------------------------------


def test_not_a_project_returns_before_anything(world):
    world.state = {}
    world.add_session("s1", CLAUDE_SURFACE.id)

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="not_a_project")
    assert world.of_kind("tree") == []
    assert world.of_kind("load_sessions") == []
    assert_nothing_sent_or_closed(world)
    assert world.of_kind("update_project") == []


def test_not_a_project_even_with_force(world):
    world.state = {}
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world, force=True).result == "not_a_project"
    assert_nothing_sent_or_closed(world)


# --- not open / no session ---------------------------------------------------


def test_not_open(world):
    world.workspaces = []

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="not_open")
    assert_nothing_sent_or_closed(world)


def test_not_open_ignores_other_titles(world):
    world.workspaces = [dataclasses.replace(world.workspaces[0], title="other")]
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world).result == "not_open"
    assert_nothing_sent_or_closed(world)


@pytest.mark.parametrize("force", [False, True])
def test_no_session(world, force):
    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="no_session")
    assert_nothing_sent_or_closed(world)
    assert world.of_kind("update_project") == []


def test_no_session_when_sessions_belong_to_other_workspaces(world):
    world.add_session("s1", CLAUDE_SURFACE.id, workspace_id="OTHER-WS")

    assert run_stop(world).result == "no_session"
    assert_nothing_sent_or_closed(world)


@pytest.mark.parametrize("surface_id", [None, "SURF-NOWHERE"])
def test_no_session_when_the_only_session_matches_no_surface(world, surface_id):
    world.add_session("s1", surface_id)

    assert run_stop(world, force=True).result == "no_session"
    assert_nothing_sent_or_closed(world)


# --- final review I1: two workspaces with the project's title ---------------------


def test_ambiguous_title_returns_before_anything_is_read_or_sent(world):
    twin = Workspace("WS-TWIN", "workspace:8", NAME, None, False, (SHELL_SURFACE,))
    world.workspaces = [world.workspaces[0], twin]
    world.add_session("s1", CLAUDE_SURFACE.id)

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="ambiguous_title")
    assert world.of_kind("load_sessions") == []
    assert world.of_kind("process_table") == []
    assert_nothing_sent_or_closed(world)
    assert world.of_kind("update_project") == []


def test_ambiguous_title_even_with_force(world):
    world.workspaces = [world.workspaces[0], dataclasses.replace(world.workspaces[0], id="WS-B")]
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world, force=True) == StopOutcome(result="ambiguous_title")
    assert_nothing_sent_or_closed(world)


def test_not_a_project_comes_before_ambiguous_title(world):
    world.state = {}
    world.workspaces = [world.workspaces[0], dataclasses.replace(world.workspaces[0], id="WS-B")]

    assert run_stop(world) == StopOutcome(result="not_a_project")


def test_one_matching_title_among_others_is_not_ambiguous(world):
    other = Workspace("WS-OTHER", "workspace:8", "other", None, False, (SHELL_SURFACE,))
    world.workspaces = [other, world.workspaces[0]]
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world).result == "parked"
    assert world.of_kind("close_workspace") == [("close_workspace", WS_REF)]


# --- owner decision 2: unmatched tab -------------------------------------------


@pytest.mark.parametrize("surface_id", [None, "SURF-NOWHERE"])
def test_unmatched_session_returns_before_anything_is_sent(world, surface_id):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.add_session("s2", surface_id, pid=SECOND_PID)

    outcome = run_stop(world, force=True)

    assert outcome == StopOutcome(result="unmatched_session")
    assert_nothing_sent_or_closed(world)
    assert world.of_kind("update_project") == []


# --- ruling E: a session without a pid must have claude on its tty ------------------


def test_pid_none_with_claude_on_its_tty_proceeds(world):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    world.table = [Proc(77, 1, 50, "ttys001", "/opt/homebrew/bin/claude --resume abc")]

    assert run_stop(world).result == "parked"
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)


def test_pid_none_with_only_a_shell_on_its_tty_is_no_session(world):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    # Claude ended there; the tab is a plain shell now, and claude runs elsewhere.
    world.table = [Proc(70, 1, 50, "ttys001", "-zsh"), Proc(71, 1, 50, "ttys002", "claude")]

    assert run_stop(world, force=True) == StopOutcome(result="no_session")
    assert_nothing_sent_or_closed(world)


def test_pid_none_on_a_surface_without_tty_is_no_session(world):
    no_tty = dataclasses.replace(CLAUDE_SURFACE, tty=None)
    world.workspaces = [dataclasses.replace(world.workspaces[0], surfaces=(no_tty, SHELL_SURFACE))]
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    # A tty-less claude (an IDE or headless one) must not confirm a tty-less tab.
    world.table = [CLAUDE_PROC, Proc(78, 1, 5, None, "claude")]

    assert run_stop(world).result == "no_session"
    assert_nothing_sent_or_closed(world)


def test_two_sessions_one_pid_none_without_claude_is_unmatched(world):
    two_tab_world(world)
    world.add_session("s2", SECOND_CLAUDE_SURFACE.id, pid=None)
    world.table = [CLAUDE_PROC, Proc(70, 1, 50, "ttys003", "-zsh")]

    assert run_stop(world, force=True) == StopOutcome(result="unmatched_session")
    assert_nothing_sent_or_closed(world)


def test_pid_none_check_propagates_ps_failure_before_sending(world, monkeypatch):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)

    def broken():
        raise subprocess.CalledProcessError(1, ["ps"])

    monkeypatch.setattr(sessions, "process_table", broken)

    with pytest.raises(subprocess.CalledProcessError):
        run_stop(world)
    assert_nothing_sent_or_closed(world)


# --- rulings B and C: session_changed ----------------------------------------------


def assert_no_exit_typed(world):
    assert [c for c in world.of_kind("send_text") if c[2] == EXIT_COMMAND] == []


@pytest.mark.parametrize("force", [False, True])
def test_first_tab_needs_input_during_second_handoff(world, force):
    two_tab_world(world)
    # Tab 1 lands at T+5; tab 2 is sent at T+5 and lands at T+10. Tab 1 hits a
    # permission prompt in between.
    world.after(7, lambda: world.set_state("s1", NEEDS_INPUT))
    # Running work too: the session check must come before the running-work check.
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, SHELL_PANE_JOB]

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="session_changed")
    assert_no_exit_typed(world)
    assert world.of_kind("out") == []
    assert_open_and_not_parked(world)


@pytest.mark.parametrize("force", [False, True])
def test_single_tab_goes_running_before_exit(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.on_process_table = lambda: world.set_state("s1", RUNNING)

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="session_changed")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_idle_tab_with_a_newer_event_is_changed(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    # Still idle, but a whole new turn finished after the handoff landed.
    world.on_process_table = lambda: world.set_state("s1", IDLE, last_event_at=world.clock + 1)

    assert run_stop(world, force=True) == StopOutcome(result="session_changed")
    assert_no_exit_typed(world)
    assert_open_and_not_parked(world)


@pytest.mark.parametrize(
    "change",
    [
        {"surface_id": SHELL_SURFACE.id},
        {"workspace_id": "OTHER-WS"},
    ],
)
def test_tab_moved_after_handoff_is_changed(world, change):
    world.add_session("s1", CLAUDE_SURFACE.id)

    def move():
        world.sessions["s1"] = dataclasses.replace(world.sessions["s1"], **change)

    world.on_process_table = move

    assert run_stop(world, force=True) == StopOutcome(result="session_changed")
    assert_no_exit_typed(world)


def test_tab_gone_after_handoff_is_changed(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.on_process_table = lambda: world.sessions.pop("s1")

    assert run_stop(world, force=True) == StopOutcome(result="session_changed")
    assert_no_exit_typed(world)


def test_second_tab_changes_while_first_exits(world):
    two_tab_world(world)
    # Tab 1 gets /exit and dies two seconds later; meanwhile tab 2 starts a turn.
    world.on_process_table = lambda: world.after(1, lambda: world.set_state("s2", RUNNING))

    outcome = run_stop(world, force=True)

    assert outcome == StopOutcome(result="session_changed")
    assert world.sent()[-2:] == exit_sends(CLAUDE_SURFACE.ref)
    assert ("send_text", SECOND_CLAUDE_SURFACE.ref, EXIT_COMMAND) not in world.calls
    assert_open_and_not_parked(world)


@pytest.mark.parametrize("force", [False, True])
def test_new_session_in_workspace_during_handoff(world, force):
    new_pane = Surface("SURF-9", "surface:9", "Claude Code", "ttys009", "terminal", "pane:3")

    def open_claude_tab():
        ws = world.workspaces[0]
        world.workspaces = [dataclasses.replace(ws, surfaces=ws.surfaces + (new_pane,))]
        world.add_session("s9", new_pane.id, pid=9999, last_event_at=world.clock)

    world.add_session("s1", CLAUDE_SURFACE.id)
    world.after(1, open_claude_tab)
    world.table = [CLAUDE_PROC, Proc(9999, 1, 3, "ttys009", "claude")]

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="session_changed")
    assert_no_exit_typed(world)
    assert world.of_kind("out") == []
    assert_open_and_not_parked(world)


def test_sessions_in_other_workspaces_do_not_count_as_new(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.after(1, lambda: world.add_session("x", "SURF-X", pid=5555, workspace_id="OTHER-WS"))

    assert run_stop(world).result == "parked"


# --- ruling H: final gate between the exit loop and the park --------------------------


def during_exit_phase(world, change):
    """Run `change` one second into the exit phase (after B.1 and the running-work check)."""
    fired = []

    def hook():
        if not fired:
            fired.append(True)
            world.after(1, change)

    world.on_process_table = hook


def assert_not_parked_or_closed(world):
    assert [c for c in world.of_kind("update_project") if "parked_at" in c[2]] == []
    assert world.of_kind("close_workspace") == []


@pytest.mark.parametrize("force", [False, True])
def test_final_gate_new_session_during_exit_phase(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    during_exit_phase(
        world, lambda: world.add_session("s9", "SURF-9", pid=9999, last_event_at=world.clock)
    )

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="session_changed")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)
    assert_not_parked_or_closed(world)


def test_final_gate_ignores_handed_off_session_still_listed(world):
    # A pid-less session stays listed after /exit; it was handed off, so it is fine.
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    world.table = [CLAUDE_PROC]

    assert run_stop(world).result == "parked"


def test_final_gate_workspace_gone(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    during_exit_phase(world, lambda: setattr(world, "workspaces", []))

    assert run_stop(world, force=True) == StopOutcome(result="not_open")
    assert_not_parked_or_closed(world)


def test_final_gate_job_started_in_shell_pane_blocks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(SHELL_PANE_JOB))

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_after_exit", running=(SHELL_PANE_JOB,))
    assert_not_parked_or_closed(world)


def test_final_gate_job_started_in_shell_pane_forced(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(SHELL_PANE_JOB))

    assert run_stop(world, force=True).result == "parked"
    assert [c[1] for c in world.of_kind("out")] == [
        "Closing will end: 601  1h 1m  npm run dev",
        f"Parked {NAME}",
    ]
    exit_at = world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND))
    warn_at = world.calls.index(("out", "Closing will end: 601  1h 1m  npm run dev"))
    assert exit_at < warn_at
    assert world.actions()[-3:] == [
        ("update_project", NAME, {"parked_at": world.clock, "stop_failed_at": None}),
        ("out", f"Parked {NAME}"),
        ("close_workspace", WS_REF),
    ]


def test_forced_announce_line_shows_control_characters_as_question_marks(world):
    # A process command line is set by whatever program runs; printed raw, an
    # escape sequence or newline in it could drive the user's terminal.
    job = dataclasses.replace(SHELL_PANE_JOB, command="npm run \x1b]0;x\x07dev\nfake")
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(job))

    assert run_stop(world, force=True).result == "parked"
    assert [c[1] for c in world.of_kind("out")][0] == (
        "Closing will end: 601  1h 1m  npm run ?]0;x?dev?fake")


# --- ruling I: re-confirm claude on the tty before typing into a pid-less tab ----------


def test_pid_none_claude_gone_before_handoff_is_typed(world):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None, state=RUNNING)
    world.table = [CLAUDE_PROC]

    def claude_quits():
        world.set_state("s1", IDLE)
        world.table = [Proc(70, 1, 50, "ttys001", "-zsh")]

    world.after(POLL_INTERVAL_SECONDS, claude_quits)

    assert run_stop(world, force=True) == StopOutcome(result="session_changed")
    assert world.sent() == []
    assert_not_parked_or_closed(world)


def test_pid_none_claude_gone_before_exit_is_typed(world):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    world.table = [CLAUDE_PROC]
    # The handoff is sent at T and lands at T+5; claude leaves the tty with it.
    world.after(4, lambda: setattr(world, "table", [Proc(70, 1, 50, "ttys001", "-zsh")]))

    assert run_stop(world, force=True) == StopOutcome(result="session_changed")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_not_parked_or_closed(world)


def test_known_pid_tab_needs_no_claude_on_tty(world):
    # Ruling I applies only to pid-less tabs: no claude row in the table is fine here.
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = []

    assert run_stop(world).result == "parked"


# --- ruling K: no surface is exempt at the final gate; a pid-less Claude must be gone ----

FORMER_TAB_JOB = Proc(pid=950, ppid=70, elapsed_seconds=61, tty="ttys001", command="vim notes.txt")
RESTARTED_CLAUDE = Proc(pid=9100, ppid=70, elapsed_seconds=1, tty="ttys001",
                        command="/opt/homebrew/bin/claude --resume abc")
SHELL_PANE_CLAUDE = Proc(pid=9200, ppid=600, elapsed_seconds=1, tty="ttys002", command="claude")


def after_exit_typed(world, change):
    """Run `change` on the first process-table read after /exit was typed.

    With one known-pid tab, that read is the final gate's.
    """
    fired = []

    def hook():
        typed = any(c[0] == "send_text" and c[2] == EXIT_COMMAND for c in world.calls)
        if typed and not fired:
            fired.append(True)
            change()

    world.on_process_table = hook


def test_final_gate_job_on_a_former_claude_tab_blocks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(FORMER_TAB_JOB))

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_after_exit", running=(FORMER_TAB_JOB,))
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


def test_final_gate_job_on_a_former_claude_tab_forced(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(FORMER_TAB_JOB))

    assert run_stop(world, force=True).result == "parked"
    assert [c[1] for c in world.of_kind("out")] == [
        "Closing will end: 950  0h 1m  vim notes.txt",
        f"Parked {NAME}",
    ]
    assert world.actions()[-3:] == [
        ("update_project", NAME, {"parked_at": world.clock, "stop_failed_at": None}),
        ("out", f"Parked {NAME}"),
        ("close_workspace", WS_REF),
    ]


@pytest.mark.parametrize("force", [False, True])
def test_final_gate_claude_back_on_a_handed_off_tab_is_exit_failed(world, force):
    # The recorded pid died, but a claude is on the tab's tty again before its
    # hook registers it: load_sessions cannot see it, the tty scan must.
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    after_exit_typed(world, lambda: world.table.append(RESTARTED_CLAUDE))

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="exit_failed")
    assert CLAUDE_PID not in world.alive
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


@pytest.mark.parametrize("force", [False, True])
def test_final_gate_unregistered_claude_in_shell_pane_is_session_changed(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    during_exit_phase(world, lambda: world.table.append(SHELL_PANE_CLAUDE))

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="session_changed")
    # Its hook has not registered it: no session is listed on the shell pane.
    assert all(s.surface_id != SHELL_SURFACE.id for s in world.sessions.values())
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


@pytest.mark.parametrize(
    "claude, expected",
    [(RESTARTED_CLAUDE, "exit_failed"), (SHELL_PANE_CLAUDE, "session_changed")],
)
def test_final_gate_claude_outranks_forced_running_work(world, claude, expected):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH]
    after_exit_typed(world, lambda: world.table.extend([claude, SHELL_PANE_JOB]))

    outcome = run_stop(world, force=True)

    assert outcome == StopOutcome(result=expected)
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


def test_final_gate_does_not_count_own_process_or_its_ps_child(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    me = Proc(pid=os.getpid(), ppid=600, elapsed_seconds=2, tty="ttys002",
              command="python3 /Users/u/.local/bin/cmux-work stop")
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, me]
    reads = []

    def fresh_ps():
        # Every `ps` run is a new child of this process on the shell pane's tty.
        reads.append(True)
        world.table = [p for p in world.table if p.ppid != os.getpid()]
        world.table.append(Proc(pid=800 + len(reads), ppid=os.getpid(), elapsed_seconds=0,
                                tty="ttys002", command="ps -Ao pid=,ppid=,etime=,tty=,command="))

    world.on_process_table = fresh_ps

    assert run_stop(world).result == "parked"
    assert len(reads) == 2  # the first running-work check and the final gate


def pid_less_first_tab_world(world):
    world.workspaces = [
        dataclasses.replace(
            world.workspaces[0],
            surfaces=(CLAUDE_SURFACE, SECOND_CLAUDE_SURFACE, SHELL_SURFACE),
        )
    ]
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    world.add_session("s2", SECOND_CLAUDE_SURFACE.id, pid=SECOND_PID)
    world.table = [
        Proc(77, 1, 50, "ttys001", "/opt/homebrew/bin/claude"),
        Proc(SECOND_PID, 1, 50, "ttys003", "claude"),
    ]


@pytest.mark.parametrize("force", [False, True])
def test_pid_less_claude_still_on_its_tty_after_exit_wait(world, force):
    pid_less_first_tab_world(world)
    # The /exit sat queued behind a turn: Claude is still on the tab's tty.
    world.exits[CLAUDE_SURFACE.ref] = False

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="exit_failed")
    assert world.sent() == (
        handoff_sends(CLAUDE_SURFACE.ref)
        + handoff_sends(SECOND_CLAUDE_SURFACE.ref)
        + exit_sends(CLAUDE_SURFACE.ref)
    )
    exit_at = world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND))
    assert ("sleep", EXIT_WAIT_SECONDS) in world.calls[exit_at:]
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


def test_pid_less_claude_gone_after_exit_wait_proceeds_and_parks(world):
    pid_less_first_tab_world(world)

    assert run_stop(world).result == "parked"
    assert world.sent() == (
        handoff_sends(CLAUDE_SURFACE.ref)
        + handoff_sends(SECOND_CLAUDE_SURFACE.ref)
        + exit_sends(CLAUDE_SURFACE.ref)
        + exit_sends(SECOND_CLAUDE_SURFACE.ref)
    )
    assert world.actions()[-3:] == [
        ("update_project", NAME, {"parked_at": world.clock, "stop_failed_at": None}),
        ("out", f"Parked {NAME}"),
        ("close_workspace", WS_REF),
    ]


# --- waiting for idle ----------------------------------------------------------


def test_busy_then_idle(world):
    world.add_session("s1", CLAUDE_SURFACE.id, state=RUNNING)
    world.after(2 * POLL_INTERVAL_SECONDS, lambda: world.set_state("s1", IDLE))

    outcome = run_stop(world)

    assert outcome.result == "parked"
    first_send = next(i for i, c in enumerate(world.calls) if c[0] == "send_text")
    before = world.calls[:first_send]
    assert [c for c in before if c[0] == "sleep"] == [("sleep", POLL_INTERVAL_SECONDS)] * 2
    assert world.sent()[:2] == handoff_sends(CLAUDE_SURFACE.ref)


def test_busy_too_long(world):
    world.add_session("s1", CLAUDE_SURFACE.id, state=RUNNING)

    outcome = run_stop(world, force=True)

    assert outcome == StopOutcome(result="busy_timeout")
    assert_nothing_sent_or_closed(world)
    assert world.clock - T_START >= IDLE_WAIT_TIMEOUT_SECONDS
    assert world.clock - T_START < IDLE_WAIT_TIMEOUT_SECONDS + 2 * POLL_INTERVAL_SECONDS
    assert set(c for c in world.of_kind("sleep")) == {("sleep", POLL_INTERVAL_SECONDS)}


def test_needs_input_is_not_idle(world):
    world.add_session("s1", CLAUDE_SURFACE.id, state=NEEDS_INPUT)

    assert run_stop(world).result == "busy_timeout"
    assert_nothing_sent_or_closed(world)


def test_needs_input_then_idle_waits_then_sends(world):
    world.add_session("s1", CLAUDE_SURFACE.id, state=NEEDS_INPUT)
    world.after(POLL_INTERVAL_SECONDS, lambda: world.set_state("s1", IDLE))

    assert run_stop(world).result == "parked"
    first_send = next(i for i, c in enumerate(world.calls) if c[0] == "send_text")
    assert ("sleep", POLL_INTERVAL_SECONDS) in world.calls[:first_send]


# --- the handoff -----------------------------------------------------------------


def test_handoff_sent_after_recording_t0(world):
    world.add_session("s1", CLAUDE_SURFACE.id)

    run_stop(world)

    i = world.calls.index(("send_text", CLAUDE_SURFACE.ref, DEFAULT_HANDOFF_COMMAND))
    assert world.calls[i - 1] == ("now",)
    assert world.calls[i + 1] == ("send_key", CLAUDE_SURFACE.ref, "enter")


def test_handoff_landed_parks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="parked")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)
    assert world.state[NAME].parked_at is not None
    assert world.of_kind("close_workspace") == [("close_workspace", WS_REF)]


def test_handoff_file_in_docs_folder_counts(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    (world.project_dir / "Docs").mkdir()

    def write_in_docs(mtime):
        path = world.project_dir / "Docs" / "HANDOFF.md"
        path.write_text("handoff\n")
        os.utime(path, (mtime, mtime))

    world.write_handoff = write_in_docs
    assert run_stop(world).result == "parked"
    assert not (world.project_dir / "HANDOFF.md").exists()


def test_idle_but_no_new_event_keeps_waiting(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.handoff_behavior[CLAUDE_SURFACE.ref] = "idle_no_event"

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="handoff_timeout")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_idle_but_no_new_event_then_lands_later(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.handoff_behavior[CLAUDE_SURFACE.ref] = "idle_no_event"
    # Claude picks the command up a minute later and finishes it.
    world.after(60, lambda: world.set_state("s1", IDLE))

    assert run_stop(world).result == "parked"
    send_at = world.calls.index(("send_key", CLAUDE_SURFACE.ref, "enter"))
    exit_at = world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND))
    slept = sum(c[1] for c in world.calls[send_at:exit_at] if c[0] == "sleep")
    assert slept >= 60


@pytest.mark.parametrize("behavior", ["old_file", "no_file"])
def test_handoff_file_not_rewritten_keeps_waiting(world, behavior):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.handoff_behavior[CLAUDE_SURFACE.ref] = behavior
    if behavior == "old_file":
        world.write_handoff(T_START - 100)

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="handoff_timeout")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_handoff_file_mtime_equal_to_t0_is_not_new(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.handoff_behavior[CLAUDE_SURFACE.ref] = "no_file"
    # Written at exactly the send time: not strictly after t0.
    world.write_handoff(T_START)

    assert run_stop(world).result == "handoff_timeout"


@pytest.mark.parametrize("force", [False, True])
def test_handoff_timeout(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.handoff_behavior[CLAUDE_SURFACE.ref] = "never"

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="handoff_timeout")
    updates = world.of_kind("update_project")
    assert updates == [("update_project", NAME, {"stop_failed_at": world.clock})]
    assert world.clock - T_START >= HANDOFF_TIMEOUT_SECONDS
    assert world.clock - T_START < HANDOFF_TIMEOUT_SECONDS + 2 * POLL_INTERVAL_SECONDS
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


# --- two tabs ----------------------------------------------------------------------


def two_tab_world(world):
    world.workspaces = [
        dataclasses.replace(
            world.workspaces[0],
            surfaces=(CLAUDE_SURFACE, SECOND_CLAUDE_SURFACE, SHELL_SURFACE),
        )
    ]
    # Listed out of surface order on purpose.
    world.add_session("s2", SECOND_CLAUDE_SURFACE.id, pid=SECOND_PID)
    world.add_session("s1", CLAUDE_SURFACE.id)


def test_two_tabs_handoff_each_in_surface_order(world):
    two_tab_world(world)

    outcome = run_stop(world)

    assert outcome.result == "parked"
    assert world.sent() == (
        handoff_sends(CLAUDE_SURFACE.ref)
        + handoff_sends(SECOND_CLAUDE_SURFACE.ref)
        + exit_sends(CLAUDE_SURFACE.ref)
        + exit_sends(SECOND_CLAUDE_SURFACE.ref)
    )


def test_two_tabs_second_handoff_fails_leaves_workspace_open(world):
    two_tab_world(world)
    world.handoff_behavior[SECOND_CLAUDE_SURFACE.ref] = "never"

    outcome = run_stop(world)

    assert outcome.result == "handoff_timeout"
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + handoff_sends(
        SECOND_CLAUDE_SURFACE.ref
    )
    assert_open_and_not_parked(world)


def test_two_tabs_second_busy_too_long(world):
    two_tab_world(world)
    world.set_state("s2", RUNNING, last_event_at=OLD_EVENT)

    outcome = run_stop(world)

    assert outcome.result == "busy_timeout"
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_second_handoff_needs_a_file_newer_than_its_own_send(world):
    two_tab_world(world)
    # The second tab goes idle with a new event but never rewrites the file;
    # the first tab's rewrite is older than the second send.
    world.handoff_behavior[SECOND_CLAUDE_SURFACE.ref] = "no_file"

    assert run_stop(world).result == "handoff_timeout"
    assert_open_and_not_parked(world)


# --- running-work guard ------------------------------------------------------------

TOOL_SHELL = Proc(
    pid=501,
    ppid=CLAUDE_PID,
    elapsed_seconds=90061,
    tty="ttys001",
    command="/bin/zsh -c source /Users/u/.claude/shell-snapshots/snapshot-zsh.sh && "
    + "x" * 200,
)
SHELL_PANE_ZSH = Proc(pid=600, ppid=1, elapsed_seconds=5000, tty="ttys002", command="-zsh")
SHELL_PANE_JOB = Proc(pid=601, ppid=600, elapsed_seconds=3700, tty="ttys002", command="npm run dev")
CLAUDE_PROC = Proc(pid=CLAUDE_PID, ppid=1, elapsed_seconds=9000, tty="ttys001", command="claude")


def test_tool_shell_running_blocks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, TOOL_SHELL, SHELL_PANE_ZSH]

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_work", running=(TOOL_SHELL,))
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_shell_pane_busy_blocks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, SHELL_PANE_JOB]

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_work", running=(SHELL_PANE_JOB,))
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


def test_running_work_guard_sees_a_pane_opened_during_the_handoff(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    new_pane = Surface("SURF-9", "surface:9", "zsh", "ttys009", "terminal", "pane:3")
    job = Proc(pid=901, ppid=900, elapsed_seconds=10, tty="ttys009", command="make watch")
    world.table = [CLAUDE_PROC, job]

    def open_pane():
        ws = world.workspaces[0]
        world.workspaces = [dataclasses.replace(ws, surfaces=ws.surfaces + (new_pane,))]

    world.after(1, open_pane)

    assert run_stop(world) == StopOutcome(result="running_work", running=(job,))


def test_workspace_gone_before_the_guard_is_not_open(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.after(1, lambda: setattr(world, "workspaces", []))

    assert run_stop(world).result == "not_open"
    assert world.of_kind("close_workspace") == []
    assert world.state[NAME].parked_at is None


def test_own_process_excluded(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    me = Proc(pid=os.getpid(), ppid=700, elapsed_seconds=2, tty="ttys002",
              command="python3 /Users/u/.local/bin/cmux-work stop")
    launcher = Proc(pid=700, ppid=600, elapsed_seconds=2, tty="ttys002",
                    command="uv run cmux-work stop")
    # The `ps` this very command runs lists itself as our child, and anything
    # it starts is a grandchild: neither is the user's running work.
    own_ps = Proc(pid=800, ppid=os.getpid(), elapsed_seconds=0, tty="ttys002",
                  command="ps -Ao pid=,ppid=,etime=,tty=,command=")
    grandchild = Proc(pid=801, ppid=800, elapsed_seconds=0, tty="ttys002", command="helper")
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, launcher, me, own_ps, grandchild]

    assert run_stop(world).result == "parked"


def test_own_children_do_not_hide_other_work(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    me = Proc(pid=os.getpid(), ppid=600, elapsed_seconds=2, tty="ttys002", command="python3 cmux-work stop")
    own_ps = Proc(pid=800, ppid=os.getpid(), elapsed_seconds=0, tty="ttys002", command="ps -Ao")
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, me, own_ps, SHELL_PANE_JOB]

    assert run_stop(world) == StopOutcome(result="running_work", running=(SHELL_PANE_JOB,))


def test_forced_past_running_work(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, TOOL_SHELL, SHELL_PANE_ZSH, SHELL_PANE_JOB]

    outcome = run_stop(world, force=True)

    assert outcome.result == "parked"
    outs = [c[1] for c in world.of_kind("out")]
    assert outs == [
        f"Closing will end: 501  1d 1h  {TOOL_SHELL.command[:80]}",
        "Closing will end: 601  1h 1m  npm run dev",
        f"Parked {NAME}",
    ]
    warn_at = world.calls.index(("out", outs[0]))
    exit_at = world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND))
    assert warn_at < exit_at


def test_process_table_error_propagates_with_nothing_parked(world, monkeypatch):
    world.add_session("s1", CLAUDE_SURFACE.id)

    def broken():
        raise subprocess.TimeoutExpired(["ps"], 10)

    monkeypatch.setattr(sessions, "process_table", broken)

    with pytest.raises(subprocess.TimeoutExpired):
        run_stop(world, force=True)
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


# --- foreground_commands -----------------------------------------------------------


def test_foreground_commands_skips_shells_claude_surfaces_and_own_pids():
    no_tty = Surface("SURF-8", "surface:8", "new", None, "terminal", "pane:4")
    browser = Surface("SURF-7", "surface:7", "web", "ttys007", "browser", "pane:5")
    ws = Workspace(WS_ID, WS_REF, NAME, None, False,
                   (CLAUDE_SURFACE, SHELL_SURFACE, no_tty, browser))
    table = [
        CLAUDE_PROC,
        Proc(10, 1, 1, "ttys001", "vim notes.txt"),  # on the Claude surface
        Proc(11, 1, 1, "ttys002", "-zsh"),
        Proc(12, 1, 1, "ttys002", "/bin/bash --login"),
        Proc(13, 1, 1, "ttys002", "fish"),
        Proc(14, 1, 1, "ttys002", "/bin/sh -c true"),
        Proc(15, 1, 1, "ttys002", "login -pfl u /bin/zsh"),
        Proc(16, 1, 1, "ttys002", "python3 server.py"),  # own pid
        Proc(17, 1, 1, "ttys002", "/usr/bin/top"),
        Proc(18, 1, 1, "ttys007", "something"),  # browser surface
        Proc(19, 1, 1, None, "daemon"),
    ]

    found = foreground_commands(ws, {CLAUDE_SURFACE.id}, table, {16})

    assert found == [Proc(17, 1, 1, "ttys002", "/usr/bin/top")]


# --- final review C1: only the tty's foreground group is running work ---------------
#
# Modelled on a cmux pane (ps -o pid,ppid,pgid,tpgid): `login` and the pane's
# interactive zsh each lead their own group; a command typed at the prompt
# gets a new group, which becomes the tty's foreground group (tpgid). cmux's
# zsh hook starts its git HEAD watcher (`{ while true; do sleep 1; … done } &!`)
# and prompt-time git probes in background groups, and runs `$(…)` subshells
# in the shell's own group while the shell is at its prompt.

PANE_LOGIN_PID = 599
PANE_ZSH_PID = 600
WATCHER_PID = 610
BG_JOB_PID = 630
FG_PID = 700


def pane(tpgid, *extra, tty="ttys002", login_pid=PANE_LOGIN_PID, zsh_pid=PANE_ZSH_PID):
    """A pane's login and interactive shell with the given tty foreground group, plus `extra`."""
    return [
        Proc(login_pid, 50, 5000, tty, "/usr/bin/login -flp u /bin/bash --noprofile --norc -c exec -l /bin/zsh",
             pgid=login_pid, tpgid=tpgid),
        Proc(zsh_pid, login_pid, 5000, tty, "-/bin/zsh", pgid=zsh_pid, tpgid=tpgid),
        *extra,
    ]


def git_watcher(tpgid, tty="ttys002", parent=PANE_ZSH_PID, pid=WATCHER_PID):
    """cmux's `&!` HEAD watcher: a forked zsh in its own group and its `sleep 1`."""
    return [
        Proc(pid, parent, 30, tty, "-/bin/zsh", pgid=pid, tpgid=tpgid),
        Proc(pid + 1, pid, 0, tty, "sleep 1", pgid=pid, tpgid=tpgid),
    ]


def shell_pane_ws():
    return Workspace(WS_ID, WS_REF, NAME, None, False, (CLAUDE_SURFACE, SHELL_SURFACE))


def fg(table, own=frozenset()):
    return foreground_commands(shell_pane_ws(), {CLAUDE_SURFACE.id}, table, set(own))


def test_background_job_and_children_at_the_prompt_not_counted():
    bg_job = Proc(BG_JOB_PID, PANE_ZSH_PID, 40, "ttys002", "-/bin/zsh", pgid=BG_JOB_PID,
                  tpgid=PANE_ZSH_PID)
    bg_child = Proc(BG_JOB_PID + 1, BG_JOB_PID, 1, "ttys002", "nc -U /tmp/cmux.sock",
                    pgid=BG_JOB_PID, tpgid=PANE_ZSH_PID)
    table = pane(PANE_ZSH_PID, *git_watcher(PANE_ZSH_PID), bg_job, bg_child)

    assert fg(table) == []


def test_prompt_subshells_in_the_shells_own_group_not_counted():
    # `$(…)` in precmd: exiting processes `ps` shows in parentheses, in the
    # shell's group, which is the foreground group while the shell is at its prompt.
    table = pane(
        PANE_ZSH_PID,
        Proc(620, PANE_ZSH_PID, 0, "ttys002", "(zsh)", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID),
        Proc(621, 620, 0, "ttys002", "(git)", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID),
        Proc(622, PANE_ZSH_PID, 0, "ttys002", "git rev-parse --git-dir", pgid=PANE_ZSH_PID,
             tpgid=PANE_ZSH_PID),
    )

    assert fg(table) == []


def test_foreground_sleep_counted_but_not_the_watcher_beside_it():
    sleep_600 = Proc(FG_PID, PANE_ZSH_PID, 30, "ttys002", "sleep 600", pgid=FG_PID, tpgid=FG_PID)
    table = pane(FG_PID, sleep_600, *git_watcher(FG_PID))

    assert fg(table) == [sleep_600]


def test_foreground_bash_script_with_no_child_counted():
    # The script is inside a shell builtin loop, so it has no child process:
    # the `bash` itself is the work, shell name or not.
    script = Proc(FG_PID, PANE_ZSH_PID, 30, "ttys002", "bash deploy.sh", pgid=FG_PID, tpgid=FG_PID)
    table = pane(FG_PID, script, *git_watcher(FG_PID))

    assert fg(table) == [script]


def test_every_process_of_the_foreground_group_counted_shells_included():
    make = Proc(FG_PID, PANE_ZSH_PID, 30, "ttys002", "make all", pgid=FG_PID, tpgid=FG_PID)
    recipe = Proc(FG_PID + 1, FG_PID, 20, "ttys002", "/bin/sh -c ./build.sh", pgid=FG_PID,
                  tpgid=FG_PID)
    table = pane(FG_PID, make, recipe)

    assert fg(table) == [make, recipe]


def test_watcher_sibling_of_an_in_pane_stop_not_counted():
    me = os.getpid()
    cmux_work = Proc(me, PANE_ZSH_PID, 2, "ttys002", "python3 /Users/u/.local/bin/cmux-work stop",
                     pgid=me, tpgid=me)
    own_ps = Proc(800, me, 0, "ttys002", "ps -Ao pid=,ppid=,pgid=,tpgid=,etime=,tty=,command=",
                  pgid=me, tpgid=me)
    table = pane(me, cmux_work, own_ps, *git_watcher(me))

    assert fg(table, own={me, 800, PANE_ZSH_PID, PANE_LOGIN_PID}) == []


def test_shell_whose_parent_is_off_the_tty_is_the_interactive_shell():
    # A VS Code-style pane: no `login`, the shell's parent is not on the tty.
    shell = Proc(PANE_ZSH_PID, 1044, 5000, "ttys002", "/bin/zsh -il", pgid=PANE_ZSH_PID,
                 tpgid=PANE_ZSH_PID)
    # Excused only because the shell is identified as at its prompt.
    probe = Proc(622, PANE_ZSH_PID, 0, "ttys002", "(git)", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID)
    table = [shell, probe, *git_watcher(PANE_ZSH_PID)]

    assert fg(table) == []


def test_no_identifiable_shell_falls_back_to_foreground_group_minus_shell_names():
    # Nothing on the tty is a shell whose parent is `login` or off the tty.
    parent_on_tty = Proc(90, 91, 50, "ttys002", "tmux: client", pgid=90, tpgid=FG_PID)
    nested = Proc(91, 90, 50, "ttys002", "-zsh", pgid=FG_PID, tpgid=FG_PID)
    job = Proc(FG_PID + 5, 91, 5, "ttys002", "npm run dev", pgid=FG_PID, tpgid=FG_PID)
    background = Proc(95, 91, 5, "ttys002", "sleep 1", pgid=95, tpgid=FG_PID)
    own = Proc(96, 91, 5, "ttys002", "python3 cmux-work stop", pgid=FG_PID, tpgid=FG_PID)

    assert fg([parent_on_tty, nested, job, background, own], own={96}) == [job]


def test_two_candidate_shells_fall_back_to_counting():
    # Two shells that could each be the pane's shell: neither identifies it, so
    # a foreground `(git)` in one of their groups is not excused as a prompt subshell.
    first = Proc(PANE_ZSH_PID, 1, 50, "ttys002", "-zsh", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID)
    second = Proc(650, 1, 50, "ttys002", "bash", pgid=650, tpgid=PANE_ZSH_PID)
    probe = Proc(651, PANE_ZSH_PID, 0, "ttys002", "(git)", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID)

    assert fg([first, second, probe]) == [probe]


@pytest.mark.parametrize("pgid, tpgid", [(None, PANE_ZSH_PID), (660, None), (None, None)])
def test_unknown_process_group_counts_as_foreground(pgid, tpgid):
    unknown = Proc(660, PANE_ZSH_PID, 5, "ttys002", "rsync -a src dst", pgid=pgid, tpgid=tpgid)
    table = pane(PANE_ZSH_PID, unknown)

    assert fg(table) == [unknown]


@pytest.mark.parametrize("shell_pgid, shell_tpgid", [(None, PANE_ZSH_PID), (PANE_ZSH_PID, None)])
def test_shell_with_unknown_group_falls_back_to_counting(shell_pgid, shell_tpgid):
    # The shell's group is unknown, so a prompt cannot be told from a command:
    # the fallback counts the foreground group, plain shell names aside.
    shell = Proc(PANE_ZSH_PID, PANE_LOGIN_PID, 50, "ttys002", "-/bin/zsh", pgid=shell_pgid,
                 tpgid=shell_tpgid)
    login = Proc(PANE_LOGIN_PID, 50, 50, "ttys002", "login -pf u", pgid=PANE_LOGIN_PID,
                 tpgid=PANE_ZSH_PID)
    subshell = Proc(619, PANE_ZSH_PID, 0, "ttys002", "-/bin/zsh", pgid=PANE_ZSH_PID,
                    tpgid=PANE_ZSH_PID)
    probe = Proc(620, PANE_ZSH_PID, 0, "ttys002", "(git)", pgid=PANE_ZSH_PID, tpgid=PANE_ZSH_PID)
    watcher = git_watcher(PANE_ZSH_PID)

    assert fg([login, shell, subshell, probe, *watcher]) == [probe]


# The same rules inside the stop sequence, on a realistic two-pane workspace.

CLAUDE_TAB_LOGIN = 69
CLAUDE_TAB_ZSH = 70


def claude_tab(tpgid, *extra):
    return pane(tpgid, *extra, tty="ttys001", login_pid=CLAUDE_TAB_LOGIN, zsh_pid=CLAUDE_TAB_ZSH)


def live_claude():
    return Proc(CLAUDE_PID, CLAUDE_TAB_ZSH, 9000, "ttys001", "claude", pgid=CLAUDE_PID,
                tpgid=CLAUDE_PID)


def test_in_pane_stop_beside_the_git_watcher_parks(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    me = os.getpid()
    cmux_work = Proc(me, PANE_ZSH_PID, 2, "ttys002", "python3 /Users/u/.local/bin/cmux-work stop",
                     pgid=me, tpgid=me)
    world.table = [
        *claude_tab(CLAUDE_PID, live_claude(), *git_watcher(CLAUDE_PID, tty="ttys001",
                                                            parent=CLAUDE_TAB_ZSH, pid=75)),
        *pane(me, cmux_work, *git_watcher(me)),
    ]

    assert run_stop(world).result == "parked"
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)


def test_final_gate_ignores_the_watcher_left_on_the_former_claude_tab(world):
    # Claude has exited: its tab's shell holds the foreground again, while the
    # watcher started when `claude` was launched still has a `sleep 1` alive.
    world.add_session("s1", CLAUDE_SURFACE.id)
    tab_watcher = git_watcher(CLAUDE_PID, tty="ttys001", parent=CLAUDE_TAB_ZSH, pid=75)
    world.table = [*claude_tab(CLAUDE_PID, live_claude(), *tab_watcher), *pane(PANE_ZSH_PID)]
    left_behind = [dataclasses.replace(p, tpgid=CLAUDE_TAB_ZSH) for p in tab_watcher]
    caffeinate = Proc(76, CLAUDE_PID, 10, "ttys001", "caffeinate -i -t 300", pgid=CLAUDE_PID,
                      tpgid=CLAUDE_TAB_ZSH)
    during_exit_phase(world, lambda: setattr(
        world, "table", [*claude_tab(CLAUDE_TAB_ZSH, *left_behind, caffeinate), *pane(PANE_ZSH_PID)]))

    assert run_stop(world).result == "parked"


@pytest.mark.parametrize("force", [False, True])
def test_final_gate_sees_claude_in_a_background_group(world, force):
    # Point 7: a surviving claude is caught whatever its process group.
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [*claude_tab(CLAUDE_PID, live_claude()), *pane(PANE_ZSH_PID)]
    hidden = Proc(9100, CLAUDE_TAB_ZSH, 1, "ttys001", "claude --resume abc", pgid=9100,
                  tpgid=CLAUDE_TAB_ZSH)
    after_exit_typed(world, lambda: setattr(
        world, "table", [*claude_tab(CLAUDE_TAB_ZSH, hidden), *pane(PANE_ZSH_PID)]))

    assert run_stop(world, force=force) == StopOutcome(result="exit_failed")
    assert_not_parked_or_closed(world)


@pytest.mark.parametrize("force", [False, True])
def test_final_gate_sees_claude_in_a_background_group_in_the_shell_pane(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [*claude_tab(CLAUDE_PID, live_claude()), *pane(PANE_ZSH_PID)]
    hidden = Proc(9200, PANE_ZSH_PID, 1, "ttys002", "claude", pgid=9200, tpgid=PANE_ZSH_PID)
    during_exit_phase(world, lambda: setattr(
        world, "table", [*claude_tab(CLAUDE_TAB_ZSH), *pane(PANE_ZSH_PID, hidden)]))

    assert run_stop(world, force=force) == StopOutcome(result="session_changed")
    assert_not_parked_or_closed(world)


def test_first_check_counts_a_foreground_sleep_only(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    sleep_600 = Proc(FG_PID, PANE_ZSH_PID, 30, "ttys002", "sleep 600", pgid=FG_PID, tpgid=FG_PID)
    world.table = [*claude_tab(CLAUDE_PID, live_claude()), *pane(FG_PID, sleep_600, *git_watcher(FG_PID))]

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_work", running=(sleep_600,))
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref)
    assert_open_and_not_parked(world)


# --- final review C2: work found after Claude exited -------------------------------------


def test_final_gate_foreground_job_is_running_after_exit(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    sleep_600 = Proc(FG_PID, PANE_ZSH_PID, 30, "ttys002", "sleep 600", pgid=FG_PID, tpgid=FG_PID)
    world.table = [*claude_tab(CLAUDE_PID, live_claude()), *pane(PANE_ZSH_PID)]
    during_exit_phase(world, lambda: setattr(
        world, "table", [*claude_tab(CLAUDE_TAB_ZSH), *pane(FG_PID, sleep_600)]))

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="running_after_exit", running=(sleep_600,))
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)
    assert world.of_kind("out") == []
    assert_not_parked_or_closed(world)


def test_first_check_still_returns_running_work(world):
    # Before /exit the result stays `running_work`: a rerun with --force can help there.
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.table = [CLAUDE_PROC, SHELL_PANE_ZSH, SHELL_PANE_JOB]

    assert run_stop(world).result == "running_work"
    assert_no_exit_typed(world)


# --- exiting Claude ----------------------------------------------------------------


def test_exit_claude_polls_pid_every_second(world):
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world).result == "parked"
    exit_at = world.calls.index(("send_key", CLAUDE_SURFACE.ref, "enter"),
                                world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND)))
    after = world.calls[exit_at + 1:]
    polls = [c for c in after if c[0] in ("pid_alive", "sleep")]
    # Claude exits two seconds after /exit: alive, sleep 1, alive, sleep 1, gone.
    assert polls[:5] == [
        ("pid_alive", CLAUDE_PID), ("sleep", 1),
        ("pid_alive", CLAUDE_PID), ("sleep", 1),
        ("pid_alive", CLAUDE_PID),
    ]


@pytest.mark.parametrize("force", [False, True])
def test_claude_will_not_exit(world, force):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.exits[CLAUDE_SURFACE.ref] = False

    outcome = run_stop(world, force=force)

    assert outcome == StopOutcome(result="exit_failed")
    i = world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND))
    exit_sent_at = sum(c[1] for c in world.calls[:i] if c[0] == "sleep")
    waited = (world.clock - T_START) - exit_sent_at
    assert EXIT_WAIT_SECONDS <= waited < EXIT_WAIT_SECONDS + 2
    assert_open_and_not_parked(world)


def test_two_tabs_first_will_not_exit_stops_before_second(world):
    two_tab_world(world)
    world.exits[CLAUDE_SURFACE.ref] = False

    assert run_stop(world).result == "exit_failed"
    assert ("send_text", SECOND_CLAUDE_SURFACE.ref, EXIT_COMMAND) not in world.calls
    assert_open_and_not_parked(world)


def test_session_without_pid_sleeps_exit_wait_once(world):
    world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
    world.table = [CLAUDE_PROC]

    assert run_stop(world).result == "parked"
    i = world.calls.index(("send_key", CLAUDE_SURFACE.ref, "enter"),
                          world.calls.index(("send_text", CLAUDE_SURFACE.ref, EXIT_COMMAND)))
    after = world.calls[i + 1:world.calls.index(("close_workspace", WS_REF))]
    assert [c for c in after if c[0] == "sleep"] == [("sleep", EXIT_WAIT_SECONDS)]
    assert world.of_kind("pid_alive") == []


# --- parking -------------------------------------------------------------------------


def test_park_records_then_prints_then_closes_last(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.state[NAME] = dataclasses.replace(world.state[NAME], stop_failed_at=123.0)

    outcome = run_stop(world)

    assert outcome == StopOutcome(result="parked")
    tail = world.actions()[-3:]
    assert tail == [
        ("update_project", NAME, {"parked_at": world.clock, "stop_failed_at": None}),
        ("out", f"Parked {NAME}"),
        ("close_workspace", WS_REF),
    ]
    assert world.calls[-1] == ("close_workspace", WS_REF)
    assert world.state[NAME].stop_failed_at is None


@pytest.mark.parametrize(("name", "shown"), [
    ("de\x1b]0;x\x07mo", "de?]0;x?mo"),
    ("Rock Climber Website", "Rock Climber Website"),
])
def test_park_line_shows_control_characters_as_question_marks(world, name, shown):
    # A folder name can hold an escape character; printed raw, it could drive
    # the user's terminal, like a command line in `Closing will end:`.
    world.state = {name: dataclasses.replace(world.state[NAME], name=name)}
    world.workspaces = [
        Workspace(WS_ID, WS_REF, name, None, True, (CLAUDE_SURFACE, SHELL_SURFACE))]
    world.add_session("s1", CLAUDE_SURFACE.id)

    outcome = stop_project(name, now=world.now, sleep=world.sleep, out=world.out)

    assert outcome == StopOutcome(result="parked")
    assert world.of_kind("out")[-1] == ("out", f"Parked {shown}")


def test_pinned_workspace_closed_with_one_call(world):
    world.add_session("s1", CLAUDE_SURFACE.id)

    run_stop(world)

    assert world.of_kind("close_workspace") == [("close_workspace", WS_REF)]


def test_close_fails_propagates_after_parking(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.close_error = CmuxError("close-workspace failed")

    with pytest.raises(CmuxError, match="close-workspace failed"):
        run_stop(world)
    assert world.state[NAME].parked_at is not None
    assert ("out", f"Parked {NAME}") in world.calls


def test_send_error_propagates_with_nothing_parked(world):
    world.add_session("s1", CLAUDE_SURFACE.id)
    world.send_error = CmuxError("no cmux workspace contains surface surface:3")

    with pytest.raises(CmuxError):
        run_stop(world, force=True)
    assert world.of_kind("update_project") == []
    assert_open_and_not_parked(world)


# --- multi-session: each session's handoff is awaited in its own folder ---------------

W1_PID = 4545
W2_PID = 4646
W1_SURFACE = Surface("SURF-W1", "surface:6", "Claude Code", "ttys006", "terminal", "pane:2")
W2_SURFACE = Surface("SURF-W2", "surface:8", "Claude Code", "ttys008", "terminal", "pane:4")
OTHER_SURFACE = Surface("SURF-O", "surface:7", "Claude Code", "ttys007", "terminal", "pane:3")
W1_CLAUDE = Proc(pid=W1_PID, ppid=1, elapsed_seconds=900, tty="ttys006", command="claude")
W1_TOOL_SHELL = Proc(
    pid=520, ppid=W1_PID, elapsed_seconds=125, tty="ttys006",
    command="/bin/zsh -c source /Users/u/.claude/shell-snapshots/snapshot-zsh.sh && make test",
)


def worktree(world, worker):
    path = world.project_dir / ".claude" / "worktrees" / f"{NAME}-{worker}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def set_cwd(world, session_id, cwd):
    world.sessions[session_id] = dataclasses.replace(world.sessions[session_id], cwd=cwd)


def spy_handoff_folders(monkeypatch):
    """Record the folder of every HANDOFF.md lookup, in order."""
    folders = []
    real = discovery.find_handoff

    def spy(folder):
        folders.append(Path(folder))
        return real(folder)

    monkeypatch.setattr(discovery, "find_handoff", spy)
    return folders


def distinct_in_order(items):
    result = []
    for item in items:
        if not result or result[-1] != item:
            result.append(item)
    return result


def test_ms_handoff_folder_main_worker_and_other(world, monkeypatch):
    world.workspaces = [
        dataclasses.replace(
            world.workspaces[0],
            surfaces=(CLAUDE_SURFACE, W1_SURFACE, OTHER_SURFACE, SHELL_SURFACE),
        )
    ]
    elsewhere = world.project_dir.parent / "elsewhere"
    elsewhere.mkdir()
    world.add_session("main", CLAUDE_SURFACE.id)
    world.add_session("w1", W1_SURFACE.id, pid=W1_PID)
    set_cwd(world, "w1", worktree(world, "w1"))
    world.add_session("other", OTHER_SURFACE.id, pid=SECOND_PID)
    set_cwd(world, "other", elsewhere)
    world.handoff_behavior[W1_SURFACE.ref] = "lands_in_cwd"
    folders = spy_handoff_folders(monkeypatch)

    assert run_stop(world).result == "parked"
    assert distinct_in_order(folders) == [
        world.project_dir, worktree(world, "w1"), world.project_dir]
    assert world.sent() == (
        handoff_sends(CLAUDE_SURFACE.ref) + handoff_sends(W1_SURFACE.ref)
        + handoff_sends(OTHER_SURFACE.ref) + exit_sends(CLAUDE_SURFACE.ref)
        + exit_sends(W1_SURFACE.ref) + exit_sends(OTHER_SURFACE.ref)
    )


def test_ms_worker_handoff_in_the_project_folder_does_not_count(world):
    # The worker's handoff is looked for only in its worktree: a fresh
    # HANDOFF.md in the project folder does not land it.
    world.workspaces = [
        dataclasses.replace(world.workspaces[0], surfaces=(CLAUDE_SURFACE, W1_SURFACE))]
    world.add_session("main", CLAUDE_SURFACE.id)
    world.add_session("w1", W1_SURFACE.id, pid=W1_PID)
    set_cwd(world, "w1", worktree(world, "w1"))

    assert run_stop(world) == StopOutcome(result="handoff_timeout")
    assert world.sent() == handoff_sends(CLAUDE_SURFACE.ref) + handoff_sends(W1_SURFACE.ref)
    assert_open_and_not_parked(world)


def write_at_worktree_top(world, worker):
    """Make every landed handoff write HANDOFF.md at the top of the worker's worktree."""
    top = worktree(world, worker)

    def write(mtime):
        path = top / "HANDOFF.md"
        path.write_text("handoff\n")
        os.utime(path, (mtime, mtime))

    world.write_handoff = write


def test_ms_handoff_folder_worker_subfolder_is_its_worktree(world, monkeypatch):
    # K24: a worker whose recorded cwd is a sub-folder has its handoff looked
    # for at its worktree's top folder, where the handoff skill writes it.
    world.workspaces = [dataclasses.replace(world.workspaces[0], surfaces=(W1_SURFACE,))]
    world.add_session("w1", W1_SURFACE.id, pid=W1_PID)
    sub = worktree(world, "w1") / "src"
    sub.mkdir()
    set_cwd(world, "w1", sub)
    write_at_worktree_top(world, "w1")
    folders = spy_handoff_folders(monkeypatch)

    assert run_stop(world).result == "parked"
    assert distinct_in_order(folders) == [worktree(world, "w1")]
    assert not (sub / "HANDOFF.md").exists()


# --- multi-session: stop one worker ---------------------------------------------------


@pytest.fixture
def wworld(world, monkeypatch):
    """A workspace with the main session, worker w1 and a shell pane."""
    monkeypatch.setattr(cmux, "close_surface", world.close_surface)
    world.workspaces = [
        dataclasses.replace(
            world.workspaces[0], surfaces=(CLAUDE_SURFACE, W1_SURFACE, SHELL_SURFACE))
    ]
    world.add_session("main", CLAUDE_SURFACE.id)
    world.add_session("w1", W1_SURFACE.id, pid=W1_PID)
    set_cwd(world, "w1", worktree(world, "w1"))
    world.handoff_behavior[W1_SURFACE.ref] = "lands_in_cwd"
    world.table = [CLAUDE_PROC, W1_CLAUDE, SHELL_PANE_ZSH]
    return world


def run_stop_worker(world, worker="w1", **kwargs):
    return stop.stop_worker(NAME, worker, now=world.now, sleep=world.sleep, out=world.out, **kwargs)


def worker_actions(world):
    kinds = {"send_text", "send_key", "close_surface", "close_workspace", "update_project", "out"}
    return [c for c in world.calls if c[0] in kinds]


def assert_pane_not_closed(world):
    assert world.of_kind("close_surface") == []
    assert world.of_kind("close_workspace") == []
    assert world.of_kind("update_project") == []


def assert_nothing_typed(world):
    assert world.sent() == []
    assert_pane_not_closed(world)


def test_ms_stop_worker_full_success_path(wworld, monkeypatch):
    folders = spy_handoff_folders(monkeypatch)

    outcome = run_stop_worker(wworld)

    assert outcome == StopOutcome(result="worker_stopped")
    assert worker_actions(wworld) == [
        ("send_text", W1_SURFACE.ref, DEFAULT_HANDOFF_COMMAND),
        ("send_key", W1_SURFACE.ref, "enter"),
        ("send_text", W1_SURFACE.ref, EXIT_COMMAND),
        ("send_key", W1_SURFACE.ref, "enter"),
        ("close_surface", WS_REF, W1_SURFACE.ref),
    ]
    assert wworld.calls[-1] == ("close_surface", WS_REF, W1_SURFACE.ref)
    assert distinct_in_order(folders) == [worktree(wworld, "w1")]
    # The worktree and its handoff stay; the project is not parked.
    assert (worktree(wworld, "w1") / "HANDOFF.md").is_file()
    assert wworld.state[NAME].parked_at is None
    assert [w.ref for w in wworld.workspaces] == [WS_REF]
    assert CLAUDE_PID in wworld.alive


def test_ms_stop_worker_waits_until_idle_and_records_t0_before_typing(wworld):
    wworld.set_state("w1", RUNNING, last_event_at=OLD_EVENT)
    wworld.after(2 * POLL_INTERVAL_SECONDS, lambda: wworld.set_state("w1", IDLE))

    assert run_stop_worker(wworld).result == "worker_stopped"
    i = wworld.calls.index(("send_text", W1_SURFACE.ref, DEFAULT_HANDOFF_COMMAND))
    assert wworld.calls[i - 1] == ("now",)
    assert [c for c in wworld.calls[:i] if c[0] == "sleep"] == [
        ("sleep", POLL_INTERVAL_SECONDS)] * 2


def test_ms_stop_worker_ignores_other_panes(wworld):
    # The main session is busy and the shell pane runs a job: neither is this
    # command's business, and neither is typed into or closed.
    wworld.set_state("main", RUNNING, last_event_at=OLD_EVENT)
    wworld.table = [CLAUDE_PROC, W1_CLAUDE, SHELL_PANE_ZSH, SHELL_PANE_JOB, TOOL_SHELL]

    assert run_stop_worker(wworld) == StopOutcome(result="worker_stopped")
    assert {c[1] for c in wworld.sent()} == {W1_SURFACE.ref}
    assert wworld.of_kind("close_surface") == [("close_surface", WS_REF, W1_SURFACE.ref)]
    assert wworld.of_kind("out") == []


def test_ms_stop_worker_with_two_workers_touches_only_the_named_one(wworld):
    wworld.workspaces = [
        dataclasses.replace(
            wworld.workspaces[0],
            surfaces=(CLAUDE_SURFACE, W1_SURFACE, W2_SURFACE, SHELL_SURFACE))
    ]
    wworld.add_session("w2", W2_SURFACE.id, pid=W2_PID)
    set_cwd(wworld, "w2", worktree(wworld, "w2"))
    wworld.handoff_behavior[W2_SURFACE.ref] = "lands_in_cwd"
    wworld.table.append(Proc(W2_PID, 1, 50, "ttys008", "claude"))

    assert run_stop_worker(wworld, "w2").result == "worker_stopped"
    assert wworld.sent() == handoff_sends(W2_SURFACE.ref) + exit_sends(W2_SURFACE.ref)
    assert wworld.of_kind("close_surface") == [("close_surface", WS_REF, W2_SURFACE.ref)]
    assert W1_PID in wworld.alive


def test_ms_stop_worker_subfolder_cwd_handoff_at_worktree_top(wworld, monkeypatch):
    sub = worktree(wworld, "w1") / "src"
    sub.mkdir()
    set_cwd(wworld, "w1", sub)
    wworld.handoff_behavior[W1_SURFACE.ref] = "lands"
    write_at_worktree_top(wworld, "w1")
    folders = spy_handoff_folders(monkeypatch)

    assert run_stop_worker(wworld) == StopOutcome(result="worker_stopped")
    assert distinct_in_order(folders) == [worktree(wworld, "w1")]


def test_ms_stop_worker_subfolder_cwd_handoff_in_subfolder_does_not_count(wworld):
    sub = worktree(wworld, "w1") / "src"
    sub.mkdir()
    set_cwd(wworld, "w1", sub)  # "lands_in_cwd" now writes into the sub-folder

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="handoff_timeout")
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_pane_closed_during_idle_wait_types_nothing(wworld):
    wworld.set_state("w1", RUNNING, last_event_at=OLD_EVENT)

    def close_pane_and_go_idle():
        ws = wworld.workspaces[0]
        wworld.workspaces = [dataclasses.replace(
            ws, surfaces=tuple(s for s in ws.surfaces if s.id != W1_SURFACE.id))]
        wworld.set_state("w1", IDLE, last_event_at=OLD_EVENT)

    wworld.after(POLL_INTERVAL_SECONDS, close_pane_and_go_idle)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="session_changed")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_pane_moved_during_idle_wait_types_nothing(wworld):
    wworld.set_state("w1", RUNNING, last_event_at=OLD_EVENT)

    def move_pane_and_go_idle():
        ws = wworld.workspaces[0]
        other = Workspace("WS-2", "workspace:9", "other", None, False, (W1_SURFACE,))
        wworld.workspaces = [
            dataclasses.replace(
                ws, surfaces=tuple(s for s in ws.surfaces if s.id != W1_SURFACE.id)),
            other,
        ]
        wworld.set_state("w1", IDLE, last_event_at=OLD_EVENT)

    wworld.after(POLL_INTERVAL_SECONDS, move_pane_and_go_idle)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="session_changed")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_types_the_handoff_by_the_fresh_ref(wworld):
    wworld.set_state("w1", RUNNING, last_event_at=OLD_EVENT)
    renumbered = dataclasses.replace(W1_SURFACE, ref="surface:16")
    wworld.handoff_behavior["surface:16"] = "lands_in_cwd"

    def renumber_and_go_idle():
        ws = wworld.workspaces[0]
        wworld.workspaces = [dataclasses.replace(
            ws, surfaces=tuple(renumbered if s.id == W1_SURFACE.id else s for s in ws.surfaces))]
        wworld.set_state("w1", IDLE, last_event_at=OLD_EVENT)

    wworld.after(POLL_INTERVAL_SECONDS, renumber_and_go_idle)

    assert run_stop_worker(wworld) == StopOutcome(result="worker_stopped")
    assert wworld.sent() == handoff_sends("surface:16") + exit_sends("surface:16")
    assert wworld.of_kind("close_surface") == [("close_surface", WS_REF, "surface:16")]


def test_ms_stop_worker_pid_less_session_confirmed_on_its_tty(wworld):
    wworld.sessions.pop("w1")
    wworld.alive.discard(W1_PID)
    wworld.add_session("w1", W1_SURFACE.id, pid=None)
    set_cwd(wworld, "w1", worktree(wworld, "w1"))

    assert run_stop_worker(wworld).result == "worker_stopped"
    exit_at = wworld.calls.index(("send_text", W1_SURFACE.ref, EXIT_COMMAND))
    assert ("sleep", EXIT_WAIT_SECONDS) in wworld.calls[exit_at:]
    assert wworld.calls[-1] == ("close_surface", WS_REF, W1_SURFACE.ref)


# --- stop one worker: guards ---------------------------------------------------------


def test_ms_stop_worker_not_a_project(wworld):
    wworld.state = {}

    assert run_stop_worker(wworld) == StopOutcome(result="not_a_project")
    assert wworld.of_kind("tree") == []
    assert_nothing_typed(wworld)


def test_ms_stop_worker_not_open(wworld):
    wworld.workspaces = [dataclasses.replace(wworld.workspaces[0], title="other")]

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="not_open")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_ambiguous_title(wworld):
    wworld.workspaces = [wworld.workspaces[0], dataclasses.replace(wworld.workspaces[0], id="WS-B")]

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="ambiguous_title")
    assert wworld.of_kind("load_sessions") == []
    assert_nothing_typed(wworld)


@pytest.mark.parametrize("force", [False, True])
def test_ms_stop_worker_no_such_worker(wworld, force):
    assert run_stop_worker(wworld, "w2", force=force) == StopOutcome(result="no_such_worker")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_no_such_worker_when_its_session_is_elsewhere(wworld):
    # A w1 session in another workspace, one on a pane this workspace lacks,
    # and one on a non-terminal surface: none of them is this project's w1.
    browser = Surface("SURF-B", "surface:12", "page", None, "browser", "pane:5")
    wworld.workspaces = [
        dataclasses.replace(
            wworld.workspaces[0], surfaces=(CLAUDE_SURFACE, browser, SHELL_SURFACE))
    ]
    wworld.sessions.pop("w1")
    for sid, surface_id, workspace_id in (
        ("a", W1_SURFACE.id, "OTHER-WS"), ("b", None, WS_ID), ("c", browser.id, WS_ID)):
        wworld.add_session(sid, surface_id, pid=W1_PID, workspace_id=workspace_id)
        set_cwd(wworld, sid, worktree(wworld, "w1"))

    assert run_stop_worker(wworld) == StopOutcome(result="no_such_worker")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_stale_pid_less_record_is_no_such_worker(wworld):
    # cmux keeps listing a pid-less session after Claude left; the tty shows no claude.
    wworld.sessions.pop("w1")
    wworld.add_session("w1", W1_SURFACE.id, pid=None)
    set_cwd(wworld, "w1", worktree(wworld, "w1"))
    wworld.table = [CLAUDE_PROC, Proc(70, 1, 50, "ttys006", "-zsh")]

    assert run_stop_worker(wworld) == StopOutcome(result="no_such_worker")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_main_is_not_a_worker(wworld):
    wworld.sessions.pop("w1")

    assert run_stop_worker(wworld) == StopOutcome(result="no_such_worker")
    assert_nothing_typed(wworld)


@pytest.mark.parametrize("force", [False, True])
def test_ms_stop_worker_two_sessions_with_the_role(wworld, force):
    wworld.workspaces = [
        dataclasses.replace(
            wworld.workspaces[0],
            surfaces=(CLAUDE_SURFACE, W1_SURFACE, W2_SURFACE, SHELL_SURFACE))
    ]
    wworld.add_session("w1b", W2_SURFACE.id, pid=W2_PID)
    sub = worktree(wworld, "w1") / "docs"
    sub.mkdir()
    set_cwd(wworld, "w1b", sub)

    assert run_stop_worker(wworld, force=force) == StopOutcome(result="unmatched_session")
    assert_nothing_typed(wworld)


# --- stop one worker: failures leave the pane open -------------------------------------


def test_ms_stop_worker_busy_timeout(wworld):
    wworld.set_state("w1", NEEDS_INPUT, last_event_at=OLD_EVENT)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="busy_timeout")
    assert_nothing_typed(wworld)


def test_ms_stop_worker_safe_to_type_fails_before_handoff(wworld):
    wworld.sessions.pop("w1")
    wworld.add_session("w1", W1_SURFACE.id, pid=None, state=RUNNING)
    set_cwd(wworld, "w1", worktree(wworld, "w1"))

    def claude_quits():
        wworld.set_state("w1", IDLE)
        wworld.table = [CLAUDE_PROC, Proc(70, 1, 50, "ttys006", "-zsh")]

    wworld.after(POLL_INTERVAL_SECONDS, claude_quits)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="session_changed")
    assert_nothing_typed(wworld)


@pytest.mark.parametrize("behavior", ["never", "lands"])
def test_ms_stop_worker_handoff_timeout(wworld, behavior):
    # "lands" writes the handoff in the project folder, not the worktree.
    wworld.handoff_behavior[W1_SURFACE.ref] = behavior

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="handoff_timeout")
    assert wworld.sent() == handoff_sends(W1_SURFACE.ref)
    assert_pane_not_closed(wworld)


@pytest.mark.parametrize("force", [False, True])
def test_ms_stop_worker_session_changed_after_handoff(wworld, force):
    wworld.on_process_table = lambda: wworld.set_state("w1", RUNNING)

    assert run_stop_worker(wworld, force=force) == StopOutcome(result="session_changed")
    assert wworld.sent() == handoff_sends(W1_SURFACE.ref)
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_running_work_refused(wworld):
    wworld.table = [CLAUDE_PROC, W1_CLAUDE, W1_TOOL_SHELL, SHELL_PANE_ZSH]

    outcome = run_stop_worker(wworld)

    assert outcome == StopOutcome(result="running_work", running=(W1_TOOL_SHELL,))
    assert wworld.sent() == handoff_sends(W1_SURFACE.ref)
    assert wworld.of_kind("out") == []
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_force_skips_only_the_running_work_refusal(wworld):
    wworld.table = [CLAUDE_PROC, W1_CLAUDE, W1_TOOL_SHELL, SHELL_PANE_ZSH]

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="worker_stopped")
    assert wworld.of_kind("out") == [("out", "Closing will end: 520  0h 2m  " + W1_TOOL_SHELL.command[:80])]
    out_at = wworld.calls.index(wworld.of_kind("out")[0])
    exit_at = wworld.calls.index(("send_text", W1_SURFACE.ref, EXIT_COMMAND))
    assert out_at < exit_at
    assert wworld.calls[-1] == ("close_surface", WS_REF, W1_SURFACE.ref)


@pytest.mark.parametrize("force", [False, True])
def test_ms_stop_worker_exit_not_confirmed(wworld, force):
    wworld.exits[W1_SURFACE.ref] = False

    assert run_stop_worker(wworld, force=force) == StopOutcome(result="exit_failed")
    # Nothing more is typed and no key is pressed after /exit (K16).
    assert wworld.sent() == handoff_sends(W1_SURFACE.ref) + exit_sends(W1_SURFACE.ref)
    assert_pane_not_closed(wworld)


@pytest.mark.parametrize("force", [False, True])
def test_ms_stop_worker_live_claude_at_final_check_refused(wworld, force):
    restarted = Proc(pid=9300, ppid=1, elapsed_seconds=1, tty="ttys006", command="claude")
    after_exit_typed(wworld, lambda: wworld.table.extend([restarted, W1_TOOL_SHELL]))

    assert run_stop_worker(wworld, force=force) == StopOutcome(result="exit_failed")
    assert wworld.of_kind("out") == []
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_final_check_ignores_claude_in_other_panes(wworld):
    other_claude = Proc(pid=9200, ppid=600, elapsed_seconds=1, tty="ttys002", command="claude")
    after_exit_typed(wworld, lambda: wworld.table.append(other_claude))

    assert run_stop_worker(wworld) == StopOutcome(result="worker_stopped")


def test_ms_stop_worker_job_on_its_tty_after_exit(wworld):
    job = Proc(pid=951, ppid=70, elapsed_seconds=61, tty="ttys006", command="vim notes.txt")
    during_exit_phase(wworld, lambda: wworld.table.append(job))

    assert run_stop_worker(wworld) == StopOutcome(result="running_after_exit", running=(job,))
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_job_on_its_tty_after_exit_forced(wworld):
    job = Proc(pid=951, ppid=70, elapsed_seconds=61, tty="ttys006", command="vim notes.txt")
    during_exit_phase(wworld, lambda: wworld.table.append(job))

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="worker_stopped")
    assert wworld.of_kind("out") == [("out", "Closing will end: 951  0h 1m  vim notes.txt")]
    assert wworld.calls[-1] == ("close_surface", WS_REF, W1_SURFACE.ref)


def test_ms_stop_worker_pane_gone_before_close(wworld):
    def close_pane():
        ws = wworld.workspaces[0]
        wworld.workspaces = [dataclasses.replace(
            ws, surfaces=tuple(s for s in ws.surfaces if s.id != W1_SURFACE.id))]

    during_exit_phase(wworld, close_pane)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="session_changed")
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_pane_moved_before_close(wworld):
    def move_pane():
        ws = wworld.workspaces[0]
        other = Workspace("WS-2", "workspace:9", "other", None, False, (W1_SURFACE,))
        wworld.workspaces = [
            dataclasses.replace(
                ws, surfaces=tuple(s for s in ws.surfaces if s.id != W1_SURFACE.id)),
            other,
        ]

    during_exit_phase(wworld, move_pane)

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="session_changed")
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_workspace_gone_before_close(wworld):
    during_exit_phase(wworld, lambda: setattr(wworld, "workspaces", []))

    assert run_stop_worker(wworld, force=True) == StopOutcome(result="not_open")
    assert_pane_not_closed(wworld)


def test_ms_stop_worker_closes_with_refs_from_a_fresh_tree(wworld):
    def renumber():
        ws = wworld.workspaces[0]
        moved = dataclasses.replace(W1_SURFACE, ref="surface:16")
        wworld.workspaces = [dataclasses.replace(
            ws, ref="workspace:17",
            surfaces=tuple(moved if s.id == W1_SURFACE.id else s for s in ws.surfaces))]

    during_exit_phase(wworld, renumber)

    assert run_stop_worker(wworld) == StopOutcome(result="worker_stopped")
    assert wworld.of_kind("close_surface") == [("close_surface", "workspace:17", "surface:16")]


def test_ms_stop_worker_close_error_propagates(wworld, monkeypatch):
    def broken(_ws, _surface):
        raise CmuxError("no such surface")

    monkeypatch.setattr(cmux, "close_surface", broken)
    with pytest.raises(CmuxError):
        run_stop_worker(wworld)
    assert wworld.state[NAME].parked_at is None


# --- the handoff command from the config file ------------------------------------------


def configure_handoff(monkeypatch, tmp_path, value) -> None:
    """A config file whose `handoff_command` is `value`."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"handoff_command": value}))
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", str(path))


def spy_handoff_reads(monkeypatch, world):
    """Record every read of the handoff command in `world.calls`."""
    real = config.handoff_command

    def spy():
        world.calls.append(("handoff_command",))
        return real()

    monkeypatch.setattr(config, "handoff_command", spy)


def test_cfg_stop_project_types_the_configured_command(world, monkeypatch, tmp_path):
    configure_handoff(monkeypatch, tmp_path, "  /my:handoff  ")
    world.handoff_text = CONFIGURED_HANDOFF
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world).result == "parked"
    assert world.sent() == [
        *handoff_sends(CLAUDE_SURFACE.ref, CONFIGURED_HANDOFF), *exit_sends(CLAUDE_SURFACE.ref)]


def test_cfg_stop_project_reads_the_command_once_before_any_cmux_call(world, monkeypatch, tmp_path):
    configure_handoff(monkeypatch, tmp_path, CONFIGURED_HANDOFF)
    world.handoff_text = CONFIGURED_HANDOFF
    two_tab_world(world)
    spy_handoff_reads(monkeypatch, world)

    assert run_stop(world).result == "parked"
    assert world.of_kind("handoff_command") == [("handoff_command",)]
    assert world.calls.index(("handoff_command",)) < world.calls.index(("tree",))
    assert [c[2] for c in world.of_kind("send_text")] == [
        CONFIGURED_HANDOFF, CONFIGURED_HANDOFF, EXIT_COMMAND, EXIT_COMMAND]


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("value", ["a\nb", "", 7])
def test_cfg_stop_project_invalid_command_raises_before_any_cmux_call(
        world, monkeypatch, tmp_path, force, value):
    configure_handoff(monkeypatch, tmp_path, value)
    world.add_session("s1", CLAUDE_SURFACE.id)

    with pytest.raises(config.ConfigError):
        run_stop(world, force=force)
    assert world.of_kind("tree") == []
    assert world.of_kind("load_sessions") == []
    assert_nothing_sent_or_closed(world)
    assert world.of_kind("update_project") == []


def test_cfg_stop_worker_types_the_configured_command_read_once(wworld, monkeypatch, tmp_path):
    configure_handoff(monkeypatch, tmp_path, CONFIGURED_HANDOFF)
    wworld.handoff_text = CONFIGURED_HANDOFF
    spy_handoff_reads(monkeypatch, wworld)

    assert run_stop_worker(wworld).result == "worker_stopped"
    assert wworld.of_kind("handoff_command") == [("handoff_command",)]
    assert wworld.calls.index(("handoff_command",)) < wworld.calls.index(("tree",))
    assert worker_actions(wworld) == [
        *handoff_sends(W1_SURFACE.ref, CONFIGURED_HANDOFF),
        *exit_sends(W1_SURFACE.ref),
        ("close_surface", WS_REF, W1_SURFACE.ref),
    ]


@pytest.mark.parametrize("force", [False, True])
def test_cfg_stop_worker_invalid_command_raises_before_any_cmux_call(
        wworld, monkeypatch, tmp_path, force):
    configure_handoff(monkeypatch, tmp_path, "x" * 2001)

    with pytest.raises(config.ConfigError):
        run_stop_worker(wworld, force=force)
    assert wworld.of_kind("tree") == []
    assert wworld.of_kind("load_sessions") == []
    assert_nothing_typed(wworld)


def test_cfg_without_a_config_file_the_default_is_typed(world):
    assert not config.config_file().exists()
    world.add_session("s1", CLAUDE_SURFACE.id)

    assert run_stop(world).result == "parked"
    assert world.sent()[:2] == handoff_sends(CLAUDE_SURFACE.ref, config.DEFAULT_HANDOFF_COMMAND)


# --- privacy: only the two commands are ever typed -----------------------------------


@pytest.mark.parametrize("scenario", ["one_tab", "two_tabs", "forced", "no_pid"])
def test_happy_paths_type_only_the_handoff_and_exit_commands(world, scenario):
    if scenario == "two_tabs":
        two_tab_world(world)
    elif scenario == "no_pid":
        world.add_session("s1", CLAUDE_SURFACE.id, pid=None)
        world.table = [CLAUDE_PROC]
    else:
        world.add_session("s1", CLAUDE_SURFACE.id)
    if scenario == "forced":
        world.table = [CLAUDE_PROC, TOOL_SHELL, SHELL_PANE_ZSH, SHELL_PANE_JOB]

    assert run_stop(world, force=scenario == "forced").result == "parked"
    texts = [c[2] for c in world.of_kind("send_text")]
    assert texts and set(texts) <= ALLOWED_TEXTS
    assert set(c[2] for c in world.of_kind("send_key")) == {"enter"}
    # Park order: state file first, then the line, then the close, last of all.
    assert world.actions()[-3:] == [
        ("update_project", NAME, {"parked_at": world.clock, "stop_failed_at": None}),
        ("out", f"Parked {NAME}"),
        ("close_workspace", WS_REF),
    ]
    assert world.calls[-1] == ("close_workspace", WS_REF)


def test_zz_every_text_typed_across_the_suite_is_allowed():
    # Runs last in file order; covers every send_text made by the tests above.
    assert ALL_SENT_TEXTS
    assert set(ALL_SENT_TEXTS) <= ALLOWED_TEXTS
