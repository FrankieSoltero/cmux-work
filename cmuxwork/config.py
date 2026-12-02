"""Paths (resolved on every call so env overrides work), shared constants, and
the optional config file.

The config file (`~/.config/cmux-work/config.json`, or `$CMUX_WORK_CONFIG_FILE`)
is a JSON object read on every call. It may set `code_root` and
`handoff_command`; any other key is ignored. It is untrusted input: a file
that cannot be used is ignored with one warning on stderr per process, and
only `handoff_command()` ever refuses (with `ConfigError`), because typing a
bad value into a Claude session could do harm.
"""
import json
import os
import shutil
import stat
import sys
import unicodedata
from pathlib import Path

STALE_SECONDS = 259200
STUCK_SHELL_SECONDS = 86400
WATCH_INTERVAL_SECONDS = 10
HANDOFF_TIMEOUT_SECONDS = 600
IDLE_WAIT_TIMEOUT_SECONDS = 1800
EXIT_WAIT_SECONDS = 30
POLL_INTERVAL_SECONDS = 5
HOME_WORKSPACE = "Home"
DEFAULT_HANDOFF_COMMAND = (
    "Write a handoff so a fresh session can continue this work: create or update HANDOFF.md"
    " at the top of the folder this session was started in, covering the goal and current"
    " task, the status and exactly where the work stopped, the decisions made and why,"
    " numbered next steps, the files involved with line references, gotchas, open"
    " questions, and the commands to resume and verify. Do nothing else."
)
EXIT_COMMAND = "/exit"
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3
WATCH_EVENTS_INTERVAL_SECONDS = 10
# The master's folder name; its Claude session name starts with this, which is
# how project sessions find it.
MASTER_NAME_PREFIX = "home-master"
PROJECT_INSTRUCTION_FILE = "project-session.md"
MASTER_INSTRUCTION_FILE = "master.md"
MASTER_SETTINGS_FILE = "master-settings.json"

_FALLBACK_CMUX = "/Applications/cmux.app/Contents/Resources/bin/cmux"
CONFIG_MAX_BYTES = 65536
HANDOFF_COMMAND_MAX_CHARS = 2000

# Config warnings already printed by this process: the board refreshes in one
# long-running process and must not repeat a warning on every refresh.
_warned: set[str] = set()


class ConfigError(ValueError):
    """A config file value that must not be used."""


def _env_path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else default


def config_file() -> Path:
    return _env_path("CMUX_WORK_CONFIG_FILE", Path.home() / ".config/cmux-work/config.json")


def _shown(path: Path) -> str:
    """`path` with the home directory written as `~`; a path outside it as it is."""
    try:
        relative = path.relative_to(Path.home())
    except (ValueError, RuntimeError):
        return str(path)
    return "~" if relative == Path(".") else f"~/{relative}"


def _warn(message: str) -> None:
    """Print `message` on stderr, once per process."""
    if message in _warned:
        return
    _warned.add(message)
    print(message, file=sys.stderr)


def _read_capped(path: Path) -> bytes | None:
    """The file's bytes, or None when it is larger than CONFIG_MAX_BYTES.

    Raises OSError when it cannot be read or is not a regular file. The open
    does not block, so a FIFO in its place cannot hang the caller.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"not a regular file: {path}")
        if info.st_size > CONFIG_MAX_BYTES:
            return None
        data = handle.read(CONFIG_MAX_BYTES + 1)
    return None if len(data) > CONFIG_MAX_BYTES else data


def load_config() -> dict:
    """The config file's JSON object, or `{}` when it is missing or unusable. Never raises.

    An unusable file (unreadable, too large, not JSON, not an object) is
    ignored with one warning on stderr.
    """
    path = config_file()
    try:
        data = _read_capped(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _warn(f"cmux-work: ignoring {_shown(path)}: cannot be read")
        return {}
    if data is None:
        _warn(f"cmux-work: ignoring {_shown(path)}: larger than {CONFIG_MAX_BYTES} bytes")
        return {}
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        _warn(f"cmux-work: ignoring {_shown(path)}: not valid JSON")
        return {}
    if not isinstance(value, dict):
        _warn(f"cmux-work: ignoring {_shown(path)}: not a JSON object")
        return {}
    return value


def _configured_code_root() -> Path | None:
    """The config file's `code_root` with `~` expanded, or None when unset or not absolute."""
    settings = load_config()
    if "code_root" not in settings:
        return None
    value = settings["code_root"]
    if isinstance(value, str) and value:
        try:
            path = Path(value).expanduser()
        except RuntimeError:  # `~user` that does not exist
            path = None
        if path is not None and path.is_absolute():
            return path
    _warn(f"cmux-work: ignoring code_root in {_shown(config_file())}: not an absolute path")
    return None


def code_root() -> Path:
    """A non-empty `$CMUX_WORK_CODE_ROOT`, else the config file's `code_root`, else `~/Desktop/Code`."""
    value = os.environ.get("CMUX_WORK_CODE_ROOT")
    if value:
        return Path(value)
    return _configured_code_root() or Path.home() / "Desktop/Code"


# Line and paragraph separators: not category Cc, but they break a line.
_SEPARATORS = {"\u2028", "\u2029"}


def _is_control(ch: str) -> bool:
    """Whether typing `ch` into a terminal could do more than show it.

    Every Unicode `Cc` character counts (0-31, 127 and 128-159, so also
    U+009B, which some terminals read as the start of an escape sequence),
    plus the line and paragraph separators.
    """
    return unicodedata.category(ch) == "Cc" or ch in _SEPARATORS


def typeable(text: str) -> bool:
    """Whether `text` may be typed into a terminal pane (the rule `cmux.send_text` enforces).

    Non-empty, every character printable, and no backslash: a non-printable
    character reaches the terminal as a key, and cmux `send` turns the
    escapes `\\n`, `\\r` and `\\t` into keys. `handoff_command` uses the same
    rule, so the config check and the typing guard cannot drift (D17).
    """
    return bool(text) and text.isprintable() and "\\" not in text


def handoff_command() -> str:
    """The text `stop` types to ask Claude for a handoff.

    The config file's `handoff_command` without surrounding spaces, else
    DEFAULT_HANDOFF_COMMAND. Raises ConfigError when the configured value is
    not a string, holds a control character, is empty, is too long, or is not
    `typeable`. Control characters are checked before the strip, so a trailing
    newline is refused, not trimmed; the length and `typeable` after it.
    """
    settings = load_config()
    if "handoff_command" not in settings:
        return DEFAULT_HANDOFF_COMMAND
    value = settings["handoff_command"]
    if isinstance(value, str) and not any(_is_control(ch) for ch in value):
        text = value.strip()
        if text and len(text) <= HANDOFF_COMMAND_MAX_CHARS and typeable(text):
            return text
    raise ConfigError(
        f"handoff_command in {_shown(config_file())} must be one line of printable text with"
        f" no backslash (at most {HANDOFF_COMMAND_MAX_CHARS} characters)")


def state_file() -> Path:
    return _env_path("CMUX_WORK_STATE_FILE", Path.home() / ".config/cmux-work/projects.json")


def claude_projects_dir() -> Path:
    return _env_path("CMUX_WORK_CLAUDE_PROJECTS", Path.home() / ".claude/projects")


def cmuxterm_dir() -> Path:
    return _env_path("CMUX_WORK_CMUXTERM_DIR", Path.home() / ".cmuxterm")


def master_dir() -> Path:
    return _env_path("CMUX_WORK_MASTER_DIR", Path.home() / ".config/cmux-work" / MASTER_NAME_PREFIX)


def prompts_dir() -> Path:
    """The package's `prompts` folder, from its real path so a symlinked launcher finds it."""
    return Path(os.path.realpath(__file__)).parent / "prompts"


def cmux_bin() -> Path:
    return _env_path("CMUX_BUNDLED_CLI_PATH", Path(shutil.which("cmux") or _FALLBACK_CMUX))
