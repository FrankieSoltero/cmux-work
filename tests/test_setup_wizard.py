"""Tests for the setup wizard: what it prints, in what order, which steps run and its exit code.

Every test runs `wizard.main` against a fake machine: `run` and `which` agree
on which programs exist and what they answer, and the commands that would
change something are only recorded. The home folder is the temporary one the
test guard provides.
"""
import io
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from cmuxwork import config
from cmuxwork.setup import (answers, cmuxfile, coderoot, commands, requirements,
                            shellprofile, uninstall, wizard)
from cmuxwork.setup.common import Line, Result, repo_root
from cmuxwork.setup.options import USAGE, parse_args
from cmuxwork.setup.prompts import format_line

GIT = "/opt/homebrew/bin/git"
BREW = "/opt/homebrew/bin/brew"
CLAUDE = "/opt/homebrew/bin/claude"
PYTHON3 = "/usr/bin/python3"
PYTHON = Path("/opt/homebrew/bin/python3.14")
NOW = 1764000000.0
ENV = {"SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin", "CMUX_WORKSPACE_ID": "workspace-1"}

# The commands that would change something; every other call only checks.
CHANGING = {"brew install git", "install.sh", "install.sh --uninstall",
            "cmux reload-config", "cmux-work home"}
VERSIONS = {"git": "git version 2.47.0\n", "cmux": "cmux 0.64.4 (84) [e78478b71]\n",
            "claude": "2.1.333 (Claude Code)\n"}


def _key(argv: list[str]) -> str:
    """A command by its program's name and arguments; cmux by its subcommand only."""
    words = [Path(argv[0]).name, *argv[1:]]
    return " ".join(words[:2] if words[0] == "cmux" else words)


class Tty(io.StringIO):
    """A text stream that says it is a terminal."""

    def isatty(self):
        return True


class NoInput:
    """A terminal stdin that fails the test when anything reads it."""

    def isatty(self):
        return True

    def readline(self, *args):
        raise AssertionError("stdin was read")


class Machine:
    """A fake machine whose `which` and `run` agree.

    `programs` maps a name to its path (a missing name is not installed);
    `codes` gives the exit code of a changing command by `_key`. Every
    changing command run, and every step recorder called, is appended to
    `events` in order.
    """

    def __init__(self, cmux: Path, repo: Path):
        self.cmux = cmux
        self.repo = repo
        self.programs = {"git": GIT, "brew": BREW, "claude": CLAUDE, "python3": PYTHON3}
        self.python_ok = True
        self.brew_adds_git = True
        self.codes: dict[str, int] = {}
        self.calls: list[tuple[list[str], dict]] = []
        self.events: list[str] = []

    def which(self, name):
        return self.programs.get(name)

    def run(self, argv, *, timeout=30.0, drop_env=()):
        argv = [str(arg) for arg in argv]
        self.calls.append((argv, {"timeout": timeout, "drop_env": drop_env}))
        name = Path(argv[0]).name
        if argv[1:] == ["--version"]:
            return Result(0, VERSIONS[name], "")
        if name == "xcode-select":
            return Result(0, "/Library/Developer/CommandLineTools\n", "")
        if argv[1:2] == ["-c"]:
            return Result(0 if self.python_ok else 1, "", "")
        key = _key(argv)
        code = self.codes.get(key, 0)
        if key in CHANGING:
            self.events.append(key)
        if key == "brew install git" and code == 0 and self.brew_adds_git:
            self.programs["git"] = GIT
        return Result(code, "", "")

    def keys(self) -> list[str]:
        return [_key(argv) for argv, _ in self.calls]


class Outcome:
    def __init__(self, code: int, out: str, err: str):
        self.code, self.out, self.err = code, out, err

    @property
    def report(self) -> str:
        """The output before the `Next:` block."""
        return self.out.split("\nNext:\n")[0]

    @property
    def next(self) -> list[str]:
        """The lines of the `Next:` block, without their indent; empty when there is none."""
        if "\nNext:\n" not in self.out:
            return []
        return [line.strip() for line in self.out.split("\nNext:\n")[1].splitlines()]

    def has(self, line: Line) -> bool:
        return format_line(line, colour=False) in self.out.splitlines()


@pytest.fixture
def home() -> Path:
    return Path.home()


@pytest.fixture
def machine(tmp_path, monkeypatch) -> Machine:
    """A machine with every requirement installed; cmux is a file that is never run."""
    cmux = tmp_path / "app" / "cmux"
    cmux.parent.mkdir()
    cmux.write_text("#!/bin/sh\nexit 97\n")
    cmux.chmod(0o755)
    monkeypatch.setenv("CMUX_BUNDLED_CLI_PATH", str(cmux))
    return Machine(cmux, tmp_path / "repo")


@pytest.fixture
def steps(monkeypatch, machine) -> dict:
    """Every step function replaced by a recorder; returns each one's last (args, kwargs)."""
    calls = {}

    def record(module, name, result):
        def recorder(*args, **kwargs):
            machine.events.append(name)
            calls[name] = (args, kwargs)
            return result
        monkeypatch.setattr(module, name, recorder)

    record(requirements, "install_git", Line("done", "install_git"))
    record(commands, "install_commands", [Line("done", "install_commands")])
    record(coderoot, "ensure_folder", Line("done", "ensure_folder"))
    record(coderoot, "write_code_root", Line("done", "write_code_root"))
    record(shellprofile, "add_path_line", Line("done", "add_path_line"))
    record(cmuxfile, "apply", [Line("done", "apply")])
    return calls


def _main(machine, argv, *, typed=None, stdin=None, stdout=None, env=None,
          platform="darwin", euid=501) -> Outcome:
    """`wizard.main` on `machine`; `typed` makes stdin a terminal holding those lines."""
    stdout = io.StringIO() if stdout is None else stdout
    stderr = io.StringIO()
    if stdin is None:
        stdin = Tty(typed) if typed is not None else io.StringIO()
    code = wizard.main(
        argv, run=machine.run, env=ENV if env is None else env, stdin=stdin,
        stdout=stdout, stderr=stderr, home=Path.home(), repo=machine.repo,
        which=machine.which, platform=platform, euid=euid, python=PYTHON,
        now=lambda: NOW)
    return Outcome(code, stdout.getvalue(), stderr.getvalue())


def _snapshot(folder: Path) -> dict[str, tuple]:
    """Every entry under `folder` with what it holds, to show nothing changed."""
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            found[str(path)] = ("link", os.readlink(path))
        elif path.is_file():
            found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        else:
            found[str(path)] = ("folder",)
    return found


# --- exact texts ---------------------------------------------------------------------


def test_exact_texts():
    assert wizard.DRY_RUN_NOTICE == "dry run: nothing will be changed"
    assert wizard.ROOT_ERROR == "setup: do not run setup as root"
    assert wizard.NEXT_FAILED == "a step failed; ./setup --uninstall removes what was installed"
    assert wizard.NEXT_MISSING == "install what is missing above, then run ./setup again"
    assert wizard.NEXT_NEW_TERMINAL == "open a new terminal so cmux-work is on your PATH"
    assert wizard.NEXT_RUN == "open a cmux terminal and run: cmux-work"
    assert wizard.NEXT_UNDO == "to undo: ./setup --uninstall"


# --- before anything runs ------------------------------------------------------------------


def test_usage_error_prints_the_message_and_usage(machine):
    with pytest.raises(ValueError) as caught:
        parse_args(["--bogus"])
    result = _main(machine, ["--bogus"], stdin=NoInput())
    assert result.code == 2
    assert result.err == f"setup: {caught.value}\n{USAGE}\n"
    assert result.out == ""
    assert machine.calls == []


@pytest.mark.parametrize("argv", [[], ["--uninstall"], ["--yes", "--dry-run"]])
def test_root_is_refused_before_anything(machine, argv):
    result = _main(machine, argv, stdin=NoInput(), euid=0)
    assert result.code == 1
    assert result.err == "setup: do not run setup as root\n"
    assert result.out == ""
    assert machine.calls == []


# --- uninstall -------------------------------------------------------------------------------


@pytest.mark.parametrize("script_code, expected", [(0, 0), (1, 1)])
def test_uninstall_prints_its_lines_and_returns_its_code(machine, home, script_code, expected):
    machine.codes["install.sh --uninstall"] = script_code
    result = _main(machine, ["--uninstall"], stdin=NoInput())
    assert result.code == expected
    # No requirement check: install.sh --uninstall is the only command run.
    assert machine.calls == [([str(machine.repo / "install.sh"), "--uninstall"],
                              {"timeout": 30.0, "drop_env": ()})]
    lines, code = uninstall.uninstall(machine.repo, home, ENV["SHELL"],
                                      lambda argv, **_: Result(script_code, "", ""), dry_run=False)
    assert code == expected
    assert result.out == "".join(format_line(line, colour=False) + "\n" for line in lines)
    assert result.err == ""


def test_uninstall_dry_run_shows_the_notice_and_runs_nothing(machine, home):
    result = _main(machine, ["--uninstall", "--dry-run"], stdin=NoInput())
    lines, _ = uninstall.uninstall(machine.repo, home, ENV["SHELL"], machine.run, dry_run=True)
    assert result.code == 0
    assert result.out == wizard.DRY_RUN_NOTICE + "\n" + "".join(
        format_line(line, colour=False) + "\n" for line in lines)
    assert machine.calls == []


# --- the order of the output -------------------------------------------------------------------


def test_output_order(machine, home):
    # Keep the current folder, create it, no PATH line, no palette, no Home.
    result = _main(machine, ["--dry-run"], typed="\ny\nn\nn\nn\n")
    expected = [format_line(requirements.as_line(found), colour=False) for found in
                requirements.check_all(machine.run, platform="darwin", which=machine.which,
                                       cmux=machine.cmux)]
    out = result.out
    assert out.splitlines()[:6] == [wizard.DRY_RUN_NOTICE, *expected]
    assert out.index(expected[-1]) < out.index("Code folder [") < out.index("Open Home now?")
    first_step = out.index("  would ", out.index("Open Home now?"))
    assert first_step < out.index("\nNext:\n")
    assert result.next[-2:] == [wizard.NEXT_RUN, wizard.NEXT_UNDO]


def test_not_macos_prints_the_requirements_and_stops(machine, tmp_path):
    before = _snapshot(tmp_path)
    result = _main(machine, [], stdin=NoInput(), platform="linux")
    assert result.code == 3
    lines = result.out.splitlines()
    assert len(lines) == 5
    assert lines[0] == format_line(requirements.as_line(
        requirements.check_all(machine.run, platform="linux", which=machine.which,
                               cmux=machine.cmux)[0]), colour=False)
    assert lines[0].split()[0] == "missing"
    assert machine.events == []
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("make_stdin, code, message", [
    (io.StringIO, 2, answers.NO_TERMINAL),
    (lambda: Tty("relative\nrelative\nrelative\n"), 1, answers.NO_CODE_ROOT),
])
def test_stop_prints_its_message_and_returns_its_code(machine, tmp_path, make_stdin, code, message):
    before = _snapshot(tmp_path)
    result = _main(machine, [], stdin=make_stdin())
    assert result.code == code
    assert result.err == f"setup: {message}\n"
    assert "Next:" not in result.out
    assert machine.events == []
    assert _snapshot(tmp_path) == before


# --- the steps ---------------------------------------------------------------------------------


EVERY_YES = ["--code-root", "~/Code", "--install-missing", "--fix-path", "--palette", "--open-home"]


def test_step_order(machine, steps):
    machine.programs.pop("git")
    _main(machine, EVERY_YES)
    assert machine.events == ["install_git", "install_commands", "ensure_folder",
                              "write_code_root", "add_path_line", "apply", "cmux-work home"]


@pytest.mark.parametrize("found_after, expected", [(True, 0), (False, 3)])
def test_git_is_installed_first_then_checked_again(machine, found_after, expected):
    machine.programs.pop("git")
    machine.brew_adds_git = found_after
    result = _main(machine, ["--yes", "--install-missing"])
    assert machine.events == ["brew install git", "install.sh"]
    # The first check found no git; the second ran the installed one.
    assert machine.keys().count("git --version") == (1 if found_after else 0)
    assert result.code == expected
    assert (wizard.NEXT_MISSING in result.next) == (not found_after)
    assert wizard.NEXT_RUN in result.next


class FlushRecorder(io.StringIO):
    """A stdout that remembers what had been flushed."""

    flushed = ""

    def flush(self):
        super().flush()
        self.flushed = self.getvalue()


def _record_output_at_brew(machine, stdout) -> list[str]:
    """What `stdout` had flushed when `brew install git` was started, once per start."""
    seen = []
    real_run = machine.run

    def run(argv, **kwargs):
        if _key([str(arg) for arg in argv]) == "brew install git":
            seen.append(stdout.flushed)
        return real_run(argv, **kwargs)

    machine.run = run
    return seen


def test_git_install_says_so_before_it_starts(machine):
    assert wizard.GIT_INSTALLING == "installing git with Homebrew; this can take a few minutes"
    machine.programs.pop("git")
    stdout = FlushRecorder()
    seen = _record_output_at_brew(machine, stdout)
    result = _main(machine, ["--yes", "--install-missing"], stdout=stdout)
    assert len(seen) == 1
    assert seen[0].endswith("\n" + wizard.GIT_INSTALLING + "\n")
    assert result.out.splitlines().count(wizard.GIT_INSTALLING) == 1


@pytest.mark.parametrize("argv, brew", [
    (["--yes", "--install-missing", "--dry-run"], True),
    (["--yes", "--install-missing"], False),
    (["--yes"], True),
], ids=["dry-run", "no-homebrew", "git-not-installed"])
def test_git_install_notice_only_for_a_real_install(machine, argv, brew):
    machine.programs.pop("git")
    if not brew:
        machine.programs.pop("brew")
    result = _main(machine, argv)
    assert wizard.GIT_INSTALLING not in result.out
    assert "brew install git" not in machine.events


def test_git_install_in_a_dry_run_leaves_git_missing(machine):
    machine.programs.pop("git")
    result = _main(machine, ["--yes", "--install-missing", "--dry-run"])
    assert machine.events == []
    assert result.code == 3
    assert wizard.NEXT_MISSING in result.next


def test_git_install_failure_stops_the_run(machine):
    machine.programs.pop("git")
    machine.programs.pop("brew")
    result = _main(machine, ["--yes", "--install-missing", "--code-root", "~/Code"])
    assert result.code == 1
    assert result.has(Line("failed", "Homebrew is not installed; see https://brew.sh"))
    assert machine.events == []
    assert not (Path.home() / "Code").exists()
    assert wizard.NEXT_FAILED in result.next
    assert wizard.NEXT_RUN not in result.next and wizard.NEXT_UNDO not in result.next


@pytest.mark.parametrize("python_ok, expected", [(True, None), (False, PYTHON)])
def test_install_form_follows_the_python_on_path(machine, steps, home, python_ok, expected):
    machine.python_ok = python_ok
    _main(machine, ["--yes"])
    args, kwargs = steps["install_commands"]
    assert args == (machine.repo, home, expected, machine.run)
    assert kwargs == {"dry_run": False}


def test_code_folder_named_is_created_then_recorded(machine, steps, home):
    result = _main(machine, ["--yes", "--code-root", "~/Code"])
    assert machine.events[1:3] == ["ensure_folder", "write_code_root"]
    assert steps["ensure_folder"] == ((home / "Code", home), {"dry_run": False})
    assert steps["write_code_root"] == ((home / "Code", home), {"dry_run": False})
    assert "does not exist yet" not in result.out


def test_code_folder_not_created_gets_a_warning_and_is_still_recorded(machine, steps, home):
    result = _main(machine, ["--yes"])
    assert "ensure_folder" not in machine.events
    assert steps["write_code_root"] == ((home / "Desktop" / "Code", home), {"dry_run": False})
    assert result.has(Line("warning", "~/Desktop/Code does not exist yet"))


def test_code_folder_with_a_file_in_the_way_fails(machine, home):
    (home / "Code").write_text("not a folder\n")
    result = _main(machine, ["--yes", "--code-root", "~/Code", "--palette"])
    assert result.code == 1
    assert "failed" in result.report.split()
    assert not config.config_file().exists()
    assert not (home / ".config" / "cmux" / "cmux.json").exists()
    assert wizard.NEXT_FAILED in result.next


def test_path_line_is_added_to_the_profile(machine, home):
    result = _main(machine, ["--yes", "--fix-path"])
    assert shellprofile.PATH_LINE in (home / ".zshrc").read_text()
    assert wizard.NEXT_NEW_TERMINAL in result.next
    assert result.code == 0


def test_path_already_set_edits_nothing(machine, home):
    env = {**ENV, "PATH": f"/usr/bin:{home}/.local/bin"}
    result = _main(machine, ["--yes", "--fix-path"], env=env)
    assert result.has(Line("skipped", "~/.local/bin is already on your PATH"))
    assert not (home / ".zshrc").exists()
    assert wizard.NEXT_NEW_TERMINAL not in result.next


def test_path_without_a_profile_prints_the_line_to_add(machine, home):
    env = {**ENV, "SHELL": "/opt/homebrew/bin/fish"}
    result = _main(machine, ["--yes", "--fix-path"], env=env)
    assert result.has(Line("warning", f"add this line to your shell profile: {shellprofile.PATH_LINE}"))
    assert not (home / ".zshrc").exists() and not (home / ".bash_profile").exists()
    assert wizard.NEXT_NEW_TERMINAL not in result.next


def test_path_in_a_dry_run_does_not_ask_for_a_new_terminal(machine, home):
    result = _main(machine, ["--yes", "--fix-path", "--dry-run"])
    assert any(line.startswith("  would") and "~/.zshrc" in line
               for line in result.report.splitlines())
    assert not (home / ".zshrc").exists()
    assert wizard.NEXT_NEW_TERMINAL not in result.next


NOT_ON_PATH = ("~/.local/bin is not on your PATH, so cmux-work will not be found; run ./setup "
               "--fix-path, or open a new terminal if your shell profile already adds it")
NOT_ON_PATH_BY_HAND = ("~/.local/bin is not on your PATH, so cmux-work will not be found; "
                       "add ~/.local/bin to your PATH in your shell's startup file")


def test_path_texts():
    assert wizard.PATH_NOT_FOUND == NOT_ON_PATH
    assert wizard.PATH_NOT_FOUND_BY_HAND == NOT_ON_PATH_BY_HAND


def test_path_not_fixed_with_yes_warns_that_cmux_work_will_not_be_found(machine, home):
    (home / "Desktop" / "Code").mkdir(parents=True)
    result = _main(machine, ["--yes"])
    assert result.has(Line("warning", NOT_ON_PATH))
    assert not (home / ".zshrc").exists()
    assert result.code == 0
    assert result.next == [wizard.NEXT_RUN, wizard.NEXT_UNDO]


def test_path_declined_interactively_warns(machine, home):
    # Keep the folder, do not create it, no PATH line, no palette, no Home.
    result = _main(machine, [], typed="\nn\nn\nn\nn\n")
    assert "Add ~/.local/bin to PATH in ~/.zshrc? [y/N] " in result.out
    assert result.has(Line("warning", NOT_ON_PATH))
    assert not (home / ".zshrc").exists()
    assert result.next == [wizard.NEXT_RUN, wizard.NEXT_UNDO]


def test_path_in_a_shell_without_a_known_profile_warns_to_add_it_by_hand(machine, home):
    env = {**ENV, "SHELL": "/opt/homebrew/bin/fish"}
    result = _main(machine, ["--yes"], env=env)
    assert result.has(Line("warning", NOT_ON_PATH_BY_HAND))
    assert not result.has(Line("warning", NOT_ON_PATH))
    assert result.next == [wizard.NEXT_RUN, wizard.NEXT_UNDO]


@pytest.mark.parametrize("argv, env", [
    (["--yes"], "on-path"),
    (["--yes", "--fix-path"], "zsh"),
    (["--yes", "--fix-path"], "fish"),
    (["--yes", "--fix-path", "--dry-run"], "zsh"),
], ids=["already-on-path", "path-step-runs", "path-step-runs-fish", "path-step-dry-run"])
def test_path_warning_only_when_cmux_work_will_not_be_found(machine, home, argv, env):
    envs = {"on-path": {**ENV, "PATH": f"/usr/bin:{home}/.local/bin"},
            "zsh": ENV,
            "fish": {**ENV, "SHELL": "/opt/homebrew/bin/fish"}}
    result = _main(machine, argv, env=envs[env])
    assert "is not on your PATH" not in result.out


@pytest.mark.parametrize("workspace, in_cmux", [("workspace-1", True), ("", False), (None, False)])
def test_palette_gets_its_paths_and_cmux(machine, steps, home, workspace, in_cmux):
    env = {key: value for key, value in ENV.items() if key != "CMUX_WORKSPACE_ID"}
    if workspace is not None:
        env["CMUX_WORKSPACE_ID"] = workspace
    _main(machine, ["--yes", "--code-root", "~/Code", "--palette"], env=env)
    args, kwargs = steps["apply"]
    assert args == (home / ".config" / "cmux" / "cmux.json", home, "~/Code", machine.run)
    assert kwargs == {"cmux": config.cmux_bin(), "in_cmux": in_cmux, "now": NOW, "dry_run": False}
    assert config.cmux_bin() == machine.cmux


@pytest.mark.parametrize("home_code, status, expected", [(0, "done", 0), (1, "failed", 1)])
def test_open_home_runs_cmux_work_home(machine, home, home_code, status, expected):
    machine.codes["cmux-work home"] = home_code
    result = _main(machine, ["--yes", "--open-home"])
    assert ([str(home / ".local" / "bin" / "cmux-work"), "home"],
            {"timeout": 120, "drop_env": ("CMUX_WORK_EPHEMERAL",)}) == machine.calls[-1]
    assert result.code == expected
    if status == "done":
        assert result.has(Line("done", "opened Home"))
    else:
        assert "failed" in result.report.split()
        assert wizard.NEXT_FAILED in result.next


def test_open_home_in_a_dry_run_is_not_run(machine):
    result = _main(machine, ["--yes", "--open-home", "--dry-run"])
    assert result.has(Line("would", "open Home"))
    assert "cmux-work home" not in machine.keys()


@pytest.mark.parametrize("workspace", ["", None])
def test_open_home_outside_cmux_is_skipped(machine, workspace):
    env = {key: value for key, value in ENV.items() if key != "CMUX_WORKSPACE_ID"}
    if workspace is not None:
        env["CMUX_WORKSPACE_ID"] = workspace
    result = _main(machine, ["--yes", "--open-home"], env=env)
    assert result.has(Line("skipped", "run cmux-work home in a cmux terminal"))
    assert "cmux-work home" not in machine.keys()


@pytest.mark.parametrize("missing", ["cmux", "claude"])
def test_open_home_needs_cmux_and_claude(machine, missing):
    if missing == "cmux":
        machine.cmux.unlink()
    else:
        machine.programs.pop("claude")
    result = _main(machine, ["--yes", "--open-home"])
    assert result.has(Line(
        "skipped", "Home needs cmux and Claude Code; install them, then run cmux-work home"))
    assert "cmux-work home" not in machine.keys()
    assert result.code == 3


# --- failures, missing requirements and the exit code --------------------------------------------


def test_failed_step_stops_the_later_steps(machine, home):
    machine.codes["install.sh"] = 1
    result = _main(machine, ["--yes", *EVERY_YES])
    assert result.code == 1
    assert machine.events == ["install.sh"]
    assert not (home / "Code").exists()
    assert not (home / ".zshrc").exists()
    assert not (home / ".config" / "cmux" / "cmux.json").exists()
    assert result.next == [wizard.NEXT_FAILED]


def test_failure_outranks_a_missing_requirement(machine):
    machine.programs.pop("claude")
    machine.codes["install.sh"] = 1
    result = _main(machine, ["--yes"])
    assert result.code == 1
    assert result.next == [wizard.NEXT_FAILED, wizard.NEXT_MISSING]


def test_ready_returns_0(machine, home):
    (home / "Desktop" / "Code").mkdir(parents=True)
    result = _main(machine, ["--yes"])
    assert result.code == 0
    assert result.next == [wizard.NEXT_RUN, wizard.NEXT_UNDO]
    assert result.err == ""


def test_every_yes_on_a_ready_machine(machine, home):
    result = _main(machine, EVERY_YES)
    assert result.code == 0
    assert machine.events == ["install.sh", "cmux reload-config", "cmux-work home"]
    assert (home / "Code").is_dir()
    assert '"code_root": "~/Code"' in config.config_file().read_text()
    assert shellprofile.PATH_LINE in (home / ".zshrc").read_text()
    assert "~/Code" in (home / ".config" / "cmux" / "cmux.json").read_text()
    assert result.next == [wizard.NEXT_NEW_TERMINAL, wizard.NEXT_RUN, wizard.NEXT_UNDO]


def test_still_missing_installs_and_returns_3(machine, home):
    machine.programs.pop("claude")
    result = _main(machine, ["--yes", "--code-root", "~/Code"])
    assert result.code == 3
    assert machine.events == ["install.sh"]
    assert (home / "Code").is_dir()
    assert '"code_root": "~/Code"' in config.config_file().read_text()
    assert result.next == [wizard.NEXT_MISSING, wizard.NEXT_RUN, wizard.NEXT_UNDO]


# --- dry run ------------------------------------------------------------------------------------------


def test_dry_run_asks_as_usual_and_changes_nothing(machine, home, tmp_path):
    machine.programs.pop("git")
    machine.python_ok = False   # the wrapper form
    cmux_json = home / ".config" / "cmux" / "cmux.json"
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text('{\n  "schemaVersion": 1\n}\n')
    before = _snapshot(tmp_path)
    # Keep the current folder and say yes to everything.
    result = _main(machine, ["--dry-run"], typed="\ny\ny\ny\ny\ny\n")
    assert "Open Home now?" in result.out
    assert machine.events == []
    assert _snapshot(tmp_path) == before
    assert result.has(Line("would", "open Home"))
    assert result.code == 3   # git is still missing


@pytest.mark.parametrize("cmux_json_exists", [False, True])
def test_dry_run_install_never_says_would_twice(machine, home, cmux_json_exists):
    machine.programs.pop("git")
    if cmux_json_exists:
        cmux_json = home / ".config" / "cmux" / "cmux.json"
        cmux_json.parent.mkdir(parents=True)
        cmux_json.write_text('{\n  "schemaVersion": 1\n}\n')
    result = _main(machine, ["--dry-run", "--yes", "--install-missing", "--code-root", "~/Code",
                             "--palette", "--fix-path"])
    would_lines = [line for line in result.out.splitlines() if line.startswith("  would")]
    # git, the commands, the folder, the code_root value, the PATH line, the palette.
    assert len(would_lines) == 6
    for line in result.out.splitlines():
        assert line.count("would") <= 1, line


def test_dry_run_uninstall_never_says_would_twice(machine, home):
    (home / ".zshrc").write_text(f"\n{shellprofile.PATH_MARKER}\n{shellprofile.PATH_LINE}\n")
    result = _main(machine, ["--uninstall", "--dry-run"], stdin=NoInput())
    would_lines = [line for line in result.out.splitlines() if line.startswith("  would")]
    assert len(would_lines) == 2   # the commands and the PATH line
    for line in result.out.splitlines():
        assert line.count("would") <= 1, line


def test_dry_run_reaches_every_step(machine, steps):
    machine.programs.pop("git")
    _main(machine, ["--dry-run", *EVERY_YES])
    assert set(steps) == {"install_git", "install_commands", "ensure_folder",
                          "write_code_root", "add_path_line", "apply"}
    assert all(kwargs["dry_run"] is True for _, kwargs in steps.values())
    assert "cmux-work home" not in machine.keys()


# --- the form of the output ------------------------------------------------------------------------


@pytest.mark.parametrize("make_stdout, env, coloured", [
    (Tty, ENV, True),
    (Tty, {**ENV, "NO_COLOR": "1"}, False),
    (io.StringIO, ENV, False),
])
def test_colour_only_on_a_terminal_without_no_color(machine, make_stdout, env, coloured):
    machine.programs.pop("claude")
    result = _main(machine, ["--yes"], stdout=make_stdout(), env=env)
    assert ("\x1b[91mmissing" in result.out) == coloured
    if not coloured:
        assert "\x1b" not in result.out + result.err


def test_a_prompt_left_open_at_end_of_input_is_ended(machine):
    result = _main(machine, [], typed="")
    # Every question was asked and got end of input; each stays on its own line.
    assert "Code folder [~/Desktop/Code]: \n" in result.out
    assert result.out.count("[y/N] ") == 4
    assert result.out.count("[y/N] \n") == 4
    for line in result.report.splitlines():
        assert line.count("[y/N]") <= 1
    assert result.code == 0


def test_an_answered_prompt_gets_no_extra_line(machine):
    result = _main(machine, [], typed="\nn\nn\nn\nn\n")
    assert "[y/N] \n" not in result.out
    assert "]: \n" not in result.out


# --- Ctrl-C -----------------------------------------------------------------------------------------


class InterruptedInput:
    """A terminal stdin where the user presses Ctrl-C at the first question."""

    def isatty(self):
        return True

    def readline(self, *args):
        raise KeyboardInterrupt


def _interrupted_main(machine, argv, **kwargs) -> Outcome:
    """`_main`, failing the test (rather than stopping pytest) when the interrupt escapes."""
    try:
        return _main(machine, argv, **kwargs)
    except KeyboardInterrupt:
        pytest.fail("the KeyboardInterrupt escaped wizard.main")


def _assert_interrupted(result: Outcome) -> None:
    assert result.code == wizard.EXIT_INTERRUPTED == 130
    assert result.err == "\nsetup: interrupted\n"
    assert "Traceback" not in result.out + result.err
    assert "Next:" not in result.out


def test_ctrl_c_at_a_question_exits_130(machine):
    result = _interrupted_main(machine, [], stdin=InterruptedInput())
    _assert_interrupted(result)
    assert "Code folder [" in result.out
    assert machine.events == []


def test_ctrl_c_inside_a_step_exits_130(machine, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(commands, "install_commands", interrupted)
    result = _interrupted_main(machine, ["--yes", "--code-root", "~/Code"])
    _assert_interrupted(result)
    # The run stopped there: the code folder step never ran.
    assert not (Path.home() / "Code").exists()


def test_python_m_cmuxwork_setup_runs_main():
    completed = subprocess.run(
        [sys.executable, "-m", "cmuxwork.setup", "--uninstall", "--dry-run"],
        cwd=repo_root(), capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith(wizard.DRY_RUN_NOTICE + "\n")
