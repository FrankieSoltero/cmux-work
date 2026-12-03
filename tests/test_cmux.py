"""Tests for cmuxwork.cmux.

The real cmux is never run: an autouse fixture replaces `cmuxwork.cmux.run`
with a function that fails the test, and each test installs a fake that
records the argv it is given. The tests of `run` itself replace
`subprocess.run` instead.
"""
import json
import subprocess
from pathlib import Path

import pytest

from cmuxwork import cmux, config
from cmuxwork.cmux import CmuxError, Surface, Workspace

FIXTURES = Path(__file__).parent / "fixtures"
TREE_JSON = (FIXTURES / "tree.json").read_text()
SIDEBAR_STATE = (FIXTURES / "sidebar_state.txt").read_text()


def _forbidden(*_args, **_kwargs):
    raise AssertionError("tests must not run the real cmux")


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(cmux, "run", _forbidden)
    # No test waits for real: the polls after `new-workspace` / `new-split` use this seam.
    monkeypatch.setattr(cmux, "_sleep", lambda _seconds: None)
    monkeypatch.delenv("CMUX_WORK_EPHEMERAL", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)


class FakeRun:
    """Records each call to `run` and answers from a table of outputs."""

    def __init__(self, outputs=None, errors=None):
        self.calls = []
        self.outputs = outputs or {}
        self.errors = errors or {}

    def __call__(self, args, *, check=True, timeout=15):
        self.calls.append((list(args), check))
        sub = next(a for a in args if not a.startswith("-") and a != "both")
        if sub in self.errors:
            raise self.errors[sub]
        return self.outputs.get(sub, "")

    @property
    def argvs(self):
        return [argv for argv, _check in self.calls]


TREE_ARGV = ["--id-format", "both", "tree", "--all", "--json"]


@pytest.fixture
def fake(monkeypatch):
    fake_run = FakeRun(outputs={"tree": TREE_JSON})
    monkeypatch.setattr(cmux, "run", fake_run)
    return fake_run


# --- run ---------------------------------------------------------------------


def _completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def real_run(monkeypatch):
    """Undo the autouse stub so `run` itself is under test, with a fake binary."""
    monkeypatch.undo()
    monkeypatch.setenv("CMUX_BUNDLED_CLI_PATH", "/fake/bin/cmux")
    monkeypatch.delenv("CMUX_WORK_EPHEMERAL", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    return monkeypatch


def test_run_prefixes_cmux_bin_and_returns_stdout(real_run):
    seen = {}

    def fake_subprocess_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return _completed(argv, stdout="OK workspace:2\n")

    real_run.setattr(cmux.subprocess, "run", fake_subprocess_run)
    assert cmux.run(["select-workspace", "--workspace", "workspace:2"]) == "OK workspace:2\n"
    assert seen["argv"] == ["/fake/bin/cmux", "select-workspace", "--workspace", "workspace:2"]
    assert seen["kwargs"].get("shell", False) is False
    assert seen["kwargs"]["timeout"] == 15


def test_cli_failure_raises_first_stderr_line(real_run):
    real_run.setattr(
        cmux.subprocess,
        "run",
        lambda argv, **kw: _completed(argv, 1, stderr="Error: no such workspace\nmore detail\n"),
    )
    with pytest.raises(CmuxError) as excinfo:
        cmux.run(["close-workspace", "--workspace", "workspace:9"])
    assert str(excinfo.value) == "Error: no such workspace"


def test_cli_failure_with_check_false_returns_stdout(real_run):
    real_run.setattr(
        cmux.subprocess,
        "run",
        lambda argv, **kw: _completed(argv, 1, stdout="partial", stderr="Error: x\n"),
    )
    assert cmux.run(["workspace-action"], check=False) == "partial"


def test_cli_timeout_raises_naming_subcommand(real_run):
    def too_slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    real_run.setattr(cmux.subprocess, "run", too_slow)
    with pytest.raises(CmuxError) as excinfo:
        cmux.run(TREE_ARGV, timeout=2)
    message = str(excinfo.value)
    assert "tree" in message
    assert "--id-format" not in message


def test_cli_missing_binary_raises_cmux_error(real_run):
    def missing(argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    real_run.setattr(cmux.subprocess, "run", missing)
    with pytest.raises(CmuxError) as excinfo:
        cmux.run(["tree"])
    assert "/fake/bin/cmux" in str(excinfo.value)


# --- tree ----------------------------------------------------------------------


def test_parse_tree_flattens_workspaces_and_surfaces(fake):
    workspaces = cmux.tree()
    assert fake.argvs == [TREE_ARGV]
    assert [w.title for w in workspaces] == ["Workspace B", "Workspace A", "Workspace C"]
    b = workspaces[0]
    assert b == Workspace(
        id="00000000-0000-0000-0000-000000000005",
        ref="workspace:2",
        title="Workspace B",
        description="probe",
        pinned=True,
        surfaces=(
            Surface(
                id="00000000-0000-0000-0000-000000000007",
                ref="surface:9",
                title="Terminal",
                tty="ttys011",
                type="terminal",
                pane_ref="pane:5",
            ),
            Surface(
                id="00000000-0000-0000-0000-000000000009",
                ref="surface:10",
                title="Terminal",
                tty="ttys012",
                type="terminal",
                pane_ref="pane:6",
            ),
            Surface(
                id="00000000-0000-0000-0000-000000000013",
                ref="surface:15",
                title="Terminal",
                tty="ttys099",
                type="terminal",
                pane_ref="pane:6",
            ),
        ),
    )
    a = workspaces[1]
    assert a.description is None
    assert a.pinned is False
    assert [s.ref for s in a.surfaces] == ["surface:4"]


def test_parse_tree_spans_every_window(monkeypatch):
    two_windows = (
        '{"windows": ['
        '{"workspaces": [{"id": "W1", "ref": "workspace:1", "title": "one",'
        ' "description": null, "pinned": false, "panes": []}]},'
        '{"workspaces": [{"id": "W2", "ref": "workspace:2", "title": "two",'
        ' "description": null, "pinned": false, "panes": []}]}]}'
    )
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"tree": two_windows}))
    assert [w.ref for w in cmux.tree()] == ["workspace:1", "workspace:2"]


def test_parse_tree_strips_dev_from_tty_and_keeps_null(monkeypatch):
    doc = (
        '{"windows": [{"workspaces": [{"id": "W1", "ref": "workspace:1", "title": "t",'
        ' "description": null, "pinned": false, "panes": [{"surfaces": ['
        '{"id": "S1", "ref": "surface:1", "title": "x", "tty": "/dev/ttys005",'
        ' "type": "terminal", "pane_ref": "pane:1"},'
        '{"id": "S2", "ref": "surface:2", "title": "y", "tty": null,'
        ' "type": "terminal", "pane_ref": "pane:1"}]}]}]}]}'
    )
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"tree": doc}))
    surfaces = cmux.tree()[0].surfaces
    assert [s.tty for s in surfaces] == ["ttys005", None]


def test_ms_parse_tree_reads_the_selected_flag(fake):
    assert [(w.title, w.selected) for w in cmux.tree()] == [
        ("Workspace B", False), ("Workspace A", True), ("Workspace C", False)]


def test_ms_workspace_selected_defaults_to_false_when_missing(monkeypatch):
    doc = (
        '{"windows": [{"workspaces": [{"id": "W1", "ref": "workspace:1", "title": "t",'
        ' "description": null, "pinned": false, "panes": []}]}]}'
    )
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"tree": doc}))
    assert cmux.tree()[0].selected is False
    assert Workspace("W", "workspace:1", "t", None, False, ()).selected is False


def test_parse_tree_bad_json_raises_cmux_error(monkeypatch):
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"tree": "not json"}))
    with pytest.raises(CmuxError):
        cmux.tree()


# --- find_workspace --------------------------------------------------------------


def test_find_by_title_exact_match(fake):
    found = cmux.find_workspace("Workspace A")
    assert found is not None and found.ref == "workspace:1"


def test_find_by_title_no_match_returns_none(fake):
    assert cmux.find_workspace("Workspace Z") is None


def test_find_by_title_is_case_sensitive(fake):
    assert cmux.find_workspace("workspace a") is None


def test_find_by_title_uses_given_list_without_running_cmux(fake):
    workspaces = cmux.tree()
    fake.calls.clear()
    assert cmux.find_workspace("Workspace C", workspaces).ref == "workspace:6"
    assert fake.calls == []


# --- new_workspace -----------------------------------------------------------------


LAYOUT = {"pane": {"surfaces": [{"type": "terminal"}]}}


def test_new_workspace_runs_argv_then_returns_from_tree(monkeypatch, tmp_path):
    fake_run = FakeRun(outputs={"new-workspace": "garbage, not parsed", "tree": TREE_JSON})
    monkeypatch.setattr(cmux, "run", fake_run)
    created = cmux.new_workspace("Workspace C", tmp_path, LAYOUT)
    assert fake_run.argvs == [
        [
            "new-workspace",
            "--name",
            "Workspace C",
            "--cwd",
            str(tmp_path),
            "--layout",
            '{"pane": {"surfaces": [{"type": "terminal"}]}}',
            "--focus",
            "true",
        ],
        TREE_ARGV,
    ]
    assert created.ref == "workspace:6"


def test_new_workspace_focus_false(fake, tmp_path):
    cmux.new_workspace("Workspace C", tmp_path, LAYOUT, focus=False)
    assert fake.argvs[0][-2:] == ["--focus", "false"]


def test_new_workspace_not_found_raises(fake, tmp_path):
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_workspace("missing", tmp_path, LAYOUT)
    assert "missing" in str(excinfo.value)


# cmux 0.65.2 answers `new-workspace` and `new-split` before `tree` lists what
# they made (seen live: listed 0.04 s to 0.23 s later), so both wait for it.


class TreesRun:
    """A fake `run`: `tree` answers come from a list (the last one repeats)."""

    def __init__(self, trees):
        self.trees = list(trees)
        self.argvs = []

    def __call__(self, args, *, check=True, timeout=15):
        self.argvs.append(list(args))
        if args == TREE_ARGV:
            return self.trees.pop(0) if len(self.trees) > 1 else self.trees[0]
        return "OK workspace:9\n"


@pytest.fixture
def sleeps(monkeypatch):
    """The waits `cmux` asked for, recorded instead of slept."""
    recorded = []
    monkeypatch.setattr(cmux, "_sleep", recorded.append)
    return recorded


def test_new_workspace_waits_until_the_tree_lists_it(monkeypatch, tmp_path, sleeps):
    not_yet = _tree_doc({"workspace:3": [("surface:7", "terminal")]})
    listed = _tree_doc({"workspace:3": [("surface:7", "terminal")],
                        "workspace:9": [("surface:20", "terminal")]})
    fake_run = TreesRun([not_yet, not_yet, listed])
    monkeypatch.setattr(cmux, "run", fake_run)
    created = cmux.new_workspace("workspace:9", tmp_path, LAYOUT)
    assert created.ref == "workspace:9"
    assert [argv for argv in fake_run.argvs if argv == TREE_ARGV] == [TREE_ARGV] * 3
    assert fake_run.argvs[0][0] == "new-workspace" and len(fake_run.argvs) == 4
    assert sleeps == [0.1, 0.1]


def test_new_workspace_never_listed_raises_after_the_wait(monkeypatch, tmp_path, sleeps):
    fake_run = TreesRun([_tree_doc({"workspace:3": [("surface:7", "terminal")]})])
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_workspace("Never", tmp_path, LAYOUT)
    assert str(excinfo.value) == "cmux created no workspace titled 'Never' (not listed after 2.9s)"
    assert sleeps == [0.1] * 29
    assert fake_run.argvs.count(TREE_ARGV) == 30


# --- new_split -------------------------------------------------------------------


def _tree_doc(workspaces):
    """A `tree` document: workspaces is {ref: [(surface_ref, type), ...]}."""
    return json.dumps({"windows": [{"workspaces": [
        {"id": f"ID-{ref}", "ref": ref, "title": ref, "description": None, "pinned": False,
         "panes": [{"surfaces": [
             {"id": f"ID-{s}", "ref": s, "title": "Terminal", "tty": None, "type": kind,
              "pane_ref": "pane:1"} for s, kind in surfaces]}]}
        for ref, surfaces in workspaces.items()]}]})


class SplitRun:
    """A fake `run` whose `tree` answers come from a list, one per call."""

    def __init__(self, trees, split_error=None):
        self.trees = list(trees)
        self.argvs = []
        self.split_error = split_error

    def __call__(self, args, *, check=True, timeout=15):
        self.argvs.append(list(args))
        if args == TREE_ARGV:
            return self.trees.pop(0) if len(self.trees) > 1 else self.trees[0]
        if args[0] == "new-split":
            if self.split_error:
                raise self.split_error
            return "OK surface:51 workspace:3\n"
        raise AssertionError(f"unexpected cmux call {args}")


SPLIT_ARGV = ["new-split", "right", "--workspace", "workspace:3", "--surface", "surface:7",
              "--focus", "false"]
BEFORE = {"workspace:3": [("surface:7", "terminal")], "workspace:4": [("surface:8", "terminal")]}


def test_new_split_runs_p7_argv_and_returns_the_new_terminal_surface(monkeypatch):
    after = {"workspace:3": [("surface:7", "terminal"), ("surface:51", "terminal")],
             "workspace:4": [("surface:8", "terminal")]}
    fake_run = SplitRun([_tree_doc(BEFORE), _tree_doc(after)])
    monkeypatch.setattr(cmux, "run", fake_run)
    surface = cmux.new_split("workspace:3", "surface:7")
    assert fake_run.argvs == [TREE_ARGV, SPLIT_ARGV, TREE_ARGV]
    assert isinstance(surface, Surface)
    assert surface.ref == "surface:51" and surface.type == "terminal"


def test_new_split_passes_direction(monkeypatch):
    after = {"workspace:3": [("surface:7", "terminal"), ("surface:51", "terminal")]}
    fake_run = SplitRun([_tree_doc(BEFORE), _tree_doc(after)])
    monkeypatch.setattr(cmux, "run", fake_run)
    cmux.new_split("workspace:3", "surface:7", "down")
    assert fake_run.argvs[1] == ["new-split", "down", "--workspace", "workspace:3",
                                 "--surface", "surface:7", "--focus", "false"]


@pytest.mark.parametrize("after", [
    BEFORE,                                                                     # none new
    {"workspace:3": [("surface:7", "terminal"), ("surface:51", "terminal"),
                     ("surface:52", "terminal")]},                              # several new
    {"workspace:3": [("surface:7", "terminal"), ("surface:51", "browser")]},    # not a terminal
    {"workspace:3": [("surface:7", "terminal")],
     "workspace:4": [("surface:8", "terminal"), ("surface:51", "terminal")]},   # other workspace
    {"workspace:4": [("surface:8", "terminal")]},                               # workspace gone
], ids=["none", "several", "browser", "other-workspace", "workspace-gone"])
def test_new_split_without_exactly_one_new_terminal_raises(monkeypatch, after):
    monkeypatch.setattr(cmux, "run", SplitRun([_tree_doc(BEFORE), _tree_doc(after)]))
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_split("workspace:3", "surface:7")
    assert len(str(excinfo.value).splitlines()) == 1


def test_new_split_waits_until_the_tree_lists_the_new_surface(monkeypatch, sleeps):
    after = {"workspace:3": [("surface:7", "terminal"), ("surface:51", "terminal")],
             "workspace:4": [("surface:8", "terminal")]}
    fake_run = SplitRun([_tree_doc(BEFORE), _tree_doc(BEFORE), _tree_doc(BEFORE), _tree_doc(after)])
    monkeypatch.setattr(cmux, "run", fake_run)
    surface = cmux.new_split("workspace:3", "surface:7")
    assert surface.ref == "surface:51"
    assert fake_run.argvs == [TREE_ARGV, SPLIT_ARGV, TREE_ARGV, TREE_ARGV, TREE_ARGV]
    assert sleeps == [0.1, 0.1]


def test_new_split_never_listed_raises_after_the_wait(monkeypatch, sleeps):
    fake_run = SplitRun([_tree_doc(BEFORE)])
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_split("workspace:3", "surface:7")
    assert str(excinfo.value) == (
        "cmux new-split in workspace:3 added 0 terminal surfaces, expected 1 (waited 2.9s)"
    )
    assert sleeps == [0.1] * 29
    assert fake_run.argvs.count(TREE_ARGV) == 31


def test_new_split_with_several_new_terminals_raises_without_waiting(monkeypatch, sleeps):
    after = {"workspace:3": [("surface:7", "terminal"), ("surface:51", "terminal"),
                             ("surface:52", "terminal")]}
    fake_run = SplitRun([_tree_doc(BEFORE), _tree_doc(after)])
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_split("workspace:3", "surface:7")
    assert str(excinfo.value) == (
        "cmux new-split in workspace:3 added 2 terminal surfaces, expected 1"
    )
    assert sleeps == []


def test_new_split_failure_raises_and_reads_no_second_tree(monkeypatch):
    fake_run = SplitRun([_tree_doc(BEFORE)], split_error=CmuxError("Error: no such surface"))
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError) as excinfo:
        cmux.new_split("workspace:3", "surface:7")
    assert str(excinfo.value) == "Error: no such surface"
    assert fake_run.argvs == [TREE_ARGV, SPLIT_ARGV]


# --- workspace actions -----------------------------------------------------------------


def test_workspace_action_plain(fake):
    cmux.workspace_action("workspace:2", "pin")
    assert fake.argvs == [["workspace-action", "--workspace", "workspace:2", "--action", "pin"]]


def test_workspace_action_with_options(fake):
    cmux.workspace_action(
        "workspace:2", "set-color", title="T", color="Orange", description="d"
    )
    assert fake.argvs == [
        [
            "workspace-action",
            "--workspace",
            "workspace:2",
            "--action",
            "set-color",
            "--title",
            "T",
            "--color",
            "Orange",
            "--description",
            "d",
        ]
    ]


def test_workspace_action_only_given_options(fake):
    cmux.workspace_action("workspace:2", "set-description", description="probe")
    assert fake.argvs == [
        [
            "workspace-action",
            "--workspace",
            "workspace:2",
            "--action",
            "set-description",
            "--description",
            "probe",
        ]
    ]


def test_select_workspace(fake):
    cmux.select_workspace("workspace:2")
    assert fake.argvs == [["select-workspace", "--workspace", "workspace:2"]]


def test_close_workspace_unpins_first(fake):
    cmux.close_workspace("workspace:2")
    assert fake.calls == [
        (["workspace-action", "--workspace", "workspace:2", "--action", "unpin"], False),
        (["close-workspace", "--workspace", "workspace:2"], True),
    ]


@pytest.mark.parametrize(
    "unpin_error",
    [CmuxError("cmux workspace-action timed out after 15s"), CmuxError("cannot run cmux")],
)
def test_close_workspace_unpin_failure_does_not_block_close(monkeypatch, unpin_error):
    fake_run = FakeRun(errors={"workspace-action": unpin_error})
    monkeypatch.setattr(cmux, "run", fake_run)
    cmux.close_workspace("workspace:2")
    assert fake_run.argvs == [
        ["workspace-action", "--workspace", "workspace:2", "--action", "unpin"],
        ["close-workspace", "--workspace", "workspace:2"],
    ]


def test_close_workspace_failure_raises(monkeypatch):
    fake_run = FakeRun(errors={"close-workspace": CmuxError("Error: no such workspace")})
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError, match="no such workspace"):
        cmux.close_workspace("workspace:9")


# --- send ------------------------------------------------------------------------


def test_send_text_looks_up_workspace(fake):
    cmux.send_text("surface:10", "/exit")
    assert fake.argvs == [
        TREE_ARGV,
        ["send", "--workspace", "workspace:2", "--surface", "surface:10", "--", "/exit"],
    ]


def test_send_key_looks_up_workspace(fake):
    cmux.send_key("surface:4", "enter")
    assert fake.argvs == [
        TREE_ARGV,
        ["send-key", "--workspace", "workspace:1", "--surface", "surface:4", "enter"],
    ]


def test_send_text_unknown_surface_raises_and_sends_nothing(fake):
    with pytest.raises(CmuxError) as excinfo:
        cmux.send_text("surface:99", "/exit")
    assert "surface:99" in str(excinfo.value)
    assert fake.argvs == [TREE_ARGV]


def test_send_key_unknown_surface_raises_and_sends_nothing(fake):
    with pytest.raises(CmuxError, match="surface:99"):
        cmux.send_key("surface:99", "enter")
    assert fake.argvs == [TREE_ARGV]


@pytest.mark.parametrize("text", ["a\nb", "a\rb", "a\tb", "a\\nb"])
def test_send_text_unsafe_raises_and_runs_nothing(fake, text):
    with pytest.raises(ValueError):
        cmux.send_text("surface:10", text)
    assert fake.calls == []


@pytest.mark.parametrize("text", ["a\x03", "a\x04", "\x1b[A", "a\x00b", "a\x7f", "a b"])
def test_send_text_non_printable_raises_and_runs_nothing(fake, text):
    with pytest.raises(ValueError):
        cmux.send_text("surface:10", text)
    assert fake.calls == []


def test_send_text_empty_raises_and_runs_nothing(fake):
    with pytest.raises(ValueError):
        cmux.send_text("surface:10", "")
    assert fake.calls == []


def test_send_text_messages_are_unchanged(fake):
    with pytest.raises(ValueError, match="^text sent to cmux may not be empty$"):
        cmux.send_text("surface:10", "")
    with pytest.raises(ValueError, match=(
            "^text sent to cmux may contain only printable characters and no backslash$")):
        cmux.send_text("surface:10", "a\\b")
    assert fake.calls == []


def test_send_text_uses_the_shared_typeable_rule(fake, monkeypatch):
    # D17: one rule for "can be typed", shared with the config check.
    monkeypatch.setattr(config, "typeable", lambda text: False)
    with pytest.raises(ValueError, match="printable characters and no backslash"):
        cmux.send_text("surface:10", "plain")
    assert fake.calls == []


# --- sidebar status ------------------------------------------------------------------


def test_sidebar_status_from_fixture(monkeypatch):
    fake_run = FakeRun(outputs={"sidebar-state": SIDEBAR_STATE})
    monkeypatch.setattr(cmux, "run", fake_run)
    assert cmux.sidebar_status("workspace:1") == {"claude_code": "Running"}
    assert fake_run.argvs == [["sidebar-state", "--workspace", "workspace:1"]]


def test_sidebar_status_from_the_065_fixture(monkeypatch):
    # cmux 0.65.2: a line that says what the session is doing, and a
    # `Running` label for a session that waits on a permission prompt.
    text = (FIXTURES / "sidebar_state_065.txt").read_text()
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"sidebar-state": text}))
    assert cmux.sidebar_status("workspace:1") == {
        "program_status": "claude-code · Parser fix ready for review; docs merge pending",
        "claude_code": "Running",
    }


def test_sidebar_no_statuses(monkeypatch):
    text = "tab=X\ncolor=#A04000\nstatus_count=0\nmeta_block_count=0\nlog_count=0\n"
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"sidebar-state": text}))
    assert cmux.sidebar_status("workspace:2") == {}


def test_sidebar_status_several_and_without_icon(monkeypatch):
    text = (
        "tab=X\nstatus_count=2\n  claude_code=Needs input icon=bell color=#FF0000\n"
        "  build=ok\nmeta_block_count=1\n  ignored=yes icon=x\n"
    )
    monkeypatch.setattr(cmux, "run", FakeRun(outputs={"sidebar-state": text}))
    assert cmux.sidebar_status("workspace:2") == {"claude_code": "Needs input", "build": "ok"}


# --- clean_title ------------------------------------------------------------------------


def test_title_spinner():
    assert cmux.clean_title("◑ Sample panel notes") == "Sample panel notes"


def test_title_other_glyph():
    assert cmux.clean_title("✳ Draft the demo") == "Draft the demo"


@pytest.mark.parametrize("raw", ["~/Desktop/Code", "/Users/x", "…/Desktop/Code/sparkUp"])
def test_title_path(raw):
    assert cmux.clean_title(raw) is None


@pytest.mark.parametrize("raw", ["", None, "   ", "claude", "zsh", "Bash", "fish", "✳ claude"])
def test_title_empty_or_bare_program(raw):
    assert cmux.clean_title(raw) is None


def test_title_only_glyphs_is_none():
    assert cmux.clean_title("◑ ✳") is None


@pytest.mark.parametrize("raw", ["Claude Code", "claude code", "✳ Claude Code", "  CLAUDE CODE  ", "◑ claude Code"])
def test_title_claude_code_says_nothing(raw):
    # Claude Code titles a pane only after a person types a prompt; until then
    # the pane is called `Claude Code`, which says nothing about the work.
    assert cmux.clean_title(raw) is None


@pytest.mark.parametrize("raw, expected", [
    ("- Fixed it", "Fixed it"),
    ("## **Done** now", "Done** now"),
    ("✳ 1. Step", "1. Step"),
    ("--", ""),
    ("", ""),
])
def test_strip_leading_marks_keeps_text_from_the_first_letter_or_digit(raw, expected):
    assert cmux.strip_leading_marks(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("Claude Code review", "Claude Code review"),
    ("✳ Review Claude Code", "Review Claude Code"),
])
def test_title_naming_claude_code_among_other_words_is_kept(raw, expected):
    assert cmux.clean_title(raw) == expected


# --- ephemeral launcher ---------------------------------------------------------------------


def test_ephemeral_launcher_closes_its_workspace(fake, monkeypatch):
    monkeypatch.setenv("CMUX_WORK_EPHEMERAL", "1")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "00000000-0000-0000-0000-0000000000AA")
    cmux.close_ephemeral_launcher()
    assert fake.argvs == [
        [
            "workspace-action",
            "--workspace",
            "00000000-0000-0000-0000-0000000000AA",
            "--action",
            "unpin",
        ],
        ["close-workspace", "--workspace", "00000000-0000-0000-0000-0000000000AA"],
    ]


def test_ephemeral_launcher_swallows_cmux_error(monkeypatch):
    fake_run = FakeRun(errors={"close-workspace": CmuxError("Error: boom")})
    monkeypatch.setattr(cmux, "run", fake_run)
    monkeypatch.setenv("CMUX_WORK_EPHEMERAL", "1")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "ID")
    cmux.close_ephemeral_launcher()
    assert ["close-workspace", "--workspace", "ID"] in fake_run.argvs


@pytest.mark.parametrize(
    "ephemeral, workspace_id",
    [(None, "ID"), ("0", "ID"), ("yes", "ID"), ("1", None)],
)
def test_not_ephemeral_runs_nothing(fake, monkeypatch, ephemeral, workspace_id):
    if ephemeral is not None:
        monkeypatch.setenv("CMUX_WORK_EPHEMERAL", ephemeral)
    if workspace_id is not None:
        monkeypatch.setenv("CMUX_WORKSPACE_ID", workspace_id)
    cmux.close_ephemeral_launcher()
    assert fake.calls == []


# --- close_surface (multi-session) ---------------------------------------------


def test_ms_close_surface_argv(fake):
    cmux.close_surface("workspace:3", "surface:9")
    assert fake.calls == [
        (["close-surface", "--surface", "surface:9", "--workspace", "workspace:3"], True),
    ]


def test_ms_close_surface_failure_is_cmux_error(monkeypatch):
    fake_run = FakeRun(errors={"close-surface": CmuxError("Error: no such surface")})
    monkeypatch.setattr(cmux, "run", fake_run)
    with pytest.raises(CmuxError, match="no such surface"):
        cmux.close_surface("workspace:3", "surface:9")
    assert fake_run.argvs == [
        ["close-surface", "--surface", "surface:9", "--workspace", "workspace:3"],
    ]
