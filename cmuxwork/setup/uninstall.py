"""`./setup --uninstall`: take out what setup put in, and say how to undo the rest (spec D10).

The two commands go through `install.sh --uninstall` and the PATH block comes
out of the shell profile. Everything else is only printed: `cmux.json` is not
restored from a backup, because it may have been edited since; the Homebrew
packages stay, because something else may use them; and cmux-work's own state
in `~/.config/cmux-work` is not deleted. For each, a line gives the command
that does it by hand.
"""
import shlex
from pathlib import Path

from cmuxwork.setup import cmuxfile, commands, shellprofile
from cmuxwork.setup.common import EXIT_FAIL, EXIT_OK, Line, clean, shown

_RESTORE_HEADING = "cmux.json was not restored; to restore a backup run:"
_RELOAD = "cmux reload-config"
_HOMEBREW_NOTE = (
    "Homebrew packages stay; if setup installed Python 3.14 or git, remove them with: "
    "brew uninstall python@3.14 git"
)
_STATE_NOTE = "cmux-work's own state stays in ~/.config/cmux-work; remove it with: rm -rf ~/.config/cmux-work"


def uninstall(repo: Path, home: Path, shell: str, run, *, dry_run: bool) -> tuple[list[Line], int]:
    """Remove the commands and the PATH line, then list the backups and the notes.

    `repo` is passed to `install.sh --uninstall` unchanged, since its checks
    compare a symlink's target with a path inside it as written. `shell` is
    the login shell's path; a shell with no profile setup edits (fish, or
    none known) gets no PATH line. A failed step does not stop the later
    ones, which only print; any `failed` line gives exit code 1. With
    `dry_run` nothing is changed or run.
    """
    lines = list(commands.uninstall_commands(repo, home, run, dry_run=dry_run))
    profile = shellprofile.profile_for(shell, home)
    if profile is not None:
        lines.append(shellprofile.remove_path_line(profile, home, dry_run=dry_run))
    lines.extend(_backup_lines(home))
    lines.append(Line("skipped", _HOMEBREW_NOTE))
    lines.append(Line("skipped", _STATE_NOTE))
    code = EXIT_FAIL if any(line.status == "failed" for line in lines) else EXIT_OK
    return lines, code


def _backup_lines(home: Path) -> list[Line]:
    """For the `cmux.json` backups setup made: a heading, a `cp` per backup and the reload; else nothing.

    The backup's name is quoted for the shell, since anyone can put a file
    with a matching name in that folder and the line is meant to be copied
    into a terminal. The folder stays unquoted, so its `~` still expands.
    """
    cmux_json = home / ".config" / "cmux" / "cmux.json"
    found = cmuxfile.list_backups(cmux_json)
    if not found:
        return []
    target = shown(cmux_json, home)
    copies = [
        Line("skipped", clean(f"cp {shown(path.parent, home)}/{shlex.quote(path.name)} {target}"))
        for path in found
    ]
    return [Line("skipped", _RESTORE_HEADING), *copies, Line("skipped", _RELOAD)]
