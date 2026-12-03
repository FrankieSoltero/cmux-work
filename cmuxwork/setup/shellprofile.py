"""The line in the shell profile that puts `~/.local/bin` on `PATH`, and its removal.

Setup only ever appends to the profile, as a blank line, `PATH_MARKER` and
`PATH_LINE`, and `./setup --uninstall` takes exactly those lines out again, so
no backup is taken. The profile is read and written as bytes, so nothing in it
is re-encoded, and it is opened in place rather than replaced by another file:
a profile that is a symlink (as dotfile managers make them) stays one.
"""
import os
from pathlib import Path, PurePosixPath

from cmuxwork.setup.common import Line, clean, shown

PATH_MARKER = "# Added by cmux-work setup"
PATH_LINE = 'export PATH="$HOME/.local/bin:$PATH"'

_MARKER = PATH_MARKER.encode()
_EXPORT = PATH_LINE.encode()
# The bytes `add_path_line` appends; the leading blank line keeps the block
# apart from whatever the profile ended with.
_BLOCK = b"\n" + _MARKER + b"\n" + _EXPORT + b"\n"

# The profile a new terminal's shell reads, by the shell's program name. Any
# other shell gets no edit: setup prints the line to add instead (D8).
_PROFILES = {"zsh": ".zshrc", "bash": ".bash_profile"}


def path_has_bin(home: Path, path_value: str) -> bool:
    """True when `path_value` (a `PATH`) has `<home>/.local/bin` as one of its entries.

    An entry with a trailing `/` names the same folder, so it counts too.
    """
    wanted = str(home / ".local" / "bin")
    return any(entry.rstrip("/") == wanted for entry in path_value.split(os.pathsep))


def profile_for(shell: str, home: Path) -> Path | None:
    """The profile in `home` to edit for the login shell at path `shell`, or None for any other shell."""
    name = _PROFILES.get(PurePosixPath(shell).name)
    return home / name if name else None


def add_path_line(profile: Path, home: Path, *, dry_run: bool) -> Line:
    """Append the PATH block to `profile`, creating the file if it is missing.

    A profile that already has the marker line is left alone. Every earlier
    byte is kept; when the last line has no newline, one is added first so
    the block starts on its own line. The block goes in with a single write
    in append mode, so a failure leaves the earlier bytes as they were. A
    file that cannot be read or written gives a `failed` line, never an
    exception.
    """
    where = clean(shown(profile, home))
    try:
        content = profile.read_bytes()
    except FileNotFoundError:
        content = b""
    except OSError as exc:
        return Line("failed", f"cannot read {where}: {_reason(exc)}")
    if _marker_indexes(_lines(content)):
        return Line("skipped", f"{where} already has the PATH line")
    if dry_run:
        return Line("would", f"would add ~/.local/bin to PATH in {where}")
    newline_first = b"\n" if content and not content.endswith(b"\n") else b""
    try:
        with open(profile, "ab") as file:
            file.write(newline_first + _BLOCK)
    except OSError as exc:
        return Line("failed", f"cannot write {where}: {_reason(exc)}")
    return Line("done", f"added ~/.local/bin to PATH in {where}")


def remove_path_line(profile: Path, home: Path, *, dry_run: bool) -> Line:
    """Take the PATH block that `add_path_line` wrote back out of `profile`.

    Each marker line goes, with the `PATH_LINE` after it and the blank line
    before it; every other byte stays. If any marker is not followed by
    `PATH_LINE`, the lines were edited by hand and nothing is removed, the
    marker included. The whole new text is worked out first and only then
    written over the file in place. A file that cannot be read or written
    gives a `failed` line, never an exception.
    """
    where = clean(shown(profile, home))
    try:
        content = profile.read_bytes()
    except FileNotFoundError:
        return Line("skipped", f"{where} does not exist; no PATH line to remove")
    except OSError as exc:
        return Line("failed", f"cannot read {where}: {_reason(exc)}")
    lines = _lines(content)
    markers = _marker_indexes(lines)
    if not markers:
        return Line("skipped", f"{where} has no PATH line from setup")
    if any(i + 1 >= len(lines) or _bare(lines[i + 1]) != _EXPORT for i in markers):
        return Line("skipped", f"the PATH lines in {where} were changed by hand; left as they are")
    if dry_run:
        return Line("would", f"would remove the PATH line from {where}")
    dropped = set()
    for i in markers:
        dropped.update((i, i + 1))
        if i > 0 and lines[i - 1] == b"\n" and i - 1 not in dropped:
            dropped.add(i - 1)
    new_content = b"".join(line for i, line in enumerate(lines) if i not in dropped)
    try:
        # "r+b" writes into the existing file (through a symlink, too), and
        # the new text is never longer, so truncating after it ends the file.
        with open(profile, "r+b") as file:
            file.write(new_content)
            file.truncate()
    except OSError as exc:
        return Line("failed", f"cannot write {where}: {_reason(exc)}")
    return Line("done", f"removed the PATH line from {where}")


def _lines(content: bytes) -> list[bytes]:
    """`content` split after each `\\n`, each piece keeping it, so joining them gives `content` back.

    Only `\\n` ends a line, as it does for the shell; a `\\r` stays part of its line.
    """
    pieces = content.split(b"\n")
    lines = [piece + b"\n" for piece in pieces[:-1]]
    if pieces[-1]:
        lines.append(pieces[-1])
    return lines


def _bare(line: bytes) -> bytes:
    """`line` without its ending `\\n`."""
    return line.removesuffix(b"\n")


def _marker_indexes(lines: list[bytes]) -> list[int]:
    """The positions of the lines that are exactly `PATH_MARKER`."""
    return [i for i, line in enumerate(lines) if _bare(line) == _MARKER]


def _reason(exc: OSError) -> str:
    """Why an OS call failed, fit to print."""
    return clean(exc.strerror or str(exc))
