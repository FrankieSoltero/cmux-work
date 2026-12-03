import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from cmuxwork.setup import commands
from cmuxwork.setup.commands import BIN_NAMES, WRAPPER_MARKER
from cmuxwork.setup.common import Line, Result

INSTALLED = "installed cmux-work and work-status into ~/.local/bin"
REMOVED = "removed cmux-work and work-status from ~/.local/bin"


class FakeRun:
    """Stands in for `run_command`: records every argument list and returns `result`."""

    def __init__(self, result=Result(0, "", "")):
        self.result = result
        self.calls = []

    def __call__(self, argv, *, timeout=30.0, drop_env=()):
        self.calls.append(list(argv))
        return self.result


@pytest.fixture
def home():
    return Path.home()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "bin").mkdir(parents=True)
    for name in BIN_NAMES:
        (root / "bin" / name).write_text("#!/usr/bin/env python3\n")
    return root


@pytest.fixture
def python(tmp_path):
    return tmp_path / "py" / "bin" / "python3.14"


def _bindir(home: Path) -> Path:
    return home / ".local" / "bin"


def _wrapper_text(python: Path, script: Path) -> str:
    return f'#!/bin/sh\n{WRAPPER_MARKER}\nexec {shlex.quote(str(python))} {shlex.quote(str(script))} "$@"\n'


def _snapshot(folder: Path) -> dict[str, tuple]:
    """Every entry under `folder` with what it holds, to show nothing changed."""
    if not folder.exists():
        return {}
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            found[str(path)] = ("link", os.readlink(path))
        elif path.is_file():
            found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        else:
            found[str(path)] = ("dir",)
    return found


def test_constants():
    assert BIN_NAMES == ("cmux-work", "work-status")
    assert WRAPPER_MARKER == "# cmux-work launcher (made by setup)"


# --- symlink form: install.sh does the work --------------------------------------------


def test_symlink_form_runs_install_sh_once(repo, home):
    run = FakeRun()
    lines = commands.install_commands(repo, home, None, run, dry_run=False)
    assert run.calls == [[str(repo / "install.sh")]]
    assert lines == [Line("done", INSTALLED)]


def _write_our_wrappers(repo: Path, home: Path, python: Path) -> None:
    bindir = _bindir(home)
    bindir.mkdir(parents=True)
    for name in BIN_NAMES:
        (bindir / name).write_text(_wrapper_text(python, repo / "bin" / name))


def test_symlink_form_removes_our_wrappers_before_install_sh(repo, home, python):
    # An earlier run with an old python3 on PATH wrote wrappers; install.sh
    # refuses a regular file in its way, so setup takes its own out first.
    _write_our_wrappers(repo, home, python)
    seen = []

    def run(argv, *, timeout=30.0, drop_env=()):
        seen.append([os.path.lexists(_bindir(home) / name) for name in BIN_NAMES])
        return Result(0, "", "")

    lines = commands.install_commands(repo, home, None, run, dry_run=False)
    assert seen == [[False, False]]
    assert lines == [Line("done", INSTALLED)]


def test_symlink_form_leaves_a_foreign_file_for_install_sh_to_refuse(repo, home, python):
    bindir = _bindir(home)
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").write_text("my own script\n")
    (bindir / "work-status").write_text(_wrapper_text(python, repo / "bin" / "work-status"))
    seen = []

    def run(argv, *, timeout=30.0, drop_env=()):
        seen.append(((bindir / "cmux-work").read_text(), os.path.lexists(bindir / "work-status")))
        return Result(1, "", "install.sh: cmux-work exists and is not a symlink\n")

    lines = commands.install_commands(repo, home, None, run, dry_run=False)
    assert seen == [("my own script\n", False)]
    assert (bindir / "cmux-work").read_text() == "my own script\n"
    assert [line.status for line in lines] == ["failed"]


def test_symlink_form_wrapper_that_cannot_be_removed_fails(repo, home, python):
    _write_our_wrappers(repo, home, python)
    bindir = _bindir(home)
    bindir.chmod(0o555)
    run = FakeRun()
    try:
        lines = commands.install_commands(repo, home, None, run, dry_run=False)
    finally:
        bindir.chmod(0o755)
    assert run.calls == []
    assert len(lines) == 1 and lines[0].status == "failed"
    assert lines[0].text.startswith("could not remove the old ~/.local/bin/cmux-work: ")


def test_symlink_form_dry_run_removes_no_wrapper(repo, home, python):
    _write_our_wrappers(repo, home, python)
    before = _snapshot(_bindir(home))
    run = FakeRun()
    lines = commands.install_commands(repo, home, None, run, dry_run=True)
    assert [line.status for line in lines] == ["would"]
    assert run.calls == []
    assert _snapshot(_bindir(home)) == before


def test_symlink_form_failure_reports_the_cleaned_stderr(repo, home):
    err = "install.sh: \x1b[31m/x/.local/bin/cmux-work exists\nand is not a symlink\n"
    run = FakeRun(Result(1, "", err))
    lines = commands.install_commands(repo, home, None, run, dry_run=False)
    assert run.calls == [[str(repo / "install.sh")]]
    assert len(lines) == 1 and lines[0].status == "failed"
    assert "install.sh: ?[31m/x/.local/bin/cmux-work exists?and is not a symlink" in lines[0].text
    assert "\x1b" not in lines[0].text and "\n" not in lines[0].text


# --- wrapper form ------------------------------------------------------------------------


@pytest.mark.parametrize("folder_exists", [False, True])
def test_wrapper_form_writes_both_wrappers(repo, home, python, folder_exists):
    if folder_exists:
        _bindir(home).mkdir(parents=True)
    run = FakeRun()
    lines = commands.install_commands(repo, home, python, run, dry_run=False)
    assert run.calls == []
    assert lines == [Line("done", f"{INSTALLED} (run with {python})")]
    for name in BIN_NAMES:
        target = _bindir(home) / name
        assert not target.is_symlink()
        assert target.read_text() == _wrapper_text(python, repo / "bin" / name)
        assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_wrapper_form_shows_a_python_under_home_with_a_tilde(repo, home):
    python = home / ".pyenv" / "bin" / "python3.14"
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert lines == [Line("done", f"{INSTALLED} (run with ~/.pyenv/bin/python3.14)")]


def test_wrapper_form_cleans_the_shown_python(repo, home, tmp_path):
    python = tmp_path / "evil\x1b[2Jdir" / "python3.14"
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert lines[0].status == "done"
    assert "\x1b" not in lines[0].text
    assert "evil?[2Jdir" in lines[0].text


def test_wrapper_form_replaces_our_symlink_and_our_wrapper(repo, home, python):
    bindir = _bindir(home)
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").symlink_to(repo / "bin" / "cmux-work")
    (bindir / "work-status").write_text(f"#!/bin/sh\n{WRAPPER_MARKER}\nexec /old/python /old/work-status \"$@\"\n")
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert lines[0].status == "done"
    for name in BIN_NAMES:
        target = bindir / name
        assert not target.is_symlink()
        assert target.read_text() == _wrapper_text(python, repo / "bin" / name)
        assert stat.S_IMODE(target.stat().st_mode) == 0o755


@pytest.mark.parametrize("make_foreign", [
    lambda p: p.write_text("my own script\n"),
    lambda p: p.write_text(f"{WRAPPER_MARKER}\n#!/bin/sh\n"),  # the marker, but not on line 2
    lambda p: p.symlink_to("/nonexistent/other/cmux-work"),
    lambda p: p.mkdir(),
], ids=["file", "marker-on-line-1", "other-symlink", "folder"])
def test_wrapper_form_refuses_a_foreign_target(repo, home, python, make_foreign):
    bindir = _bindir(home)
    bindir.mkdir(parents=True)
    make_foreign(bindir / "work-status")
    before = _snapshot(bindir)
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert lines == [Line("failed", "~/.local/bin/work-status exists and is not cmux-work's; not touching it")]
    # Nothing is written for either name, not even the free one.
    assert _snapshot(bindir) == before
    assert not os.path.lexists(bindir / "cmux-work")


def test_wrapper_quoting_survives_spaces_and_quotes(tmp_path, home):
    # A stand-in Python that prints the program it was started as and every
    # argument, one per line, so the test sees exactly what the wrapper passed.
    python = tmp_path / "my py's" / "python3.14"
    python.parent.mkdir()
    python.write_text('#!/bin/sh\nprintf \'%s\\n\' "$0" "$@"\n')
    python.chmod(0o755)
    repo = tmp_path / "the repo's copy"
    (repo / "bin").mkdir(parents=True)
    for name in BIN_NAMES:
        (repo / "bin" / name).write_text("# stand-in script\n")
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert lines[0].status == "done"
    for name in BIN_NAMES:
        result = subprocess.run(
            ["sh", str(_bindir(home) / name), "two words", "it's", "$HOME"],
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [str(python), str(repo / "bin" / name), "two words", "it's", "$HOME"]


# --- dry run -----------------------------------------------------------------------------


@pytest.mark.parametrize("with_python", [False, True], ids=["symlink-form", "wrapper-form"])
def test_install_dry_run_changes_nothing(repo, home, python, with_python):
    before = _snapshot(home)
    run = FakeRun()
    lines = commands.install_commands(repo, home, python if with_python else None, run, dry_run=True)
    assert len(lines) == 1 and lines[0].status == "would"
    assert "cmux-work and work-status" in lines[0].text
    assert run.calls == []
    assert _snapshot(home) == before
    assert not _bindir(home).exists()


def test_install_dry_run_leaves_existing_wrappers_alone(repo, home, python):
    bindir = _bindir(home)
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").symlink_to(repo / "bin" / "cmux-work")
    before = _snapshot(bindir)
    lines = commands.install_commands(repo, home, python, FakeRun(), dry_run=True)
    assert [line.status for line in lines] == ["would"]
    assert _snapshot(bindir) == before


# --- uninstall ---------------------------------------------------------------------------


def test_uninstall_runs_install_sh_uninstall(repo, home):
    run = FakeRun()
    lines = commands.uninstall_commands(repo, home, run, dry_run=False)
    assert run.calls == [[str(repo / "install.sh"), "--uninstall"]]
    assert lines == [Line("done", REMOVED)]


def test_uninstall_failure_is_failed(repo, home):
    run = FakeRun(Result(2, "", "usage: install.sh [--uninstall]\n"))
    lines = commands.uninstall_commands(repo, home, run, dry_run=False)
    assert len(lines) == 1 and lines[0].status == "failed"
    assert "usage: install.sh [--uninstall]" in lines[0].text


def test_uninstall_dry_run_runs_nothing(repo, home):
    run = FakeRun()
    lines = commands.uninstall_commands(repo, home, run, dry_run=True)
    assert len(lines) == 1 and lines[0].status == "would"
    assert "cmux-work and work-status" in lines[0].text
    assert run.calls == []


# --- the wrapper and install.sh agree --------------------------------------------------


def test_install_sh_uninstall_removes_the_wrappers_setup_writes(home, python):
    repo = Path(__file__).resolve().parent.parent
    commands.install_commands(repo, home, python, FakeRun(), dry_run=False)
    assert all((_bindir(home) / name).is_file() for name in BIN_NAMES)
    result = subprocess.run(
        [str(repo / "install.sh"), "--uninstall"],
        env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not any(os.path.lexists(_bindir(home) / name) for name in BIN_NAMES)
