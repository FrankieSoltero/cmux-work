"""Every answer setup needs, taken from the flags or asked for (spec D5, D6, D9).

Each answer is settled by the same rules, in this order: an answer that
cannot be yes is no (git that is not missing, a folder that already exists);
a flag decides without asking; a question that does not apply is no; `--yes`
takes the default without asking; with no terminal the run stops; otherwise
the question is asked. A run whose every question is answered by a flag
therefore needs no terminal, and a run that would have to ask without one
stops before it has written or read anything.

This module asks and decides; it creates no file and runs no command.
"""
from dataclasses import dataclass
from pathlib import Path

from cmuxwork.setup.coderoot import resolve_code_root
from cmuxwork.setup.common import EXIT_FAIL, EXIT_USAGE, shown
from cmuxwork.setup.options import Options
from cmuxwork.setup.prompts import ask_code_root, ask_yes_no

NO_TERMINAL = "no terminal to ask on; pass --yes or answer every question with a flag"
NO_CODE_ROOT = "no usable code folder was given"

CREATE_QUESTION = "Create {folder}?"
GIT_QUESTION = "git is missing. Install it with Homebrew?"
PATH_QUESTION = "Add ~/.local/bin to PATH in {profile}?"
PALETTE_QUESTION = (
    "Add the cmux Command Palette entries (edits ~/.config/cmux/cmux.json, after a backup)?")
HOME_QUESTION = "Open Home now?"
# Written directly before the Home question, so the user knows what opening
# Home starts before saying yes.
HOME_NOTICE = (
    "Every session cmux-work starts runs in Claude Code's auto mode.\n"
    "The master's rules are in README.md under \"What it may and may not do\".")


@dataclass(frozen=True)
class Facts:
    """What setup found out about the machine before asking anything.

    `home_ready` means neither cmux nor Claude Code is missing; `interactive`
    means stdin is a terminal.
    """
    home: Path
    current_code_root: Path
    git_missing: bool
    path_has_bin: bool
    profile: Path | None
    in_cmux: bool
    home_ready: bool
    interactive: bool


@dataclass(frozen=True)
class Answers:
    """Every decision the wizard acts on; each bool is a yes or a no."""
    code_root: Path
    create_folder: bool
    install_git: bool
    fix_path: bool
    palette: bool
    open_home: bool


class Stop(Exception):
    """Setup cannot go on: `message` says why and `code` is the exit code to use."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _decide(flag: bool | None, applies: bool, yes: bool, interactive: bool, ask) -> bool:
    """One yes/no answer by the rules in the module docstring, after any forced no.

    `ask` is called with no arguments only when the question must be asked.
    """
    if flag is not None:
        return flag
    if not applies or yes:
        return False
    if not interactive:
        raise Stop(EXIT_USAGE, NO_TERMINAL)
    return ask()


def _code_root(options: Options, facts: Facts, stdin, stdout) -> Path:
    """The code folder: from `--code-root`, the current one with `--yes`, or asked."""
    if options.code_root is not None:
        try:
            return resolve_code_root(options.code_root, facts.home)
        except ValueError as exc:
            raise Stop(EXIT_USAGE, str(exc)) from None
    if options.yes:
        return facts.current_code_root
    if not facts.interactive:
        raise Stop(EXIT_USAGE, NO_TERMINAL)
    chosen = ask_code_root(facts.current_code_root, facts.home, stdin, stdout)
    if chosen is None:
        raise Stop(EXIT_FAIL, NO_CODE_ROOT)
    return chosen


def collect(options: Options, facts: Facts, stdin, stdout) -> Answers:
    """Settle every answer from `options`, asking on `stdin`/`stdout` only when needed.

    The questions come in a fixed order: code folder, creating it, git, PATH,
    palette, then `HOME_NOTICE` and Home. Raises Stop with EXIT_USAGE for an
    unusable `--code-root` or for a question that would need a terminal there
    is not, and with EXIT_FAIL when no usable code folder was typed.
    """
    yes, interactive = options.yes, facts.interactive

    def asked(question: str):
        return lambda: ask_yes_no(question, stdin, stdout)

    code_root = _code_root(options, facts, stdin, stdout)

    # Naming the folder with --code-root is the yes to creating it (D5, D6);
    # with --yes alone nothing was named, so a missing folder stays missing.
    # Something other than a folder in its place is not a folder that exists:
    # the step that creates it reports what is in the way.
    named = True if options.code_root is not None else None
    create_folder = not code_root.is_dir() and _decide(
        named, True, yes, interactive,
        asked(CREATE_QUESTION.format(folder=shown(code_root, facts.home))))

    install_git = facts.git_missing and _decide(
        options.install_missing, True, yes, interactive, asked(GIT_QUESTION))

    # A profile of None means setup found no shell profile it could edit.
    path_applies = not facts.path_has_bin and facts.profile is not None
    profile = shown(facts.profile, facts.home) if facts.profile is not None else ""
    fix_path = _decide(options.fix_path, path_applies, yes, interactive,
                       asked(PATH_QUESTION.format(profile=profile)))

    palette = _decide(options.palette, True, yes, interactive, asked(PALETTE_QUESTION))

    def ask_home() -> bool:
        stdout.write(HOME_NOTICE + "\n")
        return ask_yes_no(HOME_QUESTION, stdin, stdout)

    open_home = _decide(options.open_home, facts.in_cmux and facts.home_ready,
                        yes, interactive, ask_home)

    return Answers(code_root=code_root, create_folder=create_folder,
                   install_git=install_git, fix_path=fix_path, palette=palette,
                   open_home=open_home)
