"""The flags `./setup` accepts, read into an `Options` value.

Each optional answer has a flag that answers yes and a `--no-…` flag that
answers no without asking (D6); an answer no flag gave stays None so the
wizard knows to ask. Nothing here checks a path or touches a file: the code
folder is kept as typed and checked by the step that uses it.
"""
from dataclasses import dataclass

from cmuxwork.setup.common import clean

USAGE = (
    "usage: setup [--code-root PATH] [--palette | --no-palette]\n"
    "             [--fix-path | --no-fix-path] [--open-home | --no-open-home]\n"
    "             [--install-missing | --no-install-missing] [--yes] [--dry-run]\n"
    "       setup --uninstall [--dry-run]"
)

# The answer each yes flag gives; its `--no-…` form gives the opposite.
_ANSWER_FLAGS = {
    "--palette": "palette",
    "--fix-path": "fix_path",
    "--open-home": "open_home",
    "--install-missing": "install_missing",
}
_CODE_ROOT = "--code-root"
# The only flags that may be given with `--uninstall`.
_UNINSTALL_FLAGS = ("--uninstall", "--dry-run")


@dataclass(frozen=True)
class Options:
    """What the command line said; None means "not answered by a flag"."""
    code_root: str | None
    palette: bool | None
    fix_path: bool | None
    open_home: bool | None
    install_missing: bool | None
    yes: bool
    dry_run: bool
    uninstall: bool


def _no_form(flag: str) -> str:
    return "--no-" + flag[2:]


def _usage_error(message: str) -> ValueError:
    """A ValueError whose message is one printable line.

    The message can quote an argument the user typed; cleaned, an escape or
    newline in it cannot drive the terminal or add a line to the output.
    """
    return ValueError(clean(message))


def parse_args(argv: list[str]) -> Options:
    """Read `argv` (the arguments after the program name) into an `Options`.

    Giving the same flag twice is accepted; a later `--code-root` replaces an
    earlier one. Raises ValueError, naming the offending argument in one
    printable line, for an unknown flag, a positional argument, `--code-root`
    without a path, a flag given with its `--no-…` form, and `--uninstall`
    with any flag other than `--dry-run`.
    """
    answers: dict[str, bool] = {}
    given: list[str] = []   # every flag as typed, to name it in an error
    code_root = None
    yes = dry_run = uninstall = False
    no_flags = {_no_form(flag): field for flag, field in _ANSWER_FLAGS.items()}

    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        if arg in _ANSWER_FLAGS:
            answers.setdefault(arg, True)
        elif arg in no_flags:
            answers.setdefault(arg, False)
        elif arg == "--yes":
            yes = True
        elif arg == "--dry-run":
            dry_run = True
        elif arg == "--uninstall":
            uninstall = True
        elif arg == _CODE_ROOT or arg.startswith(_CODE_ROOT + "="):
            if arg == _CODE_ROOT:
                # A next argument that starts with `-` is another flag, not a path.
                value = argv[index] if index < len(argv) else ""
                if value.startswith("-"):
                    value = ""
                else:
                    index += 1
            else:
                value = arg[len(_CODE_ROOT) + 1:]
            if not value:
                raise _usage_error(f"{_CODE_ROOT} needs a path")
            code_root = value
        elif arg.startswith("-"):
            raise _usage_error(f"unknown option {arg}")
        else:
            raise _usage_error(f"unexpected argument {arg}")
        given.append(arg)

    for flag in _ANSWER_FLAGS:
        if flag in answers and _no_form(flag) in answers:
            raise _usage_error(f"{flag} and {_no_form(flag)} cannot be used together")

    if uninstall:
        for arg in given:
            if arg not in _UNINSTALL_FLAGS:
                raise _usage_error(f"--uninstall cannot be used with {arg}")

    fields = {field: None for field in _ANSWER_FLAGS.values()}
    for flag, answer in answers.items():
        fields[_ANSWER_FLAGS.get(flag) or no_flags[flag]] = answer
    return Options(code_root=code_root, yes=yes, dry_run=dry_run,
                   uninstall=uninstall, **fields)
