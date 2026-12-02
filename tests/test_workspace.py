"""Tests for cmuxwork.workspace.

The real cmux is never run: `cmuxwork.cmux.run` is replaced by a function
that fails the test, and every `cmuxwork.cmux` function the module calls is
replaced by a fake that records its calls in one ordered log. The state file
and the code root point at a pytest temporary directory.
"""
import errno
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from cmuxwork import cmux, config, projects, workers, workspace
from cmuxwork.cmux import CmuxError, Surface, Workspace

RESUME_ID = "abcdef01-aaaa-bbbb-cccc-1234567890ab"


def _session_command(resume=None):
    """The project-session command as Global Constraints spell it, for the real prompts folder."""
    path = shlex.quote(str(config.prompts_dir() / config.PROJECT_INSTRUCTION_FILE))
    start = "claude --permission-mode auto"
    if resume is not None:
        start += f" --resume {resume}"
    return f"{start} --append-system-prompt-file {path}"


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not run the real cmux")


def _master_command():
    """The master command as Global Constraints spell it, for the real prompts folder."""
    prompts = config.prompts_dir()
    return (f"cd {shlex.quote(str(config.master_dir()))} && claude --permission-mode auto "
            f"--append-system-prompt-file "
            f"{shlex.quote(str(prompts / config.MASTER_INSTRUCTION_FILE))} 'Start up.'")


def _workspace(title, ref="workspace:7", surfaces=("surface:20", "surface:21"), *, types=None,
               tty=None):
    types = types or {}
    return Workspace(
        id=f"ID-{ref}",
        ref=ref,
        title=title,
        description=None,
        pinned=False,
        surfaces=tuple(
            Surface(id=f"ID-{s}", ref=s, title="Terminal", tty=tty,
                    type=types.get(s, "terminal"), pane_ref=f"pane:{i}")
            for i, s in enumerate(surfaces)
        ),
    )


class FakeCmux:
    """Stands in for the cmux functions; records every call in order."""

    def __init__(self):
        self.log = []
        self.existing = {}          # title -> Workspace already open
        self.created_surfaces = ("surface:20", "surface:21")
        self.action_errors = {}     # action -> CmuxError
        self.new_workspace_error = None
        self.split_surface = "surface:30"
        self.ready_on_poll = 1      # the tree() poll from which every surface has a tty; 0 = never
        self.polls = 0
        self.workspaces = {}        # ref -> list of surface refs, as tree() reports them
        self.kept = []              # what workers.kept_worktrees returns
        self.kept_error = None      # what workers.kept_worktrees raises instead
        self.kept_calls = []        # (project name, project path) per kept_worktrees call

    def kept_worktrees(self, project_name, project_path):
        self.kept_calls.append((project_name, Path(project_path)))
        if self.kept_error is not None:
            raise self.kept_error
        return list(self.kept)

    def find_workspace(self, title, workspaces=None):
        self.log.append(("find_workspace", title))
        found = self.existing.get(title)
        if found is not None:
            self.workspaces.setdefault(found.ref, [s.ref for s in found.surfaces])
        return found

    def new_workspace(self, name, cwd, layout, *, focus=True):
        self.log.append(("new_workspace", name, Path(cwd), layout, focus))
        if self.new_workspace_error:
            raise self.new_workspace_error
        created = _workspace(name, surfaces=self.created_surfaces)
        self.workspaces[created.ref] = list(self.created_surfaces)
        return created

    def new_split(self, workspace_ref, surface_ref, direction="right"):
        self.log.append(("new_split", workspace_ref, surface_ref, direction))
        self.workspaces.setdefault(workspace_ref, []).append(self.split_surface)
        return Surface(id="ID-split", ref=self.split_surface, title="Terminal", tty=None,
                       type="terminal", pane_ref="pane:9")

    def tree(self):
        self.log.append(("tree",))
        self.polls += 1
        ready = self.ready_on_poll and self.polls >= self.ready_on_poll
        return [_workspace(ref, ref=ref, surfaces=tuple(refs), tty="ttys001" if ready else None)
                for ref, refs in self.workspaces.items()]

    def sleep(self, seconds):
        self.log.append(("sleep", seconds))

    def workspace_action(self, ref, action, *, title=None, color=None, description=None):
        entry = ("workspace_action", ref, action)
        if color is not None:
            entry += (color,)
        self.log.append(entry)
        if action in self.action_errors:
            raise self.action_errors[action]

    def select_workspace(self, ref):
        self.log.append(("select_workspace", ref))

    def send_text(self, surface_ref, text):
        self.log.append(("send_text", surface_ref, text))

    def send_key(self, surface_ref, key):
        self.log.append(("send_key", surface_ref, key))

    def close_ephemeral_launcher(self):
        self.log.append(("close_ephemeral_launcher",))

    def names(self):
        return [entry[0] for entry in self.log]

    def cmux_names(self):
        return [n for n in self.names()
                if n not in ("ensure_project", "update_project", "tree", "sleep")]


@pytest.fixture
def root(tmp_path, monkeypatch):
    code = tmp_path / "Code"
    code.mkdir()
    monkeypatch.setenv("CMUX_WORK_STATE_FILE", str(tmp_path / "config" / "projects.json"))
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(code))
    return code


@pytest.fixture
def fake(root, monkeypatch):
    fake = FakeCmux()
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(cmux, "close_workspace", _forbidden)
    for name in ("find_workspace", "new_workspace", "workspace_action", "select_workspace",
                 "send_text", "send_key", "close_ephemeral_launcher", "new_split", "tree"):
        monkeypatch.setattr(cmux, name, getattr(fake, name))
    monkeypatch.setattr(workspace, "_sleep", fake.sleep)
    # Opening a project lists its kept worker worktrees; no test runs the real git for it.
    monkeypatch.setattr(workers, "kept_worktrees", fake.kept_worktrees)
    real_ensure, real_update = projects.ensure_project, projects.update_project

    def ensure(name, path):
        fake.log.append(("ensure_project", name))
        return real_ensure(name, path)

    def update(name, **kwargs):
        fake.log.append(("update_project", name, kwargs))
        return real_update(name, **kwargs)

    monkeypatch.setattr(projects, "ensure_project", ensure)
    monkeypatch.setattr(projects, "update_project", update)
    return fake


@pytest.fixture
def proj(root):
    (root / "proj").mkdir()
    return root / "proj"


def _commands_anywhere(value):
    if isinstance(value, dict):
        return ("command" in value) or any(_commands_anywhere(v) for v in value.values())
    if isinstance(value, list):
        return any(_commands_anywhere(v) for v in value)
    return False


# --- Layouts -----------------------------------------------------------------

def test_project_layout_is_two_plain_terminal_panes():
    assert workspace.PROJECT_LAYOUT == {
        "direction": "horizontal", "split": 0.6, "children": [
            {"pane": {"surfaces": [{"type": "terminal"}]}},
            {"pane": {"surfaces": [{"type": "terminal"}]}}]}


def test_home_layout_is_two_plain_terminal_panes():
    assert workspace.HOME_LAYOUT == {
        "direction": "horizontal", "split": 0.5, "children": [
            {"pane": {"surfaces": [{"type": "terminal"}]}},
            {"pane": {"surfaces": [{"type": "terminal"}]}}]}


def test_layouts_passed_to_new_workspace_have_no_command_key(fake, proj):
    workspace.open_project("proj")
    workspace.open_home()
    layouts = [entry[3] for entry in fake.log if entry[0] == "new_workspace"]
    assert len(layouts) == 2
    assert not any(_commands_anywhere(layout) for layout in layouts)


# --- New workspace -----------------------------------------------------------

def test_new_workspace_creates_starts_claude_pins_colours_and_prints(fake, proj, capsys):
    assert workspace.cmd_open("proj", None) == 0
    color = projects.load_state()["proj"].color
    assert fake.log == [
        ("find_workspace", "proj"),
        ("ensure_project", "proj"),
        ("new_workspace", "proj", proj, workspace.PROJECT_LAYOUT, True),
        ("send_text", "surface:20", _session_command()),
        ("send_key", "surface:20", "enter"),
        ("workspace_action", "workspace:7", "pin"),
        ("workspace_action", "workspace:7", "set-color", color),
        ("update_project", "proj", {"parked_at": None, "stop_failed_at": None}),
        ("close_ephemeral_launcher",),
    ]
    out = capsys.readouterr()
    assert out.out == "Opened proj\n"
    assert out.err == ""


def test_new_workspace_clears_parked_and_stop_failed(fake, proj):
    projects.ensure_project("proj", proj)
    projects.update_project("proj", parked_at=5.0, stop_failed_at=6.0)
    workspace.open_project("proj")
    saved = projects.load_state()["proj"]
    assert saved.parked_at is None and saved.stop_failed_at is None


def test_new_workspace_returns_workspace_and_created_true(fake, proj):
    ws, created = workspace.open_project("proj")
    assert created is True
    assert ws.title == "proj" and ws.ref == "workspace:7"


def test_new_workspace_without_surfaces_raises_and_sends_nothing(fake, proj):
    fake.created_surfaces = ()
    with pytest.raises(CmuxError):
        workspace.open_project("proj")
    assert "send_text" not in fake.names() and "send_key" not in fake.names()


# --- Already open ------------------------------------------------------------

def test_already_open_only_selects_and_prints_focused(fake, proj, capsys):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    assert workspace.cmd_open("proj", None) == 0
    assert fake.log == [
        ("find_workspace", "proj"),
        ("select_workspace", "workspace:3"),
        ("close_ephemeral_launcher",),
    ]
    assert capsys.readouterr().out == "Focused proj\n"


def test_already_open_returns_created_false(fake, proj):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    ws, created = workspace.open_project("proj")
    assert created is False and ws.ref == "workspace:3"


# --- Resume ------------------------------------------------------------------

def test_resume_sends_claude_resume_command(fake, proj):
    workspace.open_project("proj", resume=RESUME_ID)
    assert ("send_text", "surface:20", _session_command(RESUME_ID)) in fake.log


def test_resume_upper_case_id_accepted(fake, proj):
    workspace.open_project("proj", resume=RESUME_ID.upper())
    assert ("send_text", "surface:20", _session_command(RESUME_ID.upper())) in fake.log


def test_resume_already_open_focuses_and_ignores_resume(fake, proj, capsys):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    assert workspace.cmd_open("proj", RESUME_ID) == 0
    assert fake.cmux_names() == ["find_workspace", "select_workspace", "close_ephemeral_launcher"]
    assert capsys.readouterr().out == "Focused proj\n"


# --- Bad resume id -----------------------------------------------------------

@pytest.mark.parametrize("bad", ["x; rm -rf ~", "", f"{RESUME_ID}\n", f"{RESUME_ID} x",
                                 "abcdef01-aaaa-bbbb-cccc-1234567890a"])
def test_bad_resume_id_raises_value_error_before_any_cmux_call(fake, proj, bad):
    with pytest.raises(ValueError):
        workspace.open_project("proj", resume=bad)
    assert fake.log == []


def test_bad_resume_id_rejected_even_when_already_open(fake, proj):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    with pytest.raises(ValueError):
        workspace.open_project("proj", resume="x; rm -rf ~")
    assert fake.log == []


def test_bad_resume_id_cmd_open_exits_1(fake, proj, capsys):
    assert workspace.cmd_open("proj", "x; rm -rf ~") == 1
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "new_workspace" not in fake.names()
    assert "close_ephemeral_launcher" not in fake.names()


# --- Project-session command -------------------------------------------------

@pytest.fixture
def prompts(tmp_path, monkeypatch):
    """Point `config.prompts_dir()` at a temporary folder; returns a setter."""
    def use(folder, *, with_file=True):
        folder.mkdir(parents=True, exist_ok=True)
        if with_file:
            (folder / config.PROJECT_INSTRUCTION_FILE).write_text("report in\n")
        monkeypatch.setattr(config, "prompts_dir", lambda: folder)
        return folder / config.PROJECT_INSTRUCTION_FILE
    return use


def test_plain_open_project_command(prompts, tmp_path):
    instruction = prompts(tmp_path / "prompts")
    assert workspace.project_command(None) == (
        f"claude --permission-mode auto --append-system-prompt-file {instruction}")


def test_resume_project_command(prompts, tmp_path):
    instruction = prompts(tmp_path / "prompts")
    assert workspace.project_command(RESUME_ID) == (
        f"claude --permission-mode auto --resume {RESUME_ID} "
        f"--append-system-prompt-file {instruction}")


def test_plain_open_project_command_uses_real_instruction_file():
    real = config.prompts_dir() / config.PROJECT_INSTRUCTION_FILE
    assert real.is_file()
    assert workspace.project_command(None) == (
        f"claude --permission-mode auto --append-system-prompt-file {shlex.quote(str(real))}")
    assert workspace.project_command(None) == _session_command()
    assert workspace.project_command(RESUME_ID) == _session_command(RESUME_ID)


@pytest.mark.parametrize("resume", [None, RESUME_ID])
def test_project_command_opens_in_auto_mode(resume):
    # Spec Revision 4: every project session opens in auto mode.
    argv = shlex.split(workspace.project_command(resume))
    assert argv[:3] == ["claude", "--permission-mode", "auto"]
    assert argv.count("--permission-mode") == 1


def test_bad_resume_id_project_command_raises():
    with pytest.raises(ValueError):
        workspace.project_command("x; rm -rf ~")


def test_quoting_prompts_path_with_space_is_single_quoted(prompts, tmp_path):
    instruction = prompts(tmp_path / "my prompts")
    assert " " in str(instruction)
    assert workspace.project_command(None) == (
        f"claude --permission-mode auto --append-system-prompt-file '{instruction}'")
    assert workspace.project_command(RESUME_ID) == (
        f"claude --permission-mode auto --resume {RESUME_ID} "
        f"--append-system-prompt-file '{instruction}'")


@pytest.mark.parametrize("folder_name", ["back\\slash", "bell\x07char", "new\nline"])
def test_unsafe_path_raises_value_error_naming_the_path(prompts, tmp_path, folder_name):
    instruction = prompts(tmp_path / folder_name)
    assert instruction.is_file()
    with pytest.raises(ValueError) as info:
        workspace.project_command(None)
    message = str(info.value)
    assert workspace._printable(instruction) in message
    assert len(message.splitlines()) == 1


@pytest.mark.parametrize("folder_name", ["back\\slash", "bell\x07char"])
def test_unsafe_path_raises_before_any_cmux_call(fake, proj, prompts, tmp_path, folder_name):
    prompts(tmp_path / folder_name)
    with pytest.raises(ValueError):
        workspace.open_project("proj")
    assert fake.log == []
    assert not config.state_file().exists()


def test_missing_file_raises_one_line_value_error(prompts, tmp_path):
    instruction = prompts(tmp_path / "prompts", with_file=False)
    with pytest.raises(ValueError) as info:
        workspace.project_command(None)
    message = str(info.value)
    assert len(message.splitlines()) == 1
    assert str(instruction) in message


def test_missing_file_raises_before_any_cmux_call(fake, proj, prompts, tmp_path, capsys):
    prompts(tmp_path / "prompts", with_file=False)
    with pytest.raises(ValueError):
        workspace.open_project("proj")
    assert fake.log == []
    assert workspace.cmd_open("proj", None) == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert fake.log == []
    assert not config.state_file().exists()


def test_missing_file_refuses_even_when_already_open(fake, proj, prompts, tmp_path):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    prompts(tmp_path / "prompts", with_file=False)
    with pytest.raises(ValueError):
        workspace.open_project("proj")
    assert fake.log == []


@pytest.mark.parametrize("resume", [None, RESUME_ID])
def test_typed_text_is_project_command_then_enter_only(fake, proj, prompts, tmp_path, resume):
    prompts(tmp_path / "my prompts")
    expected = workspace.project_command(resume)
    workspace.open_project("proj", resume=resume)
    typed = [entry for entry in fake.log if entry[0] in ("send_text", "send_key")]
    assert typed == [("send_text", "surface:20", expected), ("send_key", "surface:20", "enter")]


def test_already_open_types_nothing(fake, proj, prompts, tmp_path):
    prompts(tmp_path / "prompts")
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    workspace.open_project("proj", resume=RESUME_ID)
    assert fake.log == [("find_workspace", "proj"), ("select_workspace", "workspace:3")]


# --- Reserved master name ----------------------------------------------------

@pytest.mark.parametrize("name", ["home-master", "Home_Master_notes", "home-master-x",
                                  "HOME-MASTER"])
def test_reserved_master_name_refused_before_any_cmux_call(fake, root, name, capsys):
    (root / name).mkdir()
    with pytest.raises(ValueError) as info:
        workspace.open_project(name)
    assert str(info.value) == f"'{name}' is reserved for the Home master agent"
    assert fake.log == []
    assert not config.state_file().exists()
    assert workspace.cmd_open(name, None) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == f"cmux-work: '{name}' is reserved for the Home master agent\n"
    assert fake.log == []
    assert not config.state_file().exists()


def test_reserved_master_name_refused_even_when_already_open(fake, root):
    (root / "home-master").mkdir()
    fake.existing["home-master"] = _workspace("home-master", ref="workspace:3")
    with pytest.raises(ValueError):
        workspace.open_project("home-master", resume=RESUME_ID)
    assert fake.log == []


def test_ordinary_name_starting_with_home_is_not_reserved(fake, root):
    (root / "homework").mkdir()
    ws, created = workspace.open_project("homework")
    assert created is True and ws.title == "homework"
    assert "homework" in projects.load_state()


# --- Reserved board workspace name -------------------------------------------

HOME_RESERVED = "'Home' is reserved for the board's workspace"


def test_board_workspace_name_refused_before_any_cmux_call(fake, root, capsys):
    # A project workspace titled `Home` would be taken for the board by
    # `cmux-work home`.
    (root / "Home").mkdir()
    with pytest.raises(ValueError) as info:
        workspace.open_project("Home")
    assert str(info.value) == HOME_RESERVED
    assert fake.log == []
    assert workspace.cmd_open("Home", None) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == f"cmux-work: {HOME_RESERVED}\n"
    assert fake.log == []
    assert not config.state_file().exists()


def test_board_workspace_name_refused_even_when_already_open(fake, root):
    (root / "Home").mkdir()
    fake.existing["Home"] = _workspace("Home", ref="workspace:3")
    with pytest.raises(ValueError):
        workspace.open_project("Home", resume=RESUME_ID)
    assert fake.log == []


@pytest.mark.parametrize("name", ["Homes", "home2", "MyHome"])
def test_names_near_the_board_workspace_name_are_not_reserved(fake, root, name):
    (root / name).mkdir()
    ws, created = workspace.open_project(name)
    assert created is True and ws.title == name
    assert name in projects.load_state()


# --- Unknown folder ----------------------------------------------------------

def test_unknown_folder_exits_1_with_resolve_message(fake, root, capsys):
    with pytest.raises(ValueError) as info:
        projects.resolve_project("missing")
    assert workspace.cmd_open("missing", None) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == f"cmux-work: {info.value}\n"
    assert fake.cmux_names() == []
    assert not config.state_file().exists()


# --- Home --------------------------------------------------------------------

HINT = 'First start: in the master pane choose "Yes, I trust this folder" (Down, then Enter)\n'
NOT_STARTED = "the master was not started — close that pane and run cmux-work home again"


def _typed(fake):
    return [entry for entry in fake.log if entry[0] in ("send_text", "send_key")]


def _made_pane(fake):
    return "new_workspace" in fake.names() or "new_split" in fake.names()


def test_home_new_creates_two_panes_starts_board_and_master_pins_charcoal_moves_top(
        fake, root, capsys):
    folder = config.master_dir()
    assert not folder.exists()
    assert workspace.cmd_home() == 0
    assert fake.log == [
        ("find_workspace", "Home"),
        ("new_workspace", "Home", root, workspace.HOME_LAYOUT, True),
        ("send_text", "surface:20", "work-status --watch"),
        ("send_key", "surface:20", "enter"),
        ("tree",),
        ("send_text", "surface:21", _master_command()),
        ("send_key", "surface:21", "enter"),
        ("workspace_action", "workspace:7", "pin"),
        ("workspace_action", "workspace:7", "set-color", "Charcoal"),
        ("workspace_action", "workspace:7", "move-top"),
        ("close_ephemeral_launcher",),
    ]
    assert capsys.readouterr().out == "Opened Home\n" + HINT
    assert folder.is_dir()
    assert folder.stat().st_mode & 0o777 == 0o700


def test_home_new_returns_created_true_and_master_added_true(fake, root):
    ws, created, master_added = workspace.open_home()
    assert created is True and master_added is True and ws.title == "Home"


def test_home_new_creates_master_folder_parents_as_needed(fake, root, tmp_path, monkeypatch):
    folder = tmp_path / "deep" / "er" / "home-master"
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(folder))
    workspace.open_home()
    assert folder.is_dir() and folder.stat().st_mode & 0o777 == 0o700


def test_home_new_waits_for_master_surface_tty_before_typing(fake, root):
    fake.ready_on_poll = 3
    workspace.open_home()
    start = fake.log.index(("send_key", "surface:20", "enter")) + 1
    assert fake.log[start:start + 6] == [
        ("tree",), ("sleep", 0.5), ("tree",), ("sleep", 0.5), ("tree",),
        ("send_text", "surface:21", _master_command()),
    ]


def test_home_new_master_surface_never_ready_raises_and_types_no_master(fake, root, capsys):
    fake.ready_on_poll = 0
    with pytest.raises(CmuxError) as info:
        workspace.open_home()
    assert str(info.value) == f"the master pane surface:21 had no terminal after 9.5s; {NOT_STARTED}"
    assert fake.names().count("tree") == workspace._SURFACE_READY_TRIES == 20
    assert fake.log.count(("sleep", workspace._SURFACE_READY_INTERVAL)) == 19
    assert workspace._SURFACE_READY_INTERVAL == 0.5
    assert _typed(fake) == [("send_text", "surface:20", "work-status --watch"),
                            ("send_key", "surface:20", "enter")]
    fake.log.clear()
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert out.err.startswith("cmux-work: ")
    assert "close_ephemeral_launcher" not in fake.names()


def test_home_new_master_never_ready_still_pins_colours_and_moves_top(fake, root, capsys):
    fake.ready_on_poll = 0
    assert workspace.cmd_home() == 1
    assert [e for e in fake.log if e[0] == "workspace_action"] == [
        ("workspace_action", "workspace:7", "pin"),
        ("workspace_action", "workspace:7", "set-color", "Charcoal"),
        ("workspace_action", "workspace:7", "move-top"),
    ]
    assert ("send_text", "surface:21", _master_command()) not in fake.log
    assert capsys.readouterr().err == (
        f"cmux-work: the master pane surface:21 had no terminal after 9.5s; {NOT_STARTED}\n")


def test_home_board_only_adds_master_pane_by_split(fake, root, capsys):
    folder = config.master_dir()
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    assert workspace.cmd_home() == 0
    assert fake.log == [
        ("find_workspace", "Home"),
        ("new_split", "workspace:1", "surface:5", "right"),
        ("select_workspace", "workspace:1"),
        ("tree",),
        ("send_text", "surface:30", _master_command()),
        ("send_key", "surface:30", "enter"),
        ("close_ephemeral_launcher",),
    ]
    assert capsys.readouterr().out == "Focused Home\nAdded the master pane\n" + HINT
    assert folder.is_dir() and folder.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("board_only", [False, True])
def test_first_start_hint_not_printed_when_master_folder_already_existed(fake, root, capsys,
                                                                         board_only):
    config.master_dir().mkdir(parents=True)
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    assert workspace.cmd_home() == 0
    expected = "Focused Home\nAdded the master pane\n" if board_only else "Opened Home\n"
    assert capsys.readouterr().out == expected


def test_first_start_hint_not_printed_when_home_only_focused(fake, root, capsys):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1")
    assert not config.master_dir().exists()
    assert workspace.cmd_home() == 0
    assert capsys.readouterr().out == "Focused Home\n"


def test_home_board_only_returns_created_false_master_added_true(fake, root):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    ws, created, master_added = workspace.open_home()
    assert ws.ref == "workspace:1" and created is False and master_added is True


def test_home_board_only_counts_terminal_surfaces_only(fake, root):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:4", "surface:5"),
                                       types={"surface:4": "browser"})
    workspace.open_home()
    assert ("new_split", "workspace:1", "surface:5", "right") in fake.log
    assert all(entry[1] == "surface:30" for entry in _typed(fake))


def test_home_board_only_waits_for_tty_after_select(fake, root):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    fake.ready_on_poll = 2
    workspace.open_home()
    assert fake.log[1:7] == [
        ("new_split", "workspace:1", "surface:5", "right"),
        ("select_workspace", "workspace:1"),
        ("tree",), ("sleep", 0.5), ("tree",),
        ("send_text", "surface:30", _master_command()),
    ]


def test_home_board_only_split_never_ready_raises_and_types_nothing(fake, root, capsys):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    fake.ready_on_poll = 0
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == (
        f"cmux-work: the master pane surface:30 had no terminal after 9.5s; {NOT_STARTED}\n")
    assert _typed(fake) == []
    assert fake.names().count("tree") == 20
    assert "close_ephemeral_launcher" not in fake.names()


def test_home_board_only_select_failure_after_split_says_master_not_started(fake, root, capsys,
                                                                           monkeypatch):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))

    def select_workspace(ref):
        fake.log.append(("select_workspace", ref))
        raise CmuxError("Error: socket closed")

    monkeypatch.setattr(cmux, "select_workspace", select_workspace)
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == ("cmux-work: cannot show Home after adding the master pane surface:30 "
                       f"(Error: socket closed); {NOT_STARTED}\n")
    assert _typed(fake) == []
    assert "close_ephemeral_launcher" not in fake.names()


def test_wait_for_tty_ignores_the_surface_in_another_workspace(fake, root, capsys, monkeypatch):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    real_split = fake.new_split

    def new_split(workspace_ref, surface_ref, direction="right"):
        made = real_split(workspace_ref, surface_ref, direction)
        fake.workspaces[workspace_ref].remove(made.ref)      # gone from Home ...
        fake.workspaces["workspace:9"] = [made.ref]          # ... listed, with a tty, elsewhere
        return made

    monkeypatch.setattr(cmux, "new_split", new_split)
    assert workspace.cmd_home() == 1
    assert capsys.readouterr().err == (
        f"cmux-work: the master pane surface:30 had no terminal after 9.5s; {NOT_STARTED}\n")
    assert fake.names().count("tree") == 20
    assert _typed(fake) == []


@pytest.mark.parametrize("surfaces", [("surface:20", "surface:21"),
                                      ("surface:20", "surface:21", "surface:22")])
def test_home_already_two_panes_only_selects_and_prints_focused(fake, root, capsys, surfaces):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=surfaces)
    assert workspace.cmd_home() == 0
    assert fake.log == [
        ("find_workspace", "Home"),
        ("select_workspace", "workspace:1"),
        ("close_ephemeral_launcher",),
    ]
    assert capsys.readouterr().out == "Focused Home\n"


def test_home_already_two_panes_returns_master_added_false(fake, root):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1")
    ws, created, master_added = workspace.open_home()
    assert ws.ref == "workspace:1" and created is False and master_added is False


@pytest.mark.parametrize("surfaces,types", [((), {}), (("surface:4",), {"surface:4": "browser"})],
                         ids=["no-surface", "browser-only"])
def test_home_no_terminal_raises_one_line_and_types_nothing(fake, root, capsys, surfaces, types):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=surfaces, types=types)
    with pytest.raises(CmuxError) as info:
        workspace.open_home()
    assert len(str(info.value).splitlines()) == 1
    assert "new_split" not in fake.names() and _typed(fake) == []
    fake.log.clear()
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert "close_ephemeral_launcher" not in fake.names()


@pytest.mark.parametrize("surfaces,types", [
    ((), {}),
    (("surface:20",), {}),
    (("surface:20", "surface:21"), {"surface:21": "browser"}),
], ids=["none", "one", "one-terminal-one-browser"])
def test_home_new_with_fewer_than_two_terminals_raises_and_types_nothing(fake, root, monkeypatch,
                                                                         surfaces, types):
    fake.created_surfaces = surfaces
    real_new = fake.new_workspace

    def new_workspace(name, cwd, layout, *, focus=True):
        real_new(name, cwd, layout, focus=focus)
        return _workspace(name, surfaces=surfaces, types=types)

    monkeypatch.setattr(cmux, "new_workspace", new_workspace)
    with pytest.raises(CmuxError):
        workspace.open_home()
    assert _typed(fake) == []


# --- Master command ----------------------------------------------------------

@pytest.fixture
def master_prompts(monkeypatch):
    """Point `config.prompts_dir()` at a folder holding the master's two files."""
    def use(folder, *, instruction=True, settings=True):
        folder.mkdir(parents=True, exist_ok=True)
        if instruction:
            (folder / config.MASTER_INSTRUCTION_FILE).write_text("be the master\n")
        if settings:
            (folder / config.MASTER_SETTINGS_FILE).write_text("{}\n")
        monkeypatch.setattr(config, "prompts_dir", lambda: folder)
        return folder
    return use


def test_master_command_default_paths():
    command = workspace.master_command()
    assert command == _master_command()
    assert "--model" not in command
    assert (config.prompts_dir() / config.MASTER_INSTRUCTION_FILE).is_file()
    assert (config.prompts_dir() / config.MASTER_SETTINGS_FILE).is_file()


def test_master_command_quotes_paths_with_spaces(master_prompts, tmp_path, monkeypatch):
    folder = master_prompts(tmp_path / "my prompts")
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(tmp_path / "my master"))
    assert workspace.master_command() == (
        f"cd '{tmp_path / 'my master'}' && claude --permission-mode auto "
        f"--append-system-prompt-file '{folder / config.MASTER_INSTRUCTION_FILE}' 'Start up.'")


def test_master_command_exact_string(master_prompts, tmp_path, monkeypatch):
    folder = master_prompts(tmp_path / "prompts")
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(tmp_path / "master"))
    assert workspace.master_command() == (
        f"cd {tmp_path / 'master'} && claude --permission-mode auto "
        f"--append-system-prompt-file {folder / config.MASTER_INSTRUCTION_FILE} 'Start up.'")


def test_master_command_has_no_model_flag_and_ends_with_the_start_prompt():
    assert workspace._MASTER_START_PROMPT == "Start up."
    command = workspace.master_command()
    assert command.endswith(" 'Start up.'")
    argv = shlex.split(command)
    assert "--model" not in argv and not any(a.startswith("--model=") for a in argv)
    assert argv[-1] == "Start up."
    assert argv[-3:-1] == ["--append-system-prompt-file",
                           str(config.prompts_dir() / config.MASTER_INSTRUCTION_FILE)]


def test_master_command_carries_no_settings_flag_and_opens_in_auto_mode():
    # Decision C17: a `--settings` here would replace the one cmux's claude wrapper adds.
    command = workspace.master_command()
    assert "--settings" not in command
    assert config.MASTER_SETTINGS_FILE not in command
    argv = shlex.split(command)
    claude = argv.index("claude")
    assert argv[claude:claude + 3] == ["claude", "--permission-mode", "auto"]
    assert argv.count("--permission-mode") == 1


def _unsafe_setups():
    return [("master_dir", "back\\slash"), ("master_dir", "bell\x07char"),
            ("prompts", "back\\slash"), ("prompts", "new\nline")]


@pytest.mark.parametrize("where,name", _unsafe_setups())
def test_master_command_unsafe_path_raises_value_error(master_prompts, tmp_path, monkeypatch,
                                                       where, name):
    if where == "master_dir":
        master_prompts(tmp_path / "prompts")
        monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(tmp_path / name))
        bad = tmp_path / name
    else:
        bad = master_prompts(tmp_path / name)
    with pytest.raises(ValueError) as info:
        workspace.master_command()
    message = str(info.value)
    assert len(message.splitlines()) == 1
    assert workspace._printable(bad) in message


@pytest.mark.parametrize("where,name", _unsafe_setups())
def test_master_command_unsafe_path_raises_before_any_pane_is_made(fake, root, master_prompts,
                                                                tmp_path, monkeypatch, where, name):
    if where == "master_dir":
        master_prompts(tmp_path / "prompts")
        monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(tmp_path / name))
    else:
        master_prompts(tmp_path / name)
    with pytest.raises(ValueError):
        workspace.open_home()
    assert fake.log == [("find_workspace", "Home")]
    assert not config.master_dir().exists()


@pytest.mark.parametrize("missing", ["instruction", "settings"])
def test_master_command_missing_file_raises_one_line_value_error(master_prompts, tmp_path, missing):
    folder = master_prompts(tmp_path / "prompts", **{missing: False})
    name = config.MASTER_INSTRUCTION_FILE if missing == "instruction" else config.MASTER_SETTINGS_FILE
    with pytest.raises(ValueError) as info:
        workspace.master_command()
    message = str(info.value)
    assert len(message.splitlines()) == 1
    assert str(folder / name) in message


@pytest.mark.parametrize("missing", ["instruction", "settings"])
@pytest.mark.parametrize("board_only", [False, True])
def test_master_command_missing_file_raises_before_any_pane_is_made(fake, root, master_prompts,
                                                                    tmp_path, capsys, missing,
                                                                    board_only):
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    master_prompts(tmp_path / "prompts", **{missing: False})
    with pytest.raises(ValueError):
        workspace.open_home()
    assert fake.log == [("find_workspace", "Home")]
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert not _made_pane(fake) and _typed(fake) == []
    assert not config.master_dir().exists()


@pytest.mark.parametrize("missing", ["instruction", "settings"])
def test_two_pane_home_focused_even_with_missing_master_file(fake, root, master_prompts, tmp_path,
                                                             capsys, missing):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1")
    master_prompts(tmp_path / "prompts", **{missing: False})
    assert workspace.cmd_home() == 0
    assert fake.log == [
        ("find_workspace", "Home"),
        ("select_workspace", "workspace:1"),
        ("close_ephemeral_launcher",),
    ]
    assert capsys.readouterr().out == "Focused Home\n"
    assert not config.master_dir().exists()


@pytest.mark.parametrize("relative", ["relative/home-master", "~/home-master"])
def test_master_command_refuses_a_non_absolute_master_folder(fake, root, tmp_path, monkeypatch,
                                                             capsys, relative):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", relative)
    with pytest.raises(ValueError) as info:
        workspace.master_command()
    assert len(str(info.value).splitlines()) == 1 and relative in str(info.value)
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert not _made_pane(fake) and _typed(fake) == []
    assert not (tmp_path / "relative").exists() and not (tmp_path / "~").exists()


@pytest.mark.parametrize("board_only", [False, True])
def test_master_folder_path_is_a_regular_file_refused_before_any_pane(fake, root, tmp_path,
                                                                      monkeypatch, capsys,
                                                                      board_only):
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    blocker = tmp_path / "home-master-file"
    blocker.write_text("not a folder\n")
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(blocker))
    with pytest.raises(ValueError) as info:
        workspace.open_home()
    assert len(str(info.value).splitlines()) == 1 and str(blocker) in str(info.value)
    assert not _made_pane(fake) and _typed(fake) == []
    assert blocker.read_text() == "not a folder\n"


# --- Order when creating -----------------------------------------------------

@pytest.mark.parametrize("board_only", [False, True])
def test_order_folder_exists_and_commands_built_before_new_workspace_or_split(
        fake, root, monkeypatch, board_only):
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    seen = []
    real_new, real_split = fake.new_workspace, fake.new_split
    built = []
    real_master = workspace.master_command
    monkeypatch.setattr(workspace, "master_command",
                        lambda: built.append("master") or real_master())

    def new_workspace(*args, **kwargs):
        seen.append((config.master_dir().is_dir(), list(built)))
        return real_new(*args, **kwargs)

    def new_split(*args, **kwargs):
        seen.append((config.master_dir().is_dir(), list(built)))
        return real_split(*args, **kwargs)

    monkeypatch.setattr(cmux, "new_workspace", new_workspace)
    monkeypatch.setattr(cmux, "new_split", new_split)
    workspace.open_home()
    assert seen == [(True, ["master"])]


@pytest.mark.parametrize("board_only", [False, True])
def test_order_master_folder_cannot_be_created_raises_before_new_workspace_or_split(
        fake, root, tmp_path, monkeypatch, capsys, board_only):
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder\n")
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(blocker / "home-master"))
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert out.err.startswith("cmux-work: ")
    assert "new_workspace" not in fake.names() and "new_split" not in fake.names()
    assert _typed(fake) == []


# --- Master's rules as the master folder's project settings (decision C17) ----

def _project_settings():
    return config.master_dir() / ".claude" / "settings.json"


def _source_settings():
    return config.prompts_dir() / config.MASTER_SETTINGS_FILE


def _home_setup(fake, board_only):
    if board_only:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=("surface:5",))


def test_master_project_settings_constant():
    assert workspace._MASTER_PROJECT_SETTINGS == ".claude/settings.json"


@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_copied_byte_for_byte_with_private_modes(fake, root, board_only):
    _home_setup(fake, board_only)
    workspace.open_home()
    target = _project_settings()
    assert target.read_bytes() == _source_settings().read_bytes()
    assert target.parent.stat().st_mode & 0o777 == 0o700
    assert target.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in target.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_overwrite_an_older_copy_and_fix_its_mode(fake, root, board_only):
    _home_setup(fake, board_only)
    target = _project_settings()
    target.parent.mkdir(parents=True)
    target.write_text('{"permissions": {"defaultMode": "default"}}\n' * 50)
    target.chmod(0o644)
    workspace.open_home()
    assert target.read_bytes() == _source_settings().read_bytes()
    assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_written_before_new_workspace_or_split(fake, root, monkeypatch,
                                                               board_only):
    _home_setup(fake, board_only)
    real_write = workspace._write_master_settings

    def write(*args):
        real_write(*args)
        fake.log.append(("write_master_settings", _project_settings().read_bytes()))

    monkeypatch.setattr(workspace, "_write_master_settings", write)
    workspace.open_home()
    made = "new_split" if board_only else "new_workspace"
    names = fake.names()
    assert names.count("write_master_settings") == 1
    assert names.index("write_master_settings") < names.index(made)
    assert names[:2] == ["find_workspace", "write_master_settings"]
    assert fake.log[1][1] == _source_settings().read_bytes()


@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_present_when_the_pane_is_made(fake, root, monkeypatch, board_only):
    _home_setup(fake, board_only)
    seen = []
    real_new, real_split = fake.new_workspace, fake.new_split

    def new_workspace(*args, **kwargs):
        seen.append(_project_settings().read_bytes())
        return real_new(*args, **kwargs)

    def new_split(*args, **kwargs):
        seen.append(_project_settings().read_bytes())
        return real_split(*args, **kwargs)

    monkeypatch.setattr(cmux, "new_workspace", new_workspace)
    monkeypatch.setattr(cmux, "new_split", new_split)
    workspace.open_home()
    assert seen == [_source_settings().read_bytes()]


def test_master_settings_not_written_when_home_is_only_focused(fake, root):
    fake.existing["Home"] = _workspace("Home", ref="workspace:1")
    config.master_dir().mkdir(parents=True)
    assert workspace.cmd_home() == 0
    assert not (config.master_dir() / ".claude").exists()


def _break_claude_is_a_file():
    config.master_dir().mkdir(parents=True)
    (config.master_dir() / ".claude").write_text("not a folder\n")


def _break_settings_not_writable():
    _project_settings().parent.mkdir(parents=True)
    _project_settings().write_text("old\n")
    _project_settings().chmod(0o400)
    _project_settings().parent.chmod(0o500)


def _break_master_folder_not_writable():
    config.master_dir().mkdir(parents=True)
    config.master_dir().chmod(0o500)


def _break_source_unreadable():
    _source_settings().chmod(0o000)


@pytest.fixture
def private_prompts(tmp_path, monkeypatch):
    """A copy of the real prompts folder, so a test may change its files' modes."""
    real = config.prompts_dir()
    folder = tmp_path / "prompts"
    folder.mkdir()
    for name in (config.MASTER_INSTRUCTION_FILE, config.MASTER_SETTINGS_FILE):
        (folder / name).write_bytes((real / name).read_bytes())
    monkeypatch.setattr(config, "prompts_dir", lambda: folder)
    return folder


@pytest.fixture
def restore_modes(private_prompts):
    """At teardown, give back the write bit to exactly the paths a test may lock.

    The paths are fixed now, at setup: the private prompts copy and the isolated
    master folder, both inside this test's temporary folder, never the package's
    own prompts.
    """
    prompt_paths = [private_prompts, *private_prompts.iterdir()]
    master = config.master_dir()
    assert master.is_relative_to(private_prompts.parent)
    yield
    for path in prompt_paths:
        path.chmod(0o700)
    if master.exists():
        for path in [master, *master.rglob("*")]:
            path.chmod(0o700)


_PERMISSION_BREAKERS = {"_break_settings_not_writable", "_break_master_folder_not_writable",
                        "_break_source_unreadable"}


def _skip_permission_case_under_root(breaker_name):
    if breaker_name in _PERMISSION_BREAKERS and os.geteuid() == 0:
        pytest.skip("root ignores file modes, so this failure cannot be produced")


@pytest.mark.parametrize("breaker", [_break_claude_is_a_file, _break_settings_not_writable,
                                     _break_master_folder_not_writable, _break_source_unreadable],
                         ids=["claude-is-a-file", "settings-not-writable",
                              "master-folder-not-writable", "source-unreadable"])
@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_failure_is_one_line_and_makes_no_pane(fake, root, private_prompts,
                                                               restore_modes, capsys, breaker,
                                                               board_only):
    _skip_permission_case_under_root(breaker.__name__)
    _home_setup(fake, board_only)
    breaker()
    with pytest.raises(ValueError) as info:
        workspace.open_home()
    message = str(info.value)
    assert len(message.splitlines()) == 1 and message.isprintable()
    assert "settings" in message
    assert fake.log == [("find_workspace", "Home")]
    fake.log.clear()
    assert workspace.cmd_home() == 1
    out = capsys.readouterr()
    assert out.out == "" and len(out.err.splitlines()) == 1
    assert out.err.startswith("cmux-work: ")
    assert not _made_pane(fake) and _typed(fake) == []
    assert "close_ephemeral_launcher" not in fake.names()


def test_master_settings_failure_message_is_made_printable(fake, root, tmp_path, monkeypatch,
                                                           private_prompts):
    folder = tmp_path / "tab\there"
    monkeypatch.setenv("CMUX_WORK_MASTER_DIR", str(folder))
    monkeypatch.setattr(workspace, "_checked_path",
                        lambda path, what, *, must_exist=True: str(path))
    folder.mkdir()
    (folder / ".claude").write_text("not a folder\n")
    with pytest.raises(ValueError) as info:
        workspace.open_home()
    assert str(info.value).isprintable() and "tab?here" in str(info.value)


@pytest.mark.parametrize("failing", ["fsync", "replace"])
@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_failed_write_keeps_the_old_copy_and_leaves_no_temporary_file(
        fake, root, monkeypatch, capsys, failing, board_only):
    _home_setup(fake, board_only)
    target = _project_settings()
    target.parent.mkdir(parents=True)
    target.write_bytes(b'{"old": "settings"}\n')

    def fail(*_args, **_kwargs):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, failing, fail)
    with pytest.raises(ValueError) as info:
        workspace.open_home()
    assert len(str(info.value).splitlines()) == 1 and "Input/output error" in str(info.value)
    assert target.read_bytes() == b'{"old": "settings"}\n'
    assert [path.name for path in target.parent.iterdir()] == ["settings.json"]
    assert fake.log == [("find_workspace", "Home")]


def test_master_settings_replace_a_symlink_instead_of_following_it(fake, root, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"not the master's\n")
    target = _project_settings()
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    workspace.open_home()
    assert not target.is_symlink() and target.is_file()
    assert target.read_bytes() == _source_settings().read_bytes()
    assert target.stat().st_mode & 0o777 == 0o600
    assert outside.read_bytes() == b"not the master's\n"
    assert [path.name for path in target.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("board_only", [False, True])
def test_unreadable_settings_source_fails_before_the_master_folder_is_made(
        fake, root, private_prompts, restore_modes, capsys, board_only):
    # Decision C14: a folder left behind by a failed run would hide the first-start hint.
    _skip_permission_case_under_root("_break_source_unreadable")
    _home_setup(fake, board_only)
    assert not config.master_dir().exists()
    _break_source_unreadable()
    assert workspace.cmd_home() == 1
    assert not config.master_dir().exists()
    assert not _made_pane(fake) and _typed(fake) == []
    _source_settings().chmod(0o600)
    capsys.readouterr()
    assert workspace.cmd_home() == 0
    assert capsys.readouterr().out.endswith(HINT)


@pytest.mark.parametrize("board_only", [False, True])
def test_master_settings_source_missing_refused_before_anything_is_written(
        fake, root, master_prompts, tmp_path, board_only):
    _home_setup(fake, board_only)
    master_prompts(tmp_path / "prompts", settings=False)
    with pytest.raises(ValueError):
        workspace.open_home()
    assert fake.log == [("find_workspace", "Home")]
    assert not config.master_dir().exists()


# --- Action failure ----------------------------------------------------------

@pytest.mark.parametrize("action", ["pin", "set-color"])
def test_project_action_failure_keeps_workspace_warns_once_exits_0(fake, proj, capsys, action):
    fake.action_errors[action] = CmuxError("boom")
    assert workspace.cmd_open("proj", None) == 0
    out = capsys.readouterr()
    assert out.out == "Opened proj\n"
    assert len(out.err.splitlines()) == 1 and "warning" in out.err and action in out.err
    # every step still ran; nothing was undone
    assert fake.cmux_names() == [
        "find_workspace", "new_workspace", "send_text", "send_key",
        "workspace_action", "workspace_action", "close_ephemeral_launcher"]
    assert "update_project" in fake.names()
    assert projects.load_state()["proj"].parked_at is None


def test_project_all_actions_fail_still_one_warning_line(fake, proj, capsys):
    fake.action_errors = {"pin": CmuxError("a"), "set-color": CmuxError("b")}
    assert workspace.cmd_open("proj", None) == 0
    assert len(capsys.readouterr().err.splitlines()) == 1


@pytest.mark.parametrize("action", ["pin", "set-color", "move-top"])
def test_home_action_failure_keeps_workspace_warns_once_exits_0(fake, root, capsys, action):
    fake.action_errors[action] = CmuxError("boom")
    assert workspace.cmd_home() == 0
    out = capsys.readouterr()
    assert out.out == "Opened Home\n" + HINT
    assert len(out.err.splitlines()) == 1 and action in out.err
    assert fake.names().count("workspace_action") == 3


# --- Printed text is made printable ------------------------------------------

def test_printable_replaces_non_printable_characters():
    assert workspace._printable("a\x1b[2Jb\nc\td\x07é") == "a?[2Jb?c?d?é"
    assert workspace._printable("plain proj") == "plain proj"


def test_printed_title_warning_and_error_are_made_printable(fake, root, capsys):
    fake.existing["Home"] = _workspace("Ho\x1bme", ref="workspace:1")
    assert workspace.cmd_home() == 0
    assert capsys.readouterr().out == "Focused Ho?me\n"

    fake.existing.clear()
    fake.action_errors["pin"] = CmuxError("bo\x07om")
    assert workspace.cmd_home() == 0
    err = capsys.readouterr().err
    assert "bo?om" in err and "\x07" not in err

    fake.new_workspace_error = CmuxError("down\x1b[2J")
    assert workspace.cmd_home() == 1
    assert capsys.readouterr().err == "cmux-work: down?[2J\n"


def test_cmd_open_error_line_is_made_printable(fake, proj, capsys):
    fake.new_workspace_error = CmuxError("down\x1b[2J")
    assert workspace.cmd_open("proj", None) == 1
    assert capsys.readouterr().err == "cmux-work: down?[2J\n"


# --- Ephemeral launcher ------------------------------------------------------

@pytest.mark.parametrize("already_open", [False, True])
def test_ephemeral_launcher_closed_after_message_is_printed(fake, proj, capsys, monkeypatch,
                                                            already_open):
    if already_open:
        fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    printed_before_close = []
    monkeypatch.setattr(cmux, "close_ephemeral_launcher",
                        lambda: printed_before_close.append(capsys.readouterr().out))
    assert workspace.cmd_open("proj", None) == 0
    expected = "Focused proj\n" if already_open else "Opened proj\n"
    assert printed_before_close == [expected]


@pytest.mark.parametrize("surfaces,expected", [
    (None, "Opened Home\n" + HINT),
    (("surface:5",), "Focused Home\nAdded the master pane\n" + HINT),
    (("surface:5", "surface:6"), "Focused Home\n"),
], ids=["new", "board-only", "two-panes"])
def test_ephemeral_launcher_closed_after_home_message_is_printed(fake, root, capsys, monkeypatch,
                                                                 surfaces, expected):
    if surfaces is not None:
        fake.existing["Home"] = _workspace("Home", ref="workspace:1", surfaces=surfaces)
    printed_before_close = []
    monkeypatch.setattr(cmux, "close_ephemeral_launcher",
                        lambda: printed_before_close.append(capsys.readouterr().out))
    assert workspace.cmd_home() == 0
    assert printed_before_close == [expected]


def test_ephemeral_launcher_not_closed_when_new_workspace_fails(fake, proj, capsys):
    fake.new_workspace_error = CmuxError("cmux is not running")
    assert workspace.cmd_open("proj", None) == 1
    assert capsys.readouterr().err == "cmux-work: cmux is not running\n"
    assert "close_ephemeral_launcher" not in fake.names()


def test_ephemeral_launcher_not_closed_when_home_fails(fake, root, capsys):
    fake.new_workspace_error = CmuxError("cmux is not running")
    assert workspace.cmd_home() == 1
    assert capsys.readouterr().err == "cmux-work: cmux is not running\n"
    assert "close_ephemeral_launcher" not in fake.names()


# --- Reopening lists kept worktrees (Task 7) ---------------------------------------

def _kept(*names):
    return [workers.Kept(worker=name, path=Path(f"/x/{name}"), branch=f"worktree-x-{name}",
                         dirty=0) for name in names]


def _open_log(proj, color):
    """The open's log as it was before kept worktrees were listed."""
    return [
        ("find_workspace", "proj"),
        ("ensure_project", "proj"),
        ("new_workspace", "proj", proj, workspace.PROJECT_LAYOUT, True),
        ("send_text", "surface:20", _session_command()),
        ("send_key", "surface:20", "enter"),
        ("workspace_action", "workspace:7", "pin"),
        ("workspace_action", "workspace:7", "set-color", color),
        ("update_project", "proj", {"parked_at": None, "stop_failed_at": None}),
        ("close_ephemeral_launcher",),
    ]


def test_ms_open_lists_kept_worktrees_after_the_open_line(fake, proj, capsys):
    fake.kept = _kept("w1", "w3")
    assert workspace.cmd_open("proj", None) == 0
    out = capsys.readouterr()
    assert out.out == ("Opened proj\n"
                       "2 worker worktrees kept: w1, w3 (bring one back with cmux-work add proj)\n")
    assert out.err == ""
    assert fake.kept_calls == [("proj", proj)]


def test_ms_focus_prints_no_kept_line_and_does_not_list_kept_worktrees(fake, proj, capsys):
    # Final review item 4: on an open project the kept worktrees may be its
    # running workers, so focusing names none and suggests no `add`.
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    fake.kept = _kept("w1", "w2")
    assert workspace.cmd_open("proj", None) == 0
    out = capsys.readouterr()
    assert out.out == "Focused proj\n"
    assert out.err == ""
    assert fake.kept_calls == []


def test_ms_open_one_kept_worktree_is_singular(fake, proj, capsys):
    fake.kept = _kept("w1")
    assert workspace.cmd_open("proj", None) == 0
    assert capsys.readouterr().out == (
        "Opened proj\n1 worker worktree kept: w1 (bring one back with cmux-work add proj)\n")


def test_ms_open_no_kept_worktrees_prints_no_extra_line(fake, proj, capsys):
    assert workspace.cmd_open("proj", None) == 0
    assert capsys.readouterr().out == "Opened proj\n"
    assert fake.kept_calls == [("proj", proj)]


@pytest.mark.parametrize("error", [
    OSError(errno.EACCES, "denied"),
    subprocess.SubprocessError("git broke"),
    subprocess.TimeoutExpired(["git"], 60),
    ValueError("project name '!!' has no letters or digits"),
], ids=["os", "subprocess", "timeout", "value"])
def test_ms_open_kept_listing_fails_prints_no_extra_line_and_exits_0(fake, proj, capsys, error):
    fake.kept_error = error
    assert workspace.cmd_open("proj", None) == 0
    out = capsys.readouterr()
    assert out.out == "Opened proj\n"
    assert out.err == ""
    assert fake.names()[-1] == "close_ephemeral_launcher"


def test_ms_open_kept_skipped_when_project_no_longer_resolves(fake, proj, capsys, monkeypatch):
    real_resolve = projects.resolve_project
    resolved = []

    def resolve_once(name):
        resolved.append(name)
        if len(resolved) > 1:
            raise ValueError(f"no folder named {name!r}")
        return real_resolve(name)

    monkeypatch.setattr(projects, "resolve_project", resolve_once)
    fake.kept = _kept("w1")
    assert workspace.cmd_open("proj", None) == 0
    assert capsys.readouterr().out == "Opened proj\n"
    assert fake.kept_calls == []


@pytest.mark.parametrize("failure", ["cmux", "no-folder"])
def test_ms_open_fails_kept_worktrees_not_called(fake, root, capsys, failure):
    if failure == "cmux":
        (root / "proj").mkdir()
        fake.new_workspace_error = CmuxError("cmux is not running")
    fake.kept = _kept("w1")
    assert workspace.cmd_open("proj", None) == 1
    assert fake.kept_calls == []
    assert capsys.readouterr().out == ""
    assert "close_ephemeral_launcher" not in fake.names()


def test_ms_open_with_kept_worktrees_starts_no_worker(fake, proj, capsys):
    fake.kept = _kept("w1", "w2", "w3")
    assert workspace.cmd_open("proj", None) == 0
    assert fake.log == _open_log(proj, projects.load_state()["proj"].color)
    assert "new_split" not in fake.names()


def test_ms_focus_with_kept_worktrees_starts_no_worker(fake, proj, capsys):
    fake.existing["proj"] = _workspace("proj", ref="workspace:3")
    fake.kept = _kept("w2")
    assert workspace.cmd_open("proj", None) == 0
    assert fake.log == [
        ("find_workspace", "proj"),
        ("select_workspace", "workspace:3"),
        ("close_ephemeral_launcher",),
    ]


def test_ms_open_kept_line_printed_before_launcher_closed(fake, proj, capsys, monkeypatch):
    fake.kept = _kept("w1", "w3")
    printed_before_close = []
    monkeypatch.setattr(cmux, "close_ephemeral_launcher",
                        lambda: printed_before_close.append(capsys.readouterr().out))
    assert workspace.cmd_open("proj", None) == 0
    assert printed_before_close == [
        "Opened proj\n"
        "2 worker worktrees kept: w1, w3 (bring one back with cmux-work add proj)\n"]
    assert capsys.readouterr().out == ""


def test_ms_open_kept_line_names_project_made_printable(fake, root, capsys):
    name = "pro\x07j"
    (root / name).mkdir()
    fake.kept = _kept("w1")
    assert workspace.cmd_open(name, None) == 0
    assert capsys.readouterr().out == (
        "Opened pro?j\n1 worker worktree kept: w1 (bring one back with cmux-work add pro?j)\n")
    assert fake.kept_calls == [(name, root / name)]


# --- cmux-work add (decisions K2, K4, K9, K16, K17, K18) --------------------------

ADD_NAME = "sparkUp"
WT_NAME = "sparkup-w1"
BRANCH = "worktree-sparkup-w1"
ADD_IGNORE_PROBE = ("git", "check-ignore", "-q", ".claude/worktrees/x")
GIT_LIST = ("git", "worktree", "list", "--porcelain")


def _add_session(surface, cwd, *, workspace_id="ID-workspace:7", sid=None, pid=100):
    from cmuxwork.sessions import Session
    return Session(session_id=sid or f"S-{surface}", workspace_id=workspace_id,
                   surface_id=None if surface is None else f"ID-{surface}", cwd=Path(cwd),
                   pid=pid, state="idle", last_event_at=0.0)


def _selected(found, selected=True):
    import dataclasses
    return dataclasses.replace(found, selected=selected)


REPO_CHECKS = [("git", "rev-parse", "--is-inside-work-tree"),
               ("git", "rev-parse", "--show-toplevel")]
MAIN_PID = 100
WORKER_PID = 300


def _proc(pid, tty, command="/u/.local/bin/claude --permission-mode auto", ppid=1):
    from cmuxwork.sessions import Proc
    return Proc(pid=pid, ppid=ppid, elapsed_seconds=5, tty=tty, command=command)


class AddWorld:
    """The cmux tree, Claude sessions, processes and git answers one `add` run sees."""

    def __init__(self, fake, project):
        self.fake = fake
        self.project = project
        self.workspaces = [
            _selected(_workspace("Home", ref="workspace:1", surfaces=("surface:5",))),
            _workspace(ADD_NAME, ref="workspace:7", surfaces=("surface:20", "surface:21")),
        ]
        self.sessions = [_add_session("surface:20", project)]
        self.inside_work_tree = "true\n"
        self.toplevel = str(project)
        self.listing = f"worktree {project}\nHEAD 0123abc\nbranch refs/heads/main\n\n"
        self.codes = {}         # git command ("check-ignore", "worktree add", ...) -> exit code
        self.stderr = {}        # git command -> stderr text
        self.timeouts = {}      # git command -> the timeout it was run with
        self.git_path = ".git/info/exclude"
        self.git_dirs = []
        self.procs = [_proc(MAIN_PID, "ttys000")]   # the process table before the worker starts
        self.cwds = {}          # pid -> working folder lsof reports
        self.worker_appears_on_poll = 1   # process-table poll after Enter showing claude; 0 = never
        self.start_polls = 0

    def tree(self):
        if "new_split" in self.fake.names():
            return self.fake.tree()   # the readiness polls after the split
        self.fake.log.append(("tree",))
        return list(self.workspaces)

    def load_sessions(self):
        self.fake.log.append(("load_sessions",))
        return list(self.sessions)

    def process_table(self):
        self.fake.log.append(("process_table",))
        table = list(self.procs)
        if ("send_key", "surface:30", "enter") in self.fake.log:
            self.start_polls += 1
            if self.worker_appears_on_poll and self.start_polls >= self.worker_appears_on_poll:
                table.append(_proc(WORKER_PID, "ttys001", ppid=WORKER_PID - 1))
        return table

    def run_lsof(self, pid):
        self.fake.log.append(("lsof", pid))
        cwd = self.cwds.get(pid)
        return f"p{pid}\nn{cwd}\n" if cwd is not None else ""

    @staticmethod
    def _key(args):
        return " ".join(args[:2]) if args[0] in ("worktree", "rev-parse") else args[0]

    def git(self, path, args, *, timeout=None):
        self.fake.log.append(("git", *args))
        self.git_dirs.append(Path(path))
        key = self._key(args)
        self.timeouts[key] = timeout
        default = {"check-ignore": 0, "show-ref": 1}.get(key, 0)
        code = self.codes.get(key, default)
        out = ""
        if key == "rev-parse --is-inside-work-tree":
            if self.inside_work_tree is None:
                code = 128
            out = self.inside_work_tree or ""
        elif key == "rev-parse --show-toplevel":
            out = self.toplevel + "\n"
        elif key == "worktree list":
            out = self.listing
        elif key == "rev-parse --git-path":
            out = self.git_path + "\n"
        if key == "worktree add" and code == 0:
            Path(args[2]).mkdir(parents=True)
            (Path(args[2]) / ".git").write_text("gitdir: x\n")
        return code, out, self.stderr.get(key, "")

    def all_git(self):
        return [entry for entry in self.fake.log if entry[0] == "git"]

    def git_calls(self):
        """The git commands run after the two repository checks."""
        return [entry for entry in self.all_git() if entry not in REPO_CHECKS]


def _forbidden_run_git(*_args, **_kwargs):
    raise AssertionError("add runs its git commands through workspace._git")


@pytest.fixture
def world(fake, root, monkeypatch):
    from cmuxwork import discovery, sessions
    project = root / ADD_NAME
    (project / ".git" / "info").mkdir(parents=True)
    added = AddWorld(fake, project)
    monkeypatch.setattr(cmux, "tree", added.tree)
    monkeypatch.setattr(sessions, "load_sessions", added.load_sessions)
    monkeypatch.setattr(sessions, "process_table", added.process_table)
    monkeypatch.setattr(sessions, "run_lsof", added.run_lsof)
    monkeypatch.setattr(discovery, "run_git", _forbidden_run_git)
    monkeypatch.setattr(workspace, "_git", added.git)
    return added


def _listed(world, path, *extra):
    world.listing += "".join(f"{line}\n" for line in (
        f"worktree {path}", "HEAD 0123abc", f"branch refs/heads/{BRANCH}", *extra)) + "\n"


def _wt(world, worker="w1"):
    return world.project / ".claude" / "worktrees" / f"sparkup-{worker}"


def _worker_command(path):
    instruction = config.prompts_dir() / config.PROJECT_INSTRUCTION_FILE
    return (f"cd {shlex.quote(str(path))} && claude --permission-mode auto "
            f"--append-system-prompt-file {shlex.quote(str(instruction))}")


def _nothing_started(world):
    assert "new_split" not in world.fake.names()
    assert _typed(world.fake) == []
    assert "select_workspace" not in world.fake.names()


def _nothing_created(world):
    _nothing_started(world)
    assert not (world.project / ".claude").exists()
    assert not [c for c in world.git_calls() if c[1:3] == ("worktree", "add")]


def _refused(world, message):
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == message
    _nothing_created(world)


# worker command

def test_ms_worker_command_exact(root):
    project = root / ADD_NAME
    assert workspace.worker_command(project, ADD_NAME, "w1") == (
        f"cd {shlex.quote(str(project / '.claude/worktrees/sparkup-w1'))} && claude "
        f"--permission-mode auto --append-system-prompt-file "
        f"{shlex.quote(str(config.prompts_dir() / config.PROJECT_INSTRUCTION_FILE))}")
    assert "--worktree" not in workspace.worker_command(project, ADD_NAME, "w1")


def test_ms_worker_command_quotes_a_path_with_a_space(tmp_path):
    project = tmp_path / "my code" / ADD_NAME
    command = workspace.worker_command(project, ADD_NAME, "w2")
    assert command.startswith(f"cd '{project}/.claude/worktrees/sparkup-w2' && claude ")


@pytest.mark.parametrize("folder_name", ["back\\slash", "bell\x07char", "new\nline"])
def test_ms_worker_command_unsafe_project_path_refused_naming_cleaned_path(fake, tmp_path,
                                                                           folder_name):
    project = tmp_path / folder_name / ADD_NAME
    with pytest.raises(ValueError) as info:
        workspace.worker_command(project, ADD_NAME, "w1")
    cleaned = workspace._printable(project / ".claude/worktrees/sparkup-w1")
    assert str(info.value) == f"unsafe path for the worker worktree: {cleaned}"
    assert fake.log == []


@pytest.mark.parametrize("folder_name", ["back\\slash", "bell\x07char"])
def test_ms_worker_command_unsafe_instruction_path_refused(fake, prompts, tmp_path, folder_name):
    prompts(tmp_path / folder_name)
    with pytest.raises(ValueError) as info:
        workspace.worker_command(tmp_path / ADD_NAME, ADD_NAME, "w1")
    assert "unsafe path for the project-session instruction file" in str(info.value)
    assert workspace._printable(tmp_path / folder_name) in str(info.value)
    assert fake.log == []


def test_ms_worker_command_missing_instruction_file_refused(fake, prompts, tmp_path):
    instruction = prompts(tmp_path / "prompts", with_file=False)
    with pytest.raises(ValueError) as info:
        workspace.worker_command(tmp_path / ADD_NAME, ADD_NAME, "w1")
    assert str(info.value) == f"project-session instruction file is missing: {instruction}"
    assert fake.log == []


def test_ms_worker_command_refuses_a_relative_project_path(fake):
    with pytest.raises(ValueError) as info:
        workspace.worker_command(Path("Code") / ADD_NAME, ADD_NAME, "w1")
    assert str(info.value) == (
        "the worker worktree must be an absolute path: Code/sparkUp/.claude/worktrees/sparkup-w1")


# refusals, each before anything is created

def test_ms_add_not_a_project_refused_with_resolve_message(world, root):
    with pytest.raises(ValueError) as info:
        workspace.add_worker("nope")
    assert str(info.value) == f"no folder named 'nope' in {str(root)!r}"
    assert world.fake.log == []


def test_ms_add_board_workspace_name_refused_before_any_cmux_call(world, root, capsys):
    # `Home` is the board's workspace; a worker must never be added into it.
    (root / "Home" / ".git").mkdir(parents=True)
    with pytest.raises(ValueError) as info:
        workspace.add_worker("Home")
    assert str(info.value) == HOME_RESERVED
    assert workspace.cmd_add("Home") == 1
    assert capsys.readouterr().err == f"cmux-work: {HOME_RESERVED}\n"
    assert world.fake.log == []
    assert world.all_git() == []


def test_ms_add_not_open_refused(world):
    world.workspaces = world.workspaces[:1]
    _refused(world, "sparkUp is not open; open it first with cmux-work sparkUp")
    assert world.fake.log == [("tree",)]


def test_ms_add_title_in_two_workspaces_refused(world):
    world.workspaces.append(_workspace(ADD_NAME, ref="workspace:8", surfaces=("surface:40",)))
    _refused(world, "sparkUp is open in more than one workspace")
    assert world.fake.log == [("tree",)]


@pytest.mark.parametrize("answer", [None, "false\n", ""])
def test_ms_add_not_a_git_repository_refused(world, answer):
    world.inside_work_tree = answer
    _refused(world, "sparkUp is not a git repository; workers need one")
    assert world.fake.log == [("tree",), REPO_CHECKS[0]]


@pytest.mark.parametrize("case", ["none", "other workspace", "browser surface", "no surface",
                                  "surface not listed"])
def test_ms_add_no_claude_session_refused(world, case):
    world.workspaces[1] = _workspace(ADD_NAME, ref="workspace:7",
                                     surfaces=("surface:20", "surface:21"),
                                     types={"surface:21": "browser"})
    world.sessions = {
        "none": [],
        "other workspace": [_add_session("surface:20", world.project, workspace_id="ID-workspace:1")],
        "browser surface": [_add_session("surface:21", world.project)],
        "no surface": [_add_session(None, world.project)],
        "surface not listed": [_add_session("surface:99", world.project)],
    }[case]
    _refused(world, "sparkUp has no Claude session; open it first with cmux-work sparkUp")
    assert world.git_calls() == []


def test_ms_add_limit_of_three_workers_refused(world):
    world.workspaces[1] = _workspace(ADD_NAME, ref="workspace:7",
                                     surfaces=("surface:20", "surface:21", "surface:22", "surface:23"))
    world.sessions = [_add_session("surface:20", world.project)] + [
        _add_session(f"surface:2{n}", _wt(world, f"w{n}") / "src") for n in (1, 2, 3)]
    _refused(world, "sparkUp already has 3 workers")
    assert world.git_calls() == []


def test_ms_add_missing_instruction_file_refused_before_any_git_command(world, prompts, tmp_path):
    instruction = prompts(tmp_path / "prompts", with_file=False)
    _refused(world, f"project-session instruction file is missing: {instruction}")
    assert world.git_calls() == []


def test_ms_add_unsafe_worktree_path_refused_before_any_git_command(world, tmp_path, monkeypatch):
    code = tmp_path / "back\\slash"
    (code / ADD_NAME).mkdir(parents=True)
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(code))
    world.project = code / ADD_NAME
    world.toplevel = str(world.project)
    world.sessions = [_add_session("surface:20", world.project)]
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value).startswith("unsafe path for the worker worktree: ")
    assert world.git_calls() == []
    _nothing_started(world)


# picking the worker

@pytest.mark.parametrize("running,expected", [(("w2",), "w1"), (("w1",), "w2"),
                                              (("w1", "w2"), "w3"), (("w1", "w3"), "w2")])
def test_ms_add_picks_the_first_free_worker(world, running, expected):
    refs = ["surface:20", *(f"surface:3{w[1]}" for w in running)]
    world.workspaces[1] = _workspace(ADD_NAME, ref="workspace:7", surfaces=tuple(refs))
    world.sessions = [_add_session("surface:20", world.project)] + [
        _add_session(f"surface:3{w[1]}", _wt(world, w)) for w in running]
    worker, branch = workspace.add_worker(ADD_NAME)
    assert (worker, branch) == (expected, f"worktree-sparkup-{expected}")
    assert ("send_text", "surface:30", _worker_command(_wt(world, expected))) in world.fake.log


# preparing the worktree

def test_ms_add_new_worktree_full_order(world):
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)
    wt = _wt(world)
    assert world.fake.log == [
        ("tree",),
        *REPO_CHECKS,
        ("load_sessions",),
        ("process_table",),
        GIT_LIST,
        ADD_IGNORE_PROBE,
        ("git", "show-ref", "--verify", "--quiet", f"refs/heads/{BRANCH}"),
        ("git", "worktree", "add", str(wt), "-b", BRANCH),
        ("new_split", "workspace:7", "surface:20", "down"),
        ("select_workspace", "workspace:7"),
        ("tree",),
        ("send_text", "surface:30", _worker_command(wt)),
        ("send_key", "surface:30", "enter"),
        ("process_table",),
        ("select_workspace", "workspace:1"),
    ]
    assert set(world.git_dirs) == {world.project}


def test_ms_add_branch_exists_checks_it_out_in_a_new_worktree(world):
    world.codes["show-ref"] = 0
    workspace.add_worker(ADD_NAME)
    assert world.git_calls() == [
        GIT_LIST, ADD_IGNORE_PROBE,
        ("git", "show-ref", "--verify", "--quiet", f"refs/heads/{BRANCH}"),
        ("git", "worktree", "add", str(_wt(world)), BRANCH),
    ]


def test_ms_add_existing_worktree_is_reused_and_no_other_git_command_runs(world):
    wt = _wt(world)
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: x\n")
    (wt / "work.txt").write_text("kept\n")
    _listed(world, wt)
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)
    assert world.git_calls() == [GIT_LIST]
    assert (wt / "work.txt").read_text() == "kept\n"
    assert ("send_text", "surface:30", _worker_command(wt)) in world.fake.log


def test_ms_add_registered_worktree_with_missing_folder_refused(world):
    wt = _wt(world)
    _listed(world, wt, "prunable gitdir file points to non-existent location")
    _refused(world, f'{wt} is registered as a worktree but its folder is missing; '
                    f'run "git worktree prune" in {world.project} and try again')
    assert world.git_calls() == [GIT_LIST]


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_ms_add_path_exists_but_is_not_a_worktree_refused(world, kind):
    wt = _wt(world)
    wt.parent.mkdir(parents=True)
    if kind == "folder":
        wt.mkdir()
        (wt / "mine.txt").write_text("mine\n")
    else:
        wt.write_text("mine\n")
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == f"{wt} exists but is not a git worktree of sparkUp"
    assert world.git_calls() == [GIT_LIST]
    _nothing_started(world)
    assert (wt / "mine.txt" if kind == "folder" else wt).read_text() == "mine\n"


def test_ms_add_already_ignored_writes_nothing(world):
    exclude = world.project / ".git" / "info" / "exclude"
    exclude.write_text("# git ls-files --others --exclude-from=.git/info/exclude\n")
    workspace.add_worker(ADD_NAME)
    assert ("git", "rev-parse", "--git-path", "info/exclude") not in world.git_calls()
    assert exclude.read_text() == "# git ls-files --others --exclude-from=.git/info/exclude\n"


def test_ms_add_not_ignored_appends_the_line_to_the_exclude_file(world):
    world.codes["check-ignore"] = 1
    exclude = world.project / ".git" / "info" / "exclude"
    exclude.write_text("# comment\n*.log\n")
    workspace.add_worker(ADD_NAME)
    assert exclude.read_text() == "# comment\n*.log\n.claude/worktrees/\n"
    assert world.git_calls()[:4] == [
        GIT_LIST, ADD_IGNORE_PROBE, ("git", "rev-parse", "--git-path", "info/exclude"),
        ("git", "show-ref", "--verify", "--quiet", f"refs/heads/{BRANCH}")]


def test_ms_add_not_ignored_creates_a_missing_info_folder_and_file(world):
    world.codes["check-ignore"] = 1
    (world.project / ".git" / "info").rmdir()
    workspace.add_worker(ADD_NAME)
    assert (world.project / ".git" / "info" / "exclude").read_text() == ".claude/worktrees/\n"


def test_ms_add_not_ignored_starts_on_a_new_line(world):
    world.codes["check-ignore"] = 1
    exclude = world.project / ".git" / "info" / "exclude"
    exclude.write_text("*.log")
    workspace.add_worker(ADD_NAME)
    assert exclude.read_text() == "*.log\n.claude/worktrees/\n"


def test_ms_add_exclude_path_absolute_from_git_is_used_as_is(world, tmp_path):
    world.codes["check-ignore"] = 1
    common = tmp_path / "common-git" / "info"
    common.mkdir(parents=True)
    world.git_path = str(common / "exclude")
    workspace.add_worker(ADD_NAME)
    assert (common / "exclude").read_text() == ".claude/worktrees/\n"
    assert not (world.project / ".git" / "info" / "exclude").exists()


def test_ms_add_ignore_check_error_refuses_and_writes_nothing(world):
    world.codes["check-ignore"] = 128
    world.stderr["check-ignore"] = "fatal: not a git repository\n"
    _refused(world, f"git check-ignore failed in {world.project}: fatal: not a git repository")
    assert world.git_calls() == [GIT_LIST, ADD_IGNORE_PROBE]
    assert list((world.project / ".git" / "info").iterdir()) == []


def test_ms_add_branch_check_error_refuses(world):
    world.codes["show-ref"] = 128
    _refused(world, f"git show-ref failed in {world.project}: exit code 128")
    assert world.git_calls()[-1][1] == "show-ref"


def test_ms_add_worktree_add_failure_is_one_line_with_the_fatal_line(world):
    world.codes["worktree add"] = 255
    world.stderr["worktree add"] = (
        "Preparing worktree (new branch 'worktree-sparkup-w1')\n"
        "fatal: a branch named 'worktree-sparkup-w1' already\x1b exists\nmore\n")
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (f"git worktree add failed in {world.project}: "
                               "fatal: a branch named 'worktree-sparkup-w1' already? exists")
    _nothing_started(world)


def test_ms_add_git_failure_without_fatal_line_uses_the_first_line(world):
    world.codes["worktree list"] = 129
    world.stderr["worktree list"] = "usage: git worktree list\n\nmore\n"
    _refused(world, f"git worktree list failed in {world.project}: usage: git worktree list")


def test_ms_add_runs_no_destructive_git_command(world):
    world.codes["check-ignore"] = 1
    workspace.add_worker(ADD_NAME)
    for call in world.git_calls():
        assert call[1] not in ("remove", "prune", "reset", "clean", "checkout", "branch")
        assert call[1:3] not in (("worktree", "remove"), ("worktree", "prune"))


# the pane and the typed command

def test_ms_add_w1_pane_goes_below_the_main_session_surface(world):
    world.workspaces[1] = _workspace(ADD_NAME, ref="workspace:7",
                                     surfaces=("surface:20", "surface:21", "surface:22",
                                               "surface:23"),
                                     types={"surface:23": "browser"})
    world.sessions = [_add_session("surface:22", _wt(world, "w2")),
                      _add_session("surface:23", world.project / "x"),
                      _add_session("surface:20", world.project)]
    workspace.add_worker(ADD_NAME)
    assert [e for e in world.fake.log if e[0] == "new_split"] == [
        ("new_split", "workspace:7", "surface:20", "down")]


def test_ms_add_already_selected_project_selects_nothing(world):
    world.workspaces = [_selected(w, w.ref == "workspace:7") for w in world.workspaces]
    workspace.add_worker(ADD_NAME)
    assert "select_workspace" not in world.fake.names()


def test_ms_add_nothing_selected_selects_project_and_restores_nothing(world):
    world.workspaces = [_selected(w, False) for w in world.workspaces]
    workspace.add_worker(ADD_NAME)
    assert [e for e in world.fake.log if e[0] == "select_workspace"] == [
        ("select_workspace", "workspace:7")]


def test_ms_add_types_exactly_one_command_and_one_enter_into_the_new_surface(world):
    workspace.add_worker(ADD_NAME)
    assert _typed(world.fake) == [("send_text", "surface:30", _worker_command(_wt(world))),
                                  ("send_key", "surface:30", "enter")]


def test_ms_add_wait_failure_restores_selection_keeps_worktree_and_says_not_started(world, capsys):
    world.fake.ready_on_poll = 0
    wt = _wt(world)
    assert workspace.cmd_add(ADD_NAME) == 1
    assert capsys.readouterr().err == (
        f"cmux-work: the w1 pane surface:30 had no terminal after 9.5s; w1 was not started — "
        f"close the empty pane surface:30; its worktree {wt} is kept and running "
        f"cmux-work add sparkUp again will reuse it\n")
    names = world.fake.names()
    assert names[-1] == "select_workspace" and world.fake.log[-1] == (
        "select_workspace", "workspace:1")
    assert names.index("new_split") < names.index("select_workspace")
    assert _typed(world.fake) == []
    assert wt.is_dir()
    assert "close_ephemeral_launcher" not in names


def test_ms_add_split_failure_keeps_worktree_and_says_not_started(world, monkeypatch):
    def new_split(workspace_ref, surface_ref, direction="right"):
        world.fake.log.append(("new_split", workspace_ref, surface_ref, direction))
        raise CmuxError("Error: no such surface")

    monkeypatch.setattr(cmux, "new_split", new_split)
    wt = _wt(world)
    with pytest.raises(CmuxError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"cannot add a pane for w1 in sparkUp (Error: no such surface); w1 was not started — "
        f"a pane may have been added: close it if it is empty; its worktree {wt} is kept and "
        f"running cmux-work add sparkUp again will reuse it")
    assert wt.is_dir()
    assert _typed(world.fake) == []
    assert "select_workspace" not in world.fake.names()


def test_ms_add_select_failure_restores_selection_and_says_not_started(world, monkeypatch):
    def select_workspace(ref):
        world.fake.log.append(("select_workspace", ref))
        if ref == "workspace:7":
            raise CmuxError("Error: socket closed")

    monkeypatch.setattr(cmux, "select_workspace", select_workspace)
    with pytest.raises(CmuxError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"cannot show sparkUp after adding the w1 pane surface:30 (Error: socket closed); "
        f"w1 was not started — close the empty pane surface:30; its worktree {_wt(world)} is "
        f"kept and running cmux-work add sparkUp again will reuse it")
    assert _typed(world.fake) == []
    assert world.fake.log[-1] == ("select_workspace", "workspace:1")


def test_ms_add_restore_failure_after_start_is_a_warning(world, monkeypatch, capsys):
    def select_workspace(ref):
        world.fake.log.append(("select_workspace", ref))
        if ref == "workspace:1":
            raise CmuxError("Error: gone")

    monkeypatch.setattr(cmux, "select_workspace", select_workspace)
    assert workspace.cmd_add(ADD_NAME) == 0
    out = capsys.readouterr()
    assert out.err == "cmux-work: warning: cannot select workspace:1 again (Error: gone)\n"
    assert out.out == f"Added w1 to sparkUp (worktree {WT_NAME}, branch {BRANCH})\n"


# output

def test_ms_cmd_add_prints_the_line_then_closes_the_launcher(world, capsys):
    assert workspace.cmd_add(ADD_NAME) == 0
    assert capsys.readouterr().out == (
        "Added w1 to sparkUp (worktree sparkup-w1, branch worktree-sparkup-w1)\n")
    assert world.fake.log[-1] == ("close_ephemeral_launcher",)


@pytest.mark.parametrize("break_it", ["value", "cmux"])
def test_ms_cmd_add_error_is_one_line_exit_1_launcher_not_closed(world, capsys, monkeypatch,
                                                                 break_it):
    if break_it == "value":
        world.workspaces = world.workspaces[:1]
    else:
        monkeypatch.setattr(cmux, "tree", lambda: (_ for _ in ()).throw(CmuxError("cmux\x07 down")))
    assert workspace.cmd_add(ADD_NAME) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == {"value": "cmux-work: sparkUp is not open; open it first with cmux-work sparkUp\n",
                       "cmux": "cmux-work: cmux? down\n"}[break_it]
    assert "close_ephemeral_launcher" not in world.fake.names()


# the git seam

def test_ms_git_seam_runs_an_argument_list_with_a_timeout(monkeypatch, tmp_path):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        import subprocess
        return subprocess.CompletedProcess(argv, 1, stdout="out", stderr="err")

    monkeypatch.setattr(workspace.subprocess, "run", run)
    assert workspace._git(tmp_path, ["check-ignore", "-q", "x"]) == (1, "out", "err")
    assert seen["argv"] == ["git", "-C", str(tmp_path), "check-ignore", "-q", "x"]
    assert seen["kwargs"].get("shell", False) is False
    assert seen["kwargs"]["timeout"] == workspace._GIT_TIMEOUT_SECONDS
    assert seen["kwargs"]["check"] is False


@pytest.mark.parametrize("error", ["timeout", "oserror"])
def test_ms_git_seam_failure_to_run_is_a_value_error(monkeypatch, tmp_path, error):
    import subprocess

    def run(argv, **kwargs):
        if error == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(workspace.subprocess, "run", run)
    with pytest.raises(ValueError) as info:
        workspace._git(tmp_path, ["worktree", "add", "p", "b"])
    assert {"timeout": "git worktree add timed out after 60s",
            "oserror": "cannot run git: No such file or directory"}[error] in str(info.value)


def test_ms_add_against_a_real_git_repository_in_the_temp_folder(fake, root, monkeypatch):
    """K17's commands against real git, in a repository made under the test's temp folder."""
    import shutil
    import subprocess
    from cmuxwork import sessions
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = root / ADD_NAME
    project.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (project / "seed.txt").write_text("seed\n")
    git("add", "seed.txt")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "seed")
    world = AddWorld(fake, project)
    monkeypatch.setattr(cmux, "tree", world.tree)
    monkeypatch.setattr(sessions, "load_sessions", world.load_sessions)
    monkeypatch.setattr(sessions, "process_table", world.process_table)
    monkeypatch.setattr(sessions, "run_lsof", world.run_lsof)
    real_git = workspace._git

    def logged(path, args, **kwargs):
        fake.log.append(("git", *args))
        return real_git(path, args, **kwargs)

    monkeypatch.setattr(workspace, "_git", logged)
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)
    wt = _wt(world)
    assert [c[1] for c in world.git_calls()] == [
        "worktree", "check-ignore", "rev-parse", "show-ref", "worktree"]
    assert (wt / "seed.txt").read_text() == "seed\n"
    assert (project / ".git" / "info" / "exclude").read_text().endswith("\n.claude/worktrees/\n")
    status = subprocess.run(["git", "-C", str(project), "status", "--porcelain"],
                            capture_output=True, text=True, check=True).stdout
    assert status == ""
    branch = subprocess.run(["git", "-C", str(wt), "branch", "--show-current"],
                            capture_output=True, text=True, check=True).stdout
    assert branch == f"{BRANCH}\n"
    assert world.all_git()[:2] == REPO_CHECKS
    fake.log.clear()
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)
    assert world.all_git() == [*REPO_CHECKS, GIT_LIST]


# fix round 1: names held by workers cmux does not know yet (K20)

def test_ms_add_untracked_claude_in_the_w1_worktree_makes_add_pick_w2(world):
    world.procs.append(_proc(500, "ttys009"))
    world.cwds[500] = _wt(world, "w1") / "src"
    assert workspace.add_worker(ADD_NAME) == ("w2", "worktree-sparkup-w2")
    assert ("lsof", 500) in world.fake.log and ("lsof", MAIN_PID) not in world.fake.log
    assert ("send_text", "surface:30", _worker_command(_wt(world, "w2"))) in world.fake.log


def test_ms_add_three_untracked_workers_reach_the_limit(world):
    for n in (1, 2, 3):
        world.procs.append(_proc(500 + n, f"ttys01{n}"))
        world.cwds[500 + n] = _wt(world, f"w{n}")
    _refused(world, "sparkUp already has 3 workers")
    assert world.git_calls() == []


def test_ms_add_tracked_worker_in_another_workspace_makes_add_pick_w2(world):
    # Final review item 15: every live tracked session counts, not only those
    # in the project's workspace (a worker's pane can be moved elsewhere).
    world.workspaces.append(_workspace("elsewhere", ref="workspace:9", surfaces=("surface:90",)))
    world.sessions.append(_add_session("surface:90", _wt(world, "w1"),
                                       workspace_id="ID-workspace:9", pid=600))
    assert workspace.add_worker(ADD_NAME) == ("w2", "worktree-sparkup-w2")
    assert ("send_text", "surface:30", _worker_command(_wt(world, "w2"))) in world.fake.log


def _pidless_w1(world, tty):
    world.workspaces[1] = _workspace(ADD_NAME, ref="workspace:7",
                                     surfaces=("surface:20", "surface:21"), tty=tty)
    world.sessions.append(_add_session("surface:21", _wt(world, "w1"), pid=None))


def test_ms_add_pidless_record_without_claude_on_its_tty_holds_no_name(world):
    # Final review item 15: as in `stop._worker_tab`, cmux keeps listing a
    # pid-less session after Claude left; it counts only while claude runs there.
    _pidless_w1(world, "ttys021")
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)


def test_ms_add_pidless_record_with_claude_on_its_tty_holds_its_name(world):
    _pidless_w1(world, "ttys021")
    world.procs.append(_proc(700, "ttys021"))
    # pid 700 is not tracked, so the untracked-process rule would also count it
    # if lsof put it in the w1 worktree; its folder is elsewhere, so only the
    # pid-less record's own check can hold w1.
    world.cwds[700] = world.project.parent
    assert workspace.add_worker(ADD_NAME) == ("w2", "worktree-sparkup-w2")


def test_ms_add_untracked_claude_elsewhere_takes_no_name(world, tmp_path):
    world.procs.append(_proc(500, "ttys009"))
    world.cwds[500] = tmp_path / "somewhere"
    assert workspace.add_worker(ADD_NAME)[0] == "w1"


def test_ms_add_unreadable_process_table_refuses_before_anything_is_created(world, monkeypatch):
    import subprocess
    from cmuxwork import sessions

    def broken():
        world.fake.log.append(("process_table",))
        raise subprocess.CalledProcessError(1, ["ps"])

    monkeypatch.setattr(sessions, "process_table", broken)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value).startswith("cannot read the process table: ")
    assert len(str(info.value).splitlines()) == 1
    _nothing_created(world)
    assert world.git_calls() == []


def test_ms_add_waits_for_claude_on_the_new_tty_and_stops_when_it_appears(world, capsys):
    world.worker_appears_on_poll = 3
    assert workspace.cmd_add(ADD_NAME) == 0
    start = world.fake.log.index(("send_key", "surface:30", "enter")) + 1
    assert world.fake.log[start:] == [
        ("process_table",), ("sleep", 0.5), ("process_table",), ("sleep", 0.5), ("process_table",),
        ("select_workspace", "workspace:1"), ("close_ephemeral_launcher",)]
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == "Added w1 to sparkUp (worktree sparkup-w1, branch worktree-sparkup-w1)\n"


def test_ms_add_worker_not_seen_still_succeeds_with_a_warning(world, capsys):
    world.worker_appears_on_poll = 0
    assert workspace._WORKER_START_TRIES == 30
    assert workspace.cmd_add(ADD_NAME) == 0
    start = world.fake.log.index(("send_key", "surface:30", "enter")) + 1
    after = world.fake.log[start:]
    assert after.count(("process_table",)) == 30
    assert after.count(("sleep", 0.5)) == 29
    assert after[-2:] == [("select_workspace", "workspace:1"), ("close_ephemeral_launcher",)]
    out = capsys.readouterr()
    assert out.out == "Added w1 to sparkUp (worktree sparkup-w1, branch worktree-sparkup-w1)\n"
    assert out.err == "cmux-work: w1 has not started yet; look at its pane\n"


def test_ms_add_wait_treats_an_unreadable_process_table_as_not_seen_yet(world, monkeypatch,
                                                                         capsys):
    import subprocess
    from cmuxwork import sessions
    real = world.process_table

    def flaky():
        if ("send_key", "surface:30", "enter") in world.fake.log and world.start_polls == 0:
            world.start_polls += 1
            world.fake.log.append(("process_table",))
            raise subprocess.TimeoutExpired(["ps"], 10)
        return real()

    monkeypatch.setattr(sessions, "process_table", flaky)
    world.worker_appears_on_poll = 2
    assert workspace.cmd_add(ADD_NAME) == 0
    assert capsys.readouterr().err == ""


# fix round 1: the long git step and git's environment (K22)

def test_ms_add_worktree_add_gets_540s_and_other_git_calls_the_short_timeout(world):
    # Final review item 12b: below the master's 600000 ms tool timeout, so the
    # product's own timeout message comes first.
    world.codes["check-ignore"] = 1
    workspace.add_worker(ADD_NAME)
    assert workspace._WORKTREE_ADD_TIMEOUT_SECONDS == 540
    assert world.timeouts.pop("worktree add") == 540
    assert set(world.timeouts) == {"rev-parse --is-inside-work-tree", "rev-parse --show-toplevel",
                                   "worktree list", "check-ignore", "rev-parse --git-path",
                                   "show-ref"}
    assert set(world.timeouts.values()) == {workspace._GIT_TIMEOUT_SECONDS}
    assert workspace._GIT_TIMEOUT_SECONDS == 60


def test_ms_add_worktree_add_timeout_says_the_worktree_may_be_partly_made(world, monkeypatch):
    def git(path, args, *, timeout=None):
        if args[:2] == ["worktree", "add"]:
            world.fake.log.append(("git", *args))
            raise workspace._GitTimeout(f"git worktree add timed out after {timeout}s in {path}")
        return world.git(path, args, timeout=timeout)

    monkeypatch.setattr(workspace, "_git", git)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"git worktree add timed out after 540s; the worktree at {_wt(world)} may be partly "
        f"created and registered: look at it before running cmux-work add sparkUp again")
    _nothing_started(world)


def test_ms_git_seam_timeout_is_a_git_timeout_with_the_given_seconds(monkeypatch, tmp_path):
    import subprocess

    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(workspace.subprocess, "run", run)
    with pytest.raises(workspace._GitTimeout) as info:
        workspace._git(tmp_path, ["worktree", "add", "p", "b"], timeout=600)
    assert str(info.value) == f"git worktree add timed out after 600s in {tmp_path}"


def test_ms_git_seam_removes_git_dir_work_tree_and_index_file(monkeypatch, tmp_path):
    import subprocess
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.setenv(var, str(tmp_path / var))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(workspace.subprocess, "run", run)
    workspace._git(tmp_path, ["worktree", "list", "--porcelain"])
    env = seen["env"]
    assert not {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} & set(env)
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["PATH"] == os.environ["PATH"]
    assert os.environ["GIT_DIR"] == str(tmp_path / "GIT_DIR")


# fix round 1: the worktree must really be inside the project (K19)

def _symlink_message(path):
    return f"{path} is a symbolic link; workers need a real folder there"


def test_ms_add_refuses_a_symlinked_claude_folder(world):
    real = world.project / "elsewhere"
    real.mkdir()
    (world.project / ".claude").symlink_to(real)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _symlink_message(world.project / ".claude")
    assert world.git_calls() == []
    assert list(real.iterdir()) == []
    _nothing_started(world)


def test_ms_add_refuses_a_symlinked_worktrees_folder(world, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (world.project / ".claude").mkdir()
    (world.project / ".claude" / "worktrees").symlink_to(outside)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _symlink_message(world.project / ".claude" / "worktrees")
    assert world.git_calls() == []
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("dangling", [False, True])
def test_ms_add_refuses_a_worktree_path_that_is_a_symlink(world, dangling):
    w2 = _wt(world, "w2")
    w2.mkdir(parents=True)
    (w2 / ".git").write_text("gitdir: x\n")
    _listed(world, w2)
    _wt(world).symlink_to(w2 if not dangling else world.project / "gone")
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _symlink_message(_wt(world))
    assert world.git_calls() == []
    _nothing_started(world)


def test_ms_add_refuses_to_reuse_a_listed_worktree_reached_through_a_symlink(world):
    real = world.project / "real-claude"
    (real / "worktrees" / WT_NAME).mkdir(parents=True)
    (real / "worktrees" / WT_NAME / ".git").write_text("gitdir: x\n")
    (world.project / ".claude").symlink_to(real)
    _listed(world, _wt(world))
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _symlink_message(world.project / ".claude")
    _nothing_started(world)


def test_ms_add_refuses_a_worktree_folder_resolving_outside_the_project(world, monkeypatch,
                                                                       tmp_path):
    real_realpath = os.path.realpath
    parent = str(_wt(world).parent)

    def realpath(path, *args, **kwargs):
        if str(path) == parent:
            return str(tmp_path / "outside")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(workspace.os.path, "realpath", realpath)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"{_wt(world)} is not inside {world.project}; workers need their worktree there")
    assert world.git_calls() == []
    _nothing_started(world)


# fix round 1: only the top folder of a repository (K21)

def test_ms_add_refuses_a_folder_below_the_repository_top(world):
    world.toplevel = str(world.project.parent)
    _refused(world, "sparkUp is not the top folder of its git repository; workers need that")
    assert world.fake.log == [("tree",), *REPO_CHECKS]


def test_ms_add_refuses_when_the_top_folder_cannot_be_read(world):
    world.codes["rev-parse --show-toplevel"] = 128
    _refused(world, "sparkUp is not the top folder of its git repository; workers need that")


def test_ms_add_accepts_the_top_folder_under_another_spelling(world, tmp_path):
    link = tmp_path / "link-to-project"
    link.symlink_to(world.project)
    world.toplevel = str(link)
    assert workspace.add_worker(ADD_NAME) == ("w1", BRANCH)


# fix round 1: listed entries that are not usable worktrees (review Minors 3 and 5)

def _unusable(world):
    return (f'{_wt(world)} is registered as a worktree but its folder is not a usable worktree; '
            f'look at it before running cmux-work add sparkUp again')


def test_ms_add_refuses_a_prunable_entry_whose_folder_exists(world):
    wt = _wt(world)
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: x\n")
    _listed(world, wt, "prunable gitdir file points to non-existent location")
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _unusable(world)
    assert world.git_calls() == [GIT_LIST]
    _nothing_started(world)


def test_ms_add_refuses_a_listed_folder_without_its_git_file(world):
    wt = _wt(world)
    wt.mkdir(parents=True)
    _listed(world, wt)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == _unusable(world)
    _nothing_started(world)


def test_ms_add_refuses_a_listed_path_that_is_a_file(world):
    wt = _wt(world)
    wt.parent.mkdir(parents=True)
    wt.write_text("mine\n")
    _listed(world, wt)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"{wt} is registered as a worktree but is a file, not a folder; "
        f"look at it before running cmux-work add sparkUp again")
    assert wt.read_text() == "mine\n"
    _nothing_started(world)


@pytest.mark.parametrize("lock_line", ["locked", "locked initializing", "locked by hand"])
@pytest.mark.parametrize("with_git_file", [True, False])
def test_ms_add_refuses_to_reuse_a_locked_worktree(world, lock_line, with_git_file):
    # Final review item 12c: git locks a worktree while `worktree add` creates
    # it, so a locked entry may be half made; it is never reused silently.
    wt = _wt(world)
    wt.mkdir(parents=True)
    if with_git_file:
        (wt / ".git").write_text("gitdir: x\n")
    _listed(world, wt, lock_line)
    with pytest.raises(ValueError) as info:
        workspace.add_worker(ADD_NAME)
    assert str(info.value) == (
        f"{wt} is locked (git may still be creating it, or it was locked by hand); "
        f"look at it before running cmux-work add sparkUp again")
    assert world.git_calls() == [GIT_LIST]
    _nothing_started(world)


def test_ms_add_enter_failure_says_the_pane_holds_the_command(world, monkeypatch):
    def send_key(surface_ref, key):
        world.fake.log.append(("send_key", surface_ref, key))
        raise CmuxError("Error: socket closed")

    monkeypatch.setattr(cmux, "send_key", send_key)
    with pytest.raises(CmuxError) as info:
        workspace.add_worker(ADD_NAME)
    message = str(info.value)
    assert message == (
        f"cannot press Enter in surface:30 (Error: socket closed); w1 was not started — its pane "
        f"surface:30 holds the command: press Enter there to start it, or close the pane; "
        f"its worktree {_wt(world)} is kept")
    assert "cmux-work add" not in message
    assert world.fake.log[-1] == ("select_workspace", "workspace:1")


# the grid: where a worker's pane goes

def _grid(world, *surfaces, browsers=()):
    """The project workspace with these terminals; each is (ref, tty or None), in cmux's order."""
    import dataclasses
    refs = tuple(ref for ref, _tty in surfaces) + tuple(browsers)
    found = _workspace(ADD_NAME, ref="workspace:7", surfaces=refs,
                       types={ref: "browser" for ref in browsers})
    ttys = dict(surfaces)
    world.workspaces[1] = dataclasses.replace(found, surfaces=tuple(
        dataclasses.replace(surface, tty=ttys.get(surface.ref)) for surface in found.surfaces))


def _grid_sessions(world, **held):
    """Tracked sessions: main on surface:20, then each worker or `other` on the surface given."""
    world.sessions = [_add_session("surface:20", world.project)]
    for pid, (role, surface) in enumerate(sorted(held.items()), start=101):
        cwd = world.project.parent / "elsewhere" if role.startswith("other") else _wt(world, role)
        world.sessions.append(_add_session(surface, cwd, pid=pid))


def _splits(world):
    return [entry for entry in world.fake.log if entry[0] == "new_split"]


def test_grid_w1_splits_the_main_session_pane_down(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"))
    _grid_sessions(world)
    assert workspace.add_worker(ADD_NAME)[0] == "w1"
    assert _splits(world) == [("new_split", "workspace:7", "surface:20", "down")]


def test_grid_w2_splits_the_shell_pane_down(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"))
    _grid_sessions(world, w1="surface:22")
    assert workspace.add_worker(ADD_NAME)[0] == "w2"
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "down")]


def test_grid_w3_splits_the_shell_pane_right_and_types_only_into_the_new_pane(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"),
          ("surface:23", "ttys003"))
    _grid_sessions(world, w1="surface:22", w2="surface:23")
    assert workspace.add_worker(ADD_NAME)[0] == "w3"
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "right")]
    assert _typed(world.fake) == [("send_text", "surface:30", _worker_command(_wt(world, "w3"))),
                                  ("send_key", "surface:30", "enter")]


def test_grid_shell_is_the_first_of_two_free_terminals(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"),
          ("surface:23", "ttys008"))
    _grid_sessions(world, w1="surface:22")
    workspace.add_worker(ADD_NAME)
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "down")]


def test_grid_terminal_running_an_untracked_claude_is_not_the_shell(world, tmp_path):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"),
          ("surface:23", "ttys008"))
    _grid_sessions(world, w1="surface:22")
    world.procs.append(_proc(500, "ttys009"))
    world.cwds[500] = tmp_path / "somewhere"
    assert workspace.add_worker(ADD_NAME)[0] == "w2"
    assert _splits(world) == [("new_split", "workspace:7", "surface:23", "down")]


def test_grid_terminal_holding_a_tracked_session_is_not_the_shell(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"),
          ("surface:23", None))
    _grid_sessions(world, other="surface:21", w1="surface:22")
    assert workspace.add_worker(ADD_NAME)[0] == "w2"
    assert _splits(world) == [("new_split", "workspace:7", "surface:23", "down")]


def test_grid_w2_without_a_free_terminal_goes_right_of_the_last_session(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys002"))
    _grid_sessions(world, w1="surface:21")
    assert workspace.add_worker(ADD_NAME)[0] == "w2"
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "right")]


def test_grid_w3_without_a_free_terminal_goes_right_of_the_last_session(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys002"), ("surface:22", "ttys003"),
          browsers=("surface:23",))
    _grid_sessions(world, w1="surface:22", w2="surface:21")
    assert workspace.add_worker(ADD_NAME)[0] == "w3"
    assert _splits(world) == [("new_split", "workspace:7", "surface:22", "right")]


def test_grid_w1_without_a_main_session_goes_right_of_the_last_session(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", None))
    world.sessions = [_add_session("surface:21", world.project.parent / "elsewhere")]
    assert workspace.add_worker(ADD_NAME)[0] == "w1"
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "right")]


def test_grid_w1_with_two_main_sessions_splits_the_first_one_down(world):
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"))
    world.sessions = [_add_session("surface:22", world.project, pid=102),
                      _add_session("surface:21", world.project, pid=101)]
    assert workspace.add_worker(ADD_NAME)[0] == "w1"
    assert _splits(world) == [("new_split", "workspace:7", "surface:21", "down")]


def test_grid_re_added_w1_splits_the_main_session_pane_down(world):
    # w1 was stopped and its pane closed; w2 still runs.
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:23", "ttys003"))
    _grid_sessions(world, w2="surface:23")
    assert workspace.add_worker(ADD_NAME)[0] == "w1"
    assert _splits(world) == [("new_split", "workspace:7", "surface:20", "down")]


def test_grid_unreadable_process_table_still_finds_a_shell_by_tracked_sessions(world, monkeypatch):
    from cmuxwork import sessions
    real = world.process_table
    calls = []

    def second_call_fails():
        calls.append(1)
        if len(calls) == 2:   # the read for the shell pane, after the worker name was picked
            world.fake.log.append(("process_table",))
            raise subprocess.CalledProcessError(1, ["ps"])
        return real()

    monkeypatch.setattr(sessions, "process_table", second_call_fails)
    _grid(world, ("surface:20", "ttys000"), ("surface:21", "ttys009"), ("surface:22", "ttys002"),
          ("surface:23", "ttys008"))
    _grid_sessions(world, other="surface:21", w1="surface:22")
    assert workspace.add_worker(ADD_NAME) == ("w2", "worktree-sparkup-w2")
    before_split = world.fake.names()[:world.fake.names().index("new_split")]
    assert before_split.count("process_table") == 2
    assert _splits(world) == [("new_split", "workspace:7", "surface:23", "down")]
