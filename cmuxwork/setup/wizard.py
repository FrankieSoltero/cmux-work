"""The setup wizard: check, ask, run the chosen steps and say what comes next (spec D2 to D11).

`main` reads the flags and refuses to run as root. With `--uninstall` it
hands over to `uninstall.uninstall`. Otherwise it prints one line per
requirement, settles every answer (asking only when it must), runs the steps
in a fixed order (git, the commands, the code folder, the PATH line, the
palette entries, Home) and ends with the `Next:` block. The first step that
fails stops the run: nothing after it runs, and the exit code is 1.

Everything the wizard reads or runs comes in through `main`'s arguments, so
tests pass a fake command runner, `which`, environment, streams and home.
"""
import os
import shutil
import sys
import time
from pathlib import Path

from cmuxwork import config
from cmuxwork.setup import (answers, cmuxfile, coderoot, commands, common, requirements,
                            shellprofile, uninstall)
from cmuxwork.setup.common import EXIT_FAIL, EXIT_MISSING, EXIT_OK, EXIT_USAGE, Line, clean, shown
from cmuxwork.setup.options import USAGE, parse_args
from cmuxwork.setup.prompts import format_line, use_colour

DRY_RUN_NOTICE = "dry run: nothing will be changed"
ROOT_ERROR = "setup: do not run setup as root"
INTERRUPTED = "setup: interrupted"
# The exit code a shell gives a program stopped by Ctrl-C (128 + SIGINT).
EXIT_INTERRUPTED = 130

NEXT_HEADING = "Next:"
NEXT_FAILED = "a step failed; ./setup --uninstall removes what was installed"
NEXT_MISSING = "install what is missing above, then run ./setup again"
NEXT_NEW_TERMINAL = "open a new terminal so cmux-work is on your PATH"
NEXT_RUN = "open a cmux terminal and run: cmux-work"
NEXT_UNDO = "to undo: ./setup --uninstall"

# Printed before the Homebrew install of git, which can run for many minutes
# with nothing else on the screen.
GIT_INSTALLING = "installing git with Homebrew; this can take a few minutes"
FOLDER_MISSING = "{folder} does not exist yet"
PATH_ALREADY_SET = "~/.local/bin is already on your PATH"
PATH_BY_HAND = "add this line to your shell profile: {line}"
# When the PATH step does not run and ~/.local/bin is not on PATH, the
# `Next:` advice to run cmux-work would end in "command not found".
PATH_NOT_FOUND = ("~/.local/bin is not on your PATH, so cmux-work will not be found; "
                  "run ./setup --fix-path, or open a new terminal if your shell profile already adds it")
# For a shell with no profile setup can edit, where --fix-path cannot help.
PATH_NOT_FOUND_BY_HAND = ("~/.local/bin is not on your PATH, so cmux-work will not be found; "
                          "add ~/.local/bin to your PATH in your shell's startup file")
HOME_OUTSIDE_CMUX = "run cmux-work home in a cmux terminal"
HOME_NOT_READY = "Home needs cmux and Claude Code; install them, then run cmux-work home"
HOME_WOULD = "open Home"
HOME_DONE = "opened Home"

# The names `requirements.check_all` gives its results.
_MACOS, _GIT = "macOS", "git"
_HOME_NEEDS = ("cmux", "Claude Code")

_HOME_TIMEOUT = 120
# Set inside the temporary workspaces cmux-work opens; Home started from one
# would take itself for one of them.
_HOME_DROP_ENV = ("CMUX_WORK_EPHEMERAL",)


def main(argv: list[str] | None = None, *, run=common.run_command, env=None, stdin=None,
         stdout=None, stderr=None, home: Path | None = None, repo: Path | None = None,
         which=shutil.which, platform: str | None = None, euid: int | None = None,
         python: Path | None = None, now=time.time) -> int:
    """Run setup with `argv` (the arguments after the program name) and return its exit code.

    Each argument left as None is the real thing: `sys.argv[1:]`,
    `os.environ`, the standard streams, the home folder, this checkout,
    `sys.platform`, the effective user id and the running Python.
    """
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    home = Path.home() if home is None else home
    repo = common.repo_root() if repo is None else repo
    platform = sys.platform if platform is None else platform
    euid = os.geteuid() if euid is None else euid
    python = Path(sys.executable) if python is None else python

    # Before the arguments are even read: as root nothing at all is done.
    if euid == 0:
        stderr.write(ROOT_ERROR + "\n")
        return EXIT_FAIL
    # Ctrl-C at a question or in a step ends the run with a plain message,
    # not a traceback, and the exit code a shell gives an interrupted program.
    try:
        try:
            options = parse_args(argv)
        except ValueError as exc:
            stderr.write(f"setup: {clean(str(exc))}\n{USAGE}\n")
            return EXIT_USAGE

        out = _Printer(stdout, use_colour(stdout, env))
        if options.dry_run:
            out.text(DRY_RUN_NOTICE)
        if options.uninstall:
            lines, code = uninstall.uninstall(repo, home, env.get("SHELL", ""), run,
                                              dry_run=options.dry_run)
            out.lines(lines)
            return code

        cmux = config.cmux_bin()
        found = requirements.check_all(run, platform=platform, which=which, cmux=cmux)
        out.lines([requirements.as_line(requirement) for requirement in found])
        if _missing(found, _MACOS):
            return EXIT_MISSING

        shell = env.get("SHELL", "")
        facts = answers.Facts(
            home=home,
            current_code_root=coderoot.current_code_root(home),
            git_missing=_missing(found, _GIT),
            path_has_bin=shellprofile.path_has_bin(home, env.get("PATH", "")),
            profile=shellprofile.profile_for(shell, home),
            in_cmux=bool(env.get("CMUX_WORKSPACE_ID")),
            home_ready=not any(_missing(found, name) for name in _HOME_NEEDS),
            interactive=_is_terminal(stdin),
        )
        try:
            chosen = answers.collect(options, facts, _AnswerReader(stdin, stdout), stdout)
        except answers.Stop as stop:
            stdout.flush()
            stderr.write(f"setup: {clean(stop.message)}\n")
            return stop.code

        steps = _Steps(chosen, facts, found, run=run, which=which, platform=platform, home=home,
                       repo=repo, python=python, cmux=cmux, now=now, dry_run=options.dry_run)
        failed = steps.run_all(out)
        missing = any(requirement.status == "missing" for requirement in steps.found)
        out.text(NEXT_HEADING)
        for text in _next_lines(failed=failed, missing=missing, path_added=steps.path_added):
            out.text(f"  {text}")
        if failed:
            return EXIT_FAIL
        return EXIT_MISSING if missing else EXIT_OK
    except KeyboardInterrupt:
        stdout.flush()
        stderr.write("\n" + INTERRUPTED + "\n")
        return EXIT_INTERRUPTED


class _Steps:
    """The install steps in their fixed order, and what they learned on the way.

    `found` is the latest requirement check (the git step checks again after
    an install); `path_added` is whether the PATH line was really written.
    """

    def __init__(self, chosen: answers.Answers, facts: answers.Facts, found, *, run, which,
                 platform: str, home: Path, repo: Path, python: Path, cmux: Path, now,
                 dry_run: bool):
        self.chosen, self.facts, self.found = chosen, facts, found
        self.run, self.which, self.platform = run, which, platform
        self.home, self.repo, self.python, self.cmux = home, repo, python, cmux
        self.now, self.dry_run = now, dry_run
        self.path_added = False
        # Set by `run_all`, for a step that must say something before it ends.
        self._out: "_Printer | None" = None

    def run_all(self, out: "_Printer") -> bool:
        """Run and print each step in order; stop after the first `failed` line. True if one failed."""
        self._out = out
        for step in (self._git, self._commands, self._code_folder, self._path_line,
                     self._palette, self._home):
            lines = step()
            out.lines(lines)
            if any(line.status == "failed" for line in lines):
                return True
        return False

    def _git(self) -> list[Line]:
        if not self.chosen.install_git:
            return []
        # Only when the install will really start: without Homebrew,
        # `install_git` fails at once and installs nothing.
        if not self.dry_run and self.which("brew"):
            self._out.text(GIT_INSTALLING)
        line = requirements.install_git(self.run, self.which, dry_run=self.dry_run)
        if line.status != "failed":
            # Look again: Homebrew's git may be somewhere PATH does not reach.
            self.found = requirements.check_all(self.run, platform=self.platform,
                                                which=self.which, cmux=self.cmux)
        return [line]

    def _commands(self) -> list[Line]:
        # Symlinks only work when the python3 on PATH is new enough; else
        # each command names the Python setup is running on.
        ok = requirements.path_python_ok(self.run, self.which)
        return commands.install_commands(self.repo, self.home, None if ok else self.python,
                                         self.run, dry_run=self.dry_run)

    def _code_folder(self) -> list[Line]:
        folder = self.chosen.code_root
        lines = []
        if self.chosen.create_folder:
            lines.append(coderoot.ensure_folder(folder, self.home, dry_run=self.dry_run))
            if lines[-1].status == "failed":
                return lines
        elif not folder.is_dir():
            lines.append(Line("warning", FOLDER_MISSING.format(folder=clean(shown(folder, self.home)))))
        lines.append(coderoot.write_code_root(folder, self.home, dry_run=self.dry_run))
        return lines

    def _path_line(self) -> list[Line]:
        if not self.chosen.fix_path:
            if self.facts.path_has_bin:
                return []
            if self.facts.profile is None:
                return [Line("warning", PATH_NOT_FOUND_BY_HAND)]
            return [Line("warning", PATH_NOT_FOUND)]
        if self.facts.path_has_bin:
            return [Line("skipped", PATH_ALREADY_SET)]
        if self.facts.profile is None:
            return [Line("warning", PATH_BY_HAND.format(line=shellprofile.PATH_LINE))]
        line = shellprofile.add_path_line(self.facts.profile, self.home, dry_run=self.dry_run)
        self.path_added = line.status == "done"
        return [line]

    def _palette(self) -> list[Line]:
        if not self.chosen.palette:
            return []
        return cmuxfile.apply(self.home / ".config" / "cmux" / "cmux.json", self.home,
                              shown(self.chosen.code_root, self.home), self.run,
                              cmux=self.cmux, in_cmux=self.facts.in_cmux, now=self.now(),
                              dry_run=self.dry_run)

    def _home(self) -> list[Line]:
        if not self.chosen.open_home:
            return []
        if not self.facts.in_cmux:
            return [Line("skipped", HOME_OUTSIDE_CMUX)]
        if not self.facts.home_ready:
            return [Line("skipped", HOME_NOT_READY)]
        if self.dry_run:
            return [Line("would", HOME_WOULD)]
        result = self.run([str(self.home / ".local" / "bin" / "cmux-work"), "home"],
                          drop_env=_HOME_DROP_ENV, timeout=_HOME_TIMEOUT)
        if result.code == 0:
            return [Line("done", HOME_DONE)]
        detail = clean(result.err.strip())
        text = f"cmux-work home failed (exit {result.code})"
        return [Line("failed", f"{text}: {detail}" if detail else text)]


class _Printer:
    """Writes setup's report to `stdout`, one line at a time, flushed as it goes."""

    def __init__(self, stdout, colour: bool):
        self._stdout = stdout
        self._colour = colour

    def text(self, text: str) -> None:
        self._stdout.write(text + "\n")
        self._stdout.flush()

    def lines(self, lines: list[Line]) -> None:
        for line in lines:
            self._stdout.write(format_line(line, colour=self._colour) + "\n")
        self._stdout.flush()


class _AnswerReader:
    """`stdin` for the questions, which ends the prompt's line when the answer did not.

    On a terminal the Enter that ends an answer moves to the next line. At end
    of input nothing does, so the next question or report line would follow
    the prompt on the same line; a newline is written to `stdout` instead.
    """

    def __init__(self, stdin, stdout):
        self._stdin = stdin
        self._stdout = stdout

    def readline(self, *args) -> str:
        answer = self._stdin.readline(*args)
        if not answer.endswith("\n"):
            self._stdout.write("\n")
        return answer


def _missing(found, name: str) -> bool:
    """Whether the requirement called `name` is `missing` in `found`."""
    return any(requirement.name == name and requirement.status == "missing" for requirement in found)


def _is_terminal(stream) -> bool:
    """Whether `stream` is a terminal; a missing or closed stream is not."""
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _next_lines(*, failed: bool, missing: bool, path_added: bool) -> list[str]:
    """The lines under `Next:`, each only when its condition holds."""
    lines = []
    if failed:
        lines.append(NEXT_FAILED)
    if missing:
        lines.append(NEXT_MISSING)
    if path_added:
        lines.append(NEXT_NEW_TERMINAL)
    if not failed:
        lines.extend((NEXT_RUN, NEXT_UNDO))
    return lines
