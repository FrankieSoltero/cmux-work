import dataclasses
import os
import sys
from pathlib import Path

import pytest

import cmuxwork
from cmuxwork.setup import common
from cmuxwork.setup.common import Line, Result

PYTHON = sys.executable


def _python(code: str) -> list[str]:
    """An argument list that runs `code` in this interpreter, no shell involved."""
    return [PYTHON, "-c", code]


# --- run_command ----------------------------------------------------------------


def test_run_command_returns_both_streams_and_exit_zero():
    result = common.run_command(_python(
        "import sys; sys.stdout.write('to out\\n'); sys.stderr.write('to err\\n')"
    ))
    assert result == Result(0, "to out\n", "to err\n")


def test_run_command_returns_the_exit_code():
    result = common.run_command(_python("import sys; print('partial'); sys.exit(3)"))
    assert result.code == 3
    assert result.out == "partial\n"


def test_run_command_missing_program_is_127_without_raising(tmp_path):
    for program in ("cmux-work-no-such-program", str(tmp_path / "absent")):
        result = common.run_command([program, "--version"])
        assert result.code == common.COMMAND_MISSING == 127
        assert result.out == ""
        assert result.err  # a message saying why it could not start


def test_run_command_timeout_is_124_without_raising():
    result = common.run_command(_python("import time; time.sleep(30)"), timeout=0.5)
    assert result.code == common.COMMAND_TIMEOUT == 124
    assert result.out == ""
    assert result.err


def test_run_command_drop_env_hides_only_the_named_variables(monkeypatch):
    monkeypatch.setenv("X", "dropped")
    monkeypatch.setenv("KEPT", "passed-on")
    code = "import os; print(os.environ.get('X', '<unset>')); print(os.environ.get('KEPT', '<unset>'))"
    result = common.run_command(_python(code), drop_env=("X",))
    assert result == Result(0, "<unset>\npassed-on\n", "")


def test_run_command_without_drop_env_passes_the_environment_on(monkeypatch):
    monkeypatch.setenv("X", "seen")
    result = common.run_command(_python("import os; print(os.environ.get('X', '<unset>'))"))
    assert result.out == "seen\n"


def test_run_command_uses_no_shell():
    result = common.run_command(["echo", "$HOME; ls"])
    assert result == Result(0, "$HOME; ls\n", "")


def test_run_command_gives_the_program_no_input():
    # A captured program that waits for input would hang unseen until its
    # timeout. pytest already points fd 0 at /dev/null, so for this call fd 0
    # is a pipe that stays open: a program inheriting it would block on read.
    read_end, write_end = os.pipe()
    saved_stdin = os.dup(0)
    try:
        os.dup2(read_end, 0)
        result = common.run_command(_python("import sys; print(repr(sys.stdin.read()))"), timeout=5)
    finally:
        os.dup2(saved_stdin, 0)
        for fd in (saved_stdin, read_end, write_end):
            os.close(fd)
    assert result == Result(0, "''\n", "")


def test_run_command_replaces_undecodable_output():
    result = common.run_command(_python("import sys; sys.stdout.buffer.write(b'a\\xffb')"))
    assert result.code == 0
    assert result.out == "a�b"


# --- clean, shown, repo_root ---------------------------------------------------------


def test_clean_replaces_every_control_character():
    assert common.clean("a\x1b[31mb\nc\td\u009be") == "a?[31mb?c?d?e"


def test_clean_keeps_printable_text():
    text = "~/Desktop/Code/café — notes (1).md"
    assert common.clean(text) == text


def test_shown_writes_home_as_tilde():
    home = Path("/Users/synthetic")
    assert common.shown(home / "Desktop" / "Code", home) == "~/Desktop/Code"
    assert common.shown(home, home) == "~"


def test_shown_keeps_a_path_elsewhere_whole():
    home = Path("/Users/x/me")
    assert common.shown(Path("/opt/homebrew/bin/brew"), home) == "/opt/homebrew/bin/brew"
    # A sibling whose name starts with the home folder's name is not under it.
    assert common.shown(Path("/Users/x/meadow/a"), home) == "/Users/x/meadow/a"


def test_repo_root_holds_the_cmuxwork_package():
    root = common.repo_root()
    assert root == Path(cmuxwork.__file__).resolve().parent.parent
    assert root == root.resolve()
    assert (root / "cmuxwork" / "setup" / "common.py").is_file()


# --- types and constants ------------------------------------------------------------


@pytest.mark.parametrize("cls,names", [(Result, ["code", "out", "err"]), (Line, ["status", "text"])])
def test_types_are_frozen_with_exact_fields(cls, names):
    assert [f.name for f in dataclasses.fields(cls)] == names
    value = cls(*(["ok"] * len(names)))
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(value, names[0], "changed")


def test_constants():
    assert common.STATUSES == ("ok", "done", "would", "skipped", "warning", "missing", "failed")
    assert (common.EXIT_OK, common.EXIT_FAIL, common.EXIT_USAGE, common.EXIT_MISSING) == (0, 1, 2, 3)
    assert (common.COMMAND_MISSING, common.COMMAND_TIMEOUT) == (127, 124)
