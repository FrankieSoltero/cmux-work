"""Adding the palette entries to cmux's `cmux.json` on disk (spec D7, steps 1 and 5; D10).

`cmuxjson.plan_edit` works out the new text; this module reads the file,
backs it up, writes the edit, asks cmux to check it and reloads cmux.

The user's file is never left half-changed: an existing file is copied to a
backup beside it (and the copy compared with what was read) before anything
else, the new text goes to a temporary file in the same folder that then
takes the file's place with `os.replace`, and an edit cmux rejects is put
back at once. An edit cmux could not check (it was not reachable) is kept,
because it has already passed `plan_edit`'s own parse, the backup exists and
the printed manual checks ask for a look in cmux.

Dotfile managers often make cmux.json a symlink to a file elsewhere. Every
write goes to the file the link points at (in that file's folder), so the
link stays a link and the user's dotfile gets the edit. What is printed, and
where the backup goes, stay the path as the user knows it.
"""
import os
import stat
import tempfile
import time
from pathlib import Path

from cmuxwork.setup import cmuxjson
from cmuxwork.setup.common import COMMAND_MISSING, COMMAND_TIMEOUT, Line, clean, shown

# The caution `config/README.md` gives about the entries, printed after an edit.
CAUTION = "not confirmed: on cmux 0.64.4 these entries were never seen to run their command from the palette"

# A heading, then the four manual checks of `config/README.md`.
CHECKS = (
    "check by hand in cmux:",
    "the Command Palette (cmd+shift+p) lists New session, Stop project and Home board, and shows no cmux.json Schema Error row",
    "New session opens a temporary workspace that shows the project picker",
    "Stop project opens a temporary workspace that shows the numbered list of open projects",
    "Home board focuses the pinned Home workspace, and its temporary workspace closes itself",
)

# What every backup's name starts with after the file's own name; `./setup
# --uninstall` finds the backups by it.
_BACKUP_TAG = ".bak-cmux-work-"

# What cmux prints to a caller outside a cmux terminal, where it cannot reach
# its socket: the check did not happen, so it says nothing about the file.
_NO_SOCKET = "Failed to write to socket"

_UNREADABLE = "the file cannot be read as UTF-8 text"


def backup(path: Path, now: float) -> Path:
    """Copy `path` to `<name>.bak-cmux-work-YYYYMMDD-HHMMSS` beside it and return the copy's path.

    The time is `now` in local time. If that name is taken, `-2`, `-3`, ... is
    appended, and the name is claimed with an exclusive create, so an
    existing file is never overwritten. The copy has the same bytes and mode
    as `path`. Raises `OSError` if `path` cannot be read or the copy cannot
    be written; a copy cut short is removed.
    """
    data = path.read_bytes()
    mode = stat.S_IMODE(path.stat().st_mode)
    stem = f"{path.name}{_BACKUP_TAG}{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}"
    number = 1
    while True:
        candidate = path.with_name(stem if number == 1 else f"{stem}-{number}")
        try:
            # Owner-only until the bytes are in, then the original's mode.
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            number += 1
            continue
        break
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            os.fchmod(file.fileno(), mode)
    except OSError:
        candidate.unlink(missing_ok=True)
        raise
    return candidate


def list_backups(path: Path) -> list[Path]:
    """The backups `backup` made of `path`, sorted by name; empty when there are none.

    A folder that does not exist or cannot be listed has none.
    """
    prefix = f"{path.name}{_BACKUP_TAG}"
    try:
        entries = list(path.parent.iterdir())
    except OSError:
        return []
    return sorted(entry for entry in entries if entry.name.startswith(prefix))


def apply(path: Path, home: Path, cwd: str, run, *, cmux: Path, in_cmux: bool,
          now: float, dry_run: bool) -> list[Line]:
    """Add the palette entries, whose `cwd` is `cwd`, to the cmux.json at `path`.

    Returns the report lines; never raises for a file that cannot be read or
    written. `cmux` is the cmux program, used to check the edited file and,
    when `in_cmux` (this is a cmux terminal), to reload cmux's configuration.
    `now` names the backup. With `dry_run` the file is read and nothing is
    written or run.

    When `path` is a symlink the edit is written to the file it points at,
    and a link to a file that does not exist is left alone: creating its
    target could put the file somewhere the user no longer keeps dotfiles.
    """
    where = clean(shown(path, home))
    target = Path(os.path.realpath(path))
    if path.is_symlink() and not path.exists():
        missing = clean(shown(target, home))
        return _manual(where, f"it is a link to {missing}, which does not exist", cwd)
    original, unreadable = _read(path)
    if unreadable:
        return _manual(where, _UNREADABLE, cwd)
    text = None if original is None else original.decode("utf-8")
    edit = cmuxjson.plan_edit(text, cwd)
    if edit.kind == "present":
        return [Line("ok", f"the palette entries are already in {where}")]
    if edit.kind in ("manual", "invalid"):
        return _manual(where, edit.reason, cwd)

    new_bytes = edit.new_text.encode("utf-8")
    if edit.kind == "create":
        if dry_run:
            return [Line("would", f"create {where} with the palette entries")]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _create(target, new_bytes)
        except OSError as exc:
            return [Line("failed", f"cannot create {where}: {_reason(exc)}")]
        first = Line("done", f"created {where} with the palette entries")
        saved, mode = None, None
    else:
        if dry_run:
            return [Line("would", f"add the palette entries to {where}, after a backup")]
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
            saved = backup(path, now)
            identical = saved.read_bytes() == original
        except OSError as exc:
            return [Line("failed", f"cannot back up {where}: {_reason(exc)}; nothing changed")]
        saved_where = clean(shown(saved, home))
        if not identical:
            return [Line("failed", f"the backup {saved_where} does not match {where}; nothing changed")]
        try:
            _replace(target, new_bytes, mode)
        except OSError as exc:
            return [Line("failed", f"cannot write {where}: {_reason(exc)}; it is as it was")]
        first = Line("done", f"added the palette entries to {where} (backup: {saved_where})")

    check = _check(run, cmux, target)
    if check is None:
        return [_put_back(target, original, mode, where, saved, home)]
    return [first, check, _reload(run, cmux, in_cmux), *_closing_lines()]


def _read(path: Path) -> tuple[bytes | None, bool]:
    """The bytes of `path` (None when there is no file), and whether it is unusable.

    A file that cannot be read, or whose bytes are not UTF-8, is unusable.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None, True
    return data, False


def _manual(where: str, reason: str, cwd: str) -> list[Line]:
    """Why the file is left alone, then the steps to add the entries by hand."""
    return [
        Line("skipped", f"not editing {where}: {reason}"),
        *[Line("warning", step) for step in cmuxjson.manual_steps(cwd)],
    ]


def _create(path: Path, data: bytes) -> None:
    """Write `data` as the new file `path`, which must not exist yet.

    A file cut short, by an error or by an interrupt such as Ctrl-C, is removed.
    """
    with open(path, "xb") as file:
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise


def _replace(path: Path, data: bytes, mode: int) -> None:
    """Make `path` hold `data` with permissions `mode`, all at once.

    The bytes go to a temporary file in the same folder, which then takes
    `path`'s place with `os.replace`; until then `path` is untouched, and a
    failure or an interrupt such as Ctrl-C removes the temporary file.
    """
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _check(run, cmux: Path, path: Path) -> Line | None:
    """cmux's own check of the edited file: an `ok` or `warning` line, or None when cmux rejected it."""
    result = run([str(cmux), "config", "validate", "--path", str(path)])
    if result.code == 0:
        return Line("ok", "cmux accepted the file")
    unavailable = result.code in (COMMAND_MISSING, COMMAND_TIMEOUT)
    if unavailable or _NO_SOCKET in result.out or _NO_SOCKET in result.err:
        return Line("warning", "cmux's own check was skipped")
    return None


def _put_back(path: Path, original: bytes | None, mode: int | None, where: str,
              saved: Path | None, home: Path) -> Line:
    """Undo an edit cmux rejected: the original bytes back, or a created file removed."""
    try:
        if original is None:
            path.unlink(missing_ok=True)
        else:
            _replace(path, original, mode)
    except OSError as exc:
        if saved is None:
            return Line("failed", f"cmux rejected the edit and {where} could not be removed: {_reason(exc)}")
        return Line("failed", f"could not put {where} back; your original is at {clean(shown(saved, home))}")
    return Line("failed", f"cmux rejected the edit; {where} is as it was")


def _reload(run, cmux: Path, in_cmux: bool) -> Line:
    """Have cmux read the file again when this is a cmux terminal; otherwise say when it applies."""
    if not in_cmux:
        return Line("skipped", "applies when cmux next starts, or run cmux reload-config in a cmux terminal")
    if run([str(cmux), "reload-config"]).code == 0:
        return Line("done", "cmux reloaded its configuration")
    return Line("warning", "run cmux reload-config yourself")


def _closing_lines() -> list[Line]:
    """The caution and the manual checks, printed after an edit that stays."""
    return [Line("warning", CAUTION), *[Line("warning", text) for text in CHECKS]]


def _reason(exc: OSError) -> str:
    """Why an OS call failed, fit to print."""
    return clean(exc.strerror or str(exc))
