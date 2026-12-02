"""Isolation from the live system, enforced for the whole pytest run.

The test process usually runs inside the user's real cmux terminal, so by
default a test would see the user's real cmux, state file and Claude
transcripts. This file guards against that at two levels.

Session level, installed when pytest imports this file, before any test
module is imported and before any fixture of any scope runs; undone in
`pytest_unconfigure`. The session temp directory is also removed by an
`atexit` hook, so it does not outlive a run that stops before
`pytest_unconfigure` (for example a usage error after this file loaded).

1. `HOME` and every path override in `cmuxwork.config` point inside a private
   temp directory. `CMUX_BUNDLED_CLI_PATH`, `CMUX_SOCKET` and
   `CMUX_SOCKET_PATH` point at paths that do not exist.
2. The cmux session variables of the surrounding terminal are removed.
3. `<session>/bin` is first on `PATH`. It holds a `cmux` stub that prints
   "tests must not execute the real cmux" and exits 97, so a `PATH` lookup
   of `cmux` made with this environment (by this process, or by a child that
   inherits it: `sh -c`, `env cmux`, `os.system`, `os.exec*p`,
   `os.posix_spawnp`) finds the stub.
4. `subprocess.run` / `subprocess.Popen` refuse, with `AssertionError`, to
   execute a program whose basename is `cmux` (any case), a launcher (`sh`,
   `bash`, `zsh`, `fish`, `dash`, `env`, `nohup`, `xargs`, `time`, `sudo`)
   whose arguments name `cmux`, or a `shell=True` command naming `cmux`.
5. When a call to `subprocess.run` / `subprocess.Popen` passes an explicit
   `env` (keyword or positional), the child gets a sanitised copy instead;
   the caller's mapping is not changed. In the copy the stub directory is
   first on `PATH` (then the caller's `PATH`, else `/usr/bin:/bin`);
   `CMUX_BUNDLED_CLI_PATH`, `CMUX_SOCKET` and `CMUX_SOCKET_PATH` are forced to
   the missing paths; `HOME` and the six `CMUX_WORK_*` paths are filled in
   from the guarded environment when missing, and a `HOME` equal to the real
   home is replaced; the cmux session variables are removed.

Function level, the autouse fixture below: fresh paths and `HOME` under the
test's own `tmp_path`, and the session protections re-asserted. It uses its
own `MonkeyPatch` instance, so a test that calls `monkeypatch.undo()` to
restore a seam does not strip it. A test's own `monkeypatch.setenv` still
wins, because it runs after this fixture and is undone before it.

Not covered:
- a child started with an explicit env through a function that is not
  wrapped (`os.execve`, `os.posix_spawn*`, `os.spawnve` and the like), or
  any program run from it by absolute path;
- runs that skip this file: `pytest --noconftest`, or the tests run with
  plain `python` / `unittest`;
- code that sets out to defeat the guard (for example restoring the
  original `subprocess` functions);
- a test that removes `CMUX_BUNDLED_CLI_PATH` and sets a `PATH` without the
  stub, then starts a child that inherits the environment: that child
  reaches the real cmux binary;
- `ps`, `lsof` and `git`, which are read-only and stay unwrapped.
"""
import atexit
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

BLOCKED_MESSAGE = "tests must not execute the real cmux"
STUB_EXIT_CODE = 97
CMUX_SESSION_VARS = (
    "CMUX_WORK_EPHEMERAL",
    "CMUX_WORKSPACE_ID",
    "CMUX_SURFACE_ID",
    "CMUX_PANEL_ID",
    "CMUX_TAB_ID",
)
_LAUNCHERS = {"sh", "bash", "zsh", "fish", "dash", "env", "nohup", "xargs", "time", "sudo"}
_TOKEN_SPLIT = re.compile(r"[\s;&|()<>`'\"]+")

# The user's real home, captured before the guard replaces HOME.
REAL_HOME = Path.home()


# --- subprocess wrapper -------------------------------------------------------


def _text(value) -> str:
    return os.fsdecode(value) if isinstance(value, (str, bytes, os.PathLike)) else ""


def _is_cmux(word: str) -> bool:
    return os.path.basename(word).lower() == "cmux"


def _names_cmux(text: str) -> bool:
    return any(_is_cmux(token) for token in _TOKEN_SPLIT.split(text) if token)


def _materialise(args):
    """Strings and paths stay as they are; any other iterable becomes a list once."""
    if isinstance(args, (str, bytes, os.PathLike)) or args is None:
        return args
    return list(args)


def _refuse_cmux(args, executable=None, shell=False) -> None:
    """Raise AssertionError if launching `args` would execute cmux."""
    if isinstance(args, (str, bytes, os.PathLike)):
        argv = [_text(args)]
        words = argv[0].split()
        program = words[0] if words else argv[0]
    else:
        argv = [_text(a) for a in (args or [])]
        program = argv[0] if argv else ""
    refused = (
        _is_cmux(program)
        or _is_cmux(_text(executable))
        or (shell and any(_names_cmux(a) for a in argv))
        or (os.path.basename(program).lower() in _LAUNCHERS and any(_names_cmux(a) for a in argv[1:]))
    )
    if refused:
        raise AssertionError(BLOCKED_MESSAGE)


_ORIGINAL_RUN = subprocess.run
_ORIGINAL_POPEN = subprocess.Popen

# Positions in Popen's signature after `args`: bufsize, executable, ..., shell, cwd, env.
_EXECUTABLE_POS = 1
_SHELL_POS = 7
_ENV_POS = 9

# Variables a child must never inherit from a caller-built env.
_FORCED_ENV_VARS = ("CMUX_BUNDLED_CLI_PATH", "CMUX_SOCKET", "CMUX_SOCKET_PATH")
# Filled in from the guarded environment when a caller-built env lacks them
# (HOME is handled on its own: a real-home value is replaced too).
_FILLED_WORK_VARS = (
    "CMUX_WORK_STATE_FILE",
    "CMUX_WORK_CODE_ROOT",
    "CMUX_WORK_CLAUDE_PROJECTS",
    "CMUX_WORK_CMUXTERM_DIR",
    "CMUX_WORK_MASTER_DIR",
    "CMUX_WORK_CONFIG_FILE",
)
_DEFAULT_CHILD_PATH = "/usr/bin:/bin"


def _launch_options(rest, kwargs):
    executable = rest[_EXECUTABLE_POS] if len(rest) > _EXECUTABLE_POS else kwargs.get("executable")
    shell = rest[_SHELL_POS] if len(rest) > _SHELL_POS else kwargs.get("shell", False)
    return executable, shell


def _is_real_home(value: str) -> bool:
    return os.path.realpath(value) == os.path.realpath(REAL_HOME)


def _sanitised_env(env):
    """A guarded copy of a caller-built child env; the caller's mapping is untouched."""
    if env is None:
        return None
    clean = {os.fsdecode(key): os.fsdecode(value) for key, value in env.items()}
    caller_path = [e for e in clean.get("PATH", _DEFAULT_CHILD_PATH).split(os.pathsep) if e != str(STUB_BIN)]
    clean["PATH"] = os.pathsep.join([str(STUB_BIN), *caller_path])
    for var in _FORCED_ENV_VARS:
        clean[var] = _BLOCKED_PATHS[var]
    for var in _FILLED_WORK_VARS:
        if var not in clean and os.environ.get(var):
            clean[var] = os.environ[var]
    if not clean.get("HOME") or _is_real_home(clean["HOME"]):
        guarded_home = os.environ.get("HOME")
        usable = guarded_home and not _is_real_home(guarded_home)
        clean["HOME"] = guarded_home if usable else str(SESSION_DIR / "home")
    for var in CMUX_SESSION_VARS:
        clean.pop(var, None)
    return clean


def _with_sanitised_env(rest, kwargs):
    """`rest` and `kwargs` with any explicit env (keyword or positional) sanitised."""
    if "env" in kwargs:
        kwargs = {**kwargs, "env": _sanitised_env(kwargs["env"])}
    elif len(rest) > _ENV_POS:
        rest = (*rest[:_ENV_POS], _sanitised_env(rest[_ENV_POS]), *rest[_ENV_POS + 1:])
    return rest, kwargs


def guarded_run(*popenargs, **kwargs):
    if popenargs:
        args = _materialise(popenargs[0])
        rest = popenargs[1:]
    else:
        args = kwargs["args"] = _materialise(kwargs.get("args"))
        rest = ()
    _refuse_cmux(args, *_launch_options(rest, kwargs))
    rest, kwargs = _with_sanitised_env(rest, kwargs)
    popenargs = (args, *rest) if popenargs else ()
    return _ORIGINAL_RUN(*popenargs, **kwargs)


class GuardedPopen(_ORIGINAL_POPEN):
    def __init__(self, args, *rest, **kwargs):
        args = _materialise(args)
        _refuse_cmux(args, *_launch_options(rest, kwargs))
        rest, kwargs = _with_sanitised_env(rest, kwargs)
        super().__init__(args, *rest, **kwargs)


# --- session-level guard --------------------------------------------------------


def _write_stub(bindir: Path) -> None:
    bindir.mkdir(parents=True)
    stub = bindir / "cmux"
    stub.write_text(f"#!/bin/sh\necho '{BLOCKED_MESSAGE}' >&2\nexit {STUB_EXIT_CODE}\n")
    stub.chmod(0o755)


def _path_with_stub_first(bindir: Path) -> str:
    entries = [e for e in os.environ.get("PATH", "").split(os.pathsep) if e and e != str(bindir)]
    return os.pathsep.join([str(bindir), *entries])


def _guarded_env(base: Path, bindir: Path, home: Path) -> dict[str, str | None]:
    """Environment values for a guarded scope; None means removed."""
    iso = base / "isolated"
    env: dict[str, str | None] = {
        "HOME": str(home),
        "CMUX_WORK_STATE_FILE": str(iso / "state" / "projects.json"),
        "CMUX_WORK_CODE_ROOT": str(iso / "code"),
        "CMUX_WORK_CLAUDE_PROJECTS": str(iso / "claude-projects"),
        "CMUX_WORK_CMUXTERM_DIR": str(iso / "cmuxterm"),
        "CMUX_WORK_MASTER_DIR": str(iso / "home-master"),
        # Never created: the tests see no config file unless they write one.
        "CMUX_WORK_CONFIG_FILE": str(iso / "config" / "config.json"),
        "CMUX_BUNDLED_CLI_PATH": str(iso / "cmux-blocked-in-tests"),
        "PATH": _path_with_stub_first(bindir),
    }
    env.update({var: None for var in CMUX_SESSION_VARS})
    return env


def remove_session_dir_now(path: Path) -> None:
    """Remove a session directory; safe to call again after it is gone."""
    shutil.rmtree(path, ignore_errors=True)


SESSION_DIR = Path(tempfile.mkdtemp(prefix="cmux-work-tests-"))
# Also runs when pytest stops before `pytest_unconfigure` (for example a usage
# error after this file was loaded); a second removal is a no-op.
atexit.register(remove_session_dir_now, SESSION_DIR)
STUB_BIN = SESSION_DIR / "bin"
_write_stub(STUB_BIN)
(SESSION_DIR / "home").mkdir()
(SESSION_DIR / "isolated" / "code").mkdir(parents=True)

_SESSION_ENV = _guarded_env(SESSION_DIR, STUB_BIN, SESSION_DIR / "home")
_SESSION_ENV["CMUX_SOCKET"] = str(SESSION_DIR / "isolated" / "cmux-socket-blocked")
_SESSION_ENV["CMUX_SOCKET_PATH"] = str(SESSION_DIR / "isolated" / "cmux-socket-blocked")
# Missing paths forced into any caller-built child env, whatever the caller set.
_BLOCKED_PATHS = {var: _SESSION_ENV[var] for var in _FORCED_ENV_VARS}
_SAVED_ENV = {var: os.environ.get(var) for var in _SESSION_ENV}

for _var, _value in _SESSION_ENV.items():
    if _value is None:
        os.environ.pop(_var, None)
    else:
        os.environ[_var] = _value
subprocess.run = guarded_run
subprocess.Popen = GuardedPopen


def pytest_unconfigure(config):
    subprocess.run = _ORIGINAL_RUN
    subprocess.Popen = _ORIGINAL_POPEN
    for var, value in _SAVED_ENV.items():
        if value is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = value
    remove_session_dir_now(SESSION_DIR)


# --- function-level guard -------------------------------------------------------


@pytest.fixture(autouse=True)
def isolate_from_live_system(tmp_path):
    # Under `isolated/`, not `tmp_path / "home"`: existing tests already use
    # that name for their own folders (a project called "home", install.sh's HOME).
    home = tmp_path / "isolated" / "home"
    home.mkdir(parents=True)
    (tmp_path / "isolated" / "code").mkdir()
    with pytest.MonkeyPatch.context() as mp:
        for var, value in _guarded_env(tmp_path, STUB_BIN, home).items():
            if value is None:
                mp.delenv(var, raising=False)
            else:
                mp.setenv(var, value)
        mp.setattr(subprocess, "run", guarded_run)
        mp.setattr(subprocess, "Popen", GuardedPopen)
        yield


@pytest.fixture
def real_home() -> Path:
    """The user's real home directory, for asserting that a path avoids it."""
    return REAL_HOME


@pytest.fixture
def isolation_session_dir() -> Path:
    """The session-level temp directory the import-time guard points into."""
    return SESSION_DIR


@pytest.fixture
def remove_session_dir():
    """The cleanup that `pytest_unconfigure` and `atexit` run on the session directory."""
    return remove_session_dir_now
