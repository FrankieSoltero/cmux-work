"""The questions setup asks and the form of every line it prints (spec D5, D6).

A line is two spaces, the status padded to eight characters, one space and the
text. On a terminal without `NO_COLOR` the words `missing` and `failed` are
red and `warning` is yellow; the padding stays outside the colour codes so the
columns line up either way. The text is always cleaned, so a path or command
output holding an escape or a newline cannot drive the terminal or forge a
line of the report.

A question is written and flushed before its answer is read, so it is on the
screen even when the output is buffered. An answer setup cannot use is asked
again, at most MAX_TRIES times in all.
"""
import os
from pathlib import Path

from cmuxwork.setup.common import Line, clean, shown
from cmuxwork.setup.coderoot import resolve_code_root

MAX_TRIES = 3

_STATUS_WIDTH = 8
_RESET = "\x1b[0m"
_COLOURS = {
    "missing": "\x1b[91m",
    "failed": "\x1b[91m",
    "warning": "\x1b[33m",
}
_YES = ("y", "yes")
_NO = ("n", "no", "")


def use_colour(stream, env) -> bool:
    """True when `stream` is a terminal and `env` has no non-empty `NO_COLOR`.

    `env` is a mapping such as `os.environ`. An empty `NO_COLOR` counts as
    unset, as the NO_COLOR convention says.
    """
    if env.get("NO_COLOR"):
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        # No isatty, or a closed stream: not a terminal anyone is watching.
        return False


def format_line(line: Line, *, colour: bool) -> str:
    """`line` as setup prints it, without a trailing newline."""
    status = line.status
    padding = " " * max(_STATUS_WIDTH - len(status), 0)
    code = _COLOURS.get(status) if colour else None
    if code:
        status = f"{code}{status}{_RESET}"
    return f"  {status}{padding} {clean(line.text)}"


def _ask(prompt: str, stdin, stdout) -> str | None:
    """Write `prompt`, flush it, and read one answer; None at end of input."""
    stdout.write(prompt)
    stdout.flush()
    answer = stdin.readline()
    return None if answer == "" else answer


def ask_yes_no(question: str, stdin, stdout) -> bool:
    """Ask `question` with `[y/N]`; True only for y or yes, in any case.

    No, an empty line and end of input are all no. Any other answer is asked
    again; after MAX_TRIES of them the answer is no, so nothing optional
    happens without a clear yes.
    """
    prompt = f"{clean(question)} [y/N] "
    for _ in range(MAX_TRIES):
        answer = _ask(prompt, stdin, stdout)
        if answer is None:
            return False
        word = answer.strip().lower()
        if word in _YES:
            return True
        if word in _NO:
            return False
    return False


def ask_code_root(current: Path, home: Path, stdin, stdout) -> Path | None:
    """Ask for the code folder, offering `current`; None after MAX_TRIES unusable answers.

    An empty line or end of input keeps `current`. Any other answer is read
    by `resolve_code_root` with its surrounding spaces removed; when it is
    refused, its reason is printed as a `failed` line and the question is
    asked again.
    """
    prompt = f"Code folder [{clean(shown(current, home))}]: "
    colour = use_colour(stdout, os.environ)
    for _ in range(MAX_TRIES):
        answer = _ask(prompt, stdin, stdout)
        if answer is None or not answer.strip():
            return current
        try:
            return resolve_code_root(answer.strip(), home)
        except ValueError as exc:
            stdout.write(format_line(Line("failed", str(exc)), colour=colour) + "\n")
    return None
