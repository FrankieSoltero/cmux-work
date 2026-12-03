"""What cmux-work needs on the machine, and installing git when it is missing (spec D3).

Checked in this order: macOS, Python, git, cmux, Claude Code. A cmux or
Claude Code version other than the ones the README names is a warning, not a
stop. Setup never installs Homebrew, cmux or Claude Code; only git can be
installed here, and only after a yes or `--install-missing`.
"""
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from cmuxwork.setup.common import Line, clean

TESTED_CMUX = "0.64.4"
TESTED_CLAUDE = "2.1.333"
REQUIRED_PYTHON = (3, 14)

# Apple's /usr/bin/git is a stub until the Command Line Tools are installed;
# running it then opens an install dialog instead of printing a version.
_APPLE_GIT = "/usr/bin/git"
_VERSION_UNKNOWN = "version unknown"
_GIT_HINT = "brew install git, or xcode-select --install"
_CMUX_HINT = "install cmux: https://cmux.com"
_CLAUDE_HINT = "install Claude Code: https://claude.com/claude-code"
_BREW_INSTALL_TIMEOUT = 1800
_PYTHON_CHECK = f"import sys; sys.exit(0 if sys.version_info >= {REQUIRED_PYTHON} else 1)"

_GIT_VERSION = re.compile(r"git version (\S+)")
_CMUX_VERSION = re.compile(r"cmux (\S+)")
_FIRST_WORD = re.compile(r"(\S+)")


@dataclass(frozen=True)
class Requirement:
    """One requirement's result; `status` is `ok`, `missing` or `warning`.

    `detail` is the version found (cleaned for printing), `hint` says what to
    do about a missing one or what a differing version was built against.
    """
    name: str
    status: str
    detail: str
    hint: str


def check_all(run, *, platform: str, which, cmux: Path) -> list[Requirement]:
    """Every requirement, in the order macOS, Python, git, cmux, Claude Code.

    `which` has `shutil.which`'s signature; `cmux` is the cmux program the
    rest of cmux-work would use. Nothing here installs or changes anything.
    """
    return [
        _check_macos(platform),
        _check_python(),
        _check_git(run, which),
        _check_cmux(run, cmux),
        _check_claude(run, which),
    ]


def as_line(requirement: Requirement) -> Line:
    """The report line for `requirement`; a warning carries the words `version differs`."""
    name, detail, hint = (clean(text) for text in
                          (requirement.name, requirement.detail, requirement.hint))
    if requirement.status == "missing":
        return Line("missing", f"{name} is missing: {hint}")
    found = f"{name} {detail}" if detail else name
    if requirement.status == "warning":
        return Line("warning", f"{found} (version differs: {hint})")
    return Line(requirement.status, found)


def path_python_ok(run, which) -> bool:
    """Whether the `python3` on `PATH` is 3.14 or newer, asked of that Python itself."""
    python3 = which("python3")
    if not python3:
        return False
    return run([python3, "-c", _PYTHON_CHECK]).code == 0


def install_git(run, which, *, dry_run: bool) -> Line:
    """Install git with Homebrew; Homebrew itself is never installed here.

    Called only after a yes or `--install-missing`. A dry run says what it
    would do and runs nothing.
    """
    brew = which("brew")
    if not brew:
        return Line("failed", "Homebrew is not installed; see https://brew.sh")
    if dry_run:
        return Line("would", "install git with Homebrew")
    result = run([brew, "install", "git"], timeout=_BREW_INSTALL_TIMEOUT)
    if result.code != 0:
        return Line("failed", f"brew install git failed (exit {result.code})")
    return Line("done", "installed git with Homebrew")


def _check_macos(platform: str) -> Requirement:
    if platform == "darwin":
        return Requirement("macOS", "ok", "", "")
    return Requirement("macOS", "missing", "", "cmux-work needs macOS")


def _check_python() -> Requirement:
    # The entry script only starts this code on 3.14 or newer, so the running
    # interpreter always meets the requirement.
    version = "{}.{}.{}".format(*sys.version_info[:3])
    return Requirement("Python", "ok", version, "")


def _check_git(run, which) -> Requirement:
    missing = Requirement("git", "missing", "", _GIT_HINT)
    git = which("git")
    if not git:
        return missing
    if git == _APPLE_GIT and run(["xcode-select", "-p"]).code != 0:
        return missing
    result = run([git, "--version"])
    if result.code != 0:
        return missing
    return Requirement("git", "ok", _version(_GIT_VERSION, result.out), "")


def _check_cmux(run, cmux: Path) -> Requirement:
    if not (cmux.is_file() and os.access(cmux, os.X_OK)):
        return Requirement("cmux", "missing", "", _CMUX_HINT)
    result = run([str(cmux), "--version"])
    version = _version(_CMUX_VERSION, result.out) if result.code == 0 else _VERSION_UNKNOWN
    return _versioned("cmux", version, TESTED_CMUX)


def _check_claude(run, which) -> Requirement:
    claude = which("claude")
    if not claude:
        return Requirement("Claude Code", "missing", "", _CLAUDE_HINT)
    result = run([claude, "--version"])
    version = _version(_FIRST_WORD, result.out) if result.code == 0 else _VERSION_UNKNOWN
    return _versioned("Claude Code", version, TESTED_CLAUDE)


def _version(pattern: re.Pattern, output: str) -> str:
    """The version `pattern` finds at the start of `output`, cleaned; else `version unknown`."""
    match = pattern.match(output.strip())
    return clean(match.group(1)) if match else _VERSION_UNKNOWN


def _versioned(name: str, version: str, tested: str) -> Requirement:
    """`ok` for the tested version or an unreadable one; a warning for any other."""
    if version in (tested, _VERSION_UNKNOWN):
        return Requirement(name, "ok", version, "")
    return Requirement(name, "warning", version, f"built against {tested}")
