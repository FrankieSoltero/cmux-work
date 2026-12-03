"""Tests for cmuxwork.dashboard: the `work-status --dash` screen.

`render` is pure, so these tests need no process seams. The board fixture
below is the plan's shared reference; later panels test against it too.
"""
import re
import time

from cmuxwork import dashboard, history, status_cli
from cmuxwork.board import ParkedRow, Row, SessionInfo
from cmuxwork.status_cli import _BLUE, _RESET, _YELLOW

NOW = 1_800_000_000.0
BOLD = "\x1b[1m"
DIM = "\x1b[90m"
RIGHT = "updated {} · refreshes every 10 s"


def info(role: str = "main", state: str = "idle", doing: str | None = None,
         last_active: float | None = NOW - 120, pid: int | None = 1,
         session_id: str | None = None, started_at: float | None = None) -> SessionInfo:
    return SessionInfo(role, state, doing, last_active, pid, session_id, started_at)


def row(project: str = "alpha", **overrides) -> Row:
    values = dict(
        project=project, state="idle", doing=None, last_active=NOW - 120, branch="main",
        dirty=0, handoff_at=None, flags=(), workspace_ref=f"workspace:{project}",
        description=None,
    )
    values.update(overrides)
    return Row(**values)


def parked_row(project: str = "zeta", **overrides) -> ParkedRow:
    values = dict(project=project, parked_at=NOW - 86400, handoff_at=None, branch="main",
                  dirty=0)
    values.update(overrides)
    return ParkedRow(**values)


def fixture_rows() -> list[Row]:
    """The plan's board fixture: three open projects, four sessions."""
    return [
        row("atlas-api", state="needs_input", doing="Script run confirmation",
            last_active=NOW - 240, branch="main", dirty=11, handoff_at=NOW - 3600,
            sessions=(info("main", "needs_input", "Script run confirmation", NOW - 240, 1,
                           "s-atlas", NOW - 90000),)),
        row("orbit", state="running", doing="Fix memory visibility in API",
            last_active=NOW - 5, branch="fix/api-memory-visibility", dirty=15,
            handoff_at=NOW - 3600, flags=("+1 worker",),
            sessions=(info("main", "running", "Fix memory visibility in API", NOW - 5, 2,
                           "s-orbit", NOW - 90000),
                      info("w1", "running", "Write API regression tests", NOW - 5, 3,
                           "s-orbit-w1", NOW - 6600))),
        row("quartz", state="idle", doing="Claude Code", last_active=NOW - 345700,
            branch="main", dirty=0, handoff_at=NOW - 432100, flags=("stale",),
            sessions=(info("main", "idle", "Claude Code", NOW - 345700, 4, "s-quartz",
                           NOW - 400000),)),
    ]


def fixture_parked() -> list[ParkedRow]:
    """The plan's board fixture: one parked project."""
    return [parked_row("toolshed", parked_at=NOW - 86500, handoff_at=NOW - 86500,
                       branch="main", dirty=54)]


def draw(rows=None, parked=None, *, color=False, width=81, height=None) -> str:
    rows = fixture_rows() if rows is None else rows
    parked = fixture_parked() if parked is None else parked
    return dashboard.render(rows, parked, None, NOW, color=color, width=width, height=height)


def lines_of(text: str) -> list[str]:
    return text.rstrip("\n").split("\n")


def bar_line(text: str) -> str:
    """The state bar's bar line: the line after the summary."""
    return lines_of(text)[3]


def runs(line: str) -> list[tuple[str, int]]:
    """The bar's segments as (glyph, length), colour sequences removed."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    return [(segment[0], len(segment)) for segment in plain.split(" ")]


# --- Result shape and width ---------------------------------------------------


def test_result_shape():
    for text in (draw(), draw(color=True), draw([], [])):
        assert text.endswith("\n") and not text.endswith("\n\n")
        lines = lines_of(text)
        for line in lines:
            if line:
                assert line.startswith(" ") and not line.startswith("  ")
                assert line == line.rstrip()
        # Panels are separated by exactly one blank line.
        assert all(not (a == "" and b == "") for a, b in zip(lines, lines[1:]))
    lines = lines_of(draw())
    assert lines[1] == "" and lines[2].startswith(" 4 sessions")


def test_effective_width():
    clock = time.strftime("%H:%M", time.localtime(NOW))
    right = RIGHT.format(clock)
    assert lines_of(draw(width=81))[0] == " work-status" + " " * (80 - 12 - len(right)) + right
    assert lines_of(draw(width=None))[0] == " work-status" + " " * (99 - 12 - len(right)) + right
    narrow = lines_of(draw(width=20))[0]
    assert status_cli._visible_len(narrow) == 30
    assert narrow.endswith(status_cli.ELLIPSIS)
    assert dashboard.DEFAULT_WIDTH == 100


def test_no_line_is_wider_than_the_width():
    many = [row(f"p{i}", state="running", sessions=(info(state="running"),) * 50) for i in range(3)]
    many.append(row("o", state="outside_cmux"))
    many.append(row("i", sessions=(info(),)))
    many.append(row("n", state="no_session"))
    for width in (20, 30, 45, 81, None):
        for color in (False, True):
            limit = 100 if width is None else max(30, width)
            for line in lines_of(draw(many, color=color, width=width)):
                assert status_cli._visible_len(line) <= limit


def test_lane_cells():
    assert dashboard.lane_cells(81) == 62
    assert dashboard.lane_cells(None) == 81
    assert dashboard.lane_cells(30) == 11
    assert dashboard.lane_cells(20) == 11
    assert dashboard.lane_cells(1000) == history.MAX_CELLS == 288


# --- Header ---------------------------------------------------------------------


def test_header_shows_local_time_and_interval():
    clock = time.strftime("%H:%M", time.localtime(NOW))
    header = lines_of(draw())[0]
    assert header.startswith(" work-status ")
    assert header.endswith(f"updated {clock} · refreshes every 10 s")
    assert len(header) == 80


# --- State bar ------------------------------------------------------------------


def test_session_counting():
    rows = [
        row("a", state="running", sessions=(info(state="running"), info("w1", "needs_input"))),
        row("b", state="outside_cmux"),
        row("c", state="no_session"),
        row("d", state="idle", sessions=(info(state="idle"),)),
    ]
    lines = lines_of(draw(rows, [], width=None))
    assert lines[2] == " 4 sessions in 4 projects"
    assert lines[4] == (" ● 1 running     ▲ 1 needs input     ○ 1 idle     ◇ 1 outside cmux"
                        "     – 1 no session")


def test_summary_singular_forms():
    lines = lines_of(draw([row("a", sessions=(info(),))], []))
    assert lines[2] == " 1 session in 1 project"
    lines = lines_of(draw([row("a", sessions=(info(), info("w1")))], []))
    assert lines[2] == " 2 sessions in 1 project"


def test_bar_shares_columns_in_proportion():
    # Fixture: 2 running, 1 needs input, 1 idle share 72 - 2 = 70 columns:
    # 35, 17.5, 17.5; the tie for the leftover column goes to the earlier segment.
    assert runs(bar_line(draw())) == [("█", 35), ("▓", 18), ("░", 17)]


def test_bar_gives_every_segment_at_least_one_column():
    rows = [row("a", state="running", sessions=(info(state="running"),) * 200),
            row("b", state="outside_cmux")]
    # width 30: 28 columns, 27 for the segments: 26.87 and 0.13.
    assert runs(bar_line(draw(rows, [], width=30))) == [("█", 26), ("▒", 1)]


def test_bar_leftover_goes_to_largest_remainder():
    rows = [row("a", sessions=(info(state="running"),) * 1 + (info(state="idle"),) * 2),
            row("b", state="outside_cmux")]
    # width 41: 39 columns, 37 for the segments: 37/4 = 9.25 and 18.5 and 9.25.
    assert runs(bar_line(draw(rows, [], width=41))) == [("█", 9), ("░", 19), ("▒", 9)]
    assert len(bar_line(draw(rows, [], width=41))) == 40


def test_bar_glyphs_with_colour():
    rows = [row("a", sessions=(info(state="running"), info(state="needs_input"),
                               info(state="idle"))),
            row("b", state="outside_cmux")]
    assert [glyph for glyph, _ in runs(bar_line(draw(rows, [])))] == ["█", "▓", "░", "▒"]
    assert [glyph for glyph, _ in runs(bar_line(draw(rows, [], color=True)))] == ["█"] * 4


def test_no_sessions_draws_no_bar():
    lines = lines_of(draw([row("a", state="no_session"), row("b", state="no_session")], []))
    assert lines[2:] == [" 0 sessions in 2 projects", " – 2 no session"]


def test_counts_line_leaves_out_zero_items():
    lines = lines_of(draw([], [parked_row("x"), parked_row("y")]))
    assert lines[2:] == [" 0 sessions in 0 projects", " ◌ 2 parked"]


def test_fixture_reference_lines():
    assert lines_of(draw())[2:5] == [
        " 4 sessions in 3 projects",
        " ███████████████████████████████████ ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓ ░░░░░░░░░░░░░░░░░",
        " ● 2 running     ▲ 1 needs input     ○ 1 idle     ◌ 1 parked",
    ]


def test_empty_board():
    lines = lines_of(draw([], []))
    assert len(lines) == 3
    assert lines[0].startswith(" work-status ")
    assert lines[1:] == ["", " No projects open."]
    assert dashboard.EMPTY == "No projects open."


# --- Colour ---------------------------------------------------------------------


def test_colour_on():
    clock = time.strftime("%H:%M", time.localtime(NOW))
    rows = fixture_rows() + [row("o", state="outside_cmux"), row("n", state="no_session")]
    lines = lines_of(draw(rows, color=True, width=None))
    assert lines[0].startswith(f" {BOLD}work-status{_RESET} ")
    assert lines[0].endswith(f"{DIM}updated {clock} · refreshes every 10 s{_RESET}")
    bar = lines[3]
    assert bar.startswith(f" {_BLUE}█")
    assert f" {_YELLOW}█" in bar
    assert bar.count(f"{DIM}█") == 2
    assert bar.count(_RESET) == 4
    assert lines[4] == (
        f" {_BLUE}●{_RESET} 2 running     {_YELLOW}▲{_RESET} 1 needs input"
        f"     {DIM}○{_RESET} 1 idle     {DIM}◇{_RESET} 1 outside cmux"
        f"     {DIM}–{_RESET} 1 no session     {DIM}◌{_RESET} 1 parked"
    )
    # Every colour sequence that opens is closed by a reset.
    for line in lines:
        opened = re.findall(r"\x1b\[(?!0m)[0-9;]*m", line)
        assert len(opened) == line.count(_RESET)


def test_colour_off_prints_no_escape():
    rows = fixture_rows() + [row("o", state="outside_cmux"), row("n", state="no_session")]
    assert "\x1b" not in draw(rows)
    assert "\x1b" not in draw([], [])


def test_hostile_project_name_changes_nothing():
    clean = draw([row("plain", sessions=(info(),))], [parked_row("quiet")])
    hostile = draw([row("evil\x1b[31m\nname", sessions=(info(),))],
                   [parked_row("bad\x1b[31m\nname")])
    assert len(lines_of(hostile)) == len(lines_of(clean))
    assert "\x1b" not in hostile
