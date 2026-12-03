"""The code folder: read what the config file says, create the folder, record a new one.

`code_root` in the config file is what every other cmux-work command reads to
find projects. Setup writes it with `~` for a folder under home, keeps every
other key of the file, and leaves a file it cannot parse as an object alone.

No backup of the config file is taken: the `done` line names the previous
value, so the change can be put back by hand or with
`./setup --code-root <previous>`.
"""
import json
import os
import stat
import tempfile
from pathlib import Path

from cmuxwork.config import CONFIG_MAX_BYTES, config_file
from cmuxwork.setup.common import Line, clean, shown

DEFAULT_CODE_ROOT = "Desktop/Code"  # relative to home

_FOLDER_MODE = 0o700
_NEW_FILE_MODE = 0o600


def resolve_code_root(text: str, home: Path) -> Path:
    """The folder `text` names: `~` or `~/...` under `home`, or an absolute path as it is.

    Raises ValueError with a one-line printable message for empty text, a
    non-printable character (a control character, a newline, a tab), a
    relative path, or `~name`: another user's home is not looked up.
    """
    if not text.strip():
        raise ValueError("no code folder was given")
    if not text.isprintable():
        raise ValueError(f"code folder {clean(text)} contains a control character")
    if text == "~" or text.startswith("~/"):
        # Without the strip, `~//x` would join to `/x`, outside home.
        return home / text[2:].lstrip("/")
    if text.startswith("~"):
        raise ValueError(f"code folder {text} must start with / or ~/ (~name is not supported)")
    path = Path(text)
    if not path.is_absolute():
        raise ValueError(f"code folder {text} must be an absolute path or start with ~/")
    return path


def _read_config(path: Path) -> tuple[dict | None, str]:
    """The config file's object and "", or None and why it cannot be used.

    A missing file gives `({}, "missing")`; the caller tells it apart by the
    reason. The open does not block, so a FIFO in the file's place cannot
    hang setup.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}, "missing"
    except OSError:
        return None, "it cannot be read"
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None, "it is not a regular file"
            data = handle.read(CONFIG_MAX_BYTES + 1)
    except OSError:
        return None, "it cannot be read"
    if len(data) > CONFIG_MAX_BYTES:
        return None, f"it is larger than {CONFIG_MAX_BYTES} bytes"
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        return None, "it is not a JSON object"
    return value, ""


def _configured(value: object, home: Path) -> Path | None:
    """A `code_root` value as a folder, or None when it is not a usable absolute path."""
    if not isinstance(value, str):
        return None
    try:
        return resolve_code_root(value, home)
    except ValueError:
        return None


def current_code_root(home: Path) -> Path:
    """The config file's `code_root`, else `home`/DEFAULT_CODE_ROOT.

    The default stands in for a missing or unusable file and for a value that
    is not an absolute path. `$CMUX_WORK_CODE_ROOT` is not consulted: setup
    asks about what is recorded, not about one shell's override.
    """
    settings, _ = _read_config(config_file())
    configured = _configured((settings or {}).get("code_root"), home)
    return configured or home / DEFAULT_CODE_ROOT


def ensure_folder(path: Path, home: Path, *, dry_run: bool) -> Line:
    """Create `path` with its parents when it is missing; `failed` when something else is there."""
    name = clean(shown(path, home))
    if path.is_dir():
        return Line("ok", f"code folder {name} exists")
    if path.exists() or path.is_symlink():
        return Line("failed", f"code folder {name} is in the way: it is not a folder")
    if dry_run:
        return Line("would", f"create code folder {name}")
    try:
        path.mkdir(parents=True)
    except OSError as exc:
        return Line("failed", f"cannot create code folder {name}: {clean(exc.strerror or str(exc))}")
    return Line("done", f"created code folder {name}")


def _replace_file(path: Path, content: str, mode: int) -> None:
    """Write `content` to `path` through a temporary file in its folder and `os.replace`.

    A crash part-way leaves the old file whole. Raises OSError; the temporary
    file is removed when the write fails.
    """
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _was(settings: dict) -> str:
    if "code_root" not in settings:
        return "not set"
    old = settings["code_root"]
    return clean(old if isinstance(old, str) else json.dumps(old))


def write_code_root(path: Path, home: Path, *, dry_run: bool) -> Line:
    """Record `path` as `code_root` in the config file, keeping every other key.

    The value is written with `~` for a path under `home`. No file is created
    for the default folder; an existing file already naming `path` is left
    untouched; a file that is not a JSON object is never changed. A new file
    gets mode 0600 in a folder created with mode 0700; an existing file keeps
    its mode.

    When the config file is a symlink (dotfile managers make them), the file
    it points at is written, in that file's folder, so the link stays a link.
    A link to a file that does not exist is left alone whenever something
    would be written, the dry run included: creating its target could put the
    file somewhere the user no longer keeps dotfiles.
    """
    target = config_file()
    target_name = clean(shown(target, home))
    settings, reason = _read_config(target)
    if settings is None:
        return Line("failed", f"not changing {target_name}: {reason}")
    is_new = reason == "missing"
    is_default = path == home / DEFAULT_CODE_ROOT
    if is_new and is_default:
        return Line("skipped", "code folder is the default; no config file needed")
    value = shown(path, home)
    if "code_root" in settings:
        already = _configured(settings["code_root"], home) == path
    else:
        already = is_default
    if already:
        return Line("ok", f"code folder is already {clean(value)} in {target_name}")
    if target.is_symlink() and not target.exists():
        missing = clean(shown(Path(os.path.realpath(target)), home))
        return Line("failed", f"not changing {target_name}: it is a link to {missing}, which does not exist")
    change = f"{clean(value)} in {target_name} (was {_was(settings)})"
    if dry_run:
        return Line("would", f"set code folder to {change}")
    try:
        if is_new and not target.parent.is_dir():
            target.parent.mkdir(mode=_FOLDER_MODE, parents=True)
            target.parent.chmod(_FOLDER_MODE)
        # The file the path names, a link followed, so the link stays a link.
        real = Path(os.path.realpath(target))
        mode = _NEW_FILE_MODE if is_new else stat.S_IMODE(real.stat().st_mode)
        _replace_file(real, json.dumps({**settings, "code_root": value}, indent=2) + "\n", mode)
    except OSError as exc:
        return Line("failed", f"cannot write {target_name}: {clean(exc.strerror or str(exc))}")
    return Line("done", f"code folder set to {change}")
