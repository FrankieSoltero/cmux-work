import io
from pathlib import Path

import pytest

from cmuxwork.setup import prompts
from cmuxwork.setup.common import STATUSES, Line, shown

RED = "\x1b[91m"
YELLOW = "\x1b[33m"
RESET = "\x1b[0m"


class TTY(io.StringIO):
    def isatty(self):
        return True


class OrderedOutput(io.StringIO):
    """Records, in one list, every write, every flush and every read it is told about."""

    def __init__(self, events: list):
        super().__init__()
        self.events = events

    def write(self, text):
        self.events.append(("write", text))
        return super().write(text)

    def flush(self):
        self.events.append(("flush",))
        super().flush()


class RecordedInput(io.StringIO):
    def __init__(self, text: str, events: list):
        super().__init__(text)
        self.events = events

    def readline(self, *args):
        self.events.append(("read",))
        return super().readline(*args)


@pytest.fixture
def home() -> Path:
    return Path.home()


def _without_colour(text: str) -> str:
    for code in (RED, YELLOW, RESET):
        text = text.replace(code, "")
    return text


# --- use_colour ----------------------------------------------------------------


@pytest.mark.parametrize("env", [{}, {"NO_COLOR": ""}])
def test_use_colour_on_a_terminal_without_no_color(env):
    assert prompts.use_colour(TTY(), env) is True


def test_use_colour_off_when_no_color_is_set():
    assert prompts.use_colour(TTY(), {"NO_COLOR": "1"}) is False


def test_use_colour_off_when_the_stream_is_not_a_terminal():
    assert prompts.use_colour(io.StringIO(), {}) is False


# --- format_line ---------------------------------------------------------------


def test_format_line_plain():
    text = prompts.format_line(Line("ok", "git 2.50.1"), colour=False)
    assert text == "  ok       git 2.50.1"
    assert "\x1b" not in text


@pytest.mark.parametrize("status", STATUSES)
def test_format_line_plain_pads_every_status_to_eight(status):
    assert prompts.format_line(Line(status, "x"), colour=False) == f"  {status:<8} x"


@pytest.mark.parametrize("status, code", [
    ("missing", RED),
    ("failed", RED),
    ("warning", YELLOW),
])
def test_format_line_colours_only_the_status_word(status, code):
    text = prompts.format_line(Line(status, "git"), colour=True)
    padding = " " * (8 - len(status))
    assert text == f"  {code}{status}{RESET}{padding} git"
    assert _without_colour(text) == prompts.format_line(Line(status, "git"), colour=False)


@pytest.mark.parametrize("status", ["ok", "done", "would", "skipped"])
def test_format_line_leaves_other_statuses_uncoloured(status):
    text = prompts.format_line(Line(status, "git"), colour=True)
    assert "\x1b" not in text
    assert text == prompts.format_line(Line(status, "git"), colour=False)


@pytest.mark.parametrize("colour", [False, True])
def test_format_line_cleans_hostile_text_onto_one_line(colour):
    text = prompts.format_line(Line("ok", "a\x1b[2Jb\nc"), colour=colour)
    assert "\n" not in text
    assert "\x1b" not in text
    assert text == "  ok       a?[2Jb?c"


# --- ask_yes_no ----------------------------------------------------------------


@pytest.mark.parametrize("answer", ["y\n", "Y\n", "yes\n", "YES\n", "  y  \n", " yes\t\n"])
def test_ask_yes_no_yes(answer):
    assert prompts.ask_yes_no("Install git?", io.StringIO(answer), io.StringIO()) is True


@pytest.mark.parametrize("answer", ["n\n", "no\n", "NO\n", "\n", "  \n", ""])
def test_ask_yes_no_no(answer):
    assert prompts.ask_yes_no("Install git?", io.StringIO(answer), io.StringIO()) is False


def test_ask_yes_no_asks_again_after_another_answer():
    stdout = io.StringIO()
    assert prompts.ask_yes_no("Install git?", io.StringIO("maybe\nyes\n"), stdout) is True
    assert stdout.getvalue().count("Install git? [y/N] ") == 2


def test_ask_yes_no_gives_up_after_max_tries():
    stdout = io.StringIO()
    stdin = io.StringIO("maybe\nsure\nok\ny\n")
    assert prompts.ask_yes_no("Install git?", stdin, stdout) is False
    assert stdout.getvalue().count("Install git? [y/N] ") == prompts.MAX_TRIES
    # The fourth line was never read.
    assert stdin.readline() == "y\n"


def test_max_tries_is_three():
    assert prompts.MAX_TRIES == 3


def test_ask_yes_no_writes_and_flushes_the_exact_prompt_before_reading():
    events: list = []
    stdout = OrderedOutput(events)
    prompts.ask_yes_no("Install git?", RecordedInput("y\n", events), stdout)
    assert stdout.getvalue() == "Install git? [y/N] "
    assert events == [("write", "Install git? [y/N] "), ("flush",), ("read",)]


# --- ask_code_root -------------------------------------------------------------


@pytest.mark.parametrize("answer", ["\n", "   \n", ""])
def test_ask_code_root_keeps_current_on_an_empty_answer(home, answer):
    current = home / "Desktop" / "Code"
    assert prompts.ask_code_root(current, home, io.StringIO(answer), io.StringIO()) == current


def test_ask_code_root_prompt_shows_current_and_is_flushed_before_reading(home):
    events: list = []
    stdout = OrderedOutput(events)
    current = home / "Desktop" / "Code"
    prompts.ask_code_root(current, home, RecordedInput("\n", events), stdout)
    assert stdout.getvalue() == "Code folder [~/Desktop/Code]: "
    assert events == [("write", "Code folder [~/Desktop/Code]: "), ("flush",), ("read",)]


def test_ask_code_root_prompt_cleans_the_shown_current(home):
    stdout = io.StringIO()
    current = home / "Co\x1bde"
    prompts.ask_code_root(current, home, io.StringIO("\n"), stdout)
    assert stdout.getvalue() == "Code folder [~/Co?de]: "


def test_ask_code_root_typed_tilde_path(home):
    result = prompts.ask_code_root(home / "Desktop" / "Code", home, io.StringIO("~/Projects\n"), io.StringIO())
    assert result == home / "Projects"


def test_ask_code_root_typed_absolute_path(home):
    result = prompts.ask_code_root(home / "Desktop" / "Code", home, io.StringIO("/srv/code\n"), io.StringIO())
    assert result == Path("/srv/code")


def test_ask_code_root_reports_an_invalid_answer_and_asks_again(home):
    stdout = io.StringIO()
    stdin = io.StringIO("Projects\n~/Projects\n")
    result = prompts.ask_code_root(home / "Desktop" / "Code", home, stdin, stdout)
    assert result == home / "Projects"
    output = stdout.getvalue()
    assert output.count("Code folder [~/Desktop/Code]: ") == 2
    expected = prompts.format_line(
        Line("failed", "code folder Projects must be an absolute path or start with ~/"), colour=False)
    assert output.count(expected + "\n") == 1


def test_ask_code_root_cleans_a_hostile_invalid_answer(home):
    stdout = io.StringIO()
    stdin = io.StringIO("rel\x1b[2J\n~/x\n")
    prompts.ask_code_root(home / "Desktop" / "Code", home, stdin, stdout)
    assert "\x1b" not in stdout.getvalue()


def test_ask_code_root_gives_none_after_max_tries_invalid_answers(home):
    stdout = io.StringIO()
    stdin = io.StringIO("a\nb\n~other\n~/Projects\n")
    assert prompts.ask_code_root(home / "Desktop" / "Code", home, stdin, stdout) is None
    output = stdout.getvalue()
    assert output.count("Code folder [~/Desktop/Code]: ") == prompts.MAX_TRIES
    assert output.count("  failed   ") == prompts.MAX_TRIES
    assert stdin.readline() == "~/Projects\n"


def test_ask_code_root_shows_a_folder_outside_home_as_it_is(home):
    stdout = io.StringIO()
    prompts.ask_code_root(Path("/srv/code"), home, io.StringIO(""), stdout)
    assert stdout.getvalue() == f"Code folder [{shown(Path('/srv/code'), home)}]: "
