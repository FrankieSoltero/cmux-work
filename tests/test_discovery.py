"""Tests for cmuxwork.discovery.

All transcript fixtures are synthetic and live under pytest's tmp_path; the
real ~/.claude/projects is never read and the real git is never run.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from cmuxwork import discovery


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "Code"
    projects = tmp_path / "projects"
    root.mkdir()
    projects.mkdir()
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(root))
    monkeypatch.setenv("CMUX_WORK_CLAUDE_PROJECTS", str(projects))
    return root, projects


def transcript(projects, dirname, lines, mtime, filename="s.jsonl"):
    """Write a synthetic transcript file; `lines` are dicts or raw strings."""
    d = projects / dirname
    d.mkdir(exist_ok=True)
    f = d / filename
    f.write_text("".join((json.dumps(x) if isinstance(x, dict) else x) + "\n" for x in lines))
    os.utime(f, (mtime, mtime))
    return f


def by_name(cands):
    return {c.name: c for c in cands}


# --- list_candidates ---------------------------------------------------------

def test_candidates_order(env):
    root, projects = env
    for name in ("old", "new", "Beta", "alpha", "charlie"):
        (root / name).mkdir()
    transcript(projects, "-a", [{"cwd": str(root / "old")}], 1000)
    transcript(projects, "-b", [{"cwd": str(root / "new")}], 2000)
    names = [c.name for c in discovery.list_candidates()]
    assert names == ["new", "old", "alpha", "Beta", "charlie"]


def test_history_from_cwd(env):
    root, projects = env
    (root / "Rock Climber Website").mkdir()
    transcript(projects, "-Users-u-Desktop-Code-Rock-Climber-Website",
               [{"type": "x"}, {"cwd": str(root / "Rock Climber Website")}], 1500)
    cands = discovery.list_candidates()
    assert cands == [discovery.Candidate(
        name="Rock Climber Website", path=root / "Rock Climber Website",
        sessions=1, last_used=1500.0, has_history=True)]


def test_subfolder_session(env):
    root, projects = env
    (root / "demo_skill" / "services" / "api").mkdir(parents=True)
    transcript(projects, "-x", [{"cwd": str(root / "demo_skill/services/api")}], 1000)
    c = by_name(discovery.list_candidates())["demo_skill"]
    assert c.has_history and c.sessions == 1 and c.path == root / "demo_skill"


def test_two_directories_one_folder(env):
    root, projects = env
    (root / "proj" / "sub").mkdir(parents=True)
    transcript(projects, "-a", [{"cwd": str(root / "proj")}], 1000, "1.jsonl")
    transcript(projects, "-a", [{"cwd": str(root / "proj")}], 1100, "2.jsonl")
    transcript(projects, "-b", [{"cwd": str(root / "proj/sub")}], 3000)
    cands = discovery.list_candidates()
    assert len(cands) == 1
    assert cands[0].sessions == 3
    assert cands[0].last_used == 3000.0


def test_root_session(env):
    root, projects = env
    transcript(projects, "-root", [{"cwd": str(root)}], 1000)
    assert discovery.list_candidates() == []


def test_deleted_folder(env):
    root, projects = env
    transcript(projects, "-gone", [{"cwd": str(root / "gone")}], 1000)
    assert discovery.list_candidates() == []


def test_outside_root(env, tmp_path):
    root, projects = env
    (tmp_path / "elsewhere").mkdir()
    transcript(projects, "-out", [{"cwd": str(tmp_path / "elsewhere")}], 1000)
    assert discovery.list_candidates() == []


def test_no_cwd_found(env):
    root, projects = env
    (root / "Foo").mkdir()
    transcript(projects, "-Foo", [{"type": "x"}, {"cwd": 5}, "not json"], 1000)
    (projects / "-empty").mkdir()
    assert discovery.list_candidates() == [discovery.Candidate(
        name="Foo", path=root / "Foo", sessions=0, last_used=None, has_history=False)]


def test_cwd_only_read_from_first_40_lines(env):
    root, projects = env
    (root / "Foo").mkdir()
    transcript(projects, "-Foo", [{"type": "x"}] * 40 + [{"cwd": str(root / "Foo")}], 1000)
    assert by_name(discovery.list_candidates())["Foo"].has_history is False


def test_cwd_only_read_from_three_newest_files(env):
    root, projects = env
    (root / "Foo").mkdir()
    transcript(projects, "-Foo", [{"cwd": str(root / "Foo")}], 1000, "oldest.jsonl")
    for i in range(3):
        transcript(projects, "-Foo", [{"type": "x"}], 2000 + i, f"n{i}.jsonl")
    assert by_name(discovery.list_candidates())["Foo"].has_history is False


def test_sessions_counts_every_jsonl_file(env):
    root, projects = env
    (root / "Foo").mkdir()
    for i in range(5):
        transcript(projects, "-Foo", [{"cwd": str(root / "Foo")}], 1000 + i, f"{i}.jsonl")
    (projects / "-Foo" / "notes.txt").write_text("x")
    c = by_name(discovery.list_candidates())["Foo"]
    assert (c.sessions, c.last_used) == (5, 1004.0)


def test_hidden_folders(env):
    root, _ = env
    for name in (".git", ".venv", "visible"):
        (root / name).mkdir()
    assert [c.name for c in discovery.list_candidates()] == ["visible"]


def test_files_under_root(env):
    root, _ = env
    (root / "notes.txt").write_text("x")
    (root / "proj").mkdir()
    assert [c.name for c in discovery.list_candidates()] == ["proj"]


def test_no_projects_directory(env, monkeypatch, tmp_path):
    root, _ = env
    monkeypatch.setenv("CMUX_WORK_CLAUDE_PROJECTS", str(tmp_path / "missing"))
    (root / "b").mkdir()
    (root / "a").mkdir()
    assert discovery.list_candidates() == [
        discovery.Candidate("a", root / "a", 0, None, False),
        discovery.Candidate("b", root / "b", 0, None, False),
    ]


# --- last_transcript_activity ------------------------------------------------

def test_transcript_activity(env):
    root, projects = env
    transcript(projects, "-a", [{"cwd": str(root / "sparkUp")}], 1000)
    transcript(projects, "-b", [{"cwd": str(root / "sparkUp/web")}], 2500)
    transcript(projects, "-c", [{"cwd": str(root / "other")}], 9000)
    transcript(projects, "-d", [{"cwd": str(root / "sparkUpX")}], 9500)
    assert discovery.last_transcript_activity(root / "sparkUp" / "api") == 2500.0


def test_transcript_activity_none(env):
    root, projects = env
    transcript(projects, "-c", [{"cwd": str(root / "other")}], 9000)
    assert discovery.last_transcript_activity(root / "sparkUp") is None


# --- find_handoff ------------------------------------------------------------

def test_handoff_at_root(tmp_path):
    (tmp_path / "HANDOFF.md").write_text("x")
    assert discovery.find_handoff(tmp_path) == tmp_path / "HANDOFF.md"


@pytest.mark.parametrize("sub", ["docs", "Docs"])
def test_handoff_in_docs(tmp_path, sub):
    (tmp_path / sub).mkdir()
    (tmp_path / sub / "HANDOFF.md").write_text("x")
    assert discovery.find_handoff(tmp_path) == tmp_path / sub / "HANDOFF.md"


def test_handoff_both(tmp_path):
    (tmp_path / "HANDOFF.md").write_text("x")
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "HANDOFF.md").write_text("x")
    assert discovery.find_handoff(tmp_path) == tmp_path / "HANDOFF.md"


def test_no_handoff(tmp_path):
    (tmp_path / "docs").mkdir()
    assert discovery.find_handoff(tmp_path) is None
    assert discovery.find_handoff(tmp_path / "missing") is None


# --- git_info / run_git ------------------------------------------------------

def fake_git(monkeypatch, replies):
    def run_git(path, args, **options):
        calls.append((path, list(args)))
        calls.options = getattr(calls, "options", []) + [options]
        return replies.get(tuple(args))

    calls = _Calls()
    monkeypatch.setattr(discovery, "run_git", run_git)
    return calls


class _Calls(list):
    """The (path, args) of each run_git call; `.options` holds its keyword options."""


def test_git_info(monkeypatch, tmp_path):
    porcelain = "".join(f" M f{i}\n" for i in range(6))
    calls = fake_git(monkeypatch, {("branch", "--show-current"): "main\n",
                                   ("status", "--porcelain"): porcelain})
    assert discovery.git_info(tmp_path) == ("main", 6)
    assert calls == [(tmp_path, ["branch", "--show-current"]),
                     (tmp_path, ["status", "--porcelain"])]


def test_git_clean(monkeypatch, tmp_path):
    fake_git(monkeypatch, {("branch", "--show-current"): "main\n",
                           ("status", "--porcelain"): ""})
    assert discovery.git_info(tmp_path) == ("main", 0)


def test_not_a_repo(monkeypatch, tmp_path):
    fake_git(monkeypatch, {})
    assert discovery.git_info(tmp_path) == (None, 0)


class FakeRun:
    """Stand-in for subprocess.run so no real git process is started."""

    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.calls = result, exc, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.exc:
            raise self.exc
        return self.result


def test_run_git_argv_and_output(monkeypatch, tmp_path):
    fake = FakeRun(subprocess.CompletedProcess([], 0, stdout="main\n", stderr=""))
    monkeypatch.setattr(discovery.subprocess, "run", fake)
    assert discovery.run_git(tmp_path, ["branch", "--show-current"]) == "main\n"
    argv, kw = fake.calls[0]
    assert argv == ["git", "-C", str(tmp_path), "branch", "--show-current"]
    assert kw["timeout"] == 5
    assert kw.get("shell", False) is False


def test_git_status_takes_no_optional_locks(monkeypatch, tmp_path):
    # `git status` would otherwise take .git/index.lock and could collide with
    # Claude's own commit; `branch --show-current` takes no lock and is unchanged.
    fake = FakeRun(subprocess.CompletedProcess([], 0, stdout="main\n", stderr=""))
    monkeypatch.setattr(discovery.subprocess, "run", fake)
    discovery.git_info(tmp_path)
    assert [argv for argv, _ in fake.calls] == [
        ["git", "-C", str(tmp_path), "branch", "--show-current"],
        ["git", "--no-optional-locks", "-C", str(tmp_path), "status", "--porcelain"],
    ]


def test_run_git_replaces_undecodable_output(monkeypatch, tmp_path):
    # A branch name that is not UTF-8 must not raise UnicodeDecodeError (it
    # would end the Home board's watch loop with a traceback).
    fake = FakeRun(subprocess.CompletedProcess([], 0, stdout="x\n", stderr=""))
    monkeypatch.setattr(discovery.subprocess, "run", fake)
    discovery.run_git(tmp_path, ["branch", "--show-current"])
    _, kw = fake.calls[0]
    assert kw.get("text") is True and kw.get("errors") == "replace"


@pytest.mark.parametrize("fake", [
    FakeRun(subprocess.CompletedProcess([], 128, stdout="", stderr="fatal")),
    FakeRun(exc=FileNotFoundError("git")),
    FakeRun(exc=subprocess.TimeoutExpired(["git"], 5)),
])
def test_run_git_failures_return_none(monkeypatch, tmp_path, fake):
    monkeypatch.setattr(discovery.subprocess, "run", fake)
    assert discovery.run_git(tmp_path, ["status", "--porcelain"]) is None
