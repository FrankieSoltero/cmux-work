"""Types, exit codes and helpers shared by every setup step.

Every step takes a "run a command" function with `run_command`'s signature as
a parameter and never calls `subprocess` itself, so tests pass a fake one and
need no real `brew`, `cmux` or home folder.
"""
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Result:
    """What a finished command left behind: its exit code and both streams as text."""
    code: int
    out: str
    err: str


@dataclass(frozen=True)
class Line:
    """One line of setup's report: a status from STATUSES and what it is about."""
    status: str   # one of STATUSES
    text: str


# `would` is what a dry run reports in place of `done`.
STATUSES = ("ok", "done", "would", "skipped", "warning", "missing", "failed")
EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_MISSING = 0, 1, 2, 3
# The codes a shell uses for a program it cannot find and `timeout(1)` uses
# for one it had to stop, so a step reads them the same way it would there.
COMMAND_MISSING, COMMAND_TIMEOUT = 127, 124

_REPLACEMENT = "?"


def run_command(argv: list[str], *, timeout: float = 30.0,
                drop_env: tuple[str, ...] = ()) -> Result:
    """Run `argv` without a shell and return its exit code and output; never raise.

    The arguments are passed to the program as they are: nothing in them is
    expanded or run. Variables named in `drop_env` are removed from the
    program's environment; the rest is passed on. The program gets no input
    (it reads end-of-file), because its output is captured: one that waited
    for an answer would hang where nobody can see the question.

    A program that cannot be started gives `COMMAND_MISSING` and one that
    outlives `timeout` seconds is stopped and gives `COMMAND_TIMEOUT`; in both
    cases `err` says why. Output that is not valid UTF-8 is decoded with
    replacement characters rather than failing the step.
    """
    env = None
    if drop_env:
        env = {name: value for name, value in os.environ.items() if name not in drop_env}
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
    except OSError as exc:
        return Result(COMMAND_MISSING, "", f"cannot run {argv[0]}: {exc.strerror or exc}")
    except subprocess.TimeoutExpired:
        return Result(COMMAND_TIMEOUT, "", f"{argv[0]} did not finish within {timeout:g} seconds")
    return Result(completed.returncode, completed.stdout, completed.stderr)


def clean(text: str) -> str:
    """`text` with every non-printable character (ESC, LF, TAB, C1 controls, ...) replaced by `?`.

    Paths the user typed, command output and environment values come from
    outside the program; printed raw, an escape or newline in them could drive
    the terminal or forge a line of setup's report.
    """
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in text)


def shown(path: Path, home: Path) -> str:
    """`path` with `home` written as `~`; a path outside `home` as it is."""
    try:
        relative = path.relative_to(home)
    except ValueError:
        return str(path)
    return "~" if relative == Path(".") else f"~/{relative}"


def repo_root() -> Path:
    """The folder that holds the `cmuxwork` package.

    Taken from the real path of this file, so a symlink to the checkout (or
    to this file) still leads to the checkout itself.
    """
    return Path(__file__).resolve().parent.parent.parent
