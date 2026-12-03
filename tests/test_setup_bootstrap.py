"""Tests for `./setup`, the shell script that finds a Python 3.14 and starts the wizard.

Every test runs the real script with `PATH` set to a temporary folder of stub
programs plus `/usr/bin:/bin`, `CMUX_WORK_SETUP_PYTHON_PATHS` pointing into
the temporary folder and `HOME` at the temporary home the test guard gives.
The folder always holds a `python3` stub, so the Apple `python3` in
`/usr/bin` is never started, and the only `brew` the script can find is a
stub that records its calls. A good Python stub passes the version check and,
for `-m`, prints the program it is, `PYTHONPATH` and its arguments one per
line, so a test sees which Python was started and with what.
"""
import os
import pty
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cmuxwork.setup.wizard import DRY_RUN_NOTICE

REPO = Path(__file__).resolve().parent.parent
SETUP = REPO / "setup"

NEEDED = ("setup: Python 3.14 or newer is needed. Install it with: brew install python@3.14 "
          "(or from https://www.python.org/downloads/), then run ./setup again.")
NO_BREW = "setup: Homebrew is not installed; see https://brew.sh"
WOULD = "setup: would install Python 3.14 with Homebrew"
QUESTION = "Python 3.14 is missing. Install it with Homebrew? [y/N] "

# Passes the version check; for `-m` it reports who it is and what it got.
GOOD_PYTHON = """#!/bin/sh
if [ "$1" = "-c" ]; then exit 0; fi
echo "python=$0"
echo "PYTHONPATH=${PYTHONPATH-}"
for a in "$@"; do echo "arg=$a"; done
"""
# Fails the version check, as an older Python does; never starts anything.
OLD_PYTHON = """#!/bin/sh
if [ "$1" = "-c" ]; then exit 1; fi
echo "old python started" >&2
exit 99
"""
# Records each call; `--prefix` names the temporary prefix; `install`
# exits with $BREW_EXIT and, when $BREW_MAKES is set, leaves a good
# python3.14 in the prefix's bin folder as a real install would.
BREW = """#!/bin/sh
echo "$*" >> "$BREW_LOG"
if [ "$1" = "--prefix" ]; then echo "$BREW_PREFIX"; exit 0; fi
if [ "$1" = "install" ] && [ -n "${BREW_MAKES-}" ]; then
    mkdir -p "$BREW_PREFIX/bin"
    cp "$BREW_MAKES" "$BREW_PREFIX/bin/python3.14"
fi
exit "${BREW_EXIT:-0}"
"""


def _stub(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class Machine:
    """A temporary folder of stub programs and the environment that runs `setup` on it."""

    def __init__(self, base: Path):
        self.base = base
        self.bin = base / "stubs"
        self.fixed = base / "fixed"
        self.prefix = base / "brew-prefix"
        self.brew_log = base / "brew.log"
        self.good = _stub(base / "templates" / "good-python", GOOD_PYTHON)
        self.bin.mkdir()
        self.fixed.mkdir()
        _stub(self.bin / "python3", OLD_PYTHON)
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": os.environ["HOME"],
            "CMUX_WORK_SETUP_PYTHON_PATHS": f"{self.fixed / 'python3.14'}:{self.fixed / 'other'}",
            "BREW_LOG": str(self.brew_log),
            "BREW_PREFIX": str(self.prefix),
        }

    def python(self, path: Path, good: bool = True) -> Path:
        return _stub(path, GOOD_PYTHON if good else OLD_PYTHON)

    def brew(self, exit_code: int = 0, makes_python: bool = False) -> None:
        _stub(self.bin / "brew", BREW)
        self.env["BREW_EXIT"] = str(exit_code)
        if makes_python:
            self.env["BREW_MAKES"] = str(self.good)

    def brew_calls(self) -> list[str]:
        return self.brew_log.read_text().splitlines() if self.brew_log.exists() else []

    def run(self, *args, script=SETUP, cwd=None):
        return subprocess.run([str(script), *args], env=self.env, cwd=cwd or self.base,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=30)

    def run_on_terminal(self, *args, typed: str):
        """Run `setup` with a terminal on stdin and `typed` already typed into it."""
        master, slave = pty.openpty()
        try:
            os.write(master, typed.encode())
            proc = subprocess.Popen([str(SETUP), *args], env=self.env, cwd=self.base,
                                    stdin=slave, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            os.close(slave)
            slave = None
            out, err = proc.communicate(timeout=30)
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def _started(r, after: str = "") -> dict:
    """The Python the stub says was started, its PYTHONPATH and its arguments.

    `after` is what the script printed before the stub did (the question),
    which shares the stub's first line because it ends without a newline.
    """
    assert r.stdout.startswith(after)
    lines = r.stdout[len(after):].splitlines()
    return {
        "python": next(line[len("python="):] for line in lines if line.startswith("python=")),
        "pythonpath": next(line[len("PYTHONPATH="):] for line in lines if line.startswith("PYTHONPATH=")),
        "args": [line[len("arg="):] for line in lines if line.startswith("arg=")],
    }


def _err_lines(r) -> list[str]:
    return r.stderr.splitlines()


# --- the script itself -----------------------------------------------------------


def test_script_is_executable_posix_sh():
    assert os.access(SETUP, os.X_OK)
    assert SETUP.read_text().startswith("#!/bin/sh\n")
    assert subprocess.run(["sh", "-n", str(SETUP)]).returncode == 0
    dash = shutil.which("dash")
    if dash:
        assert subprocess.run([dash, "-n", str(SETUP)]).returncode == 0


# --- Python found ------------------------------------------------------------------


def test_python_found_starts_module_with_arguments_unchanged(machine):
    machine.python(machine.bin / "python3.14")
    machine.env["PYTHONPATH"] = "/somewhere/else"
    r = machine.run("--code-root", "a folder with spaces", "--yes", "")
    assert r.returncode == 0, r.stderr
    started = _started(r)
    assert started["python"] == str(machine.bin / "python3.14")
    assert started["args"] == ["-P", "-m", "cmuxwork.setup", "--code-root", "a folder with spaces", "--yes", ""]
    assert started["pythonpath"] == f"{REPO}:/somewhere/else"
    assert machine.brew_calls() == []


def test_pythonpath_is_repo_alone_when_unset(machine):
    machine.python(machine.bin / "python3.14")
    r = machine.run()
    assert _started(r)["pythonpath"] == str(REPO)


def test_old_python3_then_good_fixed_path(machine):
    # python3 on PATH is the old stub; the second fixed path is good.
    machine.python(machine.fixed / "other")
    r = machine.run("--dry-run")
    assert r.returncode == 0, r.stderr
    assert _started(r)["python"] == str(machine.fixed / "other")
    assert "old python started" not in r.stderr


def test_good_python3_on_path_is_used(machine):
    machine.python(machine.bin / "python3")
    machine.python(machine.fixed / "python3.14")
    r = machine.run()
    assert _started(r)["python"] == str(machine.bin / "python3")


def test_python314_on_path_comes_before_python3(machine):
    machine.python(machine.bin / "python3")
    machine.python(machine.bin / "python3.14")
    r = machine.run()
    assert _started(r)["python"] == str(machine.bin / "python3.14")


# --- run from elsewhere -------------------------------------------------------------


def test_relative_path_finds_the_repo(machine):
    machine.python(machine.bin / "python3.14")
    elsewhere = machine.base / "elsewhere"
    elsewhere.mkdir()
    relative = os.path.relpath(SETUP, elsewhere)
    r = subprocess.run([relative], env=machine.env, cwd=elsewhere, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert _started(r)["pythonpath"] == str(REPO)


def test_symlink_from_another_folder_finds_the_repo(machine):
    machine.python(machine.bin / "python3.14")
    absolute = machine.base / "links" / "setup"
    absolute.parent.mkdir()
    absolute.symlink_to(SETUP)
    # A relative link to the absolute link: two hops, one of them relative.
    relative = machine.base / "more" / "go"
    relative.parent.mkdir()
    relative.symlink_to(Path("..") / "links" / "setup")
    for link in (absolute, relative):
        r = machine.run(script=link)
        assert r.returncode == 0, r.stderr
        assert _started(r)["pythonpath"] == str(REPO)


def test_current_folder_cannot_shadow_the_wizard(machine):
    # A folder holding a planted `cmuxwork` package and a planted standard
    # library module: neither may be imported when setup is started from it.
    # The candidate is the real Python running the tests; `--uninstall
    # --dry-run` changes nothing and runs nothing.
    marker = machine.base / "planted-code-ran"
    planted = machine.base / "untrusted"
    leave_marker = f"open({str(marker)!r}, 'a').write(__name__ + '\\n')\n"
    for name in ("cmuxwork/__init__.py", "cmuxwork/setup/__init__.py",
                 "cmuxwork/setup/__main__.py", "shutil.py"):
        (planted / name).parent.mkdir(parents=True, exist_ok=True)
        (planted / name).write_text(leave_marker)
    machine.env["CMUX_WORK_SETUP_PYTHON_PATHS"] = sys.executable
    r = machine.run("--uninstall", "--dry-run", cwd=planted)
    assert not marker.exists(), marker.read_text()
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[0] == DRY_RUN_NOTICE


# --- none found: installing with Homebrew -------------------------------------------


@pytest.mark.parametrize("flags", [("--install-missing",), ("--yes", "--install-missing")])
def test_install_flag_runs_brew_and_starts_module(machine, flags):
    machine.brew(makes_python=True)
    r = machine.run(*flags)
    assert r.returncode == 0, r.stderr
    assert "install python@3.14" in machine.brew_calls()
    started = _started(r)
    assert started["python"] == str(machine.prefix / "bin" / "python3.14")
    assert started["args"] == ["-P", "-m", "cmuxwork.setup", *flags]


def test_install_that_finds_nothing_is_needed(machine):
    machine.brew()
    r = machine.run("--install-missing")
    assert r.returncode == 3
    assert "install python@3.14" in machine.brew_calls()
    assert _err_lines(r)[-1] == NEEDED


@pytest.mark.parametrize("typed", ["y\n", "yes\n", "YES\n"])
def test_asked_yes_installs(machine, typed):
    machine.brew(makes_python=True)
    r = machine.run_on_terminal("--code-root", "x", typed=typed)
    assert r.returncode == 0, r.stderr
    assert machine.brew_calls()[0] == "install python@3.14"
    assert _started(r, after=QUESTION)["args"] == ["-P", "-m", "cmuxwork.setup", "--code-root", "x"]


@pytest.mark.parametrize("typed", ["n\n", "\n", "sure\n"])
def test_asked_anything_else_is_needed(machine, typed):
    machine.brew(makes_python=True)
    r = machine.run_on_terminal(typed=typed)
    assert r.returncode == 3
    assert r.stdout.startswith(QUESTION)
    assert machine.brew_calls() == []
    assert _err_lines(r) == [NEEDED]


@pytest.mark.parametrize("flags", [("--yes",), ("--no-install-missing",), ()])
def test_not_asked_no_brew_is_needed(machine, flags):
    # stdin is not a terminal in `machine.run`.
    machine.brew(makes_python=True)
    r = machine.run(*flags)
    assert r.returncode == 3
    assert QUESTION not in r.stdout
    assert machine.brew_calls() == []
    assert _err_lines(r) == [NEEDED]


@pytest.mark.parametrize("flags", [("--yes",), ("--no-install-missing",)])
def test_flags_win_over_a_terminal(machine, flags):
    machine.brew(makes_python=True)
    r = machine.run_on_terminal(*flags, typed="y\n")
    assert r.returncode == 3
    assert QUESTION not in r.stdout
    assert machine.brew_calls() == []
    assert _err_lines(r) == [NEEDED]


@pytest.mark.parametrize("flags", [("--install-missing", "--no-install-missing"),
                                   ("--no-install-missing", "--install-missing")])
def test_both_forms_is_no(machine, flags):
    machine.brew(makes_python=True)
    r = machine.run(*flags)
    assert r.returncode == 3
    assert machine.brew_calls() == []
    assert _err_lines(r) == [NEEDED]


@pytest.mark.parametrize("flags", [("--uninstall",), ("--uninstall", "--install-missing"),
                                   ("--install-missing", "--uninstall", "--dry-run")])
def test_uninstall_offers_nothing(machine, flags):
    machine.brew(makes_python=True)
    r = machine.run_on_terminal(*flags, typed="y\n")
    assert r.returncode == 3
    assert QUESTION not in r.stdout
    assert machine.brew_calls() == []
    assert _err_lines(r) == [NEEDED]


@pytest.mark.parametrize("answer", ["flag", "typed"])
def test_no_brew_says_so_then_needed(machine, answer):
    if answer == "flag":
        r = machine.run("--install-missing")
    else:
        r = machine.run_on_terminal(typed="y\n")
    assert r.returncode == 3
    assert _err_lines(r) == [NO_BREW, NEEDED]


@pytest.mark.parametrize("flags", [("--dry-run",), ("--dry-run", "--install-missing"),
                                   ("--install-missing", "--yes", "--dry-run")])
def test_dry_run_never_runs_brew(machine, flags):
    machine.brew(makes_python=True)
    r = machine.run(*flags)
    assert r.returncode == 3
    assert machine.brew_calls() == []
    assert _err_lines(r) == [WOULD]


def test_brew_failure_exits_one(machine):
    machine.brew(exit_code=5, makes_python=True)
    r = machine.run("--install-missing")
    assert r.returncode == 1
    assert machine.brew_calls() == ["install python@3.14"]
    assert _err_lines(r)[-1] == "setup: brew install python@3.14 failed (exit 5)"
    assert "python=" not in r.stdout


# --- nothing else ---------------------------------------------------------------------


def _tree(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


def test_writes_no_file(machine):
    home = Path(machine.env["HOME"])
    before_home, before_base = _tree(home), _tree(machine.base)
    machine.run("--yes")
    machine.python(machine.bin / "python3.14")
    before_found = _tree(machine.base)
    machine.run("--code-root", "x")
    assert _tree(home) == before_home
    assert before_found == sorted([*before_base, "stubs/python3.14"])
    assert _tree(machine.base) == before_found


def test_redirects_only_to_stderr_or_null():
    # The script only redirects to stdout, stderr and the null device, so it
    # cannot write a file of its own.
    code = re.sub(r"(^|\s)#.*", "", SETUP.read_text(), flags=re.MULTILINE)
    code = re.sub(r"'[^']*'", "''", code)
    targets = re.findall(r"\d?>>?\s*(&\d|[^\s;)]+)", code)
    assert targets, "expected at least the stderr redirections"
    assert set(targets) <= {"&1", "&2", "/dev/null"}
