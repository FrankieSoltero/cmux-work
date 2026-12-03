"""Tests for cmuxwork.dashboard: the `work-status --dash` screen.

`render` is pure, so these tests need no process seams. The board fixture
below is the plan's shared reference; later panels test against it too.
"""
import colorsys
import os
import re
import time

import pytest

from cmuxwork import dashboard, history, status_cli
from cmuxwork.board import ParkedRow, Row, SessionInfo
from cmuxwork.status_cli import _BLUE, _RESET, _YELLOW

NOW = 1_800_000_000.0
BOLD = dashboard._BOLD
DIM = dashboard._DIM
RED = dashboard._RED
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


def draw(rows=None, parked=None, *, color=False, width=81, height=None, activity=None) -> str:
    rows = fixture_rows() if rows is None else rows
    parked = fixture_parked() if parked is None else parked
    return dashboard.render(rows, parked, activity, NOW, color=color, width=width, height=height)


CELL = history.CELL_SECONDS
UNAVAILABLE = " activity unavailable: cannot read cmux's event log"
LEGEND = " ▂▄▆█ working, taller is more tool calls   ━ waiting on you   · idle"
# The plan's Repos reference block for the board fixture at width 81.
REPOS_BLOCK = [
    " REPOS           BRANCH                UNCOMMITTED      HANDOFF     SESSION",
    " toolshed        main                  ████████████ 54  1 day old   parked 1 d",
    " orbit           fix/api-memory-visi…  ███▍         15  today       open",
    " atlas-api       main                  ██▌          11  today       open",
    " quartz          main                                0  5 days old  open",
]


def repo(name: str, branch: str, bar: str, count: str, handoff: str, session: str,
         n: int = 2) -> str:
    """A Repos entry line with colour off and every column shown."""
    return f" {name:<16}{branch:<20}  {bar:<12} {count:>{n}}  {handoff:<12}{session}".rstrip()


def cell(state: str = "idle", calls: int = 0) -> history.Cell:
    return history.Cell(state, calls)


def totals(**overrides) -> history.Totals:
    values = dict(since=NOW - 3600, partial=False, tool_calls=0, prompts=0,
                  waited_seconds=0.0, longest_wait_seconds=0.0)
    values.update(overrides)
    return history.Totals(**values)


def activity_of(lanes: dict, start: float | None = None, **total_overrides) -> history.Activity:
    """An Activity whose newest cell holds NOW unless `start` is given."""
    n = max((len(cells) for cells in lanes.values()), default=0)
    if start is None:
        start = (NOW // CELL) * CELL - (max(n, 1) - 1) * CELL
    return history.Activity(start, lanes, totals(**total_overrides))


def fixture_activity() -> history.Activity:
    """62 cells (width 81) for the fixture's sessions; `s-atlas` has none."""
    return activity_of({
        "s-orbit": tuple(cell("running", 16 if i == 61 else 4) for i in range(62)),
        "s-orbit-w1": (cell(history.NO_SESSION_CELL),) * 40 + (cell("running", 2),) * 22,
        "s-quartz": (cell("idle"),) * 62,
        "s-ended": (cell("running", 99),) * 62,
    }, tool_calls=1284, prompts=31, waited_seconds=23 * 60 + 5, longest_wait_seconds=9 * 60)


def strip(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def expected_axis(start: float, n: int, drawn: int) -> str:
    """The axis worked out from each cell's UTC offset, independently of `tm_min`."""
    chars = []
    for i in range(drawn):
        at = start + (n - drawn + i) * CELL
        local = int(at) + time.localtime(at).tm_gmtoff
        # A label needs one free column after the previous one and must end by the last cell.
        free = len(chars) + 1 if chars else 0
        if local % 3600 == 0 and i >= free and i + 5 <= drawn:
            chars.extend(" " * (i - len(chars)))
            chars.extend(f"{local // 3600 % 24:02d}:00")
    return (" " * 18 + "".join(chars)) if chars else ""


def lines_of(text: str) -> list[str]:
    return text.rstrip("\n").split("\n")


def bar_line(text: str) -> str:
    """The state bar's bar line: the line after the summary."""
    return lines_of(text)[3]


def runs(line: str) -> list[tuple[str, int]]:
    """The bar's segments as (glyph, length), colour sequences removed."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    return [(segment[0], len(segment)) for segment in plain.split(" ")]


def panel(text: str, title: str) -> list[str]:
    """The lines of the panel whose first line starts with ` <title>`, up to the next blank line."""
    lines = lines_of(text)
    start = next(i for i, line in enumerate(lines) if line.startswith(" " + title))
    end = lines.index("", start) if "" in lines[start:] else len(lines)
    return lines[start:end]


def need(glyph: str, name: str, reason: str, detail: str) -> str:
    """A Needs-you line with colour off: glyph, name in 16 columns, reason in 20, detail."""
    return f" {glyph} {name:<16}{reason:<20}{detail}".rstrip()


def sess(glyph: str, name: str, label: str, doing: str, active: str, doing_width: int) -> str:
    """A Sessions project line with colour off."""
    return f" {glyph} {name:<16}{label:<13}{doing:<{doing_width}}{active}".rstrip()


def further(role: str, label: str, doing: str, active: str, doing_width: int) -> str:
    """A Sessions line for a project's further session, with colour off."""
    return f"   └ {role:<14}{label:<13}{doing:<{doing_width}}{active}".rstrip()


# --- Result shape and width ---------------------------------------------------


def test_result_shape():
    for text in (draw(), draw(color=True), draw([], [])):
        assert text.endswith("\n") and not text.endswith("\n\n")
        lines = lines_of(text)
        for line in lines:
            if line:
                # One space of indent; only a further session's `└` line is indented deeper.
                assert line.startswith(" ")
                assert not line.startswith("  ") or line.startswith("   └ ")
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
    # The state bar panel is these two lines; the next panel follows a blank line.
    assert lines[2:5] == [" 0 sessions in 2 projects", " – 2 no session", ""]


def test_counts_line_leaves_out_zero_items():
    lines = lines_of(draw([], [parked_row("x"), parked_row("y")]))
    assert lines[2:5] == [" 0 sessions in 0 projects", " ◌ 2 parked", ""]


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
    # The name is printed, cleaned, in the Sessions panel, with the columns in place.
    clean_line = panel(clean, "SESSIONS")[1]
    hostile_line = panel(hostile, "SESSIONS")[1]
    assert hostile_line.startswith(" ○ evil?[31m?name  idle ")
    assert len(hostile_line) == len(clean_line)
    coloured = draw([row("evil\x1b[31m\nname", sessions=(info(),))],
                    [parked_row("bad\x1b[31m\nname")], color=True)
    assert "\x1b[31m" not in coloured


# --- Colour: readable on a black and on a white background -----------------------

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
# xterm's 256-colour palette: 16-231 are a 6x6x6 cube with these levels, 232-255
# a grey ramp. Unlike codes 30-37 and 90-97, these do not depend on the theme.
_CUBE_LEVELS = (0, 95, 135, 175, 215, 255)
_PALETTE_SEQUENCE = re.compile(r"\x1b\[38;5;(\d+)m")
_ANY_SEQUENCE = re.compile(r"\x1b\[[0-9;]*m")


def palette_rgb(n: int) -> tuple[int, int, int]:
    """The RGB value of xterm 256-colour palette entry `n` (16 to 255)."""
    if n >= 232:
        grey = 8 + 10 * (n - 232)
        return grey, grey, grey
    n -= 16
    return _CUBE_LEVELS[n // 36], _CUBE_LEVELS[n // 6 % 6], _CUBE_LEVELS[n % 6]


def luminance(rgb: tuple[int, int, int]) -> float:
    """WCAG relative luminance of an sRGB colour."""
    def linear(channel: int) -> float:
        c = channel / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (linear(channel) for channel in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    """WCAG contrast ratio of two colours, from 1 to 21."""
    lighter, darker = sorted((luminance(a), luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def colour_constants() -> dict[str, str]:
    """Every colour sequence constant of dashboard and status_cli; bold and reset are not colours."""
    found = {}
    for module in (dashboard, status_cli):
        for name, value in vars(module).items():
            if (isinstance(value, str) and _ANY_SEQUENCE.fullmatch(value)
                    and value not in (dashboard._BOLD, status_cli._RESET)):
                found[f"{module.__name__}.{name}"] = value
    return found


def sequence_rgb(sequence: str) -> tuple[int, int, int]:
    match = _PALETTE_SEQUENCE.fullmatch(sequence)
    assert match and 16 <= int(match[1]) <= 255, repr(sequence)
    return palette_rgb(int(match[1]))


def assert_no_theme_colour(text: str) -> set[str]:
    """Every escape in `text` is reset, bold or a fixed palette foreground; returns them."""
    sequences = _ANY_SEQUENCE.findall(text)
    assert text.count("\x1b") == len(sequences)
    for sequence in set(sequences):
        if sequence not in (status_cli._RESET, dashboard._BOLD):
            sequence_rgb(sequence)
    return set(sequences)


def test_colour_constants_found():
    assert set(colour_constants()) == {
        "cmuxwork.dashboard._DIM", "cmuxwork.dashboard._RED",
        "cmuxwork.status_cli._YELLOW", "cmuxwork.status_cli._BLUE",
    }
    assert dashboard._BOLD == "\x1b[1m"
    assert status_cli._RESET == "\x1b[0m"


@pytest.mark.parametrize("name", sorted(colour_constants()))
def test_colour_readable_on_black_and_white(name):
    rgb = sequence_rgb(colour_constants()[name])
    assert contrast(rgb, BLACK) >= 4.5, (name, rgb)
    assert contrast(rgb, WHITE) >= 3.0, (name, rgb)


def test_contrast_check_can_fail():
    assert palette_rgb(16) == BLACK and palette_rgb(231) == WHITE
    assert palette_rgb(244) == (128, 128, 128)
    assert contrast(BLACK, WHITE) == pytest.approx(21.0)
    # The usual dark values of the theme colours this replaced fail on black:
    # xterm's blue (34) and Terminal.app's bright black (90).
    assert contrast((0, 0, 238), BLACK) < 4.5
    assert contrast((102, 102, 102), BLACK) < 4.5
    # A dark palette grey fails on black; a pale palette yellow fails on white.
    assert contrast(palette_rgb(238), BLACK) < 4.5
    assert contrast(palette_rgb(229), WHITE) < 3.0


def test_colours_keep_their_meaning():
    def hue_and_saturation(sequence: str) -> tuple[float, float]:
        h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in sequence_rgb(sequence)))
        return h * 360, s

    assert hue_and_saturation(DIM)[1] == 0  # a neutral grey
    hue, saturation = hue_and_saturation(_BLUE)
    assert 190 <= hue <= 250 and saturation > 0.5
    hue, saturation = hue_and_saturation(_YELLOW)
    assert 40 <= hue <= 70 and saturation > 0.5
    hue, saturation = hue_and_saturation(RED)
    assert (hue <= 10 or hue >= 350) and saturation > 0.5


def test_no_theme_colour_in_a_coloured_dashboard():
    rows = fixture_rows() + [row("o", state="outside_cmux"), row("n", state="no_session")]
    for width in (40, 81, None):
        text = draw(rows, color=True, width=width, activity=fixture_activity())
        used = assert_no_theme_colour(text)
        assert used == {BOLD, DIM, RED, _BLUE, _YELLOW, _RESET}
        assert "\x1b" not in draw(rows, width=width, activity=fixture_activity())


# --- Needs you ------------------------------------------------------------------


def test_needs_you_waiting_lines():
    rows = [
        row("a", state="needs_input",
            sessions=(info(state="needs_input", doing="Approve", last_active=NOW - 30),)),
        row("b", state="running",
            sessions=(info("main", "running"),
                      info("w1", "needs_input", None, NOW - 7200),
                      info("w2", "needs_input", "y", NOW - 59 * 60 - 59),
                      info(None, "needs_input", "x", None))),
        row("c", state="needs_input",
            sessions=(info(state="needs_input", last_active=NOW - 3 * 86400 - 5),)),
        row("d", state="idle", sessions=(info(state="idle", doing="quiet"),)),
    ]
    assert panel(draw(rows, [], width=None), "NEEDS YOU") == [
        " NEEDS YOU",
        need("▲", "a", "waiting <1 min", "Approve"),
        need("▲", "b w1", "waiting 2 h", "—"),
        need("▲", "b w2", "waiting 59 min", "y"),
        need("▲", "b", "waiting", "x"),
        need("▲", "c", "waiting 3 d", "—"),
    ]


def test_needs_you_flags_follow_waiting_lines():
    rows = [
        row("s", state="idle", last_active=NOW - 4 * 86400 - 7200 - 60,
            flags=("stale", "+1 worker", "stuck shell 1d 2h"), sessions=(info(),)),
        row("n", state="idle", last_active=None, flags=("stale",)),
        row("h", flags=("handoff incomplete", "+2 tabs")),
        row("u", state="outside_cmux", flags=("untracked",)),
        row("w", state="needs_input",
            sessions=(info(state="needs_input", doing="Go", last_active=NOW - 240),)),
    ]
    assert panel(draw(rows, [], width=None), "NEEDS YOU") == [
        " NEEDS YOU",
        need("▲", "w", "waiting 4 min", "Go"),
        need("!", "s", "stale", "idle 4d 2h"),
        need("!", "s", "stuck shell", "a command running for 1d 2h"),
        need("!", "n", "stale", "idle"),
        need("!", "h", "handoff incomplete", "the last stop did not finish its handoff"),
        need("!", "u", "untracked", "a Claude session running outside cmux"),
    ]


def test_needs_you_empty():
    text = draw([row("a", sessions=(info(),), flags=("+1 worker",))], [])
    assert panel(text, "NEEDS YOU") == [" NEEDS YOU", " Nothing needs you."]


def test_parked_only_board_has_no_sessions_panel():
    for color in (False, True):
        lines = lines_of(draw([], [parked_row("x")], color=color))
        plain = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in lines]
        # No log was read (`activity` None): the unavailable line, then Repos.
        assert plain[2:] == [" 0 sessions in 0 projects", " ◌ 1 parked", "",
                             " NEEDS YOU", " Nothing needs you.", "", UNAVAILABLE,
                             "", REPOS_BLOCK[0],
                             repo("x", "main", "", "0", "none", "parked 1 d")]
        assert not any("SESSIONS" in line for line in plain)


# --- Sessions -------------------------------------------------------------------


def test_sessions_heading_follows_the_width():
    rows = [row("a", sessions=(info(),))]
    for width, doing_width in ((81, 36), (None, 55), (57, 12), (58, 13)):
        heading = panel(draw(rows, [], width=width), "SESSIONS")[0]
        assert heading == f" {'SESSIONS':<18}{'STATE':<13}{'DOING':<{doing_width}}ACTIVE"


def test_sessions_project_lines():
    rows = [
        row("r", state="running", doing="row doing", last_active=NOW - 5,
            sessions=(info(state="running", doing="sess doing", last_active=NOW - 500),)),
        row("q", state="needs_input", last_active=NOW - 60,
            sessions=(info(state="needs_input", doing=None, last_active=NOW - 7200),)),
        row("i", state="idle", sessions=(info(state="idle", doing="x", last_active=None),)),
        row("n", state="no_session", doing=None, last_active=None),
        row("o", state="outside_cmux", doing="own", last_active=NOW - 90000),
    ]
    assert panel(draw(rows, [], width=None), "SESSIONS")[1:] == [
        sess("●", "r", "running", "sess doing", "now", 55),
        sess("▲", "q", "needs input", "—", "2 h ago", 55),
        sess("○", "i", "idle", "x", "—", 55),
        sess("–", "n", "no session", "—", "—", 55),
        sess("◇", "o", "outside cmux", "own", "1 d ago", 55),
    ]


def test_sessions_further_sessions():
    rows = [row("orbit", state="running",
                sessions=(info("main", "running", "lead", NOW - 5),
                          info("w1", "idle", "tests", NOW - 600),
                          info("tab2", "needs_input", None, NOW - 60),
                          info(None, "running", "z", None)))]
    assert panel(draw(rows, [], width=81), "SESSIONS")[1:] == [
        sess("●", "orbit", "running", "lead", "now", 36),
        further("w1", "idle", "tests", "10 min ago", 36),
        further("tab2", "needs input", "—", "1 min ago", 36),
        further("—", "running", "z", "now", 36),
    ]


def test_sessions_doing_is_shortened_to_its_column():
    # Doing takes 36 columns at width 81; its text is at most 35, one space before ACTIVE.
    rows = [row("a", sessions=(info(doing="x" * 40, last_active=None),)),
            row("b", sessions=(info(doing="y" * 36, last_active=None),)),
            row("c", sessions=(info(doing="z" * 35, last_active=None),))]
    lines = panel(draw(rows, [], width=81), "SESSIONS")
    assert lines[1] == sess("○", "a", "idle", "x" * 34 + "…", "—", 36)
    assert lines[2] == sess("○", "b", "idle", "y" * 34 + "…", "—", 36)
    assert lines[3] == sess("○", "c", "idle", "z" * 35, "—", 36)


def test_columns_never_touch():
    """A 16-character project, a 14-character role and a long doing each leave one space."""
    rows = [row("abcdefghijklmnop", state="needs_input",
                sessions=(info("main", "needs_input", "d" * 50, NOW - 240),
                          info("abcdefghijklmn", "needs_input", "e" * 50, NOW - 240)))]
    plain = draw(rows, [], width=81)
    needs = panel(plain, "NEEDS YOU")
    assert needs[1].startswith(" ▲ abcdefghijklmn… waiting 4 min       ddd")
    assert needs[2].startswith(" ▲ abcdefghijklmn… waiting 4 min       eee")
    sessions = panel(plain, "SESSIONS")
    assert sessions[1] == " ▲ abcdefghijklmn… needs input  " + "d" * 34 + "… 4 min ago"
    assert sessions[2] == "   └ abcdefghijkl… needs input  " + "e" * 34 + "… 4 min ago"
    coloured = draw(rows, [], color=True, width=81)
    stripped = re.sub(r"\x1b\[[0-9;]*m", "", coloured)
    assert stripped[stripped.index(" NEEDS YOU"):] == plain[plain.index(" NEEDS YOU"):]
    lines = lines_of(coloured)
    assert any(line.startswith(f" {_YELLOW}▲{_RESET} abcdefghijklmn… {_YELLOW}waiting 4 min")
               for line in lines)
    assert f"   └ abcdefghijkl… {_YELLOW}needs input{_RESET}  " + "e" * 34 + "… 4 min ago" \
        in lines


def test_long_project_name_is_shortened_in_both_panels():
    rows = [row("a-very-long-project-name", state="needs_input",
                sessions=(info(state="needs_input", doing="d", last_active=NOW - 240),
                          info("w1", "needs_input", "e", NOW - 240)))]
    text = draw(rows, [], width=None)
    assert panel(text, "NEEDS YOU")[1:] == [
        need("▲", "a-very-long-pr…", "waiting 4 min", "d"),
        need("▲", "a-very-long-pr…", "waiting 4 min", "e"),
    ]
    assert panel(text, "SESSIONS")[1] == sess("▲", "a-very-long-pr…", "needs input", "d",
                                              "4 min ago", 55)


def test_fixture_needs_you_and_sessions():
    lines = lines_of(draw())
    assert lines[5:] == [
        "",
        " NEEDS YOU",
        " ▲ atlas-api       waiting 4 min       Script run confirmation",
        " ! quartz          stale               idle 4d 0h",
        "",
        " SESSIONS          STATE        DOING                               ACTIVE",
        " ▲ atlas-api       needs input  Script run confirmation             4 min ago",
        " ● orbit           running      Fix memory visibility in API        now",
        "   └ w1            running      Write API regression tests          now",
        " ○ quartz          idle         Claude Code                         4 d ago",
        # No log was read (`activity` None): the unavailable line follows Sessions.
        "",
        UNAVAILABLE,
        "",
        *REPOS_BLOCK,
    ]


def test_colour_on_needs_you_and_sessions():
    red = RED
    text = draw(color=True, width=81)
    needs = panel(text, f"{BOLD}NEEDS YOU")
    assert needs == [
        f" {BOLD}NEEDS YOU{_RESET}",
        f" {_YELLOW}▲{_RESET} atlas-api       {_YELLOW}waiting 4 min{_RESET}       "
        "Script run confirmation",
        f" {red}!{_RESET} quartz          {red}stale{_RESET}               "
        f"{DIM}idle 4d 0h{_RESET}",
    ]
    sessions = panel(text, f"{BOLD}SESSIONS")
    assert sessions == [
        f" {BOLD}SESSIONS{_RESET}          {DIM}STATE{_RESET}        {DIM}DOING{_RESET}"
        + " " * 31 + f"{DIM}ACTIVE{_RESET}",
        f" {_YELLOW}▲{_RESET} atlas-api       {_YELLOW}needs input{_RESET}  "
        "Script run confirmation             4 min ago",
        f" {_BLUE}●{_RESET} orbit           {_BLUE}running{_RESET}      "
        "Fix memory visibility in API        now",
        f"   └ w1            {_BLUE}running{_RESET}      Write API regression tests          now",
        f" {DIM}○{_RESET} quartz          {DIM}idle{_RESET}         Claude Code"
        f"                         {DIM}4 d ago{_RESET}",
    ]
    nothing = draw([row("a", sessions=(info(),))], [], color=True)
    assert panel(nothing, f"{BOLD}NEEDS YOU")[1] == f" {DIM}Nothing needs you.{_RESET}"
    # Colour on or off, the columns of both panels line up the same (the state
    # bar's glyphs differ by design, so only the panels after it are compared).
    rows = fixture_rows() + [row("o", state="outside_cmux"), row("n", state="no_session")]
    for width in (81, None):
        coloured = re.sub(r"\x1b\[[0-9;]*m", "", draw(rows, color=True, width=width))
        plain = draw(rows, width=width)
        assert coloured[coloured.index(" NEEDS YOU"):] == plain[plain.index(" NEEDS YOU"):]


def test_hostile_text_is_cleaned():
    def board_with(doing: str, role: str, flag: str) -> list[Row]:
        return [row("p", state="needs_input", flags=(f"stuck shell {flag}",),
                    sessions=(info("main", "needs_input", doing, NOW - 240),
                              info(role, "needs_input", "ok", NOW - 240)))]

    clean = draw(board_with("do it now", "w1", "1d 2h"), [])
    hostile = draw(board_with("do\x1b[2J\nit\r\tnow", "w\x1b\n1", "1d\x1b[31m\n2h"), [])
    assert len(lines_of(hostile)) == len(lines_of(clean))
    assert "\x1b" not in hostile
    assert panel(hostile, "NEEDS YOU")[1:] == [
        need("▲", "p", "waiting 4 min", "do?[2J?it??now"),
        need("▲", "p w??1", "waiting 4 min", "ok"),
        need("!", "p", "stuck shell", "a command running for 1d?[31m?2h"),
    ]
    sessions = panel(hostile, "SESSIONS")
    assert sessions[1] == sess("▲", "p", "needs input", "do?[2J?it??now", "4 min ago", 36)
    assert sessions[2] == further("w??1", "needs input", "ok", "4 min ago", 36)
    # With colour on, every escape in the output is one of the dashboard's own colours.
    coloured = draw(board_with("do\x1b[2J\nit\r\tnow", "w\x1b\n1", "1d\x1b[31m\n2h"), [],
                    color=True)
    ours = {BOLD, DIM, _BLUE, _YELLOW, _RESET, RED}
    assert coloured.count("\x1b") == len(re.findall(r"\x1b\[[0-9;]*m", coloured))
    assert set(re.findall(r"\x1b\[[0-9;]*m", coloured)) <= ours


# --- Activity -------------------------------------------------------------------


@pytest.fixture
def zone():
    """Switches the process's local time zone for one test and restores it after."""
    saved = os.environ.get("TZ")

    def use(name: str) -> None:
        os.environ["TZ"] = name
        time.tzset()

    yield use
    if saved is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = saved
    time.tzset()


def lanes_in(chart: list[str], *labels: str) -> list[str]:
    """The chart's lane lines, picked by the start of their label."""
    return [line for line in chart if line.startswith(labels)]


def test_fixture_activity_and_today():
    activity = fixture_activity()
    lines = lines_of(draw(activity=activity))
    axis = expected_axis(activity.start, 62, 62)
    assert axis
    assert lines[15:] == [
        "",
        " ACTIVITY  last 5 h · one cell is 5 min",
        axis,
        " orbit            " + "▂" * 61 + "█",
        "   └ w1           " + " " * 40 + "▁" * 22,
        " quartz           " + "·" * 62,
        LEGEND,
        "",
        *REPOS_BLOCK,
        "",
        " TODAY  1,284 tool calls · 31 prompts · waited on you 23 min (longest 9 min)",
    ]
    # The panels before Activity are the plan's reference blocks, unchanged.
    assert lines[5:15] == lines_of(draw())[5:15]


def test_lanes_follow_rows_and_sessions():
    rows = [
        row("b", sessions=(info("main", session_id="s-b"), info("w1", session_id="s-b1"),
                           info("w2", session_id=None), info(None, session_id="s-b3"))),
        row("a", sessions=(info("main", session_id="s-a"),)),
        row("o", state="outside_cmux"),
        row("c", sessions=(info("main", session_id="s-c"),)),
    ]
    lanes = {key: (cell(),) for key in ("s-a", "s-b", "s-b1", "s-b3", "s-x", "s-c-other")}
    chart = panel(draw(rows, [], activity=activity_of(lanes)), "ACTIVITY")
    assert lanes_in(chart, " b ", " a ", " c ", " o ", "   └ ") == [
        " b                ·",
        "   └ w1           ·",
        "   └ —            ·",
        " a                ·",
    ]


def test_lane_labels_are_shortened_to_their_cell():
    rows = [row("abcdefghijklmnopq", sessions=(info("main", session_id="s1"),
                                               info("abcdefghijklm", session_id="s2"),
                                               info("abcdefghijkl", session_id="s3"))),
            row("abcdefghijklmnop", sessions=(info("main", session_id="s4"),))]
    lanes = {key: (cell(),) for key in ("s1", "s2", "s3", "s4")}
    chart = panel(draw(rows, [], activity=activity_of(lanes)), "ACTIVITY")
    assert lanes_in(chart, " abc", "   └ ") == [
        " abcdefghijklmno… ·",
        "   └ abcdefghijk… ·",
        "   └ abcdefghijkl ·",
        " abcdefghijklmnop ·",
    ]


def test_cells_drawn_are_the_newest_right_aligned():
    rows = [row("a", sessions=(info(session_id="long"), info("w1", session_id="short"),
                               info("w2", session_id="empty")))]
    # 70 cells at width 81 (62 fit): the 8 oldest, marked waiting, are not drawn.
    long = (cell("needs_input"),) * 8 + (cell("idle"),) * 61 + (cell("running"),)
    short = (cell("running"),) * 3
    chart = panel(draw(rows, [], activity=activity_of({"long": long, "short": short,
                                                       "empty": ()})), "ACTIVITY")
    assert chart[0] == " ACTIVITY  last 5 h · one cell is 5 min"
    assert lanes_in(chart, " a ", "   └ ") == [
        " a                " + "·" * 61 + "▁",
        "   └ w1           " + " " * 59 + "▁▁▁",
        "   └ w2",
    ]


def test_cell_glyphs():
    rows = [row("a", sessions=(info(session_id="s"),))]
    cells = (cell("running", 2), cell("needs_input", 50), cell("idle", 50),
             cell(history.NO_SESSION_CELL, 50), cell("bogus", 50), cell("running", 2))
    chart = panel(draw(rows, [], activity=activity_of({"s": cells})), "ACTIVITY")
    assert lanes_in(chart, " a ") == [" a                █━·  █"]
    assert chart[-1] == LEGEND


def test_block_height_scales_to_the_busiest_drawn_running_cell():
    rows = [row("a", sessions=(info(session_id="s"), info("w1", session_id="t")))]
    # At width 30, 11 cells are drawn: the 500-call cell is older and does not count,
    # nor do the idle cells' counts; the busiest drawn running cell has 8.
    s = (cell("running", 500), cell("idle", 900)) + tuple(
        cell("running", c) for c in (-3, 0, 1, 2, 3, 4, 5, 6, 7, 8))
    t = (cell("idle", 900),) * 11
    chart = panel(draw(rows, [], width=30, activity=activity_of({"s": s, "t": t})), "ACTIVITY")
    assert lanes_in(chart, " a ") == [" a                ·▁▁▁▂▃▄▅▆▇█"]
    # No tool calls in any drawn running cell: the lowest block.
    zero = activity_of({"s": (cell("running", 0), cell("running", -1))})
    assert lanes_in(panel(draw(rows, [], activity=zero), "ACTIVITY"), " a ") == \
        [" a                ▁▁"]


def test_activity_title_names_the_window():
    rows = [row("a", sessions=(info(session_id="s"),))]
    for count, width, span in ((62, 81, "last 5 h"), (288, 1000, "last 24 h"),
                               (12, 81, "last 1 h"), (11, 81, "last 55 min"),
                               (1, 81, "last 5 min"), (40, 30, "last 55 min")):
        text = draw(rows, [], width=width, activity=activity_of({"s": (cell(),) * count}))
        title = f" ACTIVITY  {span} · one cell is 5 min"
        assert panel(text, "ACTIVITY")[0] == status_cli._cut(title, width)


@pytest.mark.parametrize("name", ["UTC", "America/New_York", "Asia/Kolkata", "Asia/Kathmandu",
                                  "Australia/Eucla", "America/St_Johns"])
def test_axis_labels_full_local_hours(zone, name):
    zone(name)
    rows = [row("a", sessions=(info(session_id="s"),))]
    for width, n in ((81, 62), (81, 70), (1000, 288), (40, 30)):
        activity = activity_of({"s": (cell(),) * n})
        drawn = min(n, dashboard.lane_cells(width))
        axis = expected_axis(activity.start, n, drawn)
        assert axis, (name, width, n)
        chart = panel(draw(rows, [], width=width, activity=activity), "ACTIVITY")
        assert chart[1] == axis
        # Each label sits over a cell that starts on a full local hour.
        for match in re.finditer(r"\d\d:00", axis):
            at = activity.start + (n - drawn + match.start() - 18) * CELL
            moment = time.localtime(at)
            assert (moment.tm_min, moment.tm_sec) == (0, 0)
            assert match.group() == f"{moment.tm_hour:02d}:00"


def test_axis_leaves_out_labels_that_touch_or_run_past_the_end(monkeypatch):
    activity = activity_of({"s": (cell(),) * 20})

    def fake(full: dict):
        """A local clock on which cell `index` starts at `full[index]`:00 and no other does."""
        def localtime(at=None):
            index = None if at is None else round((at - activity.start) / CELL)
            hour, minute = (full[index], 0) if index in full else (1, 5)
            return time.struct_time((2026, 12, 2, hour, minute, 0, 2, 336, 0))
        return localtime

    rows = [row("a", sessions=(info(session_id="s"),))]
    # 0 is drawn; 3 overlaps it, 5 touches it; 6 is drawn; 11 touches 6; 16 runs past cell 19.
    monkeypatch.setattr(time, "localtime", fake({0: 0, 3: 3, 5: 5, 6: 6, 11: 11, 16: 16}))
    assert panel(draw(rows, [], activity=activity), "ACTIVITY")[1] == " " * 18 + "00:00 06:00"
    # A label may end on the last cell.
    monkeypatch.setattr(time, "localtime", fake({15: 15}))
    assert panel(draw(rows, [], activity=activity), "ACTIVITY")[1] == " " * 33 + "15:00"
    # No cell on a full hour: no axis line, and no blank line inside the panel.
    monkeypatch.setattr(time, "localtime", fake({}))
    assert panel(draw(rows, [], activity=activity), "ACTIVITY") == [
        " ACTIVITY  last 1 h · one cell is 5 min", " a                " + "·" * 20, LEGEND]


def test_no_matching_lane_draws_no_activity_but_today():
    rows = [row("a", sessions=(info(session_id="s"), info("w1", session_id=None)))]
    for activity in (activity_of({"other": (cell(),) * 5}), activity_of({}),
                     activity_of({"s": ()})):
        lines = lines_of(draw(rows, [], activity=activity))
        assert not any("ACTIVITY" in line for line in lines)
        assert lines[-2:] == ["", " TODAY  0 tool calls · 0 prompts · waited on you 0 min"]


# --- Today ----------------------------------------------------------------------


def today_line(*, width: int = 200, color: bool = False, **overrides) -> str:
    text = draw([row("a", sessions=(info(session_id="s"),))], [],
                activity=activity_of({}, **overrides), width=width, color=color)
    return lines_of(text)[-1]


# An ordinary day whose Today line, longest wait included, is 82 columns wide.
BUSY_DAY = dict(tool_calls=1284, prompts=213, waited_seconds=2 * 3600 + 13 * 60,
                longest_wait_seconds=45 * 60)
BUSY_TEXT = "1,284 tool calls · 213 prompts · waited on you 2 h 13 min"
BUSY_LONGEST = " (longest 45 min)"


def test_today_counts_and_waits():
    assert today_line(tool_calls=1, prompts=1, waited_seconds=59.9) == \
        " TODAY  1 tool call · 1 prompt · waited on you 0 min"
    assert today_line(tool_calls=1284, prompts=2, waited_seconds=3599,
                      longest_wait_seconds=60) == \
        " TODAY  1,284 tool calls · 2 prompts · waited on you 59 min (longest 1 min)"
    assert today_line(tool_calls=1_000_000, prompts=0, waited_seconds=3600,
                      longest_wait_seconds=59.9) == \
        " TODAY  1,000,000 tool calls · 0 prompts · waited on you 1 h 0 min"
    assert today_line(tool_calls=5, prompts=1234, waited_seconds=2 * 3600 + 7 * 60 + 59,
                      longest_wait_seconds=3600 + 120) == \
        " TODAY  5 tool calls · 1,234 prompts · waited on you 2 h 7 min (longest 1 h 2 min)"
    # Negative counts and durations are shown as 0; huge ones are shown whole.
    assert today_line(tool_calls=-4, prompts=-1, waited_seconds=-30,
                      longest_wait_seconds=-600) == \
        " TODAY  0 tool calls · 0 prompts · waited on you 0 min"
    assert today_line(tool_calls=10**12, waited_seconds=1e9, longest_wait_seconds=1e9) == \
        (" TODAY  1,000,000,000,000 tool calls · 0 prompts · waited on you 277777 h 46 min"
         " (longest 277777 h 46 min)")


def test_today_partial_is_titled_since():
    since = NOW - 5 * 3600 - 17 * 60
    clock = time.strftime("%H:%M", time.localtime(since))
    assert today_line(since=since, partial=True, prompts=3) == \
        f" SINCE {clock}  0 tool calls · 3 prompts · waited on you 0 min"
    assert today_line(since=since, partial=False).startswith(" TODAY  ")


def test_today_leaves_out_the_longest_wait_when_too_narrow():
    full = " TODAY  " + BUSY_TEXT + BUSY_LONGEST
    assert len(full) == 82
    for color in (False, True):
        # The default Home pane: the longest wait goes rather than the line being cut.
        assert strip(today_line(width=81, color=color, **BUSY_DAY)) == " TODAY  " + BUSY_TEXT
        assert strip(today_line(width=120, color=color, **BUSY_DAY)) == full
        # The clause stays while the whole line fits, and goes one column below that.
        assert strip(today_line(width=82, color=color, **BUSY_DAY)) == full
        assert strip(today_line(width=81, color=color, **BUSY_DAY)) == " TODAY  " + BUSY_TEXT


def test_today_partial_leaves_out_the_longest_wait_when_too_narrow():
    since = NOW - 5 * 3600 - 17 * 60
    clock = time.strftime("%H:%M", time.localtime(since))
    for color in (False, True):
        line = strip(today_line(width=81, color=color, since=since, partial=True, **BUSY_DAY))
        assert line == f" SINCE {clock}  " + BUSY_TEXT
        assert "(longest" not in line and status_cli.ELLIPSIS not in line
        line = strip(today_line(width=120, color=color, since=since, partial=True, **BUSY_DAY))
        assert line == f" SINCE {clock}  " + BUSY_TEXT + BUSY_LONGEST


def test_today_still_too_wide_without_the_longest_wait_is_cut():
    for color in (False, True):
        line = today_line(width=40, color=color, **BUSY_DAY)
        assert status_cli._visible_len(line) == 40
        assert strip(line) == status_cli._cut(" TODAY  " + BUSY_TEXT, 40)


def test_activity_unavailable():
    x_repos = [REPOS_BLOCK[0], repo("x", "main", "", "0", "none", "parked 1 d")]
    for rows, parked, repos in ((fixture_rows(), fixture_parked(), REPOS_BLOCK),
                                ([], [parked_row("x")], x_repos)):
        lines = lines_of(draw(rows, parked))
        # The unavailable line is followed only by the Repos panel.
        at = lines.index(UNAVAILABLE)
        assert lines[at - 1:] == ["", UNAVAILABLE, "", *repos]
        assert not any(line.startswith((" ACTIVITY", " TODAY", " SINCE")) for line in lines)
    # With colour on, the dim unavailable line sits directly before the blank line and Repos.
    lines = lines_of(draw(color=True))
    at = -(len(REPOS_BLOCK) + 2)
    assert lines[at] == f" {DIM}{UNAVAILABLE[1:]}{_RESET}"
    assert lines[at + 1] == ""
    assert lines[at + 2].startswith(f" {BOLD}REPOS{_RESET}")
    assert [strip(line) for line in lines[at:]] == [UNAVAILABLE, "", *REPOS_BLOCK]


def test_empty_board_ignores_activity():
    for activity in (None, fixture_activity(), activity_of({})):
        lines = lines_of(draw([], [], activity=activity))
        assert lines[1:] == ["", " No projects open."]


# --- Activity and Today: colour, width, hostile input ----------------------------


def test_activity_and_today_colour_on():
    rows = [row("a", sessions=(info(session_id="s"), info("w1", session_id="t")))]
    activity = activity_of({"s": (cell("running", 1), cell("running", 2), cell("needs_input"),
                                  cell("needs_input"), cell("idle"),
                                  cell(history.NO_SESSION_CELL), cell("running", 2)),
                            "t": (cell("idle"),) * 7},
                           tool_calls=3, prompts=1, partial=True)
    text = draw(rows, [], color=True, activity=activity)
    chart = panel(text, f"{BOLD}ACTIVITY")
    assert chart[0] == f" {BOLD}ACTIVITY{_RESET}  {DIM}last 35 min · one cell is 5 min{_RESET}"
    # Calls 1 and 2 with at most 2: levels (8 - 1) // 2 = 3 and 7.
    assert lanes_in(chart, " a ", "   └ ") == [
        f" a                {_BLUE}▄█{_RESET}{_YELLOW}━━{_RESET}{DIM}·{_RESET} {_BLUE}█{_RESET}",
        f"   └ w1           {DIM}·······{_RESET}",
    ]
    assert chart[-1] == (f" {_BLUE}▂▄▆█{_RESET} {DIM}working, taller is more tool calls{_RESET}"
                         f"   {_YELLOW}━{_RESET} {DIM}waiting on you{_RESET}   {DIM}· idle{_RESET}")
    clock = time.strftime("%H:%M", time.localtime(activity.totals.since))
    assert lines_of(text)[-1] == \
        f" {BOLD}SINCE {clock}{_RESET}  3 tool calls · 1 prompt · waited on you 0 min"
    # The axis is dim from its first label to its last.
    big = activity_of({"s": (cell(),) * 62})
    axis = panel(draw(rows, [], color=True, activity=big), f"{BOLD}ACTIVITY")[1]
    assert strip(axis) == expected_axis(big.start, 62, 62)
    assert axis.lstrip(" ").startswith(DIM) and axis.endswith(_RESET) and axis.count(DIM) == 1
    # Colour on or off, the text is the same once colour is removed.
    for width in (30, 40, 81, 120, None):
        plain = draw(width=width, activity=fixture_activity())
        coloured = strip(draw(width=width, color=True, activity=fixture_activity()))
        assert coloured[coloured.index(" NEEDS YOU"):] == plain[plain.index(" NEEDS YOU"):]
        for line in lines_of(draw(width=width, color=True, activity=fixture_activity())):
            opened = re.findall(r"\x1b\[(?!0m)[0-9;]*m", line)
            assert len(opened) == line.count(_RESET)


def test_activity_at_width_30():
    rows = [row("a", sessions=(info(session_id="s"),))]
    activity = activity_of({"s": (cell("running", 3),) * 62})
    for color in (False, True):
        text = draw(rows, [], width=30, color=color, activity=activity)
        assert lanes_in(panel(strip(text), "ACTIVITY"), " a ") == [" a                " + "█" * 11]
        assert all(status_cli._visible_len(line) <= 30 for line in lines_of(text))


def test_renders_at_widths_81_120_and_40():
    for width, drawn in ((81, 62), (120, 62), (40, 21)):
        for color in (False, True):
            text = draw(width=width, color=color, activity=fixture_activity())
            lines = lines_of(text)
            assert all(status_cli._visible_len(line) <= width for line in lines)
            chart = panel(strip(text), "ACTIVITY")
            assert chart[-1] == status_cli._cut(LEGEND, width)
            assert lanes_in(chart, " orbit", " quartz") == [
                " orbit            " + "▂" * (drawn - 1) + "█",
                " quartz           " + "·" * drawn,
            ]
            assert strip(lines[-1]).startswith(" TODAY  1,284 tool calls")
            # Panels stay one blank line apart, with no trailing spaces.
            assert all(line == line.rstrip() for line in lines)
            assert all(not (a == "" and b == "") for a, b in zip(lines, lines[1:]))


def test_hostile_lane_labels_are_cleaned():
    def board_with(project: str, role: str) -> list[Row]:
        return [row(project, sessions=(info("main", session_id="s"),
                                       info(role, session_id="t")))]

    lanes = {"s": (cell("running", 1),) * 5, "t": (cell("idle"),) * 5}
    clean = draw(board_with("plain", "w1"), [], activity=activity_of(lanes))
    hostile = draw(board_with("ev\x1bil\nx", "w\x1b\n1"), [], activity=activity_of(lanes))
    assert len(lines_of(hostile)) == len(lines_of(clean))
    assert "\x1b" not in hostile
    assert lanes_in(panel(hostile, "ACTIVITY"), " ev", "   └ ") == [
        " " + f"{'ev?il?x':<17}" + "█████",
        "   └ " + f"{'w??1':<13}" + "·····",
    ]
    coloured = draw(board_with("ev\x1b[31mil\nx", "w\x1b[2J\n1"), [], color=True,
                    activity=activity_of(lanes))
    assert set(re.findall(r"\x1b\[[0-9;]*m", coloured)) <= {BOLD, DIM, _BLUE, _YELLOW, _RESET}


def test_odd_activity_content_never_raises():
    rows = [row("a", sessions=(info(session_id="s"), info("w1", session_id="t"),
                               info("w2", session_id="u")))]
    odd = [
        activity_of({"s": (), "t": (), "u": ()}),
        activity_of({"s": (cell("running", 10**30),), "t": (cell("weird", -5),) * 400,
                     "u": (cell("needs_input", -1), cell("running", -7))}),
        activity_of({"s": (cell("running", -1),) * 3}, tool_calls=-1, prompts=10**20,
                    waited_seconds=-1e300, longest_wait_seconds=1e300),
        activity_of({"s": (cell(),) * 3}, start=1e300, since=1e300, partial=True),
        activity_of({"s": (cell(),) * 3}, start=-1e300, since=float("nan"), partial=True,
                    waited_seconds=float("inf"), longest_wait_seconds=float("nan")),
    ]
    for activity in odd:
        for width in (30, 81, 1000, None):
            for color in (False, True):
                text = draw(rows, [], width=width, color=color, activity=activity)
                limit = 100 if width is None else width
                assert all(status_cli._visible_len(line) <= limit for line in lines_of(text))
    # A lane of 400 cells draws at most `lane_cells(width)` of them.
    chart = panel(draw(rows, [], width=1000, activity=odd[1]), "ACTIVITY")
    assert chart[0].startswith(" ACTIVITY  last 24 h ")
    assert max(len(line) for line in chart[1:-1]) <= 18 + 288


# --- Repos ----------------------------------------------------------------------


def names_in(lines: list[str]) -> list[str]:
    """The names of a Repos panel's entries, in order."""
    return [line[1:17].rstrip() for line in lines[1:]]


def test_fixture_repos_reference_block():
    assert panel(draw(), "REPOS") == REPOS_BLOCK
    assert panel(draw(activity=fixture_activity()), "REPOS") == REPOS_BLOCK


def test_repos_entries_are_listed_once_and_sorted():
    rows = [row("beta", dirty=3), row("Alpha", dirty=3), row("beta", dirty=99, branch="dup"),
            row("gamma", dirty=0), row("delta", dirty=7)]
    parked = [parked_row("ALPS", dirty=3), parked_row("Zed", dirty=7)]
    lines = panel(draw(rows, parked, width=None), "REPOS")
    # Largest count first, then by name ignoring case; the second `beta` row is skipped.
    assert names_in(lines) == ["delta", "Zed", "Alpha", "ALPS", "beta", "gamma"]
    assert not any("dup" in line or "99" in line for line in lines)


def test_repos_heading_and_count_width():
    lines = panel(draw([row("a", dirty=12345), row("b", dirty=7)], [], width=None), "REPOS")
    assert lines == [
        f" {'REPOS':<16}{'BRANCH':<22}{'UNCOMMITTED':<20}{'HANDOFF':<12}SESSION",
        repo("a", "main", "█" * 12, "12345", "none", "open", n=5),
        # 7 / 12345 of the bar rounds to nothing, but a count above 0 shows at least an eighth.
        repo("b", "main", "▏", "7", "none", "open", n=5),
    ]
    lines = panel(draw([row("a", dirty=5)], [], width=None), "REPOS")
    assert lines == [f" {'REPOS':<16}{'BRANCH':<22}{'UNCOMMITTED':<17}{'HANDOFF':<12}SESSION",
                     repo("a", "main", "█" * 12, "5", "none", "open")]
    lines = panel(draw([row("a", dirty=100)], [], width=None), "REPOS")
    assert lines[0] == f" {'REPOS':<16}{'BRANCH':<22}{'UNCOMMITTED':<18}{'HANDOFF':<12}SESSION"
    assert lines[1] == repo("a", "main", "█" * 12, "100", "none", "open", n=3)


def test_repos_bar_eighths_and_rounding():
    # The largest count is 96, so a count of k fills k eighths of the 12 columns.
    rows = [row(f"p{k:02d}", dirty=k) for k in (96, 95, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0)]
    lines = panel(draw(rows, [], width=None), "REPOS")
    assert [line[39:51].rstrip() for line in lines[1:]] == [
        "█" * 12, "█" * 11 + "▉", "█▏", "█", "▉", "▊", "▋", "▌", "▍", "▎", "▏", ""]
    # Rounded to the nearest eighth: 1 of 3 is 32 eighths; 1 of 16 is 6; 15 of 54 is 26.67.
    for counts, bar in (((3, 1), "████"), ((16, 1), "▊"), ((54, 15), "███▍")):
        lines = panel(draw([row("a", dirty=counts[0]), row("b", dirty=counts[1])], [],
                           width=None), "REPOS")
        assert lines[2][39:51] == f"{bar:<12}"
    # Every count 0: no bar at all.
    lines = panel(draw([row("a", dirty=0)], [], width=None), "REPOS")
    assert lines[1] == repo("a", "main", "", "0", "none", "open")


def test_repos_session_cell():
    rows = [row("open", state="running"), row("outside", state="outside_cmux"),
            row("nosession", state="no_session")]
    parked = [parked_row("days", parked_at=NOW - 3 * 86400 - 5),
              parked_row("hours", parked_at=NOW - 2 * 3600 - 59),
              parked_row("minutes", parked_at=NOW - 59 * 60 - 59),
              parked_row("seconds", parked_at=NOW - 59),
              parked_row("future", parked_at=NOW + 500)]
    lines = panel(draw(rows, parked, width=None), "REPOS")
    sessions = {line[1:17].rstrip(): line[68:] for line in lines[1:]}
    assert sessions == {
        "open": "open", "outside": "outside cmux", "nosession": "open",
        "days": "parked 3 d", "hours": "parked 2 h", "minutes": "parked 59 min",
        "seconds": "parked 0 min", "future": "parked 0 min",
    }


def test_repos_columns_never_touch():
    rows = [row("abcdefghijklmnop", branch="b" * 21, dirty=1, handoff_at=NOW - 1000 * 86400),
            row("q", branch="c" * 20, dirty=1, handoff_at=NOW - 99 * 86400)]
    lines = panel(draw(rows, [], width=None), "REPOS")
    assert lines[1:] == [
        # The name shows at most 15 characters and the handoff 11: a space always follows.
        " abcdefghijklmn… " + "b" * 19 + "…  " + "█" * 12 + "  1  1000 days … open",
        repo("q", "c" * 20, "█" * 12, "1", "99 days old", "open"),
    ]


def test_repos_narrow_widths():
    rows = [row("a", dirty=5, handoff_at=NOW - 3600)]
    full = [f" {'REPOS':<16}{'BRANCH':<22}{'UNCOMMITTED':<17}{'HANDOFF':<12}SESSION",
            repo("a", "main", "█" * 12, "5", "today", "open")]
    no_branch = [f" {'REPOS':<16}{'UNCOMMITTED':<17}{'HANDOFF':<12}SESSION",
                 f" {'a':<16}{'█' * 12}  5  {'today':<12}open"]
    neither = [f" {'REPOS':<16}{'UNCOMMITTED':<17}SESSION",
               f" {'a':<16}{'█' * 12}  5  open"]
    for width, expected in ((60, full), (59, no_branch), (45, no_branch), (44, neither)):
        # Lines longer than the width are cut, as every line is.
        assert panel(draw(rows, [], width=width), "REPOS") == [status_cli._cut(line, width)
                                                               for line in expected]
    assert len(no_branch[1]) <= 59 and len(neither[1]) <= 44
    # Under 30 the width is 30: no Branch and no Handoff, and the line is cut.
    assert panel(draw(rows, [], width=20), "REPOS") == [status_cli._cut(line, 30)
                                                        for line in neither]


def test_repos_colour_on():
    red = RED
    lines = panel(draw(color=True), f"{BOLD}REPOS")
    assert lines == [
        f" {BOLD}REPOS{_RESET}" + " " * 11 + f"{DIM}BRANCH{_RESET}" + " " * 16
        + f"{DIM}UNCOMMITTED{_RESET}" + " " * 6 + f"{DIM}HANDOFF{_RESET}" + " " * 5
        + f"{DIM}SESSION{_RESET}",
        f" {DIM}toolshed{_RESET}" + " " * 8 + f"{DIM}main{_RESET}" + " " * 18
        + "████████████ 54  " + f"{DIM}1 day old{_RESET}" + " " * 3 + f"{DIM}parked 1 d{_RESET}",
        REPOS_BLOCK[2],
        REPOS_BLOCK[3],
        " quartz          main" + " " * 32 + f"{DIM}0{_RESET}  {red}5 days old{_RESET}  open",
    ]
    assert [strip(line) for line in lines] == REPOS_BLOCK


def test_repos_colour_of_handoff_and_count():
    red = RED
    rows = [row("edge", handoff_at=NOW - 259200), row("old", handoff_at=NOW - 259201),
            row("nil", handoff_at=None)]
    parked = [parked_row("park", handoff_at=NOW - 10**6, dirty=4)]
    lines = panel(draw(rows, parked, color=True, width=None), f"{BOLD}REPOS")
    zero = " " * 14 + f"{DIM}0{_RESET}  "
    assert lines[1:] == [
        # A parked entry is dim except its bar and its count; its old handoff is not red.
        f" {DIM}park{_RESET}" + " " * 12 + f"{DIM}main{_RESET}" + " " * 18 + "█" * 12
        + "  4  " + f"{DIM}11 days old{_RESET} {DIM}parked 1 d{_RESET}",
        # Exactly STALE_SECONDS old is not older than it.
        f" {'edge':<16}main" + " " * 18 + zero + "3 days old  open",
        f" {'nil':<16}main" + " " * 18 + zero + "none        open",
        f" {'old':<16}main" + " " * 18 + zero + f"{red}3 days old{_RESET}  open",
    ]
    plain = panel(draw(rows, parked, width=None), "REPOS")
    assert [strip(line) for line in lines] == plain


def test_repos_odd_values_never_raise():
    rows = [row("neg", dirty=-5), row("huge", dirty=10**5000),
            row("none", dirty=None, branch=None, handoff_at=None), row("empty", branch="", dirty=1),
            row("neg", dirty=3), row("inf", handoff_at=float("inf")),
            row("nan", handoff_at=float("nan"))]
    parked = [parked_row("future", parked_at=NOW + 9999), parked_row("dup"), parked_row("dup"),
              parked_row("odd", parked_at=float("nan"), handoff_at=float("-inf"))]
    for width in (30, 44, 59, 81, None):
        for color in (False, True):
            text = draw(rows, parked, width=width, color=color)
            limit = 100 if width is None else max(30, width)
            assert all(status_cli._visible_len(line) <= limit for line in lines_of(text))
    lines = panel(draw(rows, parked, width=None), "REPOS")
    # None counts as 0 for the order; the second `neg` row is skipped; parked rows all stay.
    assert names_in(lines) == ["huge", "empty", "dup", "dup", "future", "inf", "nan", "neg",
                               "none", "odd"]
    by_name = {line[1:17].rstrip(): line for line in lines[1:]}
    big = "999999999999"
    assert by_name["huge"] == repo("huge", "main", "█" * 12, big, "none", "open", n=12)
    assert by_name["empty"] == repo("empty", "", "▏", "1", "none", "open", n=12)
    assert by_name["neg"] == repo("neg", "main", "", "0", "none", "open", n=12)
    # Not a git repository: no count, shown as `—` in the count's place.
    assert by_name["none"] == repo("none", "—", "", "—", "none", "open", n=12)
    assert by_name["future"] == repo("future", "main", "", "0", "none", "parked 0 min", n=12)
    assert by_name["inf"] == repo("inf", "main", "", "0", "none", "open", n=12)
    assert by_name["odd"] == repo("odd", "main", "", "0", "none", "parked 0 min", n=12)


def test_repos_hostile_text_is_cleaned():
    clean = draw([row("p", branch="fix-a-b", dirty=2)], [parked_row("q", branch="main")])
    hostile = draw([row("p", branch="fix\x1b[31m\nb", dirty=2)],
                   [parked_row("q\x1b\nr", branch="ma\x1b[2Jin")])
    assert len(lines_of(hostile)) == len(lines_of(clean))
    assert "\x1b" not in hostile
    assert panel(hostile, "REPOS")[1:] == [
        repo("p", "fix?[31m?b", "█" * 12, "2", "none", "open"),
        repo("q??r", "ma?[2Jin", "", "0", "none", "parked 1 d"),
    ]
    coloured = draw([row("p", branch="fix\x1b[31m\nb", dirty=2)],
                    [parked_row("q\x1b\nr", branch="ma\x1b[2Jin")], color=True)
    assert set(re.findall(r"\x1b\[[0-9;]*m", coloured)) <= {BOLD, DIM, _BLUE, _YELLOW, _RESET,
                                                            RED}
    assert coloured.count("\x1b") == len(re.findall(r"\x1b\[[0-9;]*m", coloured))


def test_empty_board_has_no_repos():
    for height in (None, 1, 2):
        assert lines_of(draw([], [], height=height))[1:] == ["", " No projects open."]


# --- Height ---------------------------------------------------------------------


NOTE = " not shown, pane too short: "


def test_height_that_fits_removes_nothing():
    text = draw(activity=fixture_activity())
    assert len(lines_of(text)) == 30
    # The pane's last row stays free: 30 lines fit 31 rows. 0 or a negative
    # height means the size is unknown, not that nothing fits.
    for height in (None, 31, 32, 500, 0, -3):
        assert draw(activity=fixture_activity(), height=height) == text


def test_board_exactly_as_tall_as_the_pane_loses_panels():
    # A line feed on the bottom row would scroll the header off the screen.
    for activity in (fixture_activity(), None, activity_of({})):
        text = draw(activity=activity)
        n = len(lines_of(text))
        assert draw(activity=activity, height=n + 1) == text
        fitted = lines_of(draw(activity=activity, height=n))
        assert fitted[-1].startswith(NOTE) and len(fitted) <= n - 1


def test_fitted_board_leaves_the_last_row_free():
    boards = [dict(activity=fixture_activity()), dict(), dict(activity=activity_of({})),
              dict(rows=[], parked=[parked_row("x")])]
    for board_args in boards:
        # The fewest lines it can print: every panel that may go, gone.
        least = len(lines_of(draw(**board_args, height=1)))
        for height in range(1, 40):
            lines = lines_of(draw(**board_args, height=height))
            if least <= height - 1:
                assert len(lines) <= height - 1
            else:
                assert len(lines) == least


def test_short_height_removes_whole_panels_in_order():
    full = lines_of(draw(activity=fixture_activity()))
    # full: Sessions ends at 14, Activity is 16 to 21, Repos 23 to 27, Today 29.
    assert full[16].startswith(" ACTIVITY") and full[23] == REPOS_BLOCK[0]
    for height in range(25, 31):
        # Without Today alone, 28 lines and the note's 2 do not fit: Repos goes too.
        assert lines_of(draw(activity=fixture_activity(), height=height)) == \
            full[:22] + ["", NOTE + "Today, Repos"]
    for height in (24, 18, 17, 5, 1):
        # Below 18 nothing more can go: header, state bar, Needs you and Sessions stay.
        assert lines_of(draw(activity=fixture_activity(), height=height)) == \
            full[:15] + ["", NOTE + "Today, Repos, Activity"]
    # Colour on removes the same panels (the state bar's glyphs differ by design).
    coloured = strip(draw(activity=fixture_activity(), height=20, color=True))
    plain = draw(activity=fixture_activity(), height=20)
    assert coloured[coloured.index(" NEEDS YOU"):] == plain[plain.index(" NEEDS YOU"):]
    assert len(lines_of(coloured)) == len(lines_of(plain))


def test_short_height_passes_over_absent_panels():
    # No log read: no Activity, no Today; the unavailable line always stays.
    full = lines_of(draw())
    assert len(full) == 23 and full[16] == UNAVAILABLE
    for height in (22, 19, 1):
        assert lines_of(draw(height=height)) == full[:17] + ["", NOTE + "Repos"]
    # A log with no lane for any session: no Activity panel, so Today then Repos go.
    empty = activity_of({})
    full = lines_of(draw(activity=empty))
    assert len(full) == 23 and full[16] == REPOS_BLOCK[0]
    assert lines_of(draw(activity=empty, height=22)) == full[:15] + ["", NOTE + "Today, Repos"]
    # Only parked projects: Repos goes; the counts, Needs you and the unavailable line stay.
    full = lines_of(draw([], [parked_row("x")]))
    assert lines_of(draw([], [parked_row("x")], height=5)) == full[:9] + ["", NOTE + "Repos"]


def test_short_height_fixture():
    lines = lines_of(draw(activity=fixture_activity(), height=20))
    assert lines[-1].startswith(NOTE) and "Today" in lines[-1]
    assert lines[-2] == ""
