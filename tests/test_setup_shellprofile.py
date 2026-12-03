import os
from pathlib import Path

import pytest

from cmuxwork.setup import shellprofile
from cmuxwork.setup.common import Line
from cmuxwork.setup.shellprofile import PATH_LINE, PATH_MARKER

BLOCK = f"\n{PATH_MARKER}\n{PATH_LINE}\n".encode()


@pytest.fixture
def home() -> Path:
    return Path.home()


@pytest.fixture
def zshrc(home) -> Path:
    return home / ".zshrc"


def test_constants():
    assert PATH_MARKER == "# Added by cmux-work setup"
    assert PATH_LINE == 'export PATH="$HOME/.local/bin:$PATH"'


# --- path_has_bin ---------------------------------------------------------------


@pytest.mark.parametrize("entry", ["{home}/.local/bin", "{home}/.local/bin/"])
def test_path_has_bin_finds_the_folder_with_or_without_a_trailing_slash(entry):
    home = Path("/Users/synthetic")
    value = os.pathsep.join(["/usr/bin", entry.format(home=home), "/bin"])
    assert shellprofile.path_has_bin(home, value) is True


@pytest.mark.parametrize("value", [
    "/usr/bin:/bin",
    "/Users/synthetic/.local/bin-old:/Users/synthetic/.local",
    "/Users/x/.local/bin",   # another user's folder
    "",
])
def test_path_has_bin_is_false_without_the_folder(value):
    assert shellprofile.path_has_bin(Path("/Users/synthetic"), value) is False


# --- profile_for ----------------------------------------------------------------


@pytest.mark.parametrize("shell,name", [
    ("/bin/zsh", ".zshrc"),
    ("/opt/homebrew/bin/bash", ".bash_profile"),
    ("/usr/local/bin/fish", None),
    ("", None),
])
def test_profile_for_picks_the_file_by_shell_name(shell, name):
    home = Path("/Users/synthetic")
    expected = home / name if name else None
    assert shellprofile.profile_for(shell, home) == expected


# --- add_path_line --------------------------------------------------------------


def test_add_creates_a_missing_profile_with_the_block(home, zshrc):
    line = shellprofile.add_path_line(zshrc, home, dry_run=False)
    assert line == Line("done", "added ~/.local/bin to PATH in ~/.zshrc")
    assert zshrc.read_bytes() == BLOCK


def test_add_appends_and_keeps_every_earlier_byte(home, zshrc):
    original = b"# my settings\r\nalias ll='ls -l'\n\xff not utf-8\n"
    zshrc.write_bytes(original)
    line = shellprofile.add_path_line(zshrc, home, dry_run=False)
    assert line.status == "done"
    assert zshrc.read_bytes() == original + BLOCK


def test_add_repeat_leaves_the_file_alone(home, zshrc):
    original = b"alias ll='ls -l'\n" + BLOCK + b"echo after\n"
    zshrc.write_bytes(original)
    line = shellprofile.add_path_line(zshrc, home, dry_run=False)
    assert line == Line("skipped", "~/.zshrc already has the PATH line")
    assert zshrc.read_bytes() == original


def test_add_puts_the_block_on_its_own_line_after_a_missing_final_newline(home, zshrc):
    zshrc.write_bytes(b"alias ll='ls -l'")
    assert shellprofile.add_path_line(zshrc, home, dry_run=False).status == "done"
    assert zshrc.read_bytes() == b"alias ll='ls -l'\n" + BLOCK


def test_add_dry_run_changes_nothing(home, zshrc):
    line = shellprofile.add_path_line(zshrc, home, dry_run=True)
    assert line.status == "would"
    assert "~/.zshrc" in line.text
    assert not zshrc.exists()

    zshrc.write_bytes(b"alias ll='ls -l'\n")
    assert shellprofile.add_path_line(zshrc, home, dry_run=True).status == "would"
    assert zshrc.read_bytes() == b"alias ll='ls -l'\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_add_reports_a_profile_it_cannot_write_without_raising(home, zshrc):
    original = b"alias ll='ls -l'\n"
    zshrc.write_bytes(original)
    zshrc.chmod(0o444)
    try:
        line = shellprofile.add_path_line(zshrc, home, dry_run=False)
    finally:
        zshrc.chmod(0o644)
    assert line.status == "failed"
    assert "~/.zshrc" in line.text
    assert zshrc.read_bytes() == original


def test_add_reports_a_profile_it_cannot_read_without_raising(home, zshrc):
    zshrc.mkdir()  # a folder where the file should be
    line = shellprofile.add_path_line(zshrc, home, dry_run=False)
    assert line.status == "failed"
    assert zshrc.is_dir()


def test_add_cleans_the_shown_path(tmp_path):
    home = tmp_path / "isolated" / "home"
    profile = tmp_path / "odd\x1b[31mname" / ".zshrc"
    profile.parent.mkdir()
    line = shellprofile.add_path_line(profile, home, dry_run=False)
    assert line.status == "done"
    assert "\x1b" not in line.text
    assert "odd?[31mname" in line.text


# --- symlinked profile ----------------------------------------------------------


def test_a_symlinked_profile_stays_a_link_and_its_target_changes(home, zshrc, tmp_path):
    target = tmp_path / "dotfiles" / "zshrc"
    target.parent.mkdir()
    original = b"alias ll='ls -l'\n"
    target.write_bytes(original)
    zshrc.symlink_to(target)

    assert shellprofile.add_path_line(zshrc, home, dry_run=False).status == "done"
    assert zshrc.is_symlink()
    assert target.read_bytes() == original + BLOCK

    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "done"
    assert zshrc.is_symlink()
    assert target.read_bytes() == original


# --- remove_path_line -----------------------------------------------------------


def test_remove_takes_out_exactly_the_block(home, zshrc):
    before, after = b"alias ll='ls -l'\n", b"\n# later\nexport EDITOR=vim\n"
    zshrc.write_bytes(before + BLOCK + after)
    line = shellprofile.remove_path_line(zshrc, home, dry_run=False)
    assert line.status == "done"
    assert "~/.zshrc" in line.text
    assert zshrc.read_bytes() == before + after


def test_remove_leaves_a_hand_edited_block_alone(home, zshrc):
    original = f"alias ll='ls -l'\n\n{PATH_MARKER}\nexport PATH=\"$HOME/bin:$PATH\"\n".encode()
    zshrc.write_bytes(original)
    line = shellprofile.remove_path_line(zshrc, home, dry_run=False)
    assert line == Line("skipped", "the PATH lines in ~/.zshrc were changed by hand; left as they are")
    assert zshrc.read_bytes() == original


def test_remove_leaves_a_marker_at_the_end_of_the_file_alone(home, zshrc):
    original = f"alias ll='ls -l'\n\n{PATH_MARKER}\n".encode()
    zshrc.write_bytes(original)
    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "skipped"
    assert zshrc.read_bytes() == original


def test_remove_skips_a_profile_without_the_marker(home, zshrc):
    original = f"alias ll='ls -l'\n{PATH_LINE}\n".encode()
    zshrc.write_bytes(original)
    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "skipped"
    assert zshrc.read_bytes() == original


def test_remove_skips_a_missing_profile(home, zshrc):
    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "skipped"
    assert not zshrc.exists()


def test_remove_dry_run_changes_nothing(home, zshrc):
    original = b"alias ll='ls -l'\n" + BLOCK
    zshrc.write_bytes(original)
    line = shellprofile.remove_path_line(zshrc, home, dry_run=True)
    assert line.status == "would"
    assert "~/.zshrc" in line.text
    assert zshrc.read_bytes() == original


def test_remove_reports_a_profile_it_cannot_read_without_raising(home, zshrc):
    zshrc.mkdir()
    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "failed"


# --- round trip -----------------------------------------------------------------


@pytest.mark.parametrize("original,expected", [
    (b"", b""),
    (b"\n", b"\n"),
    (b"alias ll='ls -l'\n", b"alias ll='ls -l'\n"),
    (b"alias ll='ls -l'\n\n\n", b"alias ll='ls -l'\n\n\n"),
    (b"export A=1\r\nexport B=2\r\n", b"export A=1\r\nexport B=2\r\n"),
    (b"\xff\xfe binary-ish\n", b"\xff\xfe binary-ish\n"),
    # The one allowed difference: a missing final newline is added.
    (b"alias ll='ls -l'", b"alias ll='ls -l'\n"),
])
def test_round_trip_restores_the_original_bytes(home, zshrc, original, expected):
    zshrc.write_bytes(original)
    assert shellprofile.add_path_line(zshrc, home, dry_run=False).status == "done"
    assert shellprofile.remove_path_line(zshrc, home, dry_run=False).status == "done"
    assert zshrc.read_bytes() == expected
