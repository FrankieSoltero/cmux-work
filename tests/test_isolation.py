"""Pins the isolation guard in `tests/conftest.py`.

The guard is active from conftest import time (so module-level test code and
fixtures of every scope see it) and is refreshed per test: paths and `HOME`
inside temp directories, no cmux session variables from the surrounding
terminal, a `cmux` stub first on `PATH`, any attempt to execute a program
named `cmux` from this process refused before it starts, and any explicit
`env` given to a child through `subprocess.run` / `Popen` sanitised.

Tests that would launch something if the guard were missing launch only a
marker-writing fake `cmux` from a temp directory, or first check that the
`cmux` found on `PATH` is the stub, so a broken guard fails a test instead of
reaching the real cmux.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from cmuxwork import config

REPO = Path(__file__).resolve().parent.parent
BLOCKED = "tests must not execute the real cmux"


def _probe_guard() -> dict:
    """Record what code running right now sees, and try to launch a fake cmux."""
    scratch = Path(tempfile.mkdtemp(prefix="cmux-isolation-probe-"))
    try:
        marker = scratch / "cmux-was-executed"
        fake = scratch / "cmux"
        fake.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        fake.chmod(0o700)
        try:
            subprocess.run([str(fake)])
            refused = False
        except AssertionError:
            refused = True
        return {
            "cmux_bin": config.cmux_bin(),
            "state_file": config.state_file(),
            "master_dir": config.master_dir(),
            "config_file": config.config_file(),
            "home": Path.home(),
            "workspace_id_set": "CMUX_WORKSPACE_ID" in os.environ,
            "refused": refused,
            "executed": marker.exists(),
        }
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# Evaluated while pytest imports this module, before any fixture runs.
IMPORT_TIME_PROBE = _probe_guard()


def _assert_guarded(probe: dict, session_dir: Path) -> None:
    assert probe["cmux_bin"].is_relative_to(session_dir)
    assert not probe["cmux_bin"].exists()
    assert probe["state_file"].is_relative_to(session_dir)
    assert probe["master_dir"].is_relative_to(session_dir)
    assert probe["config_file"].is_relative_to(session_dir)
    assert not probe["config_file"].exists()
    assert probe["home"].is_relative_to(session_dir)
    assert not probe["workspace_id_set"]
    assert probe["refused"]
    assert not probe["executed"]


def _stub_on_path() -> Path:
    """The `cmux` that a PATH lookup finds, after checking it is the test stub."""
    found = shutil.which("cmux")
    assert found, "no cmux on PATH"
    path = Path(found)
    data = path.read_bytes() if path.stat().st_size < 4096 else b""
    assert BLOCKED.encode() in data, f"cmux on PATH is not the test stub ({found}); not running it"
    return path

PATH_FUNCS = [
    config.code_root,
    config.state_file,
    config.claude_projects_dir,
    config.cmuxterm_dir,
    config.master_dir,
    config.config_file,
    config.cmux_bin,
]
CMUX_SESSION_VARS = [
    "CMUX_WORK_EPHEMERAL",
    "CMUX_WORKSPACE_ID",
    "CMUX_SURFACE_ID",
    "CMUX_PANEL_ID",
    "CMUX_TAB_ID",
]


@pytest.fixture
def fake_cmux_on_path(tmp_path, monkeypatch):
    """A `cmux` first on PATH that leaves a marker file if it is ever executed."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    marker = tmp_path / "cmux-was-executed"
    script = bindir / "cmux"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return script, marker


@pytest.mark.parametrize("func", PATH_FUNCS, ids=lambda f: f.__name__)
def test_path_functions_resolve_under_tmp_path(tmp_path, func):
    assert func().is_relative_to(tmp_path)


def test_cmux_bin_is_not_an_existing_file():
    assert not config.cmux_bin().exists()


def test_code_root_is_an_existing_directory():
    assert config.code_root().is_dir()


@pytest.mark.parametrize("var", CMUX_SESSION_VARS)
def test_cmux_session_vars_are_unset(var):
    assert var not in os.environ


def test_run_bare_cmux_is_blocked_without_executing(fake_cmux_on_path):
    _script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run(["cmux", "ping"])
    assert not marker.exists()


def test_run_absolute_fake_cmux_is_blocked_without_executing(fake_cmux_on_path):
    script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run([str(script), "ping"])
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run([Path(script), "ping"])
    assert not marker.exists()


def test_run_app_bundle_style_path_ending_in_cmux_is_blocked(tmp_path):
    # Same shape as the real bundled CLI path, but under tmp_path, so a broken
    # guard could never reach the live app.
    bundled_like = tmp_path / "cmux.app/Contents/Resources/bin/cmux"
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run([str(bundled_like), "ping"])


def test_run_string_command_naming_cmux_is_blocked(fake_cmux_on_path):
    _script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run("cmux")
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run("cmux ping")
    assert not marker.exists()


def test_popen_cmux_is_blocked_without_executing(fake_cmux_on_path):
    script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.Popen(["cmux", "ping"])
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.Popen([str(script), "ping"])
    assert not marker.exists()


def test_other_programs_still_run():
    assert subprocess.run(["true"]).returncode == 0


def test_popen_other_programs_still_run():
    with subprocess.Popen(["true"]) as proc:
        assert proc.wait() == 0
    assert isinstance(proc, subprocess.Popen)


def test_guard_survives_a_test_calling_monkeypatch_undo(monkeypatch, tmp_path, fake_cmux_on_path):
    # Several test files call `monkeypatch.undo()` to restore a seam; that must
    # not also strip the isolation guard.
    _script, marker = fake_cmux_on_path
    monkeypatch.undo()
    assert config.state_file().is_relative_to(tmp_path)
    assert not config.cmux_bin().exists()
    assert "CMUX_WORKSPACE_ID" not in os.environ
    with pytest.raises(AssertionError, match="tests must not execute the real cmux"):
        subprocess.run(["cmux", "ping"])
    assert not marker.exists()


def test_a_test_can_still_set_an_override_itself(monkeypatch, tmp_path):
    monkeypatch.setenv("CMUX_WORK_STATE_FILE", str(tmp_path / "mine.json"))
    assert config.state_file() == tmp_path / "mine.json"


# --- guard before function scope ----------------------------------------------


@pytest.fixture(scope="module")
def module_scope_probe():
    return _probe_guard()


def test_module_scoped_fixture_sees_the_guard(module_scope_probe, isolation_session_dir):
    _assert_guarded(module_scope_probe, isolation_session_dir)


def test_module_import_time_code_sees_the_guard(isolation_session_dir):
    _assert_guarded(IMPORT_TIME_PROBE, isolation_session_dir)


def test_cmux_socket_vars_point_at_missing_paths():
    for var in ("CMUX_SOCKET", "CMUX_SOCKET_PATH"):
        assert var in os.environ
        assert not Path(os.environ[var]).exists()


# --- PATH stub: covers child processes and lookups the wrapper cannot see ------


def test_path_lookup_of_cmux_finds_the_stub(isolation_session_dir):
    assert shutil.which("cmux") == str(isolation_session_dir / "bin" / "cmux")


def test_stub_exits_97_with_the_refusal_message(tmp_path):
    stub = _stub_on_path()
    err = tmp_path / "stderr"
    # posix_spawn is not wrapped (the wrapper would refuse a program named cmux).
    pid = os.posix_spawn(
        str(stub),
        [str(stub), "ping"],
        dict(os.environ),
        file_actions=[(os.POSIX_SPAWN_OPEN, 2, str(err), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)],
    )
    _pid, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 97
    assert err.read_text().strip() == BLOCKED


def test_child_with_rebuilt_env_cannot_start_any_cmux(tmp_path, isolation_session_dir):
    # The wrapper forces CMUX_BUNDLED_CLI_PATH in the child's env to a missing
    # path, so the child's cmux.run cannot start anything, not even the stub.
    _stub_on_path()  # never start a child that could find a real cmux
    code = (
        "from cmuxwork import cmux\n"
        "try:\n"
        "    cmux.run(['ping'])\n"
        "except cmux.CmuxError as exc:\n"
        "    print('CmuxError:', exc)\n"
        "else:\n"
        "    print('no error')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    blocked = isolation_session_dir / "isolated" / "cmux-blocked-in-tests"
    assert not blocked.exists()
    assert result.stdout.strip() == f"CmuxError: cannot run cmux at {blocked}: No such file or directory", result.stderr


# --- wrapper hardening ----------------------------------------------------------


@pytest.mark.parametrize(
    "args,kwargs",
    [
        (["CMUX", "x"], {}),
        (["sh", "-c", "cmux x"], {}),
        (["/bin/sh", "-c", "echo hi; exec cmux x"], {}),
        (["bash", "-c", "true && Cmux x"], {}),
        (["zsh", "-c", "cmux x"], {}),
        (["env", "cmux", "x"], {}),
        (["/usr/bin/env", "FOO=1", "cmux", "x"], {}),
        ("exec cmux", {"shell": True}),
        ("true;cmux x", {"shell": True}),
    ],
    ids=["upper-case", "sh-c", "bin-sh-c-after-semicolon", "bash-mixed-case", "zsh-c",
         "env", "env-with-assignment", "shell-true", "shell-true-semicolon"],
)
def test_wrapper_refuses_indirect_and_disguised_cmux(fake_cmux_on_path, args, kwargs):
    _script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match=BLOCKED):
        subprocess.run(args, **kwargs)
    assert not marker.exists()


def test_wrapper_refuses_positional_executable_ending_in_cmux(fake_cmux_on_path):
    script, marker = fake_cmux_on_path
    with pytest.raises(AssertionError, match=BLOCKED):
        subprocess.run(["true"], -1, str(script))
    with pytest.raises(AssertionError, match=BLOCKED):
        subprocess.Popen(["true"], -1, str(script))
    assert not marker.exists()


def test_wrapper_does_not_consume_a_generator_of_args():
    assert subprocess.run(arg for arg in ["true"]).returncode == 0
    with subprocess.Popen(arg for arg in ["true"]) as proc:
        assert proc.wait() == 0


def test_shell_without_cmux_still_runs():
    assert subprocess.run(["sh", "-c", "exit 0"]).returncode == 0
    assert subprocess.run("exit 0", shell=True).returncode == 0


# --- HOME --------------------------------------------------------------------------


def test_home_is_a_temp_directory(tmp_path):
    assert Path.home() == tmp_path / "isolated" / "home"
    assert Path.home().is_dir()


def test_default_state_path_after_delenv_stays_out_of_the_real_home(monkeypatch, tmp_path, real_home):
    monkeypatch.delenv("CMUX_WORK_STATE_FILE")
    assert config.state_file() == tmp_path / "isolated/home/.config/cmux-work/projects.json"
    assert not config.state_file().is_relative_to(real_home)


# --- children given an explicit env -------------------------------------------------
#
# Every child below only RESOLVES paths (it prints them); none executes cmux.
# A broken guard therefore shows up as a wrong printed path, never as a launch.

_RESOLVE_CODE = (
    "import json, os, pathlib\n"
    "from cmuxwork import config\n"
    "print(json.dumps({\n"
    "    'cmux_bin': str(config.cmux_bin()),\n"
    "    'state_file': str(config.state_file()),\n"
    "    'code_root': str(config.code_root()),\n"
    "    'claude_projects': str(config.claude_projects_dir()),\n"
    "    'cmuxterm': str(config.cmuxterm_dir()),\n"
    "    'master_dir': str(config.master_dir()),\n"
    "    'config_file': str(config.config_file()),\n"
    "    'home': str(pathlib.Path.home()),\n"
    "    'environ': dict(os.environ),\n"
    "}))\n"
)
_RESOLVE_ARGV = [sys.executable, "-c", _RESOLVE_CODE]


def _resolved_by_run(env) -> dict:
    result = subprocess.run(_RESOLVE_ARGV, env=env, cwd=REPO, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _assert_child_guarded(seen: dict, tmp_path: Path, session_dir: Path, real_home: Path) -> None:
    cmux_bin = Path(seen["cmux_bin"])
    assert not cmux_bin.is_relative_to("/Applications")
    assert cmux_bin.is_relative_to(session_dir)
    assert not cmux_bin.exists()
    for key in ("state_file", "home", "code_root", "claude_projects", "cmuxterm", "master_dir",
                "config_file"):
        assert Path(seen[key]).is_relative_to(tmp_path), (key, seen[key])
        assert not Path(seen[key]).is_relative_to(real_home), (key, seen[key])
    environ = seen["environ"]
    assert environ["PATH"].split(os.pathsep)[0] == str(session_dir / "bin")
    for var in ("CMUX_SOCKET", "CMUX_SOCKET_PATH"):
        assert Path(environ[var]).is_relative_to(session_dir)
        assert not Path(environ[var]).exists()
    for var in CMUX_SESSION_VARS:
        assert var not in environ


@pytest.mark.parametrize(
    "env",
    [{"PATH": "/usr/bin:/bin"}, {}],
    ids=["path-only", "empty"],
)
def test_child_with_hand_built_env_resolves_no_real_cmux_or_home(env, tmp_path, isolation_session_dir, real_home):
    seen = _resolved_by_run(env)
    _assert_child_guarded(seen, tmp_path, isolation_session_dir, real_home)


def test_child_env_cannot_point_at_a_cmux_or_the_real_home(tmp_path, isolation_session_dir, real_home):
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(real_home),
        "CMUX_BUNDLED_CLI_PATH": str(tmp_path / "somewhere/bin/cmux"),
        "CMUX_SOCKET": str(tmp_path / "live.sock"),
        "CMUX_SOCKET_PATH": str(tmp_path / "live.sock"),
        "CMUX_WORK_EPHEMERAL": "1",
        "CMUX_WORKSPACE_ID": "workspace:1",
        "CMUX_SURFACE_ID": "surface:1",
        "CMUX_PANEL_ID": "panel:1",
        "CMUX_TAB_ID": "tab:1",
    }
    seen = _resolved_by_run(env)
    _assert_child_guarded(seen, tmp_path, isolation_session_dir, real_home)


def test_child_env_keeps_the_callers_path_after_the_stub(isolation_session_dir):
    seen = _resolved_by_run({"PATH": "/usr/bin:/bin"})
    assert seen["environ"]["PATH"] == os.pathsep.join([str(isolation_session_dir / "bin"), "/usr/bin:/bin"])
    seen = _resolved_by_run({})
    assert seen["environ"]["PATH"] == os.pathsep.join([str(isolation_session_dir / "bin"), "/usr/bin:/bin"])


def test_popen_with_env_by_keyword_or_position_resolves_no_real_cmux(tmp_path, isolation_session_dir, real_home):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(real_home)}
    with subprocess.Popen(_RESOLVE_ARGV, env=env, cwd=REPO, stdout=subprocess.PIPE, text=True) as proc:
        by_keyword = json.loads(proc.communicate(timeout=60)[0])
    # Popen(args, bufsize, executable, stdin, stdout, stderr, preexec_fn, close_fds, shell, cwd, env)
    with subprocess.Popen(
        _RESOLVE_ARGV, -1, None, None, subprocess.PIPE, None, None, True, False, REPO, env, True
    ) as proc:
        by_position = json.loads(proc.communicate(timeout=60)[0])
    for seen in (by_keyword, by_position):
        _assert_child_guarded(seen, tmp_path, isolation_session_dir, real_home)


def test_run_with_env_by_position_resolves_no_real_cmux(tmp_path, isolation_session_dir, real_home):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(real_home)}
    # run passes extra positionals on to Popen: bufsize, ..., cwd, env.
    result = subprocess.run(
        _RESOLVE_ARGV, -1, None, None, subprocess.PIPE, None, None, True, False, REPO, env, True, timeout=60
    )
    _assert_child_guarded(json.loads(result.stdout), tmp_path, isolation_session_dir, real_home)


def test_callers_env_mapping_is_not_mutated(real_home):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(real_home), "CMUX_WORKSPACE_ID": "workspace:1"}
    before = dict(env)
    _resolved_by_run(env)
    with subprocess.Popen(["true"], env=env) as proc:
        proc.wait()
    assert env == before


def test_callers_own_temp_home_and_work_paths_are_kept(tmp_path):
    mine = tmp_path / "mine"
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(mine / "home"),
        "CMUX_WORK_STATE_FILE": str(mine / "state.json"),
        "CMUX_WORK_CODE_ROOT": str(mine / "code"),
        "CMUX_WORK_CLAUDE_PROJECTS": str(mine / "claude"),
        "CMUX_WORK_CMUXTERM_DIR": str(mine / "cmuxterm"),
        "CMUX_WORK_MASTER_DIR": str(mine / "master"),
        "CMUX_WORK_CONFIG_FILE": str(mine / "config.json"),
    }
    seen = _resolved_by_run(env)
    assert seen["home"] == str(mine / "home")
    assert seen["state_file"] == str(mine / "state.json")
    assert seen["code_root"] == str(mine / "code")
    assert seen["claude_projects"] == str(mine / "claude")
    assert seen["cmuxterm"] == str(mine / "cmuxterm")
    assert seen["master_dir"] == str(mine / "master")
    assert seen["config_file"] == str(mine / "config.json")


def test_shell_child_with_hand_built_env_looks_cmux_up_as_the_stub(isolation_session_dir):
    # `command -v` only resolves; the name comes from the env so the argv never names cmux.
    result = subprocess.run(
        ["sh", "-c", 'command -v "$PROG"'],
        env={"PATH": "/usr/bin:/bin", "PROG": "cmux"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.stdout.strip() == str(isolation_session_dir / "bin" / "cmux"), result.stderr


# --- the master folder -----------------------------------------------------------------


def test_master_dir_is_redirected_into_the_isolated_folder(tmp_path, real_home):
    expected = tmp_path / "isolated" / "home-master"
    assert os.environ["CMUX_WORK_MASTER_DIR"] == str(expected)
    assert config.master_dir() == expected
    assert not config.master_dir().is_relative_to(real_home)


def test_child_gets_the_redirected_master_dir(tmp_path):
    expected = str(tmp_path / "isolated" / "home-master")
    for env in ({"PATH": "/usr/bin:/bin"}, {}):
        seen = _resolved_by_run(env)
        assert seen["environ"]["CMUX_WORK_MASTER_DIR"] == expected
        assert seen["master_dir"] == expected
    inherited = subprocess.run(_RESOLVE_ARGV, cwd=REPO, capture_output=True, text=True, timeout=60)
    assert inherited.returncode == 0, inherited.stderr
    assert json.loads(inherited.stdout)["master_dir"] == expected


def test_master_dir_set_in_the_outer_environment_is_redirected(tmp_path):
    # A pytest run started with the variable already set (as in a shell that
    # exports it): the guard must replace it at import time and in every test.
    outer = tmp_path / "outer-master"
    tests = [
        "tests/test_isolation.py::test_module_import_time_code_sees_the_guard",
        "tests/test_isolation.py::test_master_dir_is_redirected_into_the_isolated_folder",
        "tests/test_isolation.py::test_child_gets_the_redirected_master_dir",
    ]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
        env={**os.environ, "CMUX_WORK_MASTER_DIR": str(outer)},
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "3 passed" in result.stdout
    assert not outer.exists()


# --- the config file -------------------------------------------------------------------


def test_config_file_is_redirected_into_the_isolated_folder(tmp_path, real_home):
    expected = tmp_path / "isolated" / "config" / "config.json"
    assert os.environ["CMUX_WORK_CONFIG_FILE"] == str(expected)
    assert config.config_file() == expected
    assert not config.config_file().exists()
    assert not config.config_file().is_relative_to(real_home)


def test_child_gets_the_redirected_config_file(tmp_path):
    expected = str(tmp_path / "isolated" / "config" / "config.json")
    for env in ({"PATH": "/usr/bin:/bin"}, {}):
        seen = _resolved_by_run(env)
        assert seen["environ"]["CMUX_WORK_CONFIG_FILE"] == expected
        assert seen["config_file"] == expected
    inherited = subprocess.run(_RESOLVE_ARGV, cwd=REPO, capture_output=True, text=True, timeout=60)
    assert inherited.returncode == 0, inherited.stderr
    assert json.loads(inherited.stdout)["config_file"] == expected


def test_config_file_set_in_the_outer_environment_is_redirected(tmp_path):
    # A pytest run started with the variable already set: the guard must
    # replace it at import time and in every test.
    outer = tmp_path / "outer-config.json"
    outer.write_text('{"handoff_command": "/outer"}')
    tests = [
        "tests/test_isolation.py::test_module_import_time_code_sees_the_guard",
        "tests/test_isolation.py::test_config_file_is_redirected_into_the_isolated_folder",
        "tests/test_isolation.py::test_child_gets_the_redirected_config_file",
    ]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
        env={**os.environ, "CMUX_WORK_CONFIG_FILE": str(outer)},
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "3 passed" in result.stdout


# --- session directory cleanup ---------------------------------------------------------


def test_session_dir_cleanup_is_idempotent(tmp_path, remove_session_dir):
    target = tmp_path / "cmux-work-tests-fake"
    (target / "bin").mkdir(parents=True)
    (target / "bin" / "cmux").write_text("stub")
    remove_session_dir(target)
    assert not target.exists()
    remove_session_dir(target)  # a second call (atexit after pytest_unconfigure) must not raise
    assert not target.exists()


def test_session_dir_is_removed_when_pytest_fails_at_startup(tmp_path):
    # pytest loads the conftest, then rejects the unknown option before
    # pytest_unconfigure could run; the atexit path must still clean up.
    private_tmp = tmp_path / "tmpdir"
    private_tmp.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-such-option-xyz", "tests/test_config.py"],
        env={**os.environ, "TMPDIR": str(private_tmp)},
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0
    assert "no-such-option-xyz" in result.stderr
    assert sorted(p.name for p in private_tmp.glob("cmux-work-tests-*")) == []


def test_importing_the_conftest_and_exiting_removes_its_session_dir(tmp_path):
    code = "import sys; sys.path.insert(0, 'tests'); import conftest; print(conftest.SESSION_DIR)"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    session = Path(result.stdout.strip())
    try:
        assert session.name.startswith("cmux-work-tests-")
        assert not session.exists()
    finally:
        shutil.rmtree(session, ignore_errors=True)


# --- more launchers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["nohup", "cmux", "x"],
        ["xargs", "cmux"],
        ["time", "cmux", "x"],
        ["/usr/bin/time", "cmux", "x"],
        ["sudo", "cmux", "x"],
        ["fish", "-c", "cmux x"],
        ["dash", "-c", "cmux x"],
        ["/bin/dash", "-c", "exec cmux x"],
    ],
    ids=["nohup", "xargs", "time", "usr-bin-time", "sudo", "fish", "dash", "bin-dash"],
)
def test_wrapper_refuses_more_launchers_naming_cmux(fake_cmux_on_path, tmp_path, args):
    _script, marker = fake_cmux_on_path
    # A missing cwd makes an unrefused launch fail in the child before exec,
    # so a broken guard raises FileNotFoundError here instead of running anything.
    missing = tmp_path / "missing-cwd"
    with pytest.raises(AssertionError, match=BLOCKED):
        subprocess.run(args, cwd=missing)
    with pytest.raises(AssertionError, match=BLOCKED):
        subprocess.Popen(args, cwd=missing)
    assert not marker.exists()
