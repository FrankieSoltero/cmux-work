"""Tests for cmuxwork.stop_cli.

`stop.stop_project`, the cmux functions and the projects functions that
stop_cli calls are replaced on their modules; the three process seams fail the
test if anything reaches them, so the real cmux, process table, git and user
files are never touched.
"""
import io
import json
import subprocess
from pathlib import Path

import pytest

from cmuxwork import cmux, config, discovery, projects, sessions, stop, stop_cli, workers
from cmuxwork.cmux import CmuxError, Workspace
from cmuxwork.projects import Project
from cmuxwork.sessions import Proc
from cmuxwork.stop import StopOutcome
from cmuxwork.workers import Kept


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not reach a real process seam")


def ws(title: str, wid: str | None = None) -> Workspace:
    wid = wid or f"id-{title}"
    return Workspace(id=wid, ref=f"workspace:{title}", title=title, description=None,
                     pinned=False, surfaces=())


def proj(name: str) -> Project:
    return Project(name=name, path=config.code_root() / name, color="Red")


class Fakes:
    """Records calls to the substituted functions."""

    def __init__(self):
        self.state = {name: proj(name) for name in ("demo_skill", "sparkUp", "ledger-service")}
        self.workspaces = [ws("Home"), ws("demo_skill"), ws("sparkUp")]
        self.outcome = StopOutcome(result="parked")
        self.stopped: list[tuple[str, bool]] = []
        self.launcher_closed = 0
        self.forgotten: list[str] = []
        self.stop_error: BaseException | None = None

    def tree(self):
        return list(self.workspaces)

    def find_workspace(self, title, workspaces=None):
        return next((w for w in (workspaces or self.workspaces) if w.title == title), None)

    def stop_project(self, name, *, force=False, **_kwargs):
        self.stopped.append((name, force))
        if self.stop_error is not None:
            raise self.stop_error
        return self.outcome

    def close_ephemeral_launcher(self):
        self.launcher_closed += 1

    def load_state(self):
        return dict(self.state)

    def forget_project(self, name):
        self.forgotten.append(name)
        return self.state.pop(name, None) is not None


@pytest.fixture
def fakes(monkeypatch):
    f = Fakes()
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(sessions, "run_ps", _forbidden)
    monkeypatch.setattr(sessions, "run_lsof", _forbidden)
    monkeypatch.setattr(discovery, "run_git", _forbidden)
    monkeypatch.setattr(cmux, "tree", f.tree)
    monkeypatch.setattr(cmux, "find_workspace", f.find_workspace)
    monkeypatch.setattr(cmux, "close_ephemeral_launcher", f.close_ephemeral_launcher)
    monkeypatch.setattr(stop, "stop_project", f.stop_project)
    monkeypatch.setattr(projects, "load_state", f.load_state)
    monkeypatch.setattr(projects, "forget_project", f.forget_project)
    monkeypatch.setattr(projects, "save_state", _forbidden)
    monkeypatch.setattr(projects, "update_project", _forbidden)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    return f


class TtyInput(io.StringIO):
    def isatty(self):
        return True


class PipeInput(io.StringIO):
    def isatty(self):
        return False


def tty_stdin(monkeypatch, text: str = "") -> None:
    monkeypatch.setattr("sys.stdin", TtyInput(text))


def pipe_stdin(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", PipeInput(""))


def reader(*answers):
    """A `read` callable returning `answers` in turn; records prompts."""
    prompts: list[str] = []
    pending = list(answers)

    def read(prompt):
        prompts.append(prompt)
        if not pending:
            raise EOFError
        answer = pending.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    read.prompts = prompts
    return read


# --- current_project -----------------------------------------------------------


def test_current_project(fakes, monkeypatch):
    fakes.workspaces = [ws("Home", "w1"), ws("sparkUp", "w2"), ws("demo_skill", "w3")]
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "w2")
    assert stop_cli.current_project() == "sparkUp"


def test_no_current_project_env_unset(fakes, monkeypatch):
    monkeypatch.setattr(cmux, "tree", _forbidden)
    assert stop_cli.current_project() is None


def test_no_current_project_workspace_not_a_project(fakes, monkeypatch):
    fakes.workspaces = [ws("cmux-work launcher", "w9"), ws("sparkUp", "w2")]
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "w9")
    assert stop_cli.current_project() is None


def test_no_current_project_workspace_id_unknown(fakes, monkeypatch):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "nope")
    assert stop_cli.current_project() is None


# --- open_projects -------------------------------------------------------------


def test_open_projects_lists_state_projects_with_a_workspace(fakes):
    fakes.workspaces = [ws("Home"), ws("sparkUp"), ws("other"), ws("demo_skill"), ws("sparkUp", "x")]
    assert stop_cli.open_projects() == ["sparkUp", "demo_skill"]


# --- choose_project ------------------------------------------------------------


def test_choose_lists_and_returns_chosen():
    lines: list[str] = []
    read = reader("2")
    assert stop_cli.choose_project(["demo_skill", "sparkUp"], read=read, out=lines.append) == "sparkUp"
    assert lines == ["1) demo_skill", "2) sparkUp"]
    assert read.prompts == ["Stop which project? "]


@pytest.mark.parametrize("answer", ["", "q", "  ", " q "])
def test_choose_cancel(answer):
    lines: list[str] = []
    assert stop_cli.choose_project(["a", "b"], read=reader(answer), out=lines.append) is None


def test_choose_cancel_on_eof():
    assert stop_cli.choose_project(["a", "b"], read=reader(EOFError()), out=lambda _l: None) is None


@pytest.mark.parametrize("bad", ["7", "abc", "0", "-1", "1.0", "١"])
def test_choose_bad_input_asks_again(bad):
    lines: list[str] = []
    read = reader(bad, "1")
    assert stop_cli.choose_project(["demo_skill", "sparkUp"], read=read, out=lines.append) == "demo_skill"
    assert lines == ["1) demo_skill", "2) sparkUp", "Enter a number from 1 to 2, or q to cancel"]
    assert read.prompts == ["Stop which project? ", "Stop which project? "]


def test_choose_cleans_names_when_printing():
    lines: list[str] = []
    name = "evil\x1b[2Jname"
    assert stop_cli.choose_project([name], read=reader("1"), out=lines.append) == name
    assert lines == ["1) evil?[2Jname"]


# --- cmd_stop: which project ---------------------------------------------------


def test_stop_named(fakes):
    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert fakes.stopped == [("demo_skill", False)]


def test_stop_named_force_passed_through(fakes):
    stop_cli.cmd_stop("demo_skill", True)
    assert fakes.stopped == [("demo_skill", True)]


def test_stop_named_does_not_precheck_state(fakes, monkeypatch):
    monkeypatch.setattr(projects, "load_state", _forbidden)
    monkeypatch.setattr(cmux, "tree", _forbidden)
    fakes.outcome = StopOutcome(result="not_a_project")
    assert stop_cli.cmd_stop("nowhere", False) == 1
    assert fakes.stopped == [("nowhere", False)]


def test_stop_current(fakes, monkeypatch):
    fakes.workspaces = [ws("sparkUp", "w2"), ws("demo_skill", "w3")]
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "w2")
    monkeypatch.setattr("sys.stdin", _Unreadable())
    assert stop_cli.cmd_stop(None, False) == 0
    assert fakes.stopped == [("sparkUp", False)]


class _Unreadable(io.StringIO):
    def isatty(self):
        return True

    def readline(self, *_args):
        raise AssertionError("must not ask")


def test_stop_choose(fakes, monkeypatch, capsys):
    tty_stdin(monkeypatch, "2\n")
    assert stop_cli.cmd_stop(None, False) == 0
    out = capsys.readouterr().out
    assert "1) demo_skill\n2) sparkUp\n" in out
    assert "Stop which project? " in out
    assert fakes.stopped == [("sparkUp", False)]


def test_choose_cancel_exits_zero_and_closes_launcher(fakes, monkeypatch):
    tty_stdin(monkeypatch, "q\n")
    assert stop_cli.cmd_stop(None, False) == 0
    assert fakes.stopped == []
    assert fakes.launcher_closed == 1


def test_choose_cancel_on_eof_from_stdin(fakes, monkeypatch):
    tty_stdin(monkeypatch, "")
    assert stop_cli.cmd_stop(None, False) == 0
    assert fakes.stopped == []
    assert fakes.launcher_closed == 1


def test_choose_bad_input_then_valid(fakes, monkeypatch, capsys):
    tty_stdin(monkeypatch, "abc\n7\n1\n")
    assert stop_cli.cmd_stop(None, False) == 0
    out = capsys.readouterr().out
    assert out.count("Enter a number from 1 to 2, or q to cancel\n") == 2
    assert fakes.stopped == [("demo_skill", False)]


def test_choose_nothing_open(fakes, monkeypatch, capsys):
    tty_stdin(monkeypatch, "1\n")
    fakes.workspaces = [ws("Home")]
    assert stop_cli.cmd_stop(None, False) == 1
    captured = capsys.readouterr()
    assert captured.err == "No projects are open\n"
    assert fakes.stopped == []
    assert fakes.launcher_closed == 0


def test_stop_cannot_choose_without_tty(fakes, monkeypatch, capsys):
    pipe_stdin(monkeypatch)
    assert stop_cli.cmd_stop(None, False) == 2
    assert capsys.readouterr().err == "Name a project: cmux-work stop <project>\n"
    assert fakes.stopped == []
    assert fakes.launcher_closed == 0


# --- cmd_stop: outcomes --------------------------------------------------------


def test_outcome_parked(fakes, capsys):
    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert fakes.launcher_closed == 1
    assert capsys.readouterr().err == ""


OUTCOMES = [
    ("not_open", 1, "demo_skill is not open"),
    ("not_a_project", 1,
     "demo_skill is not a cmux-work project; open it with cmux-work first"),
    ("no_session", 3,
     "No Claude session in demo_skill to hand off; close the workspace by hand"),
    ("unmatched_session", 3,
     "demo_skill has a Claude session that cannot be matched to a tab; nothing was sent"),
    ("busy_timeout", 3,
     "demo_skill did not become idle within 30 minutes; nothing was sent"),
    ("handoff_timeout", 3,
     "demo_skill: HANDOFF.md was not rewritten within 10 minutes; the workspace is still open"),
    ("session_changed", 3,
     "demo_skill: a Claude session became active again after its handoff, or a new one "
     "appeared; the workspace is still open"),
    ("exit_failed", 1, "Claude did not exit in demo_skill; the workspace is still open"),
    ("ambiguous_title", 3,
     "demo_skill: more than one workspace is titled demo_skill; nothing was sent"),
    ("something_new", 1, "demo_skill: stop ended with an unexpected result: something_new"),
]


@pytest.mark.parametrize("result, code, message", OUTCOMES)
def test_outcome_messages(fakes, capsys, result, code, message):
    fakes.outcome = StopOutcome(result=result)
    assert stop_cli.cmd_stop("demo_skill", False) == code
    captured = capsys.readouterr()
    assert captured.err == message + "\n"
    assert captured.out == ""
    # Blocked or failed: the launcher stays open so the message stays readable.
    assert fakes.launcher_closed == 0


def test_timeout_minutes_follow_constants(fakes, capsys, monkeypatch):
    monkeypatch.setattr(stop_cli, "IDLE_WAIT_TIMEOUT_SECONDS", 7 * 60 + 59)
    monkeypatch.setattr(stop_cli, "HANDOFF_TIMEOUT_SECONDS", 3 * 60)
    fakes.outcome = StopOutcome(result="busy_timeout")
    stop_cli.cmd_stop("a", False)
    fakes.outcome = StopOutcome(result="handoff_timeout")
    stop_cli.cmd_stop("a", False)
    err = capsys.readouterr().err
    assert "within 7 minutes" in err and "within 3 minutes" in err


def test_outcome_running_work(fakes, capsys):
    fakes.outcome = StopOutcome(result="running_work", running=(
        Proc(pid=4242, ppid=1, elapsed_seconds=3 * 3600 + 7 * 60 + 5, tty="ttys001",
             command="npm run dev"),
        Proc(pid=77, ppid=1, elapsed_seconds=2 * 86400 + 5 * 3600 + 59 * 60, tty="ttys002",
             command="python3 -m http.server"),
        Proc(pid=8, ppid=1, elapsed_seconds=86399, tty="ttys002", command="sleep 9"),
    ))
    assert stop_cli.cmd_stop("demo_skill", False) == 3
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "demo_skill still has work running:",
        "4242  3h 7m  npm run dev",
        "77  2d 5h  python3 -m http.server",
        "8  23h 59m  sleep 9",
        "Handoff is written. Stop that work, or rerun with --force.",
    ]
    assert fakes.launcher_closed == 0


def test_outcome_running_after_exit(fakes, capsys):
    fakes.outcome = StopOutcome(result="running_after_exit", running=(
        Proc(pid=700, ppid=600, elapsed_seconds=65, tty="ttys002", command="sleep 600"),
        Proc(pid=8, ppid=1, elapsed_seconds=86400 + 3600, tty="ttys001", command="evil\x1b[2Jx"),
    ))
    assert stop_cli.cmd_stop("demo_skill", False) == 3
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "demo_skill: Claude has exited, but work is still running:",
        "700  0h 1m  sleep 600",
        "8  1d 1h  evil?[2Jx",
        "The workspace is still open and the project is not parked; stop that work and close"
        " the workspace by hand.",
    ]
    assert "--force" not in captured.err
    assert captured.out == ""
    assert fakes.launcher_closed == 0


def test_ambiguous_title_message_cleans_the_name(fakes, capsys):
    fakes.outcome = StopOutcome(result="ambiguous_title")
    assert stop_cli.cmd_stop("a\x1bb", False) == 3
    assert capsys.readouterr().err == "a?b: more than one workspace is titled a?b; nothing was sent\n"


def test_stop_current_with_a_duplicate_title_reports_ambiguous(fakes, monkeypatch, capsys):
    # The current workspace is found by id, but the stop still refuses: the
    # title it acts by names two workspaces.
    fakes.workspaces = [ws("sparkUp", "w2"), ws("sparkUp", "w5")]
    fakes.outcome = StopOutcome(result="ambiguous_title")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "w5")
    monkeypatch.setattr("sys.stdin", _Unreadable())
    assert stop_cli.cmd_stop(None, False) == 3
    assert fakes.stopped == [("sparkUp", False)]
    assert capsys.readouterr().err == (
        "sparkUp: more than one workspace is titled sparkUp; nothing was sent\n")


def test_running_work_cleans_process_text(fakes, capsys):
    fakes.outcome = StopOutcome(result="running_work", running=(
        Proc(pid=1, ppid=0, elapsed_seconds=60, tty="ttys001", command="evil\x1b]0;x\x07\nforged"),
    ))
    stop_cli.cmd_stop("demo_skill", False)
    lines = capsys.readouterr().err.splitlines()
    assert lines[1] == "1  0h 1m  evil?]0;x??forged"
    assert len(lines) == 3


def test_messages_clean_the_project_name(fakes, capsys):
    fakes.outcome = StopOutcome(result="not_open")
    stop_cli.cmd_stop("a\x1b[31mb\n", False)
    assert capsys.readouterr().err == "a?[31mb? is not open\n"


def test_unexpected_result_is_cleaned(fakes, capsys):
    fakes.outcome = StopOutcome(result="x\ty")
    assert stop_cli.cmd_stop("p", False) == 1
    assert capsys.readouterr().err == "p: stop ended with an unexpected result: x?y\n"


# --- cmd_stop: errors ----------------------------------------------------------


@pytest.mark.parametrize("error, text", [
    (subprocess.CalledProcessError(1, ["ps"]), "Command '['ps']' returned non-zero exit status 1."),
    (subprocess.TimeoutExpired(["ps"], 5), "Command '['ps']' timed out after 5 seconds"),
    (OSError("disk \x1b gone"), "disk ? gone"),
    (CmuxError("cmux said \x1b[2J no"), "cmux said ?[2J no"),
])
def test_stop_errors_are_one_line(fakes, capsys, error, text):
    fakes.stop_error = error
    assert stop_cli.cmd_stop("demo_skill", False) == 1
    captured = capsys.readouterr()
    assert captured.err == f"cmux-work: {text}\n"
    assert fakes.launcher_closed == 0


def test_stop_keyboard_interrupt_not_caught(fakes):
    fakes.stop_error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        stop_cli.cmd_stop("demo_skill", False)


def test_stop_error_while_choosing_is_one_line(fakes, monkeypatch, capsys):
    tty_stdin(monkeypatch, "1\n")

    def broken_tree():
        raise OSError("no tree")

    monkeypatch.setattr(cmux, "tree", broken_tree)
    assert stop_cli.cmd_stop(None, False) == 1
    assert capsys.readouterr().err == "cmux-work: no tree\n"


# --- cmd_forget ----------------------------------------------------------------


def test_forget_parked(fakes, capsys):
    assert stop_cli.cmd_forget("ledger-service") == 0
    assert fakes.forgotten == ["ledger-service"]
    assert "ledger-service" not in fakes.state
    assert capsys.readouterr().out == "Forgot ledger-service (nothing on disk was changed)\n"


def test_forget_open(fakes, capsys):
    assert stop_cli.cmd_forget("sparkUp") == 2
    assert fakes.forgotten == []
    assert capsys.readouterr().err == "sparkUp is open; stop it first\n"


def test_forget_unknown(fakes, capsys):
    assert stop_cli.cmd_forget("ghost") == 1
    assert fakes.forgotten == []
    assert capsys.readouterr().err == "ghost is not a known project\n"


def test_forget_unknown_name_is_cleaned(fakes, capsys):
    stop_cli.cmd_forget("gh\x1bost")
    assert capsys.readouterr().err == "gh?ost is not a known project\n"


def test_forget_error_is_one_line(fakes, monkeypatch, capsys):
    def broken(_name):
        raise OSError("read-only file system")

    monkeypatch.setattr(projects, "forget_project", broken)
    assert stop_cli.cmd_forget("ledger-service") == 1
    assert capsys.readouterr().err == "cmux-work: read-only file system\n"


# --- multi-session: per-worker lines after a project stop ---------------------------

def home_project(fakes, name="demo_skill"):
    """Put the project under the (test) home folder, with its worktrees folder."""
    path = Path.home() / "Desktop" / "Code" / name
    (path / ".claude" / "worktrees").mkdir(parents=True)
    fakes.state[name] = Project(name=name, path=path, color="Red")
    return path


def fake_kept(monkeypatch, result):
    seen = []

    def kept_worktrees(project_name, project_path):
        seen.append((project_name, Path(project_path)))
        if isinstance(result, BaseException):
            raise result
        return list(result)

    monkeypatch.setattr(workers, "kept_worktrees", kept_worktrees)
    return seen


def test_ms_parked_prints_one_line_per_kept_worktree(fakes, monkeypatch, capsys):
    path = home_project(fakes)
    wt = path / ".claude" / "worktrees"
    seen = fake_kept(monkeypatch, [
        Kept("w1", wt / "demo-skill-w1", "worktree-demo-skill-w1", 0),
        Kept("w3", wt / "demo-skill-w3", None, 4),
    ])

    assert stop_cli.cmd_stop("demo_skill", False) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "kept w1: ~/Desktop/Code/demo_skill/.claude/worktrees/demo-skill-w1"
        " (branch worktree-demo-skill-w1, 0 uncommitted)",
        "kept w3: ~/Desktop/Code/demo_skill/.claude/worktrees/demo-skill-w3"
        " (branch detached, 4 uncommitted)",
    ]
    assert captured.err == ""
    assert seen == [("demo_skill", path)]
    assert fakes.launcher_closed == 1


def test_ms_kept_lines_come_before_the_launcher_closes(fakes, monkeypatch, capsys):
    path = home_project(fakes)
    fake_kept(monkeypatch, [Kept("w1", path / ".claude/worktrees/demo-skill-w1", "b", 1)])
    order = []
    monkeypatch.setattr(cmux, "close_ephemeral_launcher",
                        lambda: order.append(("closed", capsys.readouterr().out)))

    stop_cli.cmd_stop("demo_skill", False)
    assert len(order) == 1 and order[0][1].startswith("kept w1: ")


def test_ms_kept_line_outside_home_and_cleaned(fakes, monkeypatch, capsys, tmp_path):
    path = tmp_path / "elsewhere" / "demo_skill"
    (path / ".claude" / "worktrees").mkdir(parents=True)
    fakes.state["demo_skill"] = Project(name="demo_skill", path=path, color="Red")
    fake_kept(monkeypatch, [Kept("w2", path / "x\x1b[2Jy", "evil\x07\nbranch", 2)])

    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert capsys.readouterr().out == (
        f"kept w2: {path}/x?[2Jy (branch evil??branch, 2 uncommitted)\n")


def test_ms_parked_without_kept_worktrees_prints_nothing_extra(fakes, monkeypatch, capsys):
    home_project(fakes)
    fake_kept(monkeypatch, [])

    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert capsys.readouterr().out == ""


def test_ms_no_worktrees_folder_runs_no_git(fakes, monkeypatch, capsys):
    # No `.claude/worktrees` folder: no worker worktree can exist, so nothing is listed.
    seen = fake_kept(monkeypatch, [Kept("w1", Path("/x"), "b", 0)])

    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert seen == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("error", [
    OSError("no git"), subprocess.TimeoutExpired(["git"], 5), ValueError("bad"),
])
def test_ms_kept_listing_failure_prints_nothing_extra(fakes, monkeypatch, capsys, error):
    home_project(fakes)
    fake_kept(monkeypatch, error)

    assert stop_cli.cmd_stop("demo_skill", False) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert fakes.launcher_closed == 1


def test_ms_kept_state_read_failure_prints_nothing_extra(fakes, monkeypatch, capsys):
    home_project(fakes)
    fake_kept(monkeypatch, [Kept("w1", Path("/x"), "b", 0)])

    def broken():
        raise OSError("state gone")

    monkeypatch.setattr(projects, "load_state", broken)
    assert stop_cli.cmd_stop("demo_skill", False) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("result", ["not_open", "running_work", "handoff_timeout"])
def test_ms_no_kept_lines_unless_parked(fakes, monkeypatch, capsys, result):
    home_project(fakes)
    seen = fake_kept(monkeypatch, [Kept("w1", Path("/x"), "b", 0)])
    fakes.outcome = StopOutcome(result=result)

    stop_cli.cmd_stop("demo_skill", False)
    assert seen == []
    assert "kept" not in capsys.readouterr().out


# --- multi-session: cmd_stop with a worker -----------------------------------------


@pytest.fixture
def wfakes(fakes, monkeypatch):
    fakes.worker_stops = []
    fakes.worker_outcome = StopOutcome(result="worker_stopped")

    def stop_worker(name, worker, *, force=False, **_kwargs):
        fakes.worker_stops.append((name, worker, force))
        if fakes.stop_error is not None:
            raise fakes.stop_error
        return fakes.worker_outcome

    monkeypatch.setattr(stop, "stop_worker", stop_worker)
    monkeypatch.setattr(stop, "stop_project", _forbidden)
    return fakes


def test_ms_cmd_stop_worker_calls_stop_worker(wfakes):
    home_project(wfakes)
    assert stop_cli.cmd_stop("demo_skill", True, "w2") == 0
    assert wfakes.worker_stops == [("demo_skill", "w2", True)]


def test_ms_worker_stopped_report(wfakes, monkeypatch, capsys):
    home_project(wfakes)
    seen = fake_kept(monkeypatch, [])

    assert stop_cli.cmd_stop("demo_skill", False, "w1") == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "Stopped w1 in demo_skill; its worktree is kept at"
        " ~/Desktop/Code/demo_skill/.claude/worktrees/demo-skill-w1\n")
    assert captured.err == ""
    # The workspace stays: the launcher is not closed, and no kept lines are listed.
    assert wfakes.launcher_closed == 0
    assert seen == []


def test_ms_worker_stopped_report_cleans_name_and_path(wfakes, capsys, tmp_path):
    name = "a\x1bb"
    path = tmp_path / name
    wfakes.state[name] = Project(name=name, path=path, color="Red")

    assert stop_cli.cmd_stop(name, False, "w3") == 0
    assert capsys.readouterr().out == (
        f"Stopped w3 in a?b; its worktree is kept at {tmp_path}/a?b/.claude/worktrees/a-b-w3\n")


def test_ms_no_such_worker_report(wfakes, capsys):
    wfakes.worker_outcome = StopOutcome(result="no_such_worker")

    assert stop_cli.cmd_stop("demo_skill", False, "w2") == 1
    captured = capsys.readouterr()
    assert captured.err == "demo_skill has no worker w2 running; nothing was sent\n"
    assert captured.out == ""
    assert wfakes.launcher_closed == 0


WORKER_OUTCOMES = [
    ("not_open", 1, "demo_skill (worker w1) is not open"),
    ("not_a_project", 1,
     "demo_skill (worker w1) is not a cmux-work project; open it with cmux-work first"),
    ("unmatched_session", 3,
     "demo_skill (worker w1): more than one Claude session is working in its worktree;"
     " nothing was sent"),
    ("busy_timeout", 3,
     "demo_skill (worker w1) did not become idle within 30 minutes; nothing was sent"),
    ("handoff_timeout", 3,
     "demo_skill (worker w1): HANDOFF.md was not rewritten within 10 minutes;"
     " its pane is still open"),
    ("session_changed", 3,
     "demo_skill (worker w1): a Claude session became active again after its handoff,"
     " or a new one appeared; its pane is still open"),
    ("exit_failed", 1, "Claude did not exit in demo_skill (worker w1); its pane is still open"),
    ("ambiguous_title", 3,
     "demo_skill (worker w1): more than one workspace is titled demo_skill; nothing was sent"),
]


@pytest.mark.parametrize("result, code, message", WORKER_OUTCOMES)
def test_ms_worker_outcome_messages(wfakes, capsys, result, code, message):
    wfakes.worker_outcome = StopOutcome(result=result)

    assert stop_cli.cmd_stop("demo_skill", False, "w1") == code
    captured = capsys.readouterr()
    assert captured.err == message + "\n"
    assert captured.out == ""
    assert wfakes.launcher_closed == 0


def test_ms_worker_running_work_report(wfakes, capsys):
    wfakes.worker_outcome = StopOutcome(result="running_work", running=(
        Proc(pid=520, ppid=1, elapsed_seconds=125, tty="ttys006", command="make\x1b test"),))

    assert stop_cli.cmd_stop("demo_skill", False, "w1") == 3
    assert capsys.readouterr().err.splitlines() == [
        "demo_skill (worker w1) still has work running:",
        "520  0h 2m  make? test",
        "Handoff is written. Stop that work, or rerun cmux-work stop demo_skill --worker w1"
        " --force.",
    ]


def test_ms_worker_running_after_exit_report(wfakes, capsys):
    wfakes.worker_outcome = StopOutcome(result="running_after_exit", running=(
        Proc(pid=951, ppid=70, elapsed_seconds=61, tty="ttys006", command="vim notes.txt"),))

    assert stop_cli.cmd_stop("demo_skill", False, "w1") == 3
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "demo_skill (worker w1): Claude has exited, but work is still running:",
        "951  0h 1m  vim notes.txt",
        "Its pane is still open; stop that work and close that pane by hand"
        " (the workspace and its other sessions stay open).",
    ]
    assert "close the workspace" not in captured.err
    assert captured.out == ""


def test_ms_worker_stop_error_is_one_line(wfakes, capsys):
    wfakes.stop_error = CmuxError("cmux said \x1b no")

    assert stop_cli.cmd_stop("demo_skill", False, "w1") == 1
    assert capsys.readouterr().err == "cmux-work: cmux said ? no\n"


def test_ms_worker_needs_a_project_name(wfakes, monkeypatch, capsys):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "id-demo_skill")

    assert stop_cli.cmd_stop(None, False, "w1") == 2
    assert capsys.readouterr().err == "Name a project: cmux-work stop <project> --worker <name>\n"
    assert wfakes.worker_stops == []


def test_ms_worker_running_work_rerun_line_cleans_the_name(wfakes, capsys):
    wfakes.worker_outcome = StopOutcome(result="running_work", running=(
        Proc(pid=520, ppid=1, elapsed_seconds=125, tty="ttys006", command="make"),))

    stop_cli.cmd_stop("a\x1bb", False, "w2")
    assert capsys.readouterr().err.splitlines()[-1] == (
        "Handoff is written. Stop that work, or rerun cmux-work stop 'a?b' --worker w2 --force.")


@pytest.mark.parametrize("name,shown", [("my proj", "'my proj'"), ("demo_skill", "demo_skill")])
def test_ms_worker_running_work_rerun_line_quotes_the_project_name(wfakes, capsys, name, shown):
    # Final review item 13: the rerun line is a command the user can copy.
    wfakes.worker_outcome = StopOutcome(result="running_work", running=(
        Proc(pid=520, ppid=1, elapsed_seconds=125, tty="ttys006", command="make"),))

    stop_cli.cmd_stop(name, False, "w1")
    assert capsys.readouterr().err.splitlines()[-1] == (
        f"Handoff is written. Stop that work, or rerun cmux-work stop {shown} --worker w1 --force.")


# --- the handoff command from the config file --------------------------------------

# The real functions, captured before any fixture replaces them.
REAL_STOP_PROJECT = stop.stop_project
REAL_STOP_WORKER = stop.stop_worker
INVALID_HANDOFF_LINE = (
    "cmux-work: handoff_command in ~/conf/config.json must be one line of printable text"
    " with no backslash (at most 2000 characters)\n"
)


@pytest.fixture
def invalid_handoff(fakes, monkeypatch):
    """The real stops, an invalid `handoff_command`, and every cmux/state read forbidden."""
    path = Path.home() / "conf" / "config.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"handoff_command": "a\x1b[2Jb"}))
    monkeypatch.setenv("CMUX_WORK_CONFIG_FILE", str(path))
    monkeypatch.setattr(stop, "stop_project", REAL_STOP_PROJECT)
    monkeypatch.setattr(stop, "stop_worker", REAL_STOP_WORKER)
    for name in ("tree", "send_text", "send_key", "close_workspace", "close_surface",
                 "close_ephemeral_launcher"):
        monkeypatch.setattr(cmux, name, _forbidden)
    monkeypatch.setattr(projects, "load_state", _forbidden)
    monkeypatch.setattr(sessions, "load_sessions", _forbidden)
    monkeypatch.setattr(sessions, "process_table", _forbidden)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("worker", [None, "w1"])
def test_cfg_invalid_handoff_command_refuses_before_any_cmux_call(
        invalid_handoff, capsys, force, worker):
    assert stop_cli.cmd_stop("demo", force, worker) == config.EXIT_FAIL
    assert capsys.readouterr() == ("", INVALID_HANDOFF_LINE)


@pytest.mark.parametrize("value", ["a\u00a0b", "C:\\x"], ids=["no-break-space", "backslash"])
def test_cfg_untypeable_handoff_command_refuses_before_any_cmux_call(
        invalid_handoff, capsys, value):
    # Task 5 finding F1: refused up front, not after the idle wait.
    (Path.home() / "conf" / "config.json").write_text(json.dumps({"handoff_command": value}))
    assert stop_cli.cmd_stop("demo", False) == config.EXIT_FAIL
    assert capsys.readouterr() == ("", INVALID_HANDOFF_LINE)


def test_cfg_config_error_text_is_cleaned(fakes, monkeypatch, capsys):
    fakes.stop_error = config.ConfigError("bad\x1b[2J value")
    assert stop_cli.cmd_stop("demo", False) == config.EXIT_FAIL
    assert capsys.readouterr().err == "cmux-work: bad?[2J value\n"
