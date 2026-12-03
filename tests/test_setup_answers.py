import dataclasses
import io
from pathlib import Path

import pytest

from cmuxwork.setup import answers
from cmuxwork.setup.answers import Answers, Facts, Stop, collect
from cmuxwork.setup.options import parse_args


class NoInput:
    """A stdin that fails the test when anything reads it."""

    def readline(self, *args):
        raise AssertionError("stdin was read")

    def read(self, *args):
        raise AssertionError("stdin was read")


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path


def _facts(home: Path, **changes) -> Facts:
    """Facts in which every question applies; `changes` override single fields."""
    facts = Facts(
        home=home,
        current_code_root=home / "Desktop" / "Code",
        git_missing=True,
        path_has_bin=False,
        profile=home / ".zshrc",
        in_cmux=True,
        home_ready=True,
        interactive=True,
    )
    return dataclasses.replace(facts, **changes)


def _collect(argv, facts, typed=""):
    """`collect` with the flags `argv` and the typed lines `typed`; (answers, output)."""
    stdout = io.StringIO()
    result = collect(parse_args(argv), facts, io.StringIO(typed), stdout)
    return result, stdout.getvalue()


def _stop(argv, facts, stdin=None, stdout=None) -> Stop:
    with pytest.raises(Stop) as caught:
        collect(parse_args(argv), facts, stdin or NoInput(), stdout or io.StringIO())
    return caught.value


# --- exact texts ---------------------------------------------------------------------


def test_exact_texts():
    assert answers.NO_TERMINAL == (
        "no terminal to ask on; pass --yes or answer every question with a flag")
    assert answers.HOME_NOTICE == (
        "Every session cmux-work starts runs in Claude Code's auto mode.\n"
        "The master's rules are in README.md under \"What it may and may not do\".")
    assert answers.GIT_QUESTION == "git is missing. Install it with Homebrew?"
    assert answers.PALETTE_QUESTION == (
        "Add the cmux Command Palette entries (edits ~/.config/cmux/cmux.json, after a backup)?")
    assert answers.HOME_QUESTION == "Open Home now?"
    assert answers.CREATE_QUESTION.format(folder="~/P") == "Create ~/P?"
    assert answers.PATH_QUESTION.format(profile="~/.zshrc") == (
        "Add ~/.local/bin to PATH in ~/.zshrc?")


def test_stop_carries_code_and_message():
    stop = Stop(2, "why")
    assert (stop.code, stop.message) == (2, "why")
    assert isinstance(stop, Exception)


# --- order ---------------------------------------------------------------------------


def test_questions_are_asked_in_order(home):
    result, out = _collect([], _facts(home), typed="\n" + "y\n" * 5)
    marks = [
        "Code folder [~/Desktop/Code]: ",
        "Create ~/Desktop/Code? [y/N] ",
        "git is missing. Install it with Homebrew? [y/N] ",
        "Add ~/.local/bin to PATH in ~/.zshrc? [y/N] ",
        answers.PALETTE_QUESTION + " [y/N] ",
        answers.HOME_NOTICE + "\n" + "Open Home now? [y/N] ",
    ]
    positions = [out.index(mark) for mark in marks]
    assert positions == sorted(positions)
    assert result == Answers(code_root=home / "Desktop" / "Code", create_folder=True,
                             install_git=True, fix_path=True, palette=True, open_home=True)


# --- code folder ---------------------------------------------------------------------


def test_code_folder_from_flag_is_not_asked(home):
    result, out = _collect(["--code-root", "~/P", "--yes"], _facts(home, interactive=False))
    assert result.code_root == home / "P"
    assert "Code folder" not in out


def test_code_folder_bad_flag_stops_with_its_reason(home):
    stop = _stop(["--code-root", "Projects"], _facts(home))
    assert stop.code == 2
    assert stop.message == "code folder Projects must be an absolute path or start with ~/"


def test_code_folder_asked_offers_current_and_uses_the_answer(home, monkeypatch):
    seen = []

    def fake_ask(current, given_home, stdin, stdout):
        seen.append((current, given_home))
        return home / "typed"

    monkeypatch.setattr(answers, "ask_code_root", fake_ask)
    result, _ = _collect(["--no-palette", "--no-fix-path", "--no-open-home",
                          "--no-install-missing"], _facts(home), typed="n\n")
    assert seen == [(home / "Desktop" / "Code", home)]
    assert result.code_root == home / "typed"


def test_code_folder_three_bad_answers_stop(home):
    stop = _stop([], _facts(home), stdin=io.StringIO("rel\nrel\nrel\n"))
    assert (stop.code, stop.message) == (1, "no usable code folder was given")


def test_code_folder_yes_keeps_current(home):
    result, out = _collect(["--yes"], _facts(home))
    assert result.code_root == home / "Desktop" / "Code"
    assert out == ""


# --- creating the folder -------------------------------------------------------------


def test_create_not_asked_when_folder_exists(home):
    (home / "Desktop" / "Code").mkdir(parents=True)
    result, out = _collect(["--no-palette", "--no-fix-path", "--no-open-home",
                            "--no-install-missing"], _facts(home), typed="\n")
    assert result.create_folder is False
    assert "Create" not in out


def test_create_named_by_flag_is_yes_without_asking(home):
    result, out = _collect(["--code-root", "~/New", "--yes"], _facts(home))
    assert result.create_folder is True
    assert out == ""


def test_create_existing_folder_named_by_flag_is_no(home):
    (home / "P").mkdir()
    result, _ = _collect(["--code-root", "~/P", "--yes"], _facts(home))
    assert result.create_folder is False


@pytest.mark.parametrize("typed, expected", [("y\n", True), ("n\n", False)])
def test_create_asked_for_a_typed_folder(home, typed, expected):
    result, out = _collect(["--no-palette", "--no-fix-path", "--no-open-home",
                            "--no-install-missing"], _facts(home), typed="~/Typed\n" + typed)
    assert "Create ~/Typed? [y/N] " in out
    assert result.code_root == home / "Typed"
    assert result.create_folder is expected


def test_create_with_yes_and_no_flag_is_no(home):
    result, _ = _collect(["--yes"], _facts(home))
    assert result.create_folder is False


# --- git -----------------------------------------------------------------------------


def test_git_not_missing_is_no_even_with_install_missing(home):
    result, out = _collect(["--install-missing", "--yes"], _facts(home, git_missing=False))
    assert result.install_git is False
    assert "git" not in out


@pytest.mark.parametrize("argv, typed, expected", [
    (["--install-missing"], "", True),
    (["--no-install-missing"], "", False),
    (["--yes"], "", False),
    ([], "y\n", True),
    ([], "n\n", False),
])
def test_git_each_path(home, argv, typed, expected):
    others = ["--code-root", "~/P", "--no-palette", "--no-fix-path", "--no-open-home"]
    result, out = _collect(others + argv, _facts(home), typed=typed)
    assert result.install_git is expected
    assert ("Install it with Homebrew?" in out) is (argv == [])


# --- PATH ----------------------------------------------------------------------------


@pytest.mark.parametrize("changes", [{"path_has_bin": True}, {"profile": None}])
def test_path_not_asked_when_it_does_not_apply(home, changes):
    others = ["--code-root", "~/P", "--no-palette", "--no-open-home", "--no-install-missing"]
    result, out = _collect(others, _facts(home, **changes))
    assert result.fix_path is False
    assert "PATH" not in out


@pytest.mark.parametrize("changes", [{}, {"path_has_bin": True}, {"profile": None}])
def test_path_flag_is_yes_in_any_state(home, changes):
    result, _ = _collect(["--fix-path", "--yes"], _facts(home, **changes))
    assert result.fix_path is True


@pytest.mark.parametrize("typed, expected", [("y\n", True), ("\n", False)])
def test_path_asked(home, typed, expected):
    others = ["--code-root", "~/P", "--no-palette", "--no-open-home", "--no-install-missing"]
    result, out = _collect(others, _facts(home), typed=typed)
    assert "Add ~/.local/bin to PATH in ~/.zshrc? [y/N] " in out
    assert result.fix_path is expected


# --- palette -------------------------------------------------------------------------


@pytest.mark.parametrize("argv, typed, expected", [
    (["--palette"], "", True),
    (["--no-palette"], "", False),
    (["--yes"], "", False),
    ([], "yes\n", True),
    ([], "no\n", False),
])
def test_palette_each_path(home, argv, typed, expected):
    others = ["--code-root", "~/P", "--no-fix-path", "--no-open-home", "--no-install-missing"]
    result, out = _collect(others + argv, _facts(home), typed=typed)
    assert result.palette is expected
    assert ("Command Palette" in out) is (argv == [])


# --- Home ----------------------------------------------------------------------------


@pytest.mark.parametrize("changes", [{"in_cmux": False}, {"home_ready": False}])
def test_home_not_asked_and_no_notice_when_it_does_not_apply(home, changes):
    others = ["--code-root", "~/P", "--no-palette", "--no-fix-path", "--no-install-missing"]
    result, out = _collect(others, _facts(home, **changes))
    assert result.open_home is False
    assert out == ""


@pytest.mark.parametrize("changes", [{}, {"in_cmux": False}, {"home_ready": False}])
def test_home_flag_is_yes_without_notice_or_question(home, changes):
    others = ["--code-root", "~/P", "--no-palette", "--no-fix-path", "--no-install-missing"]
    result, out = _collect(others + ["--open-home"], _facts(home, **changes))
    assert result.open_home is True
    assert out == ""


@pytest.mark.parametrize("typed, expected", [("y\n", True), ("n\n", False)])
def test_home_asked_after_the_notice(home, typed, expected):
    others = ["--code-root", "~/P", "--no-palette", "--no-fix-path", "--no-install-missing"]
    result, out = _collect(others, _facts(home), typed=typed)
    assert out == answers.HOME_NOTICE + "\nOpen Home now? [y/N] "
    assert result.open_home is expected


# --- flags, --yes and no terminal ----------------------------------------------------


def test_flag_wins_over_yes(home):
    result, out = _collect(["--yes", "--palette", "--fix-path"], _facts(home))
    assert result == Answers(code_root=home / "Desktop" / "Code", create_folder=False,
                             install_git=False, fix_path=True, palette=True, open_home=False)
    assert out == ""


@pytest.mark.parametrize("argv", [
    [],
    ["--code-root", "~/P"],
    ["--code-root", "~/P", "--no-install-missing", "--no-fix-path", "--no-palette"],
])
def test_no_terminal_stops_before_writing_or_reading(home, argv):
    stdout = io.StringIO()
    stop = _stop(argv, _facts(home, interactive=False), stdin=NoInput(), stdout=stdout)
    assert (stop.code, stop.message) == (2, answers.NO_TERMINAL)
    assert stdout.getvalue() == ""


def test_no_terminal_with_every_answer_given_by_a_flag(home):
    argv = ["--code-root", "~/P", "--install-missing", "--no-fix-path",
            "--palette", "--no-open-home"]
    stdout = io.StringIO()
    result = collect(parse_args(argv), _facts(home, interactive=False), NoInput(), stdout)
    assert result == Answers(code_root=home / "P", create_folder=True, install_git=True,
                             fix_path=False, palette=True, open_home=False)
    assert stdout.getvalue() == ""


def test_no_terminal_with_only_inapplicable_questions_left(home):
    (home / "Desktop" / "Code").mkdir(parents=True)
    facts = _facts(home, interactive=False, git_missing=False, path_has_bin=True,
                   in_cmux=False)
    stop = _stop(["--no-palette"], facts)
    # The code folder itself still has to be asked without --code-root or --yes.
    assert stop.message == answers.NO_TERMINAL
    result = collect(parse_args(["--code-root", "~/Desktop/Code", "--no-palette"]),
                     facts, NoInput(), io.StringIO())
    assert result == Answers(code_root=home / "Desktop" / "Code", create_folder=False,
                             install_git=False, fix_path=False, palette=False, open_home=False)


def test_types_are_frozen(home):
    with pytest.raises(dataclasses.FrozenInstanceError):
        _facts(home).home = home
    with pytest.raises(dataclasses.FrozenInstanceError):
        Answers(home, False, False, False, False, False).palette = True
