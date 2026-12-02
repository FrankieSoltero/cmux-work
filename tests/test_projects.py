import json
import os
import stat
from pathlib import Path

import pytest

from cmuxwork import projects
from cmuxwork.projects import Project


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    """Point the state file and code root at a temp dir in every test."""
    state = tmp_path / "config" / "cmux-work" / "projects.json"
    root = tmp_path / "Code"
    root.mkdir()
    monkeypatch.setenv("CMUX_WORK_STATE_FILE", str(state))
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(root))
    return state, root


@pytest.fixture
def state_path(isolated_paths):
    return isolated_paths[0]


@pytest.fixture
def code_root(isolated_paths):
    return isolated_paths[1]


# --- First run ---------------------------------------------------------------

def test_first_run_no_state_file_loads_empty(state_path):
    assert not state_path.exists()
    assert projects.load_state() == {}


# --- Round trip --------------------------------------------------------------

def test_round_trip_save_then_load_equal(state_path):
    data = {
        "demo_skill": Project("demo_skill", Path("/abs/demo_skill"), "Red"),
        "x": Project("x", Path("/abs/x"), "Orange", parked_at=5.0, stop_failed_at=7.5),
    }
    projects.save_state(data)
    assert projects.load_state() == data


def test_round_trip_file_shape(state_path):
    projects.save_state({"demo_skill": Project("demo_skill", Path("/abs/demo_skill"), "Red")})
    assert json.loads(state_path.read_text()) == {
        "version": 1,
        "projects": {
            "demo_skill": {
                "path": "/abs/demo_skill",
                "color": "Red",
                "parked_at": None,
                "stop_failed_at": None,
            }
        },
    }


def test_round_trip_file_mode_0600_parent_0700(state_path):
    projects.save_state({"x": Project("x", Path("/abs/x"), "Orange")})
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(state_path.parent.stat().st_mode) == 0o700


def test_round_trip_written_via_temp_file_and_os_replace(state_path, monkeypatch):
    calls = []
    real_replace = os.replace

    def recording_replace(src, dst):
        calls.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(projects.os, "replace", recording_replace)
    projects.save_state({"x": Project("x", Path("/abs/x"), "Orange")})
    assert len(calls) == 1
    src, dst = calls[0]
    assert dst == state_path
    assert src.parent == state_path.parent
    assert src != state_path
    assert not src.exists()
    assert sorted(p.name for p in state_path.parent.iterdir()) == ["projects.json"]


# --- Corrupt state -----------------------------------------------------------

VALID_ENTRY = {"path": "/abs/x", "color": "Red", "parked_at": None, "stop_failed_at": None}

CORRUPT_CONTENTS = [
    b"{not json",
    b"\xff\xfe\x00garbage",
    b"[]",
    b'{"projects": {}}',
    b'{"version": 2, "projects": {}}',
    b'{"version": 1}',
    b'{"version": 1, "projects": []}',
    json.dumps({"version": 1, "projects": {"x": "nope"}}).encode(),
    json.dumps({"version": 1, "projects": {"x": {**VALID_ENTRY, "path": 1}}}).encode(),
    json.dumps({"version": 1, "projects": {"x": {**VALID_ENTRY, "color": None}}}).encode(),
    json.dumps({"version": 1, "projects": {"x": {**VALID_ENTRY, "parked_at": "soon"}}}).encode(),
    json.dumps({"version": 1, "projects": {"x": {**VALID_ENTRY, "stop_failed_at": True}}}).encode(),
    json.dumps({"version": 1, "projects": {"x": {"path": "/abs/x", "color": "Red"}}}).encode(),
]


@pytest.mark.parametrize("content", CORRUPT_CONTENTS)
def test_corrupt_state_renamed_warned_and_empty(state_path, monkeypatch, capsys, content):
    state_path.parent.mkdir(parents=True)
    state_path.write_bytes(content)
    monkeypatch.setattr(projects.time, "time", lambda: 1700000000.9)

    assert projects.load_state() == {}

    assert not state_path.exists()
    moved = state_path.parent / "projects.json.corrupt-1700000000"
    assert moved.read_bytes() == content
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1
    assert err.endswith("\n")


# --- Colours -----------------------------------------------------------------

def test_colour_constants_exact():
    assert not hasattr(projects, "DEFAULT_COLORS")
    assert projects.HOME_COLOR == "Charcoal"
    assert projects.COLOR_ORDER == [
        "Orange", "Teal", "Magenta", "Amber", "Aqua", "Indigo", "Olive", "Rose",
        "Navy", "Brown", "Crimson", "Red", "Green", "Purple", "Blue",
    ]
    assert projects.HOME_COLOR not in projects.COLOR_ORDER


def test_first_project_colour_on_empty_state(code_root, state_path):
    p = projects.ensure_project("demo_skill", code_root / "demo_skill")
    assert p == Project("demo_skill", code_root / "demo_skill", projects.COLOR_ORDER[0])
    assert projects.load_state() == {"demo_skill": p}


def test_new_project_colour_follows_colours_in_state(code_root):
    stored = {
        "ledger-service": Project("ledger-service", Path("/abs/ledger-service"), "Orange"),
        "sample-plugins": Project("sample-plugins", Path("/abs/sample-plugins"), "Magenta"),
    }
    projects.save_state(stored)
    assert projects.ensure_project("sparkUp", code_root / "sparkUp").color == "Teal"
    assert projects.ensure_project("Planning_Budgets_tool",
                                   code_root / "Planning_Budgets_tool").color == "Amber"
    state = projects.load_state()
    assert {name: p.color for name, p in state.items()} == {
        "ledger-service": "Orange", "sample-plugins": "Magenta",
        "sparkUp": "Teal", "Planning_Budgets_tool": "Amber",
    }


def test_new_project_colour_skips_used_colours(code_root):
    projects.ensure_project("a", code_root / "a")
    projects.ensure_project("b", code_root / "b")
    assert [p.color for p in projects.load_state().values()] == ["Orange", "Teal"]


def test_next_color_first_unused():
    assert projects.next_color([]) == "Orange"
    assert projects.next_color(["Orange", "Magenta"]) == "Teal"
    assert projects.next_color(iter(["Orange", "Teal"])) == "Magenta"


def test_colours_exhausted_returns_first():
    assert projects.next_color(projects.COLOR_ORDER) == projects.COLOR_ORDER[0]
    assert projects.next_color(projects.COLOR_ORDER + ["Charcoal"]) == "Orange"


def test_ensure_existing_returned_unchanged_and_not_rewritten(code_root, monkeypatch):
    existing = Project("demo_skill", Path("/elsewhere/demo_skill"), "Teal", parked_at=3.0)
    projects.save_state({"demo_skill": existing})

    def fail_save(_projects):
        raise AssertionError("state file must not be rewritten")

    monkeypatch.setattr(projects, "save_state", fail_save)
    assert projects.ensure_project("demo_skill", code_root / "demo_skill") == existing


# --- Update ------------------------------------------------------------------

def _seed_x():
    projects.save_state({"x": Project("x", Path("/abs/x"), "Orange", parked_at=1.0, stop_failed_at=2.0)})


def test_update_sets_parked_at_keeps_stop_failed_at_and_saves():
    _seed_x()
    p = projects.update_project("x", parked_at=5.0)
    assert p.parked_at == 5.0
    assert p.stop_failed_at == 2.0
    assert projects.load_state()["x"] == Project("x", Path("/abs/x"), "Orange", 5.0, 2.0)


def test_update_sets_stop_failed_at_keeps_parked_at():
    _seed_x()
    p = projects.update_project("x", stop_failed_at=9.0)
    assert (p.parked_at, p.stop_failed_at) == (1.0, 9.0)
    assert projects.load_state()["x"].stop_failed_at == 9.0


def test_update_clear_parked_at_with_none_and_saves():
    _seed_x()
    p = projects.update_project("x", parked_at=None)
    assert p.parked_at is None
    assert p.stop_failed_at == 2.0
    assert projects.load_state()["x"].parked_at is None


def test_update_clear_both_fields():
    _seed_x()
    projects.update_project("x", parked_at=None, stop_failed_at=None)
    stored = projects.load_state()["x"]
    assert (stored.parked_at, stored.stop_failed_at) == (None, None)


def test_update_unknown_raises_value_error():
    _seed_x()
    with pytest.raises(ValueError):
        projects.update_project("nope", parked_at=5.0)


# --- Forget ------------------------------------------------------------------

def test_forget_known_removes_and_returns_true():
    _seed_x()
    projects.save_state({**projects.load_state(), "y": Project("y", Path("/abs/y"), "Teal")})
    assert projects.forget_project("x") is True
    assert list(projects.load_state()) == ["y"]


def test_forget_unknown_returns_false():
    _seed_x()
    assert projects.forget_project("nope") is False
    assert list(projects.load_state()) == ["x"]


# --- Resolve -----------------------------------------------------------------

def test_resolve_existing_folder(code_root):
    (code_root / "demo_skill").mkdir()
    assert projects.resolve_project("demo_skill") == code_root / "demo_skill"


def test_resolve_symlink_to_folder_inside_root_is_allowed(code_root):
    (code_root / "real").mkdir()
    (code_root / "alias").symlink_to(code_root / "real")
    assert projects.resolve_project("alias") == code_root / "alias"


@pytest.mark.parametrize("name", ["-x", "--name", "--command=touch x"])
def test_resolve_rejects_a_name_that_starts_with_a_dash(code_root, name):
    # The name is passed as the value of `cmux new-workspace --name`; a value
    # that starts with `-` could be read as one of cmux's own options.
    (code_root / name).mkdir()
    with pytest.raises(ValueError) as excinfo:
        projects.resolve_project(name)
    assert "\n" not in str(excinfo.value)


@pytest.mark.parametrize(
    "name", [".", "..", "../x", "a/b", "", "missing", "notes.txt", "escape", "multi\nline"]
)
def test_resolve_rejects_with_one_line_value_error(code_root, tmp_path, name):
    # Every rejected name except "missing" would point at something that exists.
    (tmp_path / "x").mkdir()
    (code_root / "a").mkdir()
    (code_root / "a" / "b").mkdir()
    (code_root / "notes.txt").write_text("hi")
    outside = tmp_path / "outside"
    outside.mkdir()
    (code_root / "escape").symlink_to(outside)

    with pytest.raises(ValueError) as excinfo:
        projects.resolve_project(name)
    message = str(excinfo.value)
    assert message
    assert "\n" not in message


# --- New folder names --------------------------------------------------------

@pytest.mark.parametrize("name", ["my_app", "Rock Climber 2", "a.b-c", "x" * 64, "_x", "9"])
def test_valid_new_name_returned_unchanged(name):
    assert projects.validate_new_folder_name(name) == name


@pytest.mark.parametrize(
    "name",
    [".hidden", "-x", "a/b", "a\\b", "", "x ", "x.", "x" * 65, "..", " x", "x\n", "a\0b", "naïve"],
)
def test_invalid_new_name_raises_value_error(name):
    with pytest.raises(ValueError) as excinfo:
        projects.validate_new_folder_name(name)
    assert "\n" not in str(excinfo.value)
