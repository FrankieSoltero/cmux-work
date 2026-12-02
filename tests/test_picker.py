"""Tests for cmuxwork.picker.

Curses is never started and the real cmux is never run: the key logic is
driven through `PickerModel` directly, the drawing loop through a fake
screen, and `cmd_pick` with `run_picker`, the tty check and every cmux,
discovery, projects and workspace function it calls substituted. The code
root and state file point inside the test's temporary directory (conftest).
"""
from pathlib import Path

import pytest

from cmuxwork import picker
from cmuxwork.discovery import Candidate
from cmuxwork.picker import Selection
from cmuxwork.projects import Project

NOW = 1_800_000_000.0
DAY = 86400


def _cand(name, sessions=0, last_used=None):
    return Candidate(name, Path("/code") / name, sessions, last_used, sessions > 0)


CANDIDATES = [
    _cand("Planning_Budgets_tool", 4, NOW - 100),
    _cand("demo_skill", 12, NOW - 3 * DAY),
    _cand("FizzBins"),
    _cand("sparkUp"),
]


# --- filter_candidates ----------------------------------------------------------


def test_filter_case_insensitive_original_order():
    names = [c.name for c in picker.filter_candidates(CANDIDATES, "IN")]
    assert names == ["Planning_Budgets_tool", "FizzBins"]


def test_filter_uppercase_query():
    names = [c.name for c in picker.filter_candidates(CANDIDATES, "DEMO")]
    assert names == ["demo_skill"]


def test_empty_query_returns_all_candidates():
    assert picker.filter_candidates(CANDIDATES, "") == CANDIDATES


# --- candidate_status -------------------------------------------------------------


def _project(name, parked_at=None):
    return Project(name=name, path=Path("/code") / name, color="Red", parked_at=parked_at)


def test_status_open_when_a_workspace_has_the_title():
    state = {"demo_skill": _project("demo_skill", parked_at=NOW - 50)}
    assert picker.candidate_status(CANDIDATES[1], state, {"demo_skill", "Home"}) == "open"


def test_status_parked_when_parked_and_not_open():
    state = {"demo_skill": _project("demo_skill", parked_at=NOW - 50)}
    assert picker.candidate_status(CANDIDATES[1], state, {"Home"}) == "parked"


def test_status_empty_when_neither():
    state = {"demo_skill": _project("demo_skill")}
    assert picker.candidate_status(CANDIDATES[1], state, {"Home"}) == ""
    assert picker.candidate_status(CANDIDATES[2], state, set()) == ""


# --- format_row -------------------------------------------------------------------


def test_row_today_plural_sessions():
    row = picker.format_row(CANDIDATES[0], "open", NOW)
    assert row == f"{'Planning_Budgets_tool':<32} {'4 sessions':<14} {'today':<12} open"


def test_row_days_ago_and_single_session():
    row = picker.format_row(_cand("solo", 1, NOW - 3 * DAY - 5), "parked", NOW)
    assert row == f"{'solo':<32} {'1 session':<14} {'3 d ago':<12} parked"


def test_row_just_under_a_day_is_today_and_one_day_is_1_d_ago():
    assert picker.format_row(_cand("a", 2, NOW - 86399), "", NOW).split()[3] == "today"
    assert "1 d ago" in picker.format_row(_cand("a", 2, NOW - 86400), "", NOW)


def test_row_no_history():
    row = picker.format_row(CANDIDATES[2], "", NOW)
    assert row == f"{'FizzBins':<32} {'no history':<14} {'':<12} "


def test_row_replaces_non_printable_characters_in_the_name():
    row = picker.format_row(_cand("evil\x1b]0;x\x07\nname"), "", NOW)
    assert row.startswith("evil?]0;x??name")
    assert all(ch.isprintable() for ch in row)


# --- PickerModel ------------------------------------------------------------------

KEY_UP, KEY_DOWN, KEY_BACKSPACE, KEY_ENTER = 259, 258, 263, 343
ENTER, ESC, CTRL_C = 10, 27, 3


def _model():
    return picker.PickerModel(CANDIDATES)


def _type(model, text):
    results = [model.handle_key(ch) for ch in text]
    assert results == [None] * len(text)


def test_visible_follows_the_query():
    model = _model()
    assert model.visible() == CANDIDATES
    _type(model, "IN")
    assert [c.name for c in model.visible()] == ["Planning_Budgets_tool", "FizzBins"]


def test_create_row_is_last_and_selectable_even_when_nothing_matches():
    model = _model()
    _type(model, "zzz")
    assert model.visible() == []
    assert model.handle_key(ENTER) is None
    assert model.mode == "name"


def test_create_row_reached_by_down_after_the_last_folder():
    model = _model()
    for _ in range(len(CANDIDATES)):
        assert model.handle_key(KEY_DOWN) is None
    assert model.index == len(CANDIDATES)
    assert model.handle_key(ENTER) is None
    assert model.mode == "name"


def test_typing_appends_to_query_and_resets_index():
    model = _model()
    model.handle_key(KEY_DOWN)
    assert model.index == 1
    assert model.handle_key("f") is None
    assert model.handle_key(ord("i")) is None
    assert model.query == "fi"
    assert model.index == 0


def test_typing_accepts_any_printable_one_character_string():
    model = _model()
    assert model.handle_key("é") is None
    assert model.query == "é"


def test_non_printable_keys_are_not_typed():
    model = _model()
    for key in ("\t", "ab", 31, 127 + 1, 410):  # tab, two chars, control, out of range, resize
        assert model.handle_key(key) is None
    assert model.query == ""


@pytest.mark.parametrize("key", [KEY_BACKSPACE, 127, 8, "\x7f", "\b"])
def test_backspace_removes_last_character(key):
    model = _model()
    _type(model, "fin")
    assert model.handle_key(key) is None
    assert model.query == "fi"


def test_backspace_on_empty_query_changes_nothing():
    model = _model()
    model.handle_key(KEY_DOWN)
    assert model.handle_key(KEY_BACKSPACE) is None
    assert (model.query, model.index, model.mode) == ("", 1, "list")


def test_up_at_index_0_stays():
    model = _model()
    assert model.handle_key(KEY_UP) is None
    assert model.index == 0


def test_down_on_the_last_row_stays():
    model = _model()
    for _ in range(len(CANDIDATES) + 3):
        model.handle_key(KEY_DOWN)
    assert model.index == len(CANDIDATES)  # the create row, no wrap
    model.handle_key(KEY_UP)
    assert model.index == len(CANDIDATES) - 1


@pytest.mark.parametrize("key", [ENTER, 13, KEY_ENTER, "\n", "\r"])
def test_enter_on_a_folder_returns_existing_selection(key):
    model = _model()
    model.handle_key(KEY_DOWN)
    assert model.handle_key(key) == Selection("existing", "demo_skill")


def test_enter_on_a_filtered_folder_uses_the_filtered_list():
    model = _model()
    _type(model, "IN")
    model.handle_key(KEY_DOWN)
    assert model.handle_key(ENTER) == Selection("existing", "FizzBins")


def _name_mode():
    model = _model()
    _type(model, "zzz")
    model.handle_key(ENTER)
    assert model.mode == "name"
    return model


def test_name_entry_appends_typed_characters():
    model = _name_mode()
    _type(model, "new_tool")
    assert model.new_name == "new_tool"
    assert model.query == "zzz"
    model.handle_key(KEY_BACKSPACE)
    assert model.new_name == "new_too"


def test_arrows_do_nothing_in_name_mode():
    model = _name_mode()
    index = model.index
    assert model.handle_key(KEY_UP) is None
    assert model.handle_key(KEY_DOWN) is None
    assert (model.index, model.mode) == (index, "name")


def test_name_confirmed_valid_returns_create_selection():
    model = _name_mode()
    _type(model, "My tool-2")
    assert model.handle_key(ENTER) == Selection("create", "My tool-2")


def test_name_confirmed_invalid_sets_error_and_stays():
    model = _name_mode()
    _type(model, "bad/name")
    assert model.handle_key(ENTER) is None
    assert model.mode == "name"
    assert model.error is not None and "invalid folder name" in model.error
    assert model.new_name == "bad/name"


def test_name_confirmed_empty_is_invalid():
    model = _name_mode()
    assert model.handle_key(ENTER) is None
    assert model.mode == "name"
    assert model.error


def test_escape_in_name_mode_returns_to_list_and_clears():
    model = _name_mode()
    _type(model, "x/")
    model.handle_key(ENTER)
    assert model.error
    assert model.handle_key(ESC) is None
    assert (model.mode, model.new_name, model.error) == ("list", "", None)


@pytest.mark.parametrize("key", [ESC, CTRL_C, "\x1b", "\x03"])
def test_escape_or_ctrl_c_in_list_mode_cancels(key):
    model = _model()
    assert model.handle_key(key) == "cancel"


def test_ctrl_c_in_name_mode_cancels():
    model = _name_mode()
    assert model.handle_key(CTRL_C) == "cancel"


# --- screen lines (what run_picker draws) -------------------------------------------

HEADER = "New session: type to filter, Enter to open, Esc to cancel"
ROWS = {c.name: picker.format_row(c, "", NOW) for c in CANDIDATES}


def test_screen_starts_with_header_and_ends_with_create_row():
    lines = picker._screen_lines(_model(), ROWS, 40, 200)
    texts = [t for t, _ in lines]
    assert texts[0] == HEADER
    assert texts[-1].endswith("Create new folder…")
    assert [t[2:] for t in texts[2:-1]] == [ROWS[c.name] for c in CANDIDATES]
    assert texts[2].startswith("> ") and texts[3].startswith("  ")
    assert [h for _, h in lines].count(True) == 1
    assert lines[2][1] is True  # index 0 highlighted


def test_screen_create_row_shown_when_nothing_matches_and_highlighted():
    model = _model()
    _type(model, "zzz")
    lines = picker._screen_lines(model, ROWS, 40, 200)
    assert "zzz" in lines[1][0]
    assert lines[2][0].endswith("Create new folder…") and lines[2][1] is True
    assert len(lines) == 3


def test_screen_truncates_every_line_below_the_width():
    model = picker.PickerModel([_cand("x" * 300)])
    rows = {"x" * 300: picker.format_row(model.candidates[0], "", NOW)}
    for width in (1, 2, 10, 80):
        assert all(len(t) <= max(width - 1, 0) for t, _ in picker._screen_lines(model, rows, 40, width))


def test_screen_never_has_more_lines_than_the_height_and_keeps_selection_visible():
    many = [_cand(f"p{i:02}") for i in range(30)]
    model = picker.PickerModel(many)
    rows = {c.name: picker.format_row(c, "", NOW) for c in many}
    for _ in range(25):
        model.handle_key(KEY_DOWN)
    lines = picker._screen_lines(model, rows, 10, 80)
    assert len(lines) <= 10
    selected = [t for t, h in lines if h]
    assert len(selected) == 1 and "p25" in selected[0]
    assert picker._screen_lines(model, rows, 1, 80) == [(HEADER, False)]


def test_screen_name_mode_shows_prompt_and_error():
    model = _name_mode()
    _type(model, "a/b")
    model.handle_key(ENTER)
    texts = [t for t, _ in picker._screen_lines(model, ROWS, 40, 400)]
    assert texts[0] == HEADER
    assert "New folder name: a/b" in texts
    assert any("invalid folder name" in t for t in texts)


def test_screen_text_is_always_printable():
    model = _name_mode()
    model.error = "bad\x1b[31m\nthing"
    texts = [t for t, _ in picker._screen_lines(model, ROWS, 40, 400)]
    assert "bad?[31m?thing" in texts
    assert all(ch.isprintable() for t in texts for ch in t)


# --- run_picker (curses substituted) ----------------------------------------------


class FakeScreen:
    """Stands in for the curses window: scripted keys, recorded drawing."""

    def __init__(self, keys, size=(24, 80), fail_rows=()):
        self.keys = list(keys)
        self.size = size
        self.fail_rows = set(fail_rows)
        self.drawn = []

    def getmaxyx(self):
        return self.size

    def erase(self):
        self.drawn.append("erase")

    def addnstr(self, y, x, text, n, attr=0):
        assert len(text) <= n <= self.size[1] - 1
        if y in self.fail_rows:
            import curses
            raise curses.error("addnstr() returned ERR")
        self.drawn.append((y, x, text, attr))

    def refresh(self):
        pass

    def get_wch(self):
        return self.keys.pop(0)


@pytest.fixture
def fake_curses(monkeypatch):
    import curses

    holder = {}

    def wrapper(func, *args, **kwargs):
        return func(holder["screen"], *args, **kwargs)

    monkeypatch.setattr(curses, "wrapper", wrapper)
    monkeypatch.setattr(curses, "curs_set", lambda *_a: None)
    monkeypatch.setattr(curses, "set_escdelay", lambda *_a: None)
    return holder


def test_run_picker_returns_the_selection(fake_curses):
    fake_curses["screen"] = screen = FakeScreen([KEY_DOWN, "\n"])
    state = {"demo_skill": _project("demo_skill", parked_at=NOW)}
    assert picker.run_picker(CANDIDATES, state, set(), NOW) == Selection("existing", "demo_skill")
    texts = [d[2] for d in screen.drawn if d != "erase"]
    assert HEADER in texts
    assert any(t.startswith("> demo_skill") and t.rstrip().endswith("parked") for t in texts)


def test_run_picker_cancel_returns_none(fake_curses):
    fake_curses["screen"] = FakeScreen(["f", ESC])
    assert picker.run_picker(CANDIDATES, {}, set(), NOW) is None


def test_run_picker_keyboard_interrupt_is_cancel(monkeypatch):
    import curses

    def wrapper(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(curses, "wrapper", wrapper)
    assert picker.run_picker(CANDIDATES, {}, set(), NOW) is None


def test_run_picker_survives_a_line_curses_cannot_draw(fake_curses):
    fake_curses["screen"] = FakeScreen(["\n"], size=(5, 20), fail_rows={2})
    assert picker.run_picker(CANDIDATES, {}, set(), NOW) == Selection("existing", CANDIDATES[0].name)


# --- cmd_pick -----------------------------------------------------------------------


class FakeWorld:
    """Stands in for discovery, projects, cmux, workspace and run_picker; one ordered log."""

    def __init__(self):
        self.log = []
        self.selection = None
        self.created = True
        self.open_error = None
        self.state = {"demo_skill": _project("demo_skill", parked_at=NOW)}

    def list_candidates(self):
        self.log.append(("list_candidates",))
        return CANDIDATES

    def load_state(self):
        self.log.append(("load_state",))
        return self.state

    def tree(self):
        self.log.append(("tree",))
        return [_ws("Home"), _ws("sparkUp")]

    def run_picker(self, candidates, state, open_titles, now):
        self.log.append(("run_picker", candidates, state, open_titles, now))
        return self.selection

    def open_project(self, name, *, resume=None):
        self.log.append(("open_project", name, resume))
        if self.open_error is not None:
            raise self.open_error
        return _ws(name), self.created

    def close_ephemeral_launcher(self):
        self.log.append(("close_ephemeral_launcher",))


def _ws(title):
    from cmuxwork.cmux import Workspace
    return Workspace(id=f"ID-{title}", ref=f"workspace:{title}", title=title,
                     description=None, pinned=False, surfaces=())


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not run the real cmux")


@pytest.fixture
def world(monkeypatch):
    from cmuxwork import cmux, discovery, projects, workspace

    w = FakeWorld()
    monkeypatch.setattr(cmux, "run", _forbidden)
    monkeypatch.setattr(discovery, "list_candidates", w.list_candidates)
    monkeypatch.setattr(projects, "load_state", w.load_state)
    monkeypatch.setattr(projects, "save_state", _forbidden)
    monkeypatch.setattr(cmux, "tree", w.tree)
    monkeypatch.setattr(cmux, "close_ephemeral_launcher", w.close_ephemeral_launcher)
    monkeypatch.setattr(workspace, "open_project", w.open_project)
    monkeypatch.setattr(picker, "run_picker", w.run_picker)
    monkeypatch.setattr(picker, "_is_terminal", lambda: True)
    monkeypatch.setattr(picker.time, "time", lambda: NOW)
    return w


def _names(log):
    return [entry[0] for entry in log]


def test_cmd_pick_passes_candidates_state_open_titles_and_now(world):
    world.selection = None
    assert picker.cmd_pick() == 0
    call = next(e for e in world.log if e[0] == "run_picker")
    assert call[1:] == (CANDIDATES, world.state, {"Home", "sparkUp"}, NOW)


def test_cancel_exits_0_and_creates_or_opens_nothing(world, capsys):
    code_root = Path(picker.config.code_root())
    before = sorted(code_root.iterdir())
    world.selection = None
    assert picker.cmd_pick() == 0
    assert "open_project" not in _names(world.log)
    assert _names(world.log)[-1] == "close_ephemeral_launcher"
    assert sorted(code_root.iterdir()) == before
    assert capsys.readouterr().out == ""


def test_existing_chosen_opens_and_prints_opened(world, capsys):
    world.selection = Selection("existing", "demo_skill")
    assert picker.cmd_pick() == 0
    assert ("open_project", "demo_skill", None) in world.log
    assert _names(world.log)[-2:] == ["open_project", "close_ephemeral_launcher"]
    assert capsys.readouterr().out == "Opened demo_skill\n"


def test_existing_chosen_already_open_prints_focused(world, capsys):
    world.selection = Selection("existing", "sparkUp")
    world.created = False
    assert picker.cmd_pick() == 0
    assert capsys.readouterr().out == "Focused sparkUp\n"
    assert _names(world.log)[-1] == "close_ephemeral_launcher"


def test_printed_name_has_non_printable_characters_replaced(world, capsys):
    world.selection = Selection("existing", "evil\x1b]0;x\x07name")
    assert picker.cmd_pick() == 0
    assert capsys.readouterr().out == "Opened evil?]0;x?name\n"


def test_create_chosen_makes_exactly_the_folder_then_opens(world, monkeypatch, capsys):
    calls = []
    original_mkdir = Path.mkdir

    def recording_mkdir(self, *args, **kwargs):
        calls.append((self, args, kwargs))
        world.log.append(("mkdir", self))
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", recording_mkdir)
    world.selection = Selection("create", "new_tool")
    assert picker.cmd_pick() == 0
    target = picker.config.code_root() / "new_tool"
    assert calls == [(target, (), {})]
    assert target.is_dir()
    assert _names(world.log)[-3:] == ["mkdir", "open_project", "close_ephemeral_launcher"]
    assert ("open_project", "new_tool", None) in world.log
    assert capsys.readouterr().out == "Opened new_tool\n"


def test_create_never_makes_parent_folders(world, monkeypatch):
    missing_root = picker.config.code_root() / "not-there"
    monkeypatch.setenv("CMUX_WORK_CODE_ROOT", str(missing_root))
    world.selection = Selection("create", "new_tool")
    with pytest.raises(ValueError, match="new_tool"):
        picker.cmd_pick()
    assert not missing_root.exists()
    assert "open_project" not in _names(world.log)
    assert "close_ephemeral_launcher" not in _names(world.log)


def test_create_failure_message_is_one_printable_line(world, monkeypatch):
    def failing_mkdir(self, *args, **kwargs):
        raise PermissionError(13, "Permission\ndenied\x1b")

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    world.selection = Selection("create", "new_tool")
    with pytest.raises(ValueError) as excinfo:
        picker.cmd_pick()
    assert all(ch.isprintable() for ch in str(excinfo.value))


def test_create_rejects_an_invalid_name_without_touching_disk(world):
    world.selection = Selection("create", "../escape")
    with pytest.raises(ValueError):
        picker.cmd_pick()
    assert not (picker.config.code_root().parent / "escape").exists()
    assert "open_project" not in _names(world.log)


def test_create_when_folder_exists_does_not_recreate_it_and_opens(world, capsys):
    target = picker.config.code_root() / "new_tool"
    target.mkdir()
    (target / "keep.txt").write_text("kept")
    world.selection = Selection("create", "new_tool")
    world.created = False
    assert picker.cmd_pick() == 0
    assert (target / "keep.txt").read_text() == "kept"
    assert ("open_project", "new_tool", None) in world.log
    assert capsys.readouterr().out == "Focused new_tool\n"


def test_create_reserved_master_name_refused_before_making_the_folder(world, capsys):
    # A new folder named like the Home master would be made and then refused by
    # open_project, leaving it behind empty; the name is refused first instead.
    from cmuxwork import cli

    code_root = Path(picker.config.code_root())
    before = sorted(code_root.iterdir())
    world.selection = Selection("create", "home-master-notes")
    assert cli.main(["pick"]) == 1
    assert capsys.readouterr().err == (
        "cmux-work: 'home-master-notes' is reserved for the Home master agent\n")
    assert sorted(code_root.iterdir()) == before
    assert _names(world.log)[-1] == "run_picker"  # no open, no further cmux call


def test_create_board_workspace_name_refused_before_making_the_folder(world, capsys):
    # A project workspace titled `Home` would be taken for the board.
    from cmuxwork import cli

    code_root = Path(picker.config.code_root())
    before = sorted(code_root.iterdir())
    world.selection = Selection("create", "Home")
    assert cli.main(["pick"]) == 1
    assert capsys.readouterr().err == (
        "cmux-work: 'Home' is reserved for the board's workspace\n")
    assert sorted(code_root.iterdir()) == before
    assert _names(world.log)[-1] == "run_picker"  # no open, no further cmux call


@pytest.mark.parametrize("error_type", ["ValueError", "CmuxError"])
def test_open_error_propagates_and_keeps_the_launcher(world, capsys, error_type):
    from cmuxwork.cmux import CmuxError

    error = ValueError("no folder") if error_type == "ValueError" else CmuxError("cmux down")
    world.open_error = error
    world.selection = Selection("existing", "demo_skill")
    with pytest.raises(type(error)):
        picker.cmd_pick()
    assert "close_ephemeral_launcher" not in _names(world.log)
    assert capsys.readouterr().out == ""


def test_open_error_through_cli_main_is_one_line_exit_1(world, capsys):
    from cmuxwork import cli

    world.open_error = ValueError("no folder named 'gone'")
    world.selection = Selection("existing", "gone")
    assert cli.main(["pick"]) == 1
    assert capsys.readouterr().err == "cmux-work: no folder named 'gone'\n"


def test_not_a_terminal_exits_2(world, monkeypatch, capsys):
    monkeypatch.setattr(picker, "_is_terminal", lambda: False)
    assert picker.cmd_pick() == 2
    assert capsys.readouterr().err == "cmux-work pick needs a terminal\n"
    assert world.log == []


class _Stream:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


@pytest.mark.parametrize("stdin_tty,stdout_tty,expected", [
    (True, True, True), (False, True, False), (True, False, False), (False, False, False),
])
def test_is_terminal_needs_both_stdin_and_stdout(monkeypatch, stdin_tty, stdout_tty, expected):
    monkeypatch.setattr("sys.stdin", _Stream(stdin_tty))
    monkeypatch.setattr("sys.stdout", _Stream(stdout_tty))
    result = picker._is_terminal()
    monkeypatch.undo()
    assert result is expected
