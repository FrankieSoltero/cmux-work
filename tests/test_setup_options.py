import dataclasses

import pytest

from cmuxwork.setup import options
from cmuxwork.setup.options import Options, parse_args

# The four optional answers that each have a yes flag and a `--no-…` flag.
ANSWERS = {
    "palette": "--palette",
    "fix_path": "--fix-path",
    "open_home": "--open-home",
    "install_missing": "--install-missing",
}


def _error(argv: list[str]) -> str:
    """The message of the ValueError `parse_args(argv)` raises."""
    with pytest.raises(ValueError) as caught:
        parse_args(argv)
    return str(caught.value)


def _one_printable_line(message: str) -> bool:
    return bool(message) and message.isprintable()


# --- usage and the Options type ---------------------------------------------------


def test_usage_text_is_exact():
    assert options.USAGE == (
        "usage: setup [--code-root PATH] [--palette | --no-palette]\n"
        "             [--fix-path | --no-fix-path] [--open-home | --no-open-home]\n"
        "             [--install-missing | --no-install-missing] [--yes] [--dry-run]\n"
        "       setup --uninstall [--dry-run]"
    )


def test_options_is_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        parse_args([]).yes = True


# --- accepted arguments -------------------------------------------------------------


def test_no_arguments_answers_nothing():
    assert parse_args([]) == Options(
        code_root=None, palette=None, fix_path=None, open_home=None,
        install_missing=None, yes=False, dry_run=False, uninstall=False,
    )


@pytest.mark.parametrize("field", sorted(ANSWERS))
@pytest.mark.parametrize("answer", [True, False])
def test_each_answer_flag_sets_only_its_field(field, answer):
    flag = ANSWERS[field] if answer else "--no-" + ANSWERS[field][2:]
    parsed = parse_args([flag])
    assert getattr(parsed, field) is answer
    for other in ANSWERS:
        if other != field:
            assert getattr(parsed, other) is None
    assert parsed.code_root is None
    assert (parsed.yes, parsed.dry_run, parsed.uninstall) == (False, False, False)


def test_yes_and_dry_run_flags():
    assert parse_args(["--yes"]) == dataclasses.replace(parse_args([]), yes=True)
    assert parse_args(["--dry-run"]) == dataclasses.replace(parse_args([]), dry_run=True)


@pytest.mark.parametrize("argv", [["--code-root", "~/P"], ["--code-root=~/P"]])
def test_code_root_is_kept_as_given(argv):
    assert parse_args(argv) == dataclasses.replace(parse_args([]), code_root="~/P")


def test_several_flags_together():
    parsed = parse_args(["--code-root", "~/P", "--palette", "--no-fix-path", "--yes", "--dry-run"])
    assert parsed == Options(
        code_root="~/P", palette=True, fix_path=False, open_home=None,
        install_missing=None, yes=True, dry_run=True, uninstall=False,
    )


def test_the_same_flag_twice_is_accepted():
    assert parse_args(["--palette", "--palette"]).palette is True
    assert parse_args(["--no-palette", "--no-palette"]).palette is False


def test_uninstall_alone():
    parsed = parse_args(["--uninstall"])
    assert parsed == dataclasses.replace(parse_args([]), uninstall=True)


def test_uninstall_with_dry_run_in_either_order():
    expected = dataclasses.replace(parse_args([]), uninstall=True, dry_run=True)
    assert parse_args(["--uninstall", "--dry-run"]) == expected
    assert parse_args(["--dry-run", "--uninstall"]) == expected


# --- errors -------------------------------------------------------------------------


def test_unknown_flag_is_named():
    message = _error(["--palette", "--colour"])
    assert "--colour" in message
    assert _one_printable_line(message)


@pytest.mark.parametrize("argv", [["--code-root"], ["--code-root="], ["--code-root", "--yes"]])
def test_code_root_without_a_value(argv):
    message = _error(argv)
    assert "--code-root" in message
    assert _one_printable_line(message)


@pytest.mark.parametrize("field", sorted(ANSWERS))
def test_a_flag_and_its_no_form_together(field):
    yes_flag = ANSWERS[field]
    no_flag = "--no-" + yes_flag[2:]
    for argv in ([yes_flag, no_flag], [no_flag, yes_flag]):
        message = _error(argv)
        assert yes_flag in message and no_flag in message
        assert _one_printable_line(message)


@pytest.mark.parametrize("other", [
    "--yes", "--palette", "--no-palette", "--fix-path", "--no-open-home",
    "--install-missing", "--code-root=~/P",
])
def test_uninstall_with_another_flag(other):
    for argv in (["--uninstall", other], [other, "--uninstall"]):
        message = _error(argv)
        assert "--uninstall" in message and other in message
        assert _one_printable_line(message)


def test_positional_argument_is_named():
    message = _error(["--yes", "extra"])
    assert "extra" in message
    assert _one_printable_line(message)


@pytest.mark.parametrize("argv", [
    ["--evil\x1b[31m"],
    ["bad\x1b]0;title\x07\nline"],
    ["--uninstall", "--code-root=~/\x1b[2J"],
])
def test_error_message_shows_the_argument_cleaned(argv):
    message = _error(argv)
    assert "\x1b" not in message and "\n" not in message
    assert _one_printable_line(message)
    assert "?[" in message or "?]" in message
