import sys
import types

import pytest

import cmuxwork
from cmuxwork import cli


class CmuxError(Exception):
    pass


class CallLog(list):
    pass


@pytest.fixture
def calls(monkeypatch):
    log = CallLog()

    def make(modname, **funcs):
        mod = types.ModuleType(modname)
        for name, ret in funcs.items():
            def f(*a, _n=name, **k):
                log.append((_n, a))
                if isinstance(ret, Exception):
                    raise ret
                return ret
            setattr(mod, name, f)
        # `from cmuxwork import <name>` reads the package attribute before
        # `sys.modules`, so both must point at the fake, or an already
        # imported real module wins.
        monkeypatch.setitem(sys.modules, modname, mod)
        monkeypatch.setattr(cmuxwork, modname.rsplit(".", 1)[1], mod, raising=False)

    make("cmuxwork.picker", cmd_pick=0)
    make("cmuxwork.workspace", cmd_open=0, cmd_home=0, cmd_add=0)
    make("cmuxwork.stop_cli", cmd_stop=0, cmd_forget=0)
    make("cmuxwork.watch", cmd_watch=0)
    log.make = make
    return log


def test_fake_replaces_an_already_imported_real_module(calls, monkeypatch):
    """Regression: `from cmuxwork import workspace` reads the package attribute
    first, so a fake only in `sys.modules` lost to an already imported real
    module and the CLI ran the real `cmd_open` against the live cmux."""

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("the real command module was called")

    real = types.ModuleType("cmuxwork.workspace")
    real.cmd_open = must_not_run
    real.cmd_home = must_not_run
    monkeypatch.setitem(sys.modules, "cmuxwork.workspace", real)
    monkeypatch.setattr(cmuxwork, "workspace", real, raising=False)

    calls.make("cmuxwork.workspace", cmd_open=0, cmd_home=0)
    assert cli.main(["demo_skill"]) == 0
    assert cli.main(["home"]) == 0
    assert calls == [("cmd_open", ("demo_skill", None)), ("cmd_home", ())]


def test_no_arguments_calls_pick(calls):
    assert cli.main([]) == 0
    assert calls == [("cmd_pick", ())]


def test_pick(calls):
    assert cli.main(["pick"]) == 0
    assert calls == [("cmd_pick", ())]


def test_bare_project(calls):
    cli.main(["demo_skill"])
    assert calls == [("cmd_open", ("demo_skill", None))]


def test_reserved_word_home_still_home(calls, tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(tmp_path))
    cli.main(["home"])
    assert calls == [("cmd_home", ())]


def test_resume(calls):
    cli.main(["demo_skill", "--resume", "abc123"])
    assert calls == [("cmd_open", ("demo_skill", "abc123"))]


def test_stop_current(calls):
    cli.main(["stop"])
    assert calls == [("cmd_stop", (None, False))]


def test_stop_named_forced(calls):
    cli.main(["stop", "demo_skill", "--force"])
    assert calls == [("cmd_stop", ("demo_skill", True))]


def test_forget(calls):
    cli.main(["forget", "demo_skill"])
    assert calls == [("cmd_forget", ("demo_skill",))]


def test_forget_without_name_is_usage_error(calls, capsys):
    assert cli.main(["forget"]) == 2
    assert capsys.readouterr().err.strip()
    assert calls == []


def test_home(calls):
    cli.main(["home"])
    assert calls == [("cmd_home", ())]


def test_watch(calls):
    assert cli.main(["watch"]) == 0
    assert calls == [("cmd_watch", ())]


def test_watch_wait(calls):
    assert cli.main(["watch", "--wait"]) == 0
    assert calls == [("cmd_watch", (True,))]


@pytest.mark.parametrize("rest", [["x"], ["--wait", "x"], ["--bogus"], ["--wait", "--wait"]])
def test_watch_extra_arguments_is_usage_error(calls, capsys, rest):
    assert cli.main(["watch", *rest]) == 2
    err = capsys.readouterr().err
    assert err.startswith("cmux-work: ") and err.endswith(cli.USAGE + "\n")
    assert calls == []


def test_reserved_word_watch_still_watch(calls, tmp_path, monkeypatch):
    (tmp_path / "watch").mkdir()
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(tmp_path))
    cli.main(["watch"])
    assert calls == [("cmd_watch", ())]


def test_usage_lists_watch():
    assert "       cmux-work watch [--wait]" in cli.USAGE.splitlines()


def test_unknown_flag(calls, capsys):
    assert cli.main(["--bogus"]) == 2
    assert capsys.readouterr().err.strip()
    assert calls == []


@pytest.mark.parametrize("exc", [ValueError("bad project"), CmuxError("cmux down")])
def test_expected_error_one_line_exit_1(calls, capsys, exc):
    calls.make("cmuxwork.workspace", cmd_open=exc)
    assert cli.main(["p"]) == 1
    err = capsys.readouterr().err
    assert err.strip().endswith(str(exc)) and len(err.strip().splitlines()) == 1
    assert "Traceback" not in err


@pytest.mark.parametrize("exc", [ValueError("bad\x1b[2Jproject\n"), CmuxError("cmux\x07 down\t")])
def test_expected_error_text_is_cleaned(calls, capsys, exc):
    calls.make("cmuxwork.workspace", cmd_open=exc)
    assert cli.main(["p"]) == 1
    err = capsys.readouterr().err
    assert err == "cmux-work: " + "".join(c if c.isprintable() else "?" for c in str(exc)) + "\n"
    assert "\x1b" not in err and "\x07" not in err


def test_unexpected_error_propagates(calls):
    calls.make("cmuxwork.workspace", cmd_open=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        cli.main(["p"])


# --- cmux-work add -------------------------------------------------------------


def test_ms_add_calls_cmd_add(calls):
    assert cli.main(["add", "sparkUp"]) == 0
    assert calls == [("cmd_add", ("sparkUp",))]


@pytest.mark.parametrize("rest", [[], ["a", "b"], ["--x"]])
def test_ms_add_bad_arguments_is_usage_error(calls, capsys, rest):
    assert cli.main(["add", *rest]) == 2
    err = capsys.readouterr().err
    assert err.startswith("cmux-work: ") and err.endswith(cli.USAGE + "\n")
    assert calls == []


def test_ms_reserved_word_add_is_the_command(calls, capsys, tmp_path, monkeypatch):
    (tmp_path / "add").mkdir()
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(tmp_path))
    assert cli.main(["add"]) == 2
    assert calls == []
    capsys.readouterr()
    assert cli.main(["add", "add"]) == 0
    assert calls == [("cmd_add", ("add",))]


def test_ms_usage_lists_add():
    assert "       cmux-work add <project>" in cli.USAGE.splitlines()


@pytest.mark.parametrize("exc", [ValueError("p is not open"), CmuxError("cmux down")])
def test_ms_add_error_is_one_line_exit_1(calls, capsys, exc):
    calls.make("cmuxwork.workspace", cmd_add=exc)
    assert cli.main(["add", "p"]) == 1
    assert capsys.readouterr().err == f"cmux-work: {exc}\n"


# --- cmux-work stop --worker ---------------------------------------------------


@pytest.mark.parametrize(
    "rest, expected",
    [
        (["p", "--worker", "w1"], ("p", False, "w1")),
        (["--force", "p", "--worker", "w2"], ("p", True, "w2")),
        (["p", "--force", "--worker", "w3"], ("p", True, "w3")),
        (["p", "--worker", "w1", "--force"], ("p", True, "w1")),
        (["--worker", "w1", "p"], ("p", False, "w1")),
    ],
)
def test_ms_stop_worker_calls_cmd_stop(calls, rest, expected):
    assert cli.main(["stop", *rest]) == 0
    assert calls == [("cmd_stop", expected)]


@pytest.mark.parametrize(
    "rest",
    [
        ["p", "--worker"],
        ["p", "--worker", "--force"],
        ["p", "--worker", "main"],
        ["p", "--worker", "w4"],
        ["p", "--worker", "W1"],
        ["p", "--worker", ""],
        ["--worker", "w1"],
        ["--force", "--worker", "w1"],
        ["p", "--worker", "w1", "--worker", "w2"],
        ["p", "--worker", "w1", "--worker", "w1"],
        ["p", "q", "--worker", "w1"],
        ["p", "--worker", "w1", "--bogus"],
    ],
)
def test_ms_stop_worker_usage_errors(calls, capsys, rest):
    assert cli.main(["stop", *rest]) == 2
    err = capsys.readouterr().err
    assert err.startswith("cmux-work: ") and err.endswith(cli.USAGE + "\n")
    assert calls == []


def test_ms_stop_without_worker_keeps_its_call_form(calls):
    cli.main(["stop", "--force", "p"])
    assert calls == [("cmd_stop", ("p", True))]


def test_ms_usage_stop_line_names_worker():
    lines = cli.USAGE.splitlines()
    assert "       cmux-work stop [<project>] [--force] [--worker <name>]" in lines
    assert "       cmux-work stop [<project>] [--force]" not in lines
