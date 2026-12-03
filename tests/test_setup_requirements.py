"""Tests for the requirement checks (spec D3).

Every test passes a fake `run` and a fake `which`, so no real `git`, `brew`,
`cmux`, `claude` or `xcode-select` is started.
"""
import sys
from pathlib import Path

import pytest

from cmuxwork.setup import requirements
from cmuxwork.setup.common import Line, Result
from cmuxwork.setup.requirements import Requirement

BREW = "/opt/homebrew/bin/brew"
BREW_GIT = "/opt/homebrew/bin/git"
CLAUDE = "/x/.local/bin/claude"
PYTHON3 = "/opt/homebrew/bin/python3"
GIT_HINT = "brew install git, or xcode-select --install"


class FakeRun:
    """A `run_command` stand-in: answers by argv and records every call."""

    def __init__(self, answers=None):
        self.answers = {tuple(argv): result for argv, result in (answers or {}).items()}
        self.calls = []

    def __call__(self, argv, *, timeout=30.0, drop_env=()):
        self.calls.append((list(argv), timeout))
        return self.answers.get(tuple(argv), Result(127, "", f"cannot run {argv[0]}"))

    def argvs(self):
        return [argv for argv, _ in self.calls]


def fake_which(paths):
    """A `shutil.which` stand-in that knows only the programs in `paths`."""
    def which(name, mode=None, path=None):
        return paths.get(name)
    return which


def _cmux(tmp_path, executable=True):
    cmux = tmp_path / "cmux-app" / "cmux"
    cmux.parent.mkdir()
    cmux.write_text("#!/bin/sh\n")
    cmux.chmod(0o755 if executable else 0o644)
    return cmux


def _check(run, which, cmux, platform="darwin"):
    return {r.name: r for r in requirements.check_all(run, platform=platform, which=which, cmux=cmux)}


# --- constants and as_line ------------------------------------------------------


def test_tested_versions_and_required_python():
    assert requirements.TESTED_CMUX == "0.65.2"
    assert requirements.TESTED_CLAUDE == "2.1.335"
    assert requirements.REQUIRED_PYTHON == (3, 14)


def test_as_line_ok():
    assert requirements.as_line(Requirement("git", "ok", "2.50.1", "")) == Line("ok", "git 2.50.1")


def test_as_line_warning_says_version_differs():
    requirement = Requirement("cmux", "warning", "0.70.0", "built against 0.64.4")
    assert requirements.as_line(requirement) == Line(
        "warning", "cmux 0.70.0 (version differs: built against 0.64.4)")


def test_as_line_missing():
    requirement = Requirement("cmux", "missing", "", "install cmux: https://cmux.com")
    assert requirements.as_line(requirement) == Line(
        "missing", "cmux is missing: install cmux: https://cmux.com")


# --- check_all: order, macOS, Python ---------------------------------------------


def test_check_all_order(tmp_path):
    result = requirements.check_all(FakeRun(), platform="darwin", which=fake_which({}),
                                    cmux=tmp_path / "absent")
    assert [r.name for r in result] == ["macOS", "Python", "git", "cmux", "Claude Code"]


@pytest.mark.parametrize("platform, status, hint", [
    ("darwin", "ok", ""),
    ("linux", "missing", "cmux-work needs macOS"),
])
def test_macos(tmp_path, platform, status, hint):
    macos = _check(FakeRun(), fake_which({}), tmp_path / "absent", platform=platform)["macOS"]
    assert (macos.status, macos.hint) == (status, hint)


def test_python_is_ok_with_the_running_version(tmp_path):
    python = _check(FakeRun(), fake_which({}), tmp_path / "absent")["Python"]
    assert python.status == "ok"
    assert python.detail == "{}.{}.{}".format(*sys.version_info[:3])


# --- git -------------------------------------------------------------------------


def test_git_present():
    run = FakeRun({(BREW_GIT, "--version"): Result(0, "git version 2.50.1\n", "")})
    git = _check(run, fake_which({"git": BREW_GIT}), Path("/absent"))["git"]
    assert (git.status, git.detail) == ("ok", "2.50.1")
    assert ["xcode-select", "-p"] not in run.argvs()


def test_git_apple_stub_without_tools_is_missing_and_git_is_not_run():
    run = FakeRun({("xcode-select", "-p"): Result(2, "", "no developer tools")})
    git = _check(run, fake_which({"git": "/usr/bin/git"}), Path("/absent"))["git"]
    assert (git.status, git.hint) == ("missing", GIT_HINT)
    assert all(argv[0] != "/usr/bin/git" for argv in run.argvs())


def test_git_apple_with_tools_is_checked_with_version():
    run = FakeRun({
        ("xcode-select", "-p"): Result(0, "/Library/Developer/CommandLineTools\n", ""),
        ("/usr/bin/git", "--version"): Result(0, "git version 2.39.5 (Apple Git-154)\n", ""),
    })
    git = _check(run, fake_which({"git": "/usr/bin/git"}), Path("/absent"))["git"]
    assert (git.status, git.detail) == ("ok", "2.39.5")
    assert run.argvs().index(["xcode-select", "-p"]) < run.argvs().index(["/usr/bin/git", "--version"])


def test_git_absent():
    run = FakeRun()
    git = _check(run, fake_which({}), Path("/absent"))["git"]
    assert (git.status, git.hint) == ("missing", GIT_HINT)


def test_git_version_fails():
    run = FakeRun({(BREW_GIT, "--version"): Result(1, "", "broken")})
    git = _check(run, fake_which({"git": BREW_GIT}), Path("/absent"))["git"]
    assert (git.status, git.hint) == ("missing", GIT_HINT)


# --- cmux ------------------------------------------------------------------------


def test_cmux_tested_version(tmp_path):
    cmux = _cmux(tmp_path)
    run = FakeRun({(str(cmux), "--version"): Result(0, f"cmux {requirements.TESTED_CMUX} (84) [e78478b71]\n", "")})
    found = _check(run, fake_which({}), cmux)["cmux"]
    assert (found.status, found.detail) == ("ok", requirements.TESTED_CMUX)


def test_cmux_other_version_is_a_warning(tmp_path):
    cmux = _cmux(tmp_path)
    run = FakeRun({(str(cmux), "--version"): Result(0, "cmux 0.70.0 (90) [abc]\n", "")})
    found = _check(run, fake_which({}), cmux)["cmux"]
    assert found == Requirement("cmux", "warning", "0.70.0", f"built against {requirements.TESTED_CMUX}")


@pytest.mark.parametrize("answer", [
    Result(1, "", "socket error"),
    Result(0, "something else\n", ""),
    Result(0, "", ""),
])
def test_cmux_version_unreadable_is_ok(tmp_path, answer):
    cmux = _cmux(tmp_path)
    found = _check(FakeRun({(str(cmux), "--version"): answer}), fake_which({}), cmux)["cmux"]
    assert (found.status, found.detail) == ("ok", "version unknown")


@pytest.mark.parametrize("make", [
    lambda tmp_path: tmp_path / "absent",
    lambda tmp_path: _cmux(tmp_path, executable=False),
    lambda tmp_path: tmp_path,  # a folder, not a file
])
def test_cmux_absent(tmp_path, make):
    run = FakeRun()
    cmux = make(tmp_path)
    found = _check(run, fake_which({}), cmux)["cmux"]
    assert (found.status, found.hint) == ("missing", "install cmux: https://cmux.com")
    assert all(argv[0] != str(cmux) for argv in run.argvs())


# --- Claude Code -----------------------------------------------------------------


def test_claude_tested_version():
    run = FakeRun({(CLAUDE, "--version"): Result(0, f"{requirements.TESTED_CLAUDE} (Claude Code)\n", "")})
    claude = _check(run, fake_which({"claude": CLAUDE}), Path("/absent"))["Claude Code"]
    assert (claude.status, claude.detail) == ("ok", requirements.TESTED_CLAUDE)


def test_claude_other_version_is_a_warning():
    run = FakeRun({(CLAUDE, "--version"): Result(0, "9.9.9 (Claude Code)\n", "")})
    claude = _check(run, fake_which({"claude": CLAUDE}), Path("/absent"))["Claude Code"]
    assert claude == Requirement("Claude Code", "warning", "9.9.9", f"built against {requirements.TESTED_CLAUDE}")


def test_claude_absent():
    claude = _check(FakeRun(), fake_which({}), Path("/absent"))["Claude Code"]
    assert (claude.status, claude.hint) == (
        "missing", "install Claude Code: https://claude.com/claude-code")


# --- hostile output ----------------------------------------------------------------


def test_hostile_version_output_is_cleaned(tmp_path):
    hostile = Result(0, "\x1b[31m9.9.9\n", "")
    cmux = _cmux(tmp_path)
    run = FakeRun({
        (BREW_GIT, "--version"): Result(0, "git version \x1b[31m9.9.9\n", ""),
        (str(cmux), "--version"): Result(0, "cmux \x1b[31m9.9.9\n", ""),
        (CLAUDE, "--version"): hostile,
    })
    found = requirements.check_all(run, platform="darwin",
                                   which=fake_which({"git": BREW_GIT, "claude": CLAUDE}), cmux=cmux)
    for requirement in found:
        assert "\x1b" not in requirement.detail
        assert "\x1b" not in requirements.as_line(requirement).text
    claude = found[-1]
    assert claude.status == "warning"  # still read as a version, just a cleaned one


def test_as_line_cleans_a_raw_detail():
    line = requirements.as_line(Requirement("Claude Code", "warning", "\x1b[31m9.9.9", "built against 2.1.333"))
    assert "\x1b" not in line.text


# --- path_python_ok ------------------------------------------------------------------


CHECK = "import sys; sys.exit(0 if sys.version_info >= (3, 14) else 1)"


@pytest.mark.parametrize("code, expected", [(0, True), (1, False)])
def test_path_python_ok(code, expected):
    run = FakeRun({(PYTHON3, "-c", CHECK): Result(code, "", "")})
    assert requirements.path_python_ok(run, fake_which({"python3": PYTHON3})) is expected
    assert run.argvs() == [[PYTHON3, "-c", CHECK]]


def test_path_python_ok_without_python3():
    run = FakeRun()
    assert requirements.path_python_ok(run, fake_which({})) is False
    assert run.calls == []


# --- install_git -----------------------------------------------------------------------


def test_install_git_without_brew():
    run = FakeRun()
    line = requirements.install_git(run, fake_which({}), dry_run=False)
    assert line == Line("failed", "Homebrew is not installed; see https://brew.sh")
    assert run.calls == []


def test_install_git_ok():
    run = FakeRun({(BREW, "install", "git"): Result(0, "", "")})
    line = requirements.install_git(run, fake_which({"brew": BREW}), dry_run=False)
    assert line == Line("done", "installed git with Homebrew")
    assert run.calls == [([BREW, "install", "git"], 1800)]


def test_install_git_fails():
    run = FakeRun({(BREW, "install", "git"): Result(1, "", "Error: no network")})
    line = requirements.install_git(run, fake_which({"brew": BREW}), dry_run=False)
    assert line == Line("failed", "brew install git failed (exit 1)")


def test_install_git_dry_run_runs_nothing():
    run = FakeRun({(BREW, "install", "git"): Result(0, "", "")})
    line = requirements.install_git(run, fake_which({"brew": BREW}), dry_run=True)
    assert line == Line("would", "install git with Homebrew")
    assert run.calls == []
