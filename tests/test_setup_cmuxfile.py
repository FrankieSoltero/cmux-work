import os
import re
import stat
import time
from pathlib import Path

import pytest

from cmuxwork.setup import cmuxfile, cmuxjson
from cmuxwork.setup.cmuxfile import CAUTION, CHECKS
from cmuxwork.setup.common import Line, Result

CWD = "~/Code"
CMUX = Path("/Applications/cmux.app/Contents/Resources/bin/cmux")
NOW = 1_764_700_000.0   # a fixed moment, so backup names are predictable

# A small cmux.json as cmux writes it: comments and a schemaVersion line.
ORIGINAL = (
    "{\n"
    "  // cmux settings\n"
    '  "schemaVersion": 1,\n'
    '  "theme": "dark" // the colours\n'
    "}\n"
)

SHOWN = "~/.config/cmux/cmux.json"
RELOAD_OUTSIDE = Line("skipped", "applies when cmux next starts, or run cmux reload-config in a cmux terminal")
TAIL = [Line("warning", CAUTION), *[Line("warning", text) for text in CHECKS]]


class FakeRun:
    """Stands in for `run_command`: records every argument list and answers by subcommand.

    `validate` and `reload` are the results for `cmux config validate` and
    `cmux reload-config`; `on_validate` is called before answering a validate,
    so a test can change the disk at that moment.
    """

    def __init__(self, validate=Result(0, "", ""), reload=Result(0, "", ""), on_validate=None):
        self.validate = validate
        self.reload = reload
        self.on_validate = on_validate
        self.calls = []

    def __call__(self, argv, *, timeout=30.0, drop_env=()):
        self.calls.append(list(argv))
        if argv[1:3] == ["config", "validate"]:
            if self.on_validate:
                self.on_validate()
            return self.validate
        if argv[1:2] == ["reload-config"]:
            return self.reload
        raise AssertionError(f"unexpected command {argv}")


@pytest.fixture
def home() -> Path:
    return Path.home()


@pytest.fixture
def cmux_json(home) -> Path:
    return home / ".config" / "cmux" / "cmux.json"


@pytest.fixture
def existing(cmux_json) -> Path:
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(ORIGINAL, encoding="utf-8")
    return cmux_json


@pytest.fixture
def read_only(request):
    """Makes folders read-only for one test and gives them their mode back afterwards."""
    folders = []

    def lock(folder: Path):
        folders.append((folder, stat.S_IMODE(folder.stat().st_mode)))
        folder.chmod(0o555)

    yield lock
    for folder, mode in folders:
        folder.chmod(mode)


def _apply(path, home, run, *, in_cmux=False, dry_run=False):
    return cmuxfile.apply(path, home, CWD, run, cmux=CMUX, in_cmux=in_cmux, now=NOW, dry_run=dry_run)


def _stamp(now=NOW) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now))


def _snapshot(folder: Path) -> dict[str, tuple]:
    """Every entry under `folder` with what it holds, to show nothing changed."""
    if not folder.exists():
        return {}
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            found[str(path)] = ("link", os.readlink(path))
        elif path.is_file():
            found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        else:
            found[str(path)] = ("dir",)
    return found


def _validate_argv(path: Path) -> list[str]:
    return [str(CMUX), "config", "validate", "--path", str(path)]


def test_constants():
    assert CAUTION == "not confirmed: on cmux 0.64.4 these entries were never seen to run their command from the palette"
    assert CHECKS == (
        "check by hand in cmux:",
        "the Command Palette (cmd+shift+p) lists New session, Stop project and Home board, and shows no cmux.json Schema Error row",
        "New session opens a temporary workspace that shows the project picker",
        "Stop project opens a temporary workspace that shows the numbered list of open projects",
        "Home board focuses the pinned Home workspace, and its temporary workspace closes itself",
    )


# --- backup ---------------------------------------------------------------------


def test_backup_is_an_identical_copy_with_the_exact_name_and_mode(existing):
    existing.chmod(0o640)
    copy = cmuxfile.backup(existing, NOW)
    assert copy == existing.parent / f"cmux.json.bak-cmux-work-{_stamp()}"
    assert re.fullmatch(r"cmux\.json\.bak-cmux-work-\d{8}-\d{6}", copy.name)
    assert copy.read_bytes() == existing.read_bytes()
    assert stat.S_IMODE(copy.stat().st_mode) == 0o640


def test_backup_in_the_same_second_gets_a_number(existing):
    first = cmuxfile.backup(existing, NOW)
    second = cmuxfile.backup(existing, NOW)
    third = cmuxfile.backup(existing, NOW + 0.5)
    assert second.name == f"{first.name}-2"
    assert third.name == f"{first.name}-3"
    assert first.read_bytes() == second.read_bytes() == third.read_bytes() == existing.read_bytes()


# --- list_backups ---------------------------------------------------------------


def test_list_backups_finds_only_ours_sorted(existing):
    folder = existing.parent
    names = [
        "cmux.json.bak-cmux-work-20261202-120000-2",
        "cmux.json.bak-cmux-work-20261201-090000",
        "cmux.json.bak-cmux-work-20261202-120000",
    ]
    for name in names:
        (folder / name).write_text("{}")
    for name in ("cmux.json.bak", "cmux.json.bak-20261202", "other.json.bak-cmux-work-20261202-120000", "notes.txt"):
        (folder / name).write_text("{}")
    assert cmuxfile.list_backups(existing) == [folder / name for name in sorted(names)]


def test_list_backups_without_the_folder_is_empty(home):
    assert cmuxfile.list_backups(home / "nowhere" / "cmux.json") == []


# --- apply: nothing to write ----------------------------------------------------


def test_apply_present_changes_nothing(cmux_json, home):
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(cmuxjson.plan_edit(None, CWD).new_text, encoding="utf-8")
    before = _snapshot(cmux_json.parent)
    run = FakeRun()
    lines = _apply(cmux_json, home, run, in_cmux=True)
    assert lines == [Line("ok", f"the palette entries are already in {SHOWN}")]
    assert _snapshot(cmux_json.parent) == before
    assert run.calls == []


def _manual_lines(reason: str) -> list[Line]:
    return [
        Line("skipped", f"not editing {SHOWN}: {reason}"),
        *[Line("warning", text) for text in cmuxjson.manual_steps(CWD)],
    ]


@pytest.mark.parametrize("text", [
    '{\n  "schemaVersion": 1,\n  "commands": []\n}\n',     # manual: a commands key not ours
    '{\n  "schemaVersion": 1,\n  "theme": \n',              # invalid: cut short
])
def test_apply_manual_or_invalid_prints_the_manual_steps(cmux_json, home, text):
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(text, encoding="utf-8")
    before = _snapshot(cmux_json.parent)
    run = FakeRun()
    lines = _apply(cmux_json, home, run)
    assert lines == _manual_lines(cmuxjson.plan_edit(text, CWD).reason)
    assert _snapshot(cmux_json.parent) == before
    assert run.calls == []


def test_apply_unreadable_text_is_treated_as_invalid(cmux_json, home):
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_bytes(b'{\n  "schemaVersion": 1,\n  "theme": "\xff"\n}\n')
    before = _snapshot(cmux_json.parent)
    run = FakeRun()
    lines = _apply(cmux_json, home, run)
    assert lines[0].status == "skipped"
    assert lines[0].text.startswith(f"not editing {SHOWN}: ")
    assert lines[1:] == [Line("warning", text) for text in cmuxjson.manual_steps(CWD)]
    assert _snapshot(cmux_json.parent) == before
    assert run.calls == []


def test_apply_file_without_read_permission_is_treated_as_invalid(existing, home):
    existing.chmod(0o200)
    try:
        lines = _apply(existing, home, FakeRun())
    finally:
        existing.chmod(0o644)
    assert lines[0].status == "skipped"
    assert lines[0].text.startswith(f"not editing {SHOWN}: ")
    assert lines[1:] == [Line("warning", text) for text in cmuxjson.manual_steps(CWD)]
    assert existing.read_text(encoding="utf-8") == ORIGINAL
    assert cmuxfile.list_backups(existing) == []


# --- apply: insert --------------------------------------------------------------


def test_apply_insert_backs_up_then_replaces_and_keeps_the_mode(existing, home, monkeypatch):
    existing.chmod(0o600)
    replaced = []
    real_replace = os.replace

    def spy_replace(src, dst):
        # The backup is already there, identical, when the file is replaced.
        assert [p.read_text(encoding="utf-8") for p in cmuxfile.list_backups(existing)] == [ORIGINAL]
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(cmuxfile.os, "replace", spy_replace)
    run = FakeRun()
    lines = _apply(existing, home, run)

    backup = existing.parent / f"cmux.json.bak-cmux-work-{_stamp()}"
    assert lines == [
        Line("done", f"added the palette entries to {SHOWN} (backup: ~/.config/cmux/{backup.name})"),
        Line("ok", "cmux accepted the file"),
        RELOAD_OUTSIDE,
        *TAIL,
    ]
    assert existing.read_text(encoding="utf-8") == cmuxjson.plan_edit(ORIGINAL, CWD).new_text
    assert stat.S_IMODE(existing.stat().st_mode) == 0o600
    assert backup.read_text(encoding="utf-8") == ORIGINAL
    assert len(replaced) == 1
    src, dst = replaced[0]
    assert dst == existing and src.parent == existing.parent and src != existing
    assert sorted(p.name for p in existing.parent.iterdir()) == ["cmux.json", backup.name]
    assert run.calls == [_validate_argv(existing)]


def test_apply_insert_stops_when_the_backup_differs(existing, home, monkeypatch):
    real_backup = cmuxfile.backup

    def bad_backup(path, now):
        copy = real_backup(path, now)
        copy.write_text("{}\n")
        return copy

    monkeypatch.setattr(cmuxfile, "backup", bad_backup)
    run = FakeRun()
    lines = _apply(existing, home, run)
    assert [line.status for line in lines] == ["failed"]
    assert existing.read_text(encoding="utf-8") == ORIGINAL
    assert run.calls == []


def test_apply_insert_keeps_crlf_and_comments(existing, home):
    original = ORIGINAL.replace("\n", "\r\n")
    existing.write_bytes(original.encode())
    lines = _apply(existing, home, FakeRun())
    assert lines[0].status == "done"
    assert existing.read_bytes().decode() == cmuxjson.plan_edit(original, CWD).new_text
    assert "// cmux settings\r\n" in existing.read_bytes().decode()


# --- apply: create --------------------------------------------------------------


def test_apply_create_makes_the_folder_and_the_file(cmux_json, home):
    run = FakeRun()
    lines = _apply(cmux_json, home, run)
    assert lines == [
        Line("done", f"created {SHOWN} with the palette entries"),
        Line("ok", "cmux accepted the file"),
        RELOAD_OUTSIDE,
        *TAIL,
    ]
    assert cmux_json.read_text(encoding="utf-8") == cmuxjson.plan_edit(None, CWD).new_text
    assert sorted(p.name for p in cmux_json.parent.iterdir()) == ["cmux.json"]
    assert run.calls == [_validate_argv(cmux_json)]


# --- apply: cmux's check unavailable --------------------------------------------


@pytest.mark.parametrize("result", [
    Result(127, "", "cannot run cmux: No such file or directory"),
    Result(124, "", "cmux did not finish within 30 seconds"),
    Result(1, "", "Error: Failed to write to socket\n"),
    Result(1, "Failed to write to socket", ""),
])
def test_apply_keeps_the_edit_when_cmux_cannot_check(existing, home, result):
    lines = _apply(existing, home, FakeRun(validate=result))
    assert lines[0].status == "done"
    assert lines[1:] == [Line("warning", "cmux's own check was skipped"), RELOAD_OUTSIDE, *TAIL]
    assert existing.read_text(encoding="utf-8") == cmuxjson.plan_edit(ORIGINAL, CWD).new_text


# --- apply: cmux rejects the edit -----------------------------------------------


REJECTED = Result(1, "", "Error: cmux config doctor found 1 error(s)\n")


def test_apply_rejected_insert_puts_the_bytes_back(existing, home):
    existing.chmod(0o640)
    original = existing.read_bytes()
    run = FakeRun(validate=REJECTED)
    lines = _apply(existing, home, run, in_cmux=True)
    assert lines == [Line("failed", f"cmux rejected the edit; {SHOWN} is as it was")]
    assert existing.read_bytes() == original
    assert stat.S_IMODE(existing.stat().st_mode) == 0o640
    assert run.calls == [_validate_argv(existing)]   # no reload
    assert len(cmuxfile.list_backups(existing)) == 1


def test_apply_rejected_create_removes_the_file(cmux_json, home):
    run = FakeRun(validate=REJECTED)
    lines = _apply(cmux_json, home, run, in_cmux=True)
    assert lines == [Line("failed", f"cmux rejected the edit; {SHOWN} is as it was")]
    assert not cmux_json.exists()
    assert run.calls == [_validate_argv(cmux_json)]


def test_apply_restore_failure_names_the_backup(existing, home, read_only):
    run = FakeRun(validate=REJECTED, on_validate=lambda: read_only(existing.parent))
    lines = _apply(existing, home, run)
    backup = f"~/.config/cmux/cmux.json.bak-cmux-work-{_stamp()}"
    assert lines == [Line("failed", f"could not put {SHOWN} back; your original is at {backup}")]
    assert (existing.parent / backup.rsplit("/", 1)[1]).read_text(encoding="utf-8") == ORIGINAL


def test_apply_rejected_create_that_cannot_be_removed_is_failed(cmux_json, home, read_only):
    run = FakeRun(validate=REJECTED, on_validate=lambda: read_only(cmux_json.parent))
    lines = _apply(cmux_json, home, run)
    assert len(lines) == 1 and lines[0].status == "failed"
    assert SHOWN in lines[0].text


# --- apply: reload --------------------------------------------------------------


def test_apply_inside_cmux_reloads(existing, home):
    run = FakeRun()
    lines = _apply(existing, home, run, in_cmux=True)
    assert lines[2] == Line("done", "cmux reloaded its configuration")
    assert lines[3:] == TAIL
    assert run.calls == [_validate_argv(existing), [str(CMUX), "reload-config"]]


def test_apply_inside_cmux_reload_failure_is_a_warning(existing, home):
    run = FakeRun(reload=Result(1, "", "Error: Failed to write to socket"))
    lines = _apply(existing, home, run, in_cmux=True)
    assert lines[2] == Line("warning", "run cmux reload-config yourself")
    assert lines[3:] == TAIL


def test_apply_outside_cmux_does_not_reload(existing, home):
    run = FakeRun()
    lines = _apply(existing, home, run, in_cmux=False)
    assert lines[2] == RELOAD_OUTSIDE
    assert [str(CMUX), "reload-config"] not in run.calls


# --- apply: dry run -------------------------------------------------------------


def test_apply_dry_run_insert_changes_nothing(existing, home):
    before = _snapshot(existing.parent)
    run = FakeRun()
    lines = _apply(existing, home, run, in_cmux=True, dry_run=True)
    assert [line.status for line in lines] == ["would"]
    assert SHOWN in lines[0].text
    assert _snapshot(existing.parent) == before
    assert run.calls == []


def test_apply_dry_run_create_changes_nothing(cmux_json, home):
    run = FakeRun()
    lines = _apply(cmux_json, home, run, in_cmux=True, dry_run=True)
    assert [line.status for line in lines] == ["would"]
    assert SHOWN in lines[0].text
    assert not cmux_json.parent.exists()
    assert run.calls == []


# --- apply: cannot write --------------------------------------------------------


def test_apply_read_only_folder_insert_is_failed(existing, home, read_only):
    before = _snapshot(existing.parent)
    read_only(existing.parent)
    run = FakeRun()
    lines = _apply(existing, home, run)
    assert [line.status for line in lines] == ["failed"]
    assert SHOWN in lines[0].text
    assert _snapshot(existing.parent) == before
    assert run.calls == []


def test_apply_read_only_folder_create_is_failed(cmux_json, home, read_only):
    cmux_json.parent.mkdir(parents=True)
    read_only(cmux_json.parent)
    run = FakeRun()
    lines = _apply(cmux_json, home, run)
    assert [line.status for line in lines] == ["failed"]
    assert not cmux_json.exists()
    assert run.calls == []


# --- apply: interrupted part way ------------------------------------------------


def _interrupt(*args):
    raise KeyboardInterrupt


def test_apply_create_interrupted_leaves_no_file(cmux_json, home, monkeypatch):
    # The new bytes are written; Ctrl-C lands before they reach the disk.
    monkeypatch.setattr(cmuxfile.os, "fsync", _interrupt)
    run = FakeRun()
    with pytest.raises(KeyboardInterrupt):
        _apply(cmux_json, home, run)
    assert not cmux_json.exists()
    assert list(cmux_json.parent.iterdir()) == []
    assert run.calls == []


def test_apply_insert_interrupted_leaves_no_temporary_file(existing, home, monkeypatch):
    monkeypatch.setattr(cmuxfile.os, "fsync", _interrupt)
    run = FakeRun()
    with pytest.raises(KeyboardInterrupt):
        _apply(existing, home, run)
    assert existing.read_text(encoding="utf-8") == ORIGINAL
    # Only the file and its backup: the temporary file is gone.
    names = sorted(path.name for path in existing.parent.iterdir())
    assert names == ["cmux.json", f"cmux.json.bak-cmux-work-{_stamp()}"]
    assert run.calls == []


def test_apply_cleans_the_shown_path(home):
    folder = home / "odd\x1b[31mname"
    path = folder / "cmux.json"
    lines = _apply(path, home, FakeRun(), dry_run=True)
    assert "\x1b" not in lines[0].text
    assert "~/odd?[31mname/cmux.json" in lines[0].text


# --- apply: a symlinked cmux.json -----------------------------------------------
# Dotfile managers make cmux.json a link to a file elsewhere. The edit goes
# into the file the link points at, so the link stays a link; the printed
# path and the backup stay where the user knows the file to be.


@pytest.fixture
def dotfile(home) -> Path:
    target = home / "dotfiles" / "cmux.json"
    target.parent.mkdir()
    target.write_text(ORIGINAL, encoding="utf-8")
    return target


@pytest.fixture
def linked(cmux_json, dotfile) -> Path:
    cmux_json.parent.mkdir(parents=True)
    cmux_json.symlink_to(Path("..", "..", "dotfiles", "cmux.json"))   # relative, as stow makes them
    return cmux_json


def _still_linked(link: Path, dotfile: Path) -> bool:
    return link.is_symlink() and link.resolve() == dotfile.resolve()


def test_apply_symlink_accepted_edits_the_target_and_keeps_the_link(linked, dotfile, home):
    run = FakeRun()
    lines = _apply(linked, home, run)
    backup = linked.parent / f"cmux.json.bak-cmux-work-{_stamp()}"
    assert lines == [
        Line("done", f"added the palette entries to {SHOWN} (backup: ~/.config/cmux/{backup.name})"),
        Line("ok", "cmux accepted the file"),
        RELOAD_OUTSIDE,
        *TAIL,
    ]
    assert _still_linked(linked, dotfile)
    assert dotfile.read_text(encoding="utf-8") == cmuxjson.plan_edit(ORIGINAL, CWD).new_text
    assert backup.read_text(encoding="utf-8") == ORIGINAL and not backup.is_symlink()
    assert sorted(p.name for p in dotfile.parent.iterdir()) == ["cmux.json"]   # no stray temporary file
    assert run.calls == [_validate_argv(dotfile.resolve())]


def test_apply_symlink_rejected_puts_the_target_back_and_keeps_the_link(linked, dotfile, home):
    dotfile.chmod(0o640)
    original = dotfile.read_bytes()
    lines = _apply(linked, home, FakeRun(validate=REJECTED))
    assert lines == [Line("failed", f"cmux rejected the edit; {SHOWN} is as it was")]
    assert _still_linked(linked, dotfile)
    assert dotfile.read_bytes() == original
    assert stat.S_IMODE(dotfile.stat().st_mode) == 0o640
    assert sorted(p.name for p in dotfile.parent.iterdir()) == ["cmux.json"]


def test_apply_symlink_to_a_read_only_target_is_failed(linked, dotfile, home, read_only):
    # As home-manager makes it: the link points into a folder nobody may write.
    dotfile.chmod(0o444)
    read_only(dotfile.parent)
    run = FakeRun()
    lines = _apply(linked, home, run)
    assert [line.status for line in lines] == ["failed"]
    assert lines[0].text.startswith(f"cannot write {SHOWN}: ")
    assert lines[0].text.endswith("; it is as it was")
    assert _still_linked(linked, dotfile)
    assert dotfile.read_text(encoding="utf-8") == ORIGINAL
    assert run.calls == []


def test_apply_dangling_symlink_is_left_alone(cmux_json, home):
    cmux_json.parent.mkdir(parents=True)
    missing = home / "dotfiles" / "cmux.json"
    cmux_json.symlink_to(missing)
    before = _snapshot(home)
    run = FakeRun()
    lines = _apply(cmux_json, home, run)
    assert lines == _manual_lines(f"it is a link to ~/dotfiles/cmux.json, which does not exist")
    assert _snapshot(home) == before
    assert run.calls == []


def test_apply_dry_run_on_a_symlink_changes_nothing(linked, dotfile, home):
    before = _snapshot(home)
    run = FakeRun()
    lines = _apply(linked, home, run, in_cmux=True, dry_run=True)
    assert [line.status for line in lines] == ["would"]
    assert SHOWN in lines[0].text
    assert _snapshot(home) == before
    assert run.calls == []
