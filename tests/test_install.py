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


# --- --uninstall and the wrappers setup writes ----------------------------------

MARKER = "# cmux-work launcher (made by setup)"


def _wrapper(python="/opt/py/bin/python3.14", script="/x/repo/bin/cmux-work"):
    return f'#!/bin/sh\n{MARKER}\nexec {python} {script} "$@"\n'


def test_uninstall_removes_marked_wrappers(home):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    for n in NAMES:
        (bindir / n).write_text(_wrapper(script=f"/x/repo/bin/{n}"))
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    for n in NAMES:
        assert not (bindir / n).exists() and not (bindir / n).is_symlink()


def test_uninstall_removes_marked_wrapper_without_final_newline(home):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    (bindir / "cmux-work").write_text(f"#!/bin/sh\n{MARKER}")
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert not (bindir / "cmux-work").exists()


@pytest.mark.parametrize("text", [
    "mine\n",
    f"{MARKER}\n#!/bin/sh\n",
    f"#!/bin/sh\nexec x\n{MARKER}\n",
    f"#!/bin/sh\n{MARKER} \n",
    f"#!/bin/sh\n{MARKER}\r\n",
    f"#!/bin/sh\n  {MARKER}\n",
], ids=["no-marker", "marker-line-1", "marker-line-3", "trailing-space", "crlf", "indented"])
def test_uninstall_leaves_foreign_files(home, text):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    # Bytes, not text: reading text would turn the CRLF case's "\r\n" into "\n".
    (bindir / "cmux-work").write_bytes(text.encode())
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert (bindir / "cmux-work").read_bytes() == text.encode()


def test_uninstall_leaves_symlink_to_a_marked_file_elsewhere(home, tmp_path):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(_wrapper())
    (bindir / "cmux-work").symlink_to(elsewhere)
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert (bindir / "cmux-work").is_symlink()
    assert elsewhere.read_text() == _wrapper()


def test_uninstall_leaves_marked_file_under_another_name(home):
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    (bindir / "other-tool").write_text(_wrapper())
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert (bindir / "other-tool").read_text() == _wrapper()


def test_uninstall_removes_own_symlink_and_wrapper_together(home):
    home.mkdir()
    run(home)
    bindir = home / ".local/bin"
    (bindir / "work-status").unlink()
    (bindir / "work-status").write_text(_wrapper(script="/x/repo/bin/work-status"))
    r = run(home, "--uninstall")
    assert r.returncode == 0, r.stderr
    for n in NAMES:
        assert not (bindir / n).exists() and not (bindir / n).is_symlink()
