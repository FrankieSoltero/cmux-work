"""Putting the `cmux-work` and `work-status` commands into `~/.local/bin`, and taking them out.

When the `python3` on `PATH` is new enough, `install.sh` makes its usual
symlinks. When it is older but a newer Python was found, each command becomes
a small wrapper script that names that Python by its full path, because a
symlink would start the old one and only print "needs Python 3.14". The
wrapper carries `WRAPPER_MARKER` on its second line so that both this module
and `install.sh --uninstall` can tell it from a file someone else put there.
"""
import os
import shlex
import tempfile
from pathlib import Path

from cmuxwork.setup.common import Line, Result, clean, shown

BIN_NAMES = ("cmux-work", "work-status")
WRAPPER_MARKER = "# cmux-work launcher (made by setup)"

_BOTH = "cmux-work and work-status"
_WRAPPER_MODE = 0o755
# Enough of a file to hold a wrapper's first two lines; a foreign file is
# never read whole just to learn that it is not ours.
_HEAD_BYTES = 4096


def install_commands(repo: Path, home: Path, python: Path | None, run, *, dry_run: bool) -> list[Line]:
    """Install the two commands: symlinks through `install.sh` when `python` is None, else wrappers.

    A wrapper replaces only what cmux-work made itself (a symlink to the
    repo's own script, or an earlier wrapper); if either place holds anything
    else, neither wrapper is written. Before the symlink form, a wrapper an
    earlier run wrote is taken out, since `install.sh` refuses any regular
    file in its way; a file that is not ours stays for `install.sh` to refuse.
    A dry run reports what it would do and changes nothing, but still
    reports a place it would refuse to touch.
    """
    bindir = home / ".local" / "bin"
    where = shown(bindir, home)
    if python is None:
        if dry_run:
            return [Line("would", f"install {_BOTH} into {where}")]
        for name in BIN_NAMES:
            target = bindir / name
            if target.is_symlink() or not _is_ours(target, repo / "bin" / name):
                continue
            try:
                target.unlink()
            except OSError as exc:
                return [Line("failed", f"could not remove the old {clean(shown(target, home))}: "
                                       f"{clean(exc.strerror or str(exc))}")]
        result = run([str(repo / "install.sh")])
        if result.code != 0:
            return [_script_failed(result)]
        return [Line("done", f"installed {_BOTH} into {where}")]

    for name in BIN_NAMES:
        target = bindir / name
        if os.path.lexists(target) and not _is_ours(target, repo / "bin" / name):
            return [Line("failed", f"{clean(shown(target, home))} exists and is not cmux-work's; not touching it")]
    with_python = f"(run with {clean(shown(python, home))})"
    if dry_run:
        return [Line("would", f"install {_BOTH} into {where} {with_python}")]
    try:
        bindir.mkdir(parents=True, exist_ok=True)
        for name in BIN_NAMES:
            _write_wrapper(bindir / name, python, repo / "bin" / name)
    except OSError as exc:
        return [Line("failed", f"could not write the commands into {where}: {clean(exc.strerror or str(exc))}")]
    return [Line("done", f"installed {_BOTH} into {where} {with_python}")]


def uninstall_commands(repo: Path, home: Path, run, *, dry_run: bool) -> list[Line]:
    """Remove the two commands with `install.sh --uninstall`, which knows both the symlinks and the wrappers."""
    where = shown(home / ".local" / "bin", home)
    if dry_run:
        return [Line("would", f"remove {_BOTH} from {where}")]
    result = run([str(repo / "install.sh"), "--uninstall"])
    if result.code != 0:
        return [_script_failed(result)]
    return [Line("done", f"removed {_BOTH} from {where}")]


def _script_failed(result: Result) -> Line:
    """A `failed` line for an `install.sh` run, carrying what the script said on stderr."""
    detail = clean(result.err.strip())
    text = f"install.sh failed (exit {result.code})"
    return Line("failed", f"{text}: {detail}" if detail else text)


def _is_ours(target: Path, script: Path) -> bool:
    """Whether `target` is something cmux-work made: a symlink to `script`, or a marked wrapper.

    Mirrors `install.sh --uninstall`: the link is compared as written, and a
    wrapper is a regular file whose second line is exactly the marker.
    """
    if target.is_symlink():
        return os.readlink(target) == str(script)
    if not target.is_file():
        return False
    try:
        with target.open("rb") as handle:
            head = handle.read(_HEAD_BYTES)
    except OSError:
        return False
    lines = head.split(b"\n")
    # The second line counts only when it is whole: ended by a newline, or by
    # the end of a file shorter than what was read.
    second_is_whole = len(lines) > 2 or len(head) < _HEAD_BYTES
    return len(lines) > 1 and second_is_whole and lines[1] == WRAPPER_MARKER.encode()


def _write_wrapper(target: Path, python: Path, script: Path) -> None:
    """Write the wrapper for one command, replacing whatever is at `target` in one step.

    The file is written beside `target` and renamed over it, so a failure
    part way never leaves a half-written command, and a symlink in the way is
    replaced rather than followed.
    """
    text = f'#!/bin/sh\n{WRAPPER_MARKER}\nexec {shlex.quote(str(python))} {shlex.quote(str(script))} "$@"\n'
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temp, _WRAPPER_MODE)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
