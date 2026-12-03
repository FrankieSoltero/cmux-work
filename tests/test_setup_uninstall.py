import os
import stat
from pathlib import Path

import pytest

from cmuxwork.setup import uninstall
from cmuxwork.setup.common import Line, Result
from cmuxwork.setup.shellprofile import PATH_LINE, PATH_MARKER

REMOVED = Line("done", "removed cmux-work and work-status from ~/.local/bin")
WOULD_REMOVE = Line("would", "remove cmux-work and work-status from ~/.local/bin")
PATH_REMOVED = Line("done", "removed the PATH line from ~/.zshrc")
RESTORE_HEADING = Line("skipped", "cmux.json was not restored; to restore a backup run:")
RELOAD = Line("skipped", "cmux reload-config")
HOMEBREW = Line(
    "skipped",
    "Homebrew packages stay; if setup installed Python 3.14 or git, remove them with: "
    "brew uninstall python@3.14 git",
)
STATE = Line(
    "skipped",
    "cmux-work's own state stays in ~/.config/cmux-work; remove it with: rm -rf ~/.config/cmux-work",
)

BACKUP_NAMES = ("cmux.json.bak-cmux-work-20261201-090000", "cmux.json.bak-cmux-work-20261202-100000")
PROFILE_BEFORE = b"export EDITOR=vim\n"
PROFILE_WITH_BLOCK = PROFILE_BEFORE + f"\n{PATH_MARKER}\n{PATH_LINE}\n".encode()


class FakeRun:
    """Stands in for `run_command`: records every argument list and returns `result`."""

    def __init__(self, result=Result(0, "", "")):
        self.result = result
        self.calls = []

    def __call__(self, argv, *, timeout=30.0, drop_env=()):
        self.calls.append(list(argv))
        return self.result


@pytest.fixture
def home():
    return Path.home()


@pytest.fixture
def repo(tmp_path):
    return tmp_path / "repo"


@pytest.fixture
def cmux_dir(home):
    folder = home / ".config" / "cmux"
    folder.mkdir(parents=True)
    (folder / "cmux.json").write_text('{"commands": []}\n')
    return folder


@pytest.fixture
def backups(cmux_dir):
    for number, name in enumerate(BACKUP_NAMES):
        (cmux_dir / name).write_text(f'{{"backup": {number}}}\n')
    return [cmux_dir / name for name in BACKUP_NAMES]


@pytest.fixture
def state_dir(home):
    folder = home / ".config" / "cmux-work"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text('{"code_root": "~/Desktop/Code"}\n')
    (folder / "projects.json").write_text("{}\n")
    return folder


def _snapshot(folder: Path) -> dict[str, tuple]:
    """Every entry under `folder` with what it holds, to show nothing changed."""
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            found[str(path)] = ("link", os.readlink(path))
        elif path.is_file():
            found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        else:
            found[str(path)] = ("dir",)
    return found


def _backup_lines(names) -> list[Line]:
    return [
        RESTORE_HEADING,
        *[Line("skipped", f"cp ~/.config/cmux/{name} ~/.config/cmux/cmux.json") for name in names],
        RELOAD,
    ]


# --- order --------------------------------------------------------------------


def test_lines_come_in_the_stated_order(repo, home, backups):
    (home / ".zshrc").write_bytes(PROFILE_WITH_BLOCK)
    lines, code = uninstall.uninstall(repo, home, "/bin/zsh", FakeRun(), dry_run=False)
    assert lines == [REMOVED, PATH_REMOVED, *_backup_lines(BACKUP_NAMES), HOMEBREW, STATE]
    assert code == 0


# --- the commands ---------------------------------------------------------------


def test_commands_are_removed_with_install_sh_given_the_repo_unchanged(repo, home):
    run = FakeRun()
    lines, code = uninstall.uninstall(repo, home, "", run, dry_run=False)
    assert run.calls == [[str(repo / "install.sh"), "--uninstall"]]
    assert lines[0] == REMOVED
    assert code == 0


def test_a_failed_removal_gives_exit_1_and_the_later_lines_still_come(repo, home, backups):
    (home / ".zshrc").write_bytes(PROFILE_WITH_BLOCK)
    run = FakeRun(Result(1, "", "something went wrong\n"))
    lines, code = uninstall.uninstall(repo, home, "/bin/zsh", run, dry_run=False)
    assert lines[0] == Line("failed", "install.sh failed (exit 1): something went wrong")
    assert lines[1:] == [PATH_REMOVED, *_backup_lines(BACKUP_NAMES), HOMEBREW, STATE]
    assert code == 1


# --- the PATH line --------------------------------------------------------------


def test_the_path_block_is_removed_from_zshrc(repo, home):
    profile = home / ".zshrc"
    profile.write_bytes(PROFILE_WITH_BLOCK)
    lines, code = uninstall.uninstall(repo, home, "/bin/zsh", FakeRun(), dry_run=False)
    assert profile.read_bytes() == PROFILE_BEFORE
    assert PATH_REMOVED in lines
    assert code == 0


def test_a_failed_path_line_removal_gives_exit_1(repo, home):
    (home / ".zshrc").mkdir()   # a folder where the profile should be cannot be read
    lines, code = uninstall.uninstall(repo, home, "/bin/zsh", FakeRun(), dry_run=False)
    assert lines[1].status == "failed"
    assert lines[1].text.startswith("cannot read ~/.zshrc")
    assert lines[2:] == [HOMEBREW, STATE]
    assert code == 1


@pytest.mark.parametrize("shell", ["/opt/homebrew/bin/fish", ""])
def test_no_path_line_and_no_file_touched_for_a_shell_without_a_profile(repo, home, shell):
    (home / ".zshrc").write_bytes(PROFILE_WITH_BLOCK)
    before = _snapshot(home)
    lines, code = uninstall.uninstall(repo, home, shell, FakeRun(), dry_run=False)
    assert lines == [REMOVED, HOMEBREW, STATE]
    assert _snapshot(home) == before
    assert code == 0


# --- the backups ----------------------------------------------------------------


def test_each_backup_is_listed_with_the_command_that_restores_it(repo, home, backups):
    lines, _ = uninstall.uninstall(repo, home, "", FakeRun(), dry_run=False)
    assert lines[1:-2] == _backup_lines(BACKUP_NAMES)


@pytest.mark.parametrize("with_cmux_json", [True, False])
def test_no_backup_lines_without_backups(repo, home, with_cmux_json):
    if with_cmux_json:
        (home / ".config" / "cmux").mkdir(parents=True)
        (home / ".config" / "cmux" / "cmux.json").write_text("{}\n")
    lines, _ = uninstall.uninstall(repo, home, "", FakeRun(), dry_run=False)
    assert lines == [REMOVED, HOMEBREW, STATE]


def test_a_backup_name_with_shell_characters_is_quoted_and_cleaned(repo, home, cmux_dir):
    name = "cmux.json.bak-cmux-work-x; rm -rf ~\x1b[2J"
    (cmux_dir / name).write_text("{}\n")
    lines, _ = uninstall.uninstall(repo, home, "", FakeRun(), dry_run=False)
    assert lines[2] == Line(
        "skipped", "cp ~/.config/cmux/'cmux.json.bak-cmux-work-x; rm -rf ~?[2J' ~/.config/cmux/cmux.json"
    )


# --- the notes ------------------------------------------------------------------


def test_the_homebrew_note_is_printed_and_brew_is_not_run(repo, home):
    run = FakeRun()
    lines, _ = uninstall.uninstall(repo, home, "/bin/zsh", run, dry_run=False)
    assert lines.count(HOMEBREW) == 1
    assert lines[-2] == HOMEBREW
    assert all(call[0] != "brew" for call in run.calls)
    assert run.calls == [[str(repo / "install.sh"), "--uninstall"]]


def test_the_state_note_comes_last_and_the_state_folder_stays(repo, home, state_dir):
    before = _snapshot(state_dir)
    lines, _ = uninstall.uninstall(repo, home, "/bin/zsh", FakeRun(), dry_run=False)
    assert lines[-1] == STATE
    assert lines.count(STATE) == 1
    assert _snapshot(state_dir) == before


# --- dry run --------------------------------------------------------------------


def test_a_dry_run_changes_nothing_and_runs_nothing(repo, home, backups, state_dir):
    (home / ".zshrc").write_bytes(PROFILE_WITH_BLOCK)
    before = _snapshot(home)
    run = FakeRun(Result(1, "", "must not be run"))
    lines, code = uninstall.uninstall(repo, home, "/bin/zsh", run, dry_run=True)
    assert lines == [
        WOULD_REMOVE,
        Line("would", "would remove the PATH line from ~/.zshrc"),
        *_backup_lines(BACKUP_NAMES),
        HOMEBREW,
        STATE,
    ]
    assert not any(line.status == "done" for line in lines)
    assert run.calls == []
    assert _snapshot(home) == before
    assert code == 0


# --- nothing deleted ------------------------------------------------------------


def test_cmux_json_its_backups_and_the_state_folder_are_left_byte_identical(repo, home, backups, state_dir):
    (home / ".zshrc").write_bytes(PROFILE_WITH_BLOCK)
    cmux_dir = home / ".config" / "cmux"
    before = (_snapshot(cmux_dir), _snapshot(state_dir))
    uninstall.uninstall(repo, home, "/bin/zsh", FakeRun(), dry_run=False)
    assert (_snapshot(cmux_dir), _snapshot(state_dir)) == before
