"""Tests for cmuxwork.workers.

Folders live under pytest's tmp_path; `discovery.run_git` is replaced by a
fake, so no real git process is started.
"""
from pathlib import Path

import pytest

from cmuxwork import discovery, workers

PROJECT = "sparkUp"
SLUG = "sparkup"


def fake_git(monkeypatch, replies):
    """Replace run_git; `replies` maps (path, args) or args to stdout (None = failure)."""
    calls = []

    def run_git(path, args, **options):
        calls.append((Path(path), list(args)))
        key = (Path(path), tuple(args))
        if key in replies:
            return replies[key]
        return replies.get(tuple(args))

    monkeypatch.setattr(discovery, "run_git", run_git)
    return calls


def entry(path, branch=None, detached=False, extra=()):
    lines = [f"worktree {path}", "HEAD 34ebbcd0000000000000000000000000000000"]
    lines.append("detached" if detached else f"branch refs/heads/{branch}")
    lines.extend(extra)
    return "\n".join(lines) + "\n"


def porcelain(*entries):
    return "\n".join(entries)


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "sparkUp"
    path.mkdir()
    return path


def wt(project_path, worker, slug=SLUG):
    return project_path / ".claude" / "worktrees" / f"{slug}-{worker}"


# --- constants and names --------------------------------------------------------

def test_ms_constants():
    assert workers.MAX_WORKERS == 3
    assert workers.WORKER_NAMES == ("w1", "w2", "w3")
    assert workers.MAIN == "main"
    assert workers.OTHER == "other"
    assert workers.WORKTREES_DIR == ".claude/worktrees"


@pytest.mark.parametrize("name, expected", [
    ("My_App", "my-app"),
    ("sparkUp", "sparkup"),
    ("Postcards Website", "postcards-website"),
    ("a..b", "a-b"),
    ("--Já  zz--", "j-zz"),
])
def test_ms_slug(name, expected):
    assert workers.slug(name) == expected


@pytest.mark.parametrize("name", ["___", "", "..."])
def test_ms_slug_nothing_left_is_value_error(name):
    with pytest.raises(ValueError):
        workers.slug(name)


def test_ms_worktree_name():
    assert workers.worktree_name("sparkUp", "w2") == "sparkup-w2"
    assert workers.worktree_name("My_App", "w1") == "my-app-w1"


@pytest.mark.parametrize("worker", ["w9", "main", "", "W1", "w0"])
def test_ms_worktree_name_bad_worker(worker):
    with pytest.raises(ValueError):
        workers.worktree_name("sparkUp", worker)


def test_ms_branch_name():
    assert workers.branch_name("sparkup-w1") == "worktree-sparkup-w1"


def test_ms_worktree_path(project):
    assert workers.worktree_path(PROJECT, project, "w3") == (
        project / ".claude" / "worktrees" / "sparkup-w3")


@pytest.mark.parametrize("worker", ["w9", "main"])
def test_ms_worktree_path_bad_worker(project, worker):
    with pytest.raises(ValueError):
        workers.worktree_path(PROJECT, project, worker)


# --- role_of ----------------------------------------------------------------------

def test_ms_role_main(project):
    assert workers.role_of(PROJECT, project, project) == workers.MAIN


def test_ms_role_main_through_unresolved_path(project):
    assert workers.role_of(PROJECT, project, project / "src" / "..") == workers.MAIN


def test_ms_role_main_through_symlink(project, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(project)
    assert workers.role_of(PROJECT, link, project) == workers.MAIN
    assert workers.role_of(PROJECT, project, link) == workers.MAIN


def test_ms_role_worker(project):
    folder = wt(project, "w2")
    folder.mkdir(parents=True)
    assert workers.role_of(PROJECT, project, folder) == "w2"


def test_ms_role_worker_deeper(project):
    deep = wt(project, "w2") / "src" / "pkg"
    deep.mkdir(parents=True)
    assert workers.role_of(PROJECT, project, deep) == "w2"


def test_ms_role_worker_each_name(project):
    for worker in workers.WORKER_NAMES:
        assert workers.role_of(PROJECT, project, wt(project, worker)) == worker


def test_ms_role_other_subfolder(project):
    (project / "src").mkdir()
    assert workers.role_of(PROJECT, project, project / "src") == workers.OTHER


def test_ms_role_other_outside_project(project, tmp_path):
    assert workers.role_of(PROJECT, project, tmp_path) == workers.OTHER
    assert workers.role_of(PROJECT, project, tmp_path / "elsewhere") == workers.OTHER


def test_ms_role_other_none(project):
    assert workers.role_of(PROJECT, project, None) == workers.OTHER


def test_ms_role_other_unresolvable(project):
    assert workers.role_of(PROJECT, project, Path("/a\0b")) == workers.OTHER
    assert workers.role_of(PROJECT, Path("/a\0b"), project) == workers.OTHER


def test_ms_role_other_project_name_unsluggable(project):
    assert workers.role_of("___", project, project / "x") == workers.OTHER


def test_ms_role_another_projects_name(project):
    folder = project / ".claude" / "worktrees" / "otherproject-w1"
    folder.mkdir(parents=True)
    assert workers.role_of(PROJECT, project, folder) == workers.OTHER


def test_ms_role_worker_folder_elsewhere_in_project(project):
    folder = project / "sub" / "sparkup-w2"
    folder.mkdir(parents=True)
    assert workers.role_of(PROJECT, project, folder) == workers.OTHER
    beside = project / "sparkup-w2"
    beside.mkdir()
    assert workers.role_of(PROJECT, project, beside) == workers.OTHER


def test_ms_role_worktrees_dir_itself_and_bad_worker(project):
    base = project / ".claude" / "worktrees"
    (base / "sparkup-w9").mkdir(parents=True)
    assert workers.role_of(PROJECT, project, base) == workers.OTHER
    assert workers.role_of(PROJECT, project, base / "sparkup-w9") == workers.OTHER


# --- kept_worktrees -----------------------------------------------------------------

def test_ms_kept_worktrees(monkeypatch, project):
    w1, w3 = wt(project, "w1"), wt(project, "w3")
    w1.mkdir(parents=True)
    w3.mkdir(parents=True)
    listing = porcelain(
        entry(project, "main"),
        entry(w3, detached=True),
        entry(project / ".claude" / "worktrees" / "feature-x", "feature-x"),
        entry(w1, "worktree-sparkup-w1"),
    )
    fake_git(monkeypatch, {
        (project, ("worktree", "list", "--porcelain")): listing,
        ("branch", "--show-current"): "whatever\n",
        (w1, ("status", "--porcelain")): "?? a\n M b\n",
        (w3, ("status", "--porcelain")): "",
    })
    assert workers.kept_worktrees(PROJECT, project) == [
        workers.Kept(worker="w1", path=w1, branch="worktree-sparkup-w1", dirty=2),
        workers.Kept(worker="w3", path=w3, branch=None, dirty=0),
    ]


def test_ms_kept_is_frozen(project):
    kept = workers.Kept(worker="w1", path=project, branch=None, dirty=0)
    with pytest.raises(AttributeError):
        kept.dirty = 1


def test_ms_kept_worktrees_not_a_repo(monkeypatch, project):
    fake_git(monkeypatch, {})
    assert workers.kept_worktrees(PROJECT, project) == []


def test_ms_kept_worktrees_read_only(monkeypatch, project):
    w2 = wt(project, "w2")
    w2.mkdir(parents=True)
    calls = fake_git(monkeypatch, {
        ("worktree", "list", "--porcelain"): porcelain(entry(project, "main"),
                                                     entry(w2, "worktree-sparkup-w2")),
        ("branch", "--show-current"): "worktree-sparkup-w2\n",
        ("status", "--porcelain"): "",
    })
    workers.kept_worktrees(PROJECT, project)
    assert calls[0] == (project, ["worktree", "list", "--porcelain"])
    assert [args for path, args in calls if path == project] == [["worktree", "list", "--porcelain"]]
    assert calls[1:] == [(w2, ["branch", "--show-current"]), (w2, ["status", "--porcelain"])]


def test_ms_kept_worktrees_exact_path_only(monkeypatch, project):
    listing = porcelain(
        entry(project, "main"),
        entry(project / "sub" / "sparkup-w1", "a"),
        entry(wt(project, "w2") / "deeper", "b"),
        entry(project / ".claude" / "worktrees" / "otherproject-w1", "c"),
        entry(wt(project, "w9", ), "d"),
        entry(wt(project.parent / "elsewhere", "w3"), "e"),
    )
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): listing,
                           ("branch", "--show-current"): "x\n",
                           ("status", "--porcelain"): ""})
    assert workers.kept_worktrees(PROJECT, project) == []


def test_ms_kept_worktrees_resolved_paths(monkeypatch, project, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(project)
    w1 = wt(project, "w1")
    w1.mkdir(parents=True)
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): porcelain(
                               entry(project, "main"), entry(w1, "worktree-sparkup-w1")),
                           ("branch", "--show-current"): "worktree-sparkup-w1\n",
                           ("status", "--porcelain"): ""})
    kept = workers.kept_worktrees(PROJECT, link)
    assert [(k.worker, k.branch) for k in kept] == [("w1", "worktree-sparkup-w1")]


def test_ms_kept_worktrees_extra_lines_and_no_trailing_newline(monkeypatch, project):
    w2 = wt(project, "w2")
    w2.mkdir(parents=True)
    listing = porcelain(entry(project, "main"),
                        entry(w2, "worktree-sparkup-w2", extra=("locked claude session x",))).rstrip("\n")
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): listing,
                           ("branch", "--show-current"): "worktree-sparkup-w2\n",
                           ("status", "--porcelain"): " M f\n"})
    assert workers.kept_worktrees(PROJECT, project) == [
        workers.Kept(worker="w2", path=w2, branch="worktree-sparkup-w2", dirty=1)]


def test_ms_kept_worktrees_unsluggable_project(monkeypatch, project):
    calls = fake_git(monkeypatch, {("worktree", "list", "--porcelain"): entry(project, "main")})
    assert workers.kept_worktrees("___", project) == []
    assert all(args == ["worktree", "list", "--porcelain"] for _, args in calls)


def test_ms_kept_worktrees_prunable_left_out(monkeypatch, project):
    w1, w3 = wt(project, "w1"), wt(project, "w3")
    w1.mkdir(parents=True)
    w3.mkdir(parents=True)
    listing = porcelain(
        entry(project, "main"),
        entry(w1, "worktree-sparkup-w1",
              extra=("prunable gitdir file points to non-existent location",)),
        entry(w3, "worktree-sparkup-w3"),
    )
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): listing,
                           ("branch", "--show-current"): "x\n",
                           ("status", "--porcelain"): ""})
    assert [k.worker for k in workers.kept_worktrees(PROJECT, project)] == ["w3"]


def test_ms_kept_worktrees_missing_folder_left_out(monkeypatch, project):
    w1, w2 = wt(project, "w1"), wt(project, "w2")
    w1.mkdir(parents=True)
    listing = porcelain(entry(project, "main"),
                        entry(w1, "worktree-sparkup-w1"),
                        entry(w2, "worktree-sparkup-w2"))
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): listing,
                           ("branch", "--show-current"): "x\n",
                           ("status", "--porcelain"): ""})
    assert workers.kept_worktrees(PROJECT, project) == [
        workers.Kept(worker="w1", path=w1, branch="worktree-sparkup-w1", dirty=0)]


def test_ms_kept_worktrees_non_string_project_name(monkeypatch, project):
    fake_git(monkeypatch, {("worktree", "list", "--porcelain"): entry(project, "main")})
    assert workers.kept_worktrees(None, project) == []


def test_ms_role_other_non_string_project_name(project):
    assert workers.role_of(None, project, project / ".claude" / "worktrees" / "x") == workers.OTHER


# --- next_free ------------------------------------------------------------------------

@pytest.mark.parametrize("running, expected", [
    ({"main"}, "w1"),
    ({"main", "w1", "w3"}, "w2"),
    ({"main", "w1", "w2", "w3"}, None),
    (set(), "w1"),
    ({"main", "other", "w1"}, "w2"),
])
def test_ms_next_free(running, expected):
    assert workers.next_free(running) == expected
