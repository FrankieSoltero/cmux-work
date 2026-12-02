import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
NAMES = ("cmux-work", "work-status")


def run(home, *args):
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run([str(INSTALL), *args], env=env, capture_output=True, text=True)


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


def test_fresh_install(home):
    home.mkdir()
    r = run(home)
    bindir = home / ".local/bin"
    assert r.returncode == 0, r.stderr
    for n in NAMES:
        assert (bindir / n).is_symlink()
        assert (bindir / n).resolve() == REPO / "bin" / n
    assert f"Installed cmux-work and work-status into {bindir}" in r.stdout


def test_repeat_leaves_symlinks(home):
    home.mkdir()
    run(home)
    link = home / ".local/bin/cmux-work"
    before = os.readlink(link)
    r = run(home)
    assert r.returncode == 0
    assert os.readlink(link) == before
    assert "Replaced" not in r.stdout


def test_other_symlink_replaced(home):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").symlink_to("/nonexistent/old")
    r = run(home)
    assert r.returncode == 0
    assert f"Replaced {bindir / 'cmux-work'} (was -> /nonexistent/old)" in r.stdout
    assert (bindir / "cmux-work").resolve() == REPO / "bin/cmux-work"


def test_real_file_not_touched(home):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").write_text("mine")
    r = run(home)
    assert r.returncode == 1
    assert (bindir / "cmux-work").read_text() == "mine"
    assert not (bindir / "cmux-work").is_symlink()
    assert len(r.stderr.strip().splitlines()) == 1


def test_uninstall_removes_only_own_symlinks(home):
    home.mkdir()
    run(home)
    bindir = home / ".local/bin"
    (bindir / "work-status").unlink()
    (bindir / "work-status").symlink_to("/nonexistent/other")
    r = run(home, "--uninstall")
    assert r.returncode == 0
    assert not (bindir / "cmux-work").exists() and not (bindir / "cmux-work").is_symlink()
    assert (bindir / "work-status").is_symlink()


def test_bad_argument_usage(home):
    home.mkdir()
    r = run(home, "--bogus")
    assert r.returncode == 2
    assert r.stderr.strip()


def test_launcher_through_symlink(home):
    home.mkdir()
    run(home)
    r = subprocess.run([str(home / ".local/bin/cmux-work"), "--bogus"], capture_output=True, text=True)
    assert r.returncode == 2, r.stderr


def test_executable_bits():
    for p in (INSTALL, REPO / "bin/cmux-work", REPO / "bin/work-status"):
        assert os.access(p, os.X_OK)
        assert p.read_text().startswith("#!")
