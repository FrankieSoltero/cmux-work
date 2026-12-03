import json
import os
import stat
from pathlib import Path

import pytest

from cmuxwork import config
from cmuxwork.setup import coderoot
from cmuxwork.setup.common import Line, shown


@pytest.fixture
def home() -> Path:
    return Path.home()


@pytest.fixture
def config_path() -> Path:
    """The config file the guard points at; its folder does not exist yet."""
    return config.config_file()


def _write_config(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(mode)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- resolve_code_root ---------------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("~/Projects", "Projects"),
    ("~", ""),
    ("~/", ""),
    ("~/a/b", "a/b"),
    ("~//a", "a"),
])
def test_resolve_code_root_expands_a_leading_tilde_to_home(home, text, expected):
    assert coderoot.resolve_code_root(text, home) == home / expected


def test_resolve_code_root_keeps_an_absolute_path():
    assert coderoot.resolve_code_root("/srv/code", Path("/Users/x")) == Path("/srv/code")


@pytest.mark.parametrize("text", [
    "",
    "   ",
    "Projects",
    "./Projects",
    "~other/x",
    "~other",
    "/srv/co\x1bde",
    "/srv/code\n",
    "~/Pro\tjects",
    "/srv/\u009bcode",
])
def test_resolve_code_root_refuses_with_one_printable_line(home, text):
    with pytest.raises(ValueError) as caught:
        coderoot.resolve_code_root(text, home)
    message = str(caught.value)
    assert message
    assert message.isprintable()


def test_resolve_code_root_message_names_the_refused_text(home):
    with pytest.raises(ValueError, match="Projects"):
        coderoot.resolve_code_root("Projects", home)


# --- current_code_root ---------------------------------------------------------


def test_current_code_root_expands_a_tilde_value(home, config_path):
    _write_config(config_path, json.dumps({"code_root": "~/Work"}))
    assert coderoot.current_code_root(home) == home / "Work"


def test_current_code_root_keeps_an_absolute_value(home, config_path):
    _write_config(config_path, json.dumps({"code_root": "/srv/code"}))
    assert coderoot.current_code_root(home) == Path("/srv/code")


@pytest.mark.parametrize("content", [
    None,
    "[1, 2]",
    "not json {",
    json.dumps({"code_root": "Projects"}),
    json.dumps({"code_root": 42}),
    json.dumps({"code_root": ""}),
    json.dumps({"code_root": "~other/x"}),
    json.dumps({"handoff_command": "hi"}),
])
def test_current_code_root_falls_back_to_the_default(home, config_path, content):
    if content is not None:
        _write_config(config_path, content)
    assert coderoot.current_code_root(home) == home / "Desktop/Code"
    assert coderoot.DEFAULT_CODE_ROOT == "Desktop/Code"


def test_current_code_root_ignores_the_environment_variable(home, monkeypatch):
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", "/srv/from-env")
    assert coderoot.current_code_root(home) == home / "Desktop/Code"


# --- ensure_folder -------------------------------------------------------------


def test_ensure_folder_creates_a_missing_folder_with_its_parents(home):
    folder = home / "a" / "b" / "Code"
    line = coderoot.ensure_folder(folder, home, dry_run=False)
    assert line.status == "done"
    assert shown(folder, home) in line.text
    assert folder.is_dir()


def test_ensure_folder_present_is_ok(home):
    folder = home / "Code"
    folder.mkdir()
    line = coderoot.ensure_folder(folder, home, dry_run=False)
    assert line.status == "ok"
    assert "~/Code" in line.text


def test_ensure_folder_with_a_file_in_the_way_fails(home):
    folder = home / "Code"
    folder.write_text("not a folder")
    line = coderoot.ensure_folder(folder, home, dry_run=False)
    assert line.status == "failed"
    assert "~/Code" in line.text
    assert folder.read_text() == "not a folder"


def test_ensure_folder_dry_run_creates_nothing(home):
    folder = home / "a" / "Code"
    line = coderoot.ensure_folder(folder, home, dry_run=True)
    assert line.status == "would"
    assert not (home / "a").exists()


def test_ensure_folder_cleans_the_path_it_prints(home):
    folder = home / "Co\x1b[31mde"
    line = coderoot.ensure_folder(folder, home, dry_run=True)
    assert line.text.isprintable()


# --- write_code_root -----------------------------------------------------------


def test_write_code_root_default_without_a_file_writes_nothing(home, config_path):
    line = coderoot.write_code_root(home / "Desktop/Code", home, dry_run=False)
    assert line == Line("skipped", "code folder is the default; no config file needed")
    assert not config_path.exists()
    assert not config_path.parent.exists()


def test_write_code_root_new_file(home, config_path):
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert json.loads(config_path.read_text()) == {"code_root": "~/Projects"}
    assert _mode(config_path) == 0o600
    assert _mode(config_path.parent) == 0o700
    assert line == Line(
        "done", f"code folder set to ~/Projects in {shown(config_path, home)} (was not set)")


def test_write_code_root_new_file_under_home_shows_it_with_a_tilde(home, monkeypatch):
    monkeypatch.delenv("CMUX_WORK_CONFIG_FILE")
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    target = home / ".config/cmux-work/config.json"
    assert json.loads(target.read_text()) == {"code_root": "~/Projects"}
    assert line == Line(
        "done", "code folder set to ~/Projects in ~/.config/cmux-work/config.json (was not set)")


def test_write_code_root_outside_home_writes_the_whole_path(home, config_path):
    line = coderoot.write_code_root(Path("/srv/code"), home, dry_run=False)
    assert json.loads(config_path.read_text()) == {"code_root": "/srv/code"}
    assert line.status == "done"
    assert "/srv/code" in line.text


def test_write_code_root_keeps_an_existing_folders_mode(home, config_path):
    config_path.parent.mkdir(mode=0o755)
    config_path.parent.chmod(0o755)
    coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert _mode(config_path.parent) == 0o755


def test_write_code_root_merges_into_an_existing_file(home, config_path, monkeypatch):
    original = {"handoff_command": "write it down", "unknown": [1, {"a": 2}], "code_root": "~/Old"}
    _write_config(config_path, json.dumps(original), mode=0o640)
    replaced = []
    real_replace = os.replace

    def recording_replace(src, dst):
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(coderoot.os, "replace", recording_replace)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert json.loads(config_path.read_text()) == {
        "handoff_command": "write it down", "unknown": [1, {"a": 2}], "code_root": "~/Projects"}
    assert _mode(config_path) == 0o640
    assert len(replaced) == 1
    source, target = replaced[0]
    assert target == config_path
    assert source.parent == config_path.parent
    assert source != config_path
    assert line.status == "done"
    assert line.text.endswith("(was ~/Old)")
    assert sorted(p.name for p in config_path.parent.iterdir()) == [config_path.name]


def test_write_code_root_same_value_leaves_the_file_alone(home, config_path):
    content = '{"code_root":   "~/Projects", "x": 1}'
    _write_config(config_path, content)
    before = config_path.stat().st_mtime_ns
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert line.status == "ok"
    assert config_path.read_text() == content
    assert config_path.stat().st_mtime_ns == before


def test_write_code_root_default_with_another_value_in_the_file(home, config_path):
    _write_config(config_path, json.dumps({"code_root": "~/Old"}))
    line = coderoot.write_code_root(home / "Desktop/Code", home, dry_run=False)
    assert json.loads(config_path.read_text()) == {"code_root": "~/Desktop/Code"}
    assert line.status == "done"
    assert line.text.endswith("(was ~/Old)")


@pytest.mark.parametrize("content", ["[1, 2]", "not json {", '"a string"'])
def test_write_code_root_refuses_a_file_that_is_not_an_object(home, config_path, content):
    _write_config(config_path, content)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert config_path.read_text() == content
    assert line == Line(
        "failed", f"not changing {shown(config_path, home)}: it is not a JSON object")


def test_write_code_root_dry_run_new_file_writes_nothing(home, config_path):
    line = coderoot.write_code_root(home / "Projects", home, dry_run=True)
    assert line.status == "would"
    assert "~/Projects" in line.text
    assert not config_path.parent.exists()


def test_write_code_root_dry_run_merge_writes_nothing(home, config_path):
    content = json.dumps({"code_root": "~/Old", "x": 1})
    _write_config(config_path, content)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=True)
    assert line.status == "would"
    assert config_path.read_text() == content
    assert sorted(p.name for p in config_path.parent.iterdir()) == [config_path.name]


def test_write_code_root_through_a_symlink_writes_the_linked_file(home, config_path, tmp_path):
    # Dotfile managers keep the real file elsewhere and link to it.
    real = tmp_path / "dotfiles" / "cmux-work.json"
    _write_config(real, json.dumps({"code_root": "~/Old", "x": 1}), mode=0o640)
    config_path.parent.mkdir(parents=True)
    config_path.symlink_to(real)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert config_path.is_symlink()
    assert os.readlink(config_path) == str(real)
    assert json.loads(real.read_text()) == {"code_root": "~/Projects", "x": 1}
    assert _mode(real) == 0o640
    # The temporary file went in the target's folder and is gone.
    assert sorted(p.name for p in real.parent.iterdir()) == [real.name]
    assert sorted(p.name for p in config_path.parent.iterdir()) == [config_path.name]
    assert line == Line(
        "done", f"code folder set to ~/Projects in {shown(config_path, home)} (was ~/Old)")


@pytest.mark.parametrize("dry_run", [False, True])
def test_write_code_root_refuses_a_link_to_a_missing_file(home, config_path, tmp_path, dry_run):
    missing = tmp_path / "gone" / "cmux-work.json"
    config_path.parent.mkdir(parents=True)
    config_path.symlink_to(missing)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=dry_run)
    assert line == Line("failed", f"not changing {shown(config_path, home)}: it is a link to "
                                  f"{shown(missing, home)}, which does not exist")
    assert config_path.is_symlink()
    assert not missing.parent.exists()
    assert sorted(p.name for p in config_path.parent.iterdir()) == [config_path.name]


def test_write_code_root_dry_run_through_a_symlink_writes_nothing(home, config_path, tmp_path):
    real = tmp_path / "dotfiles" / "cmux-work.json"
    content = json.dumps({"code_root": "~/Old"})
    _write_config(real, content)
    config_path.parent.mkdir(parents=True)
    config_path.symlink_to(real)
    line = coderoot.write_code_root(home / "Projects", home, dry_run=True)
    assert line == Line(
        "would", f"set code folder to ~/Projects in {shown(config_path, home)} (was ~/Old)")
    assert config_path.is_symlink()
    assert real.read_text() == content
    assert sorted(p.name for p in real.parent.iterdir()) == [real.name]


def test_write_code_root_cleans_the_old_value_it_prints(home, config_path):
    _write_config(config_path, json.dumps({"code_root": "~/Old\u001b[2J"}))
    line = coderoot.write_code_root(home / "Projects", home, dry_run=False)
    assert line.status == "done"
    assert line.text.isprintable()
