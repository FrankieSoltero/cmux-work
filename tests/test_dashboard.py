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
        assert plain[2:] == [" 0 sessions in 0 projects", " ◌ 1 parked", "",
                             " NEEDS YOU", " Nothing needs you."]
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
    ]


def test_colour_on_needs_you_and_sessions():
    red = "\x1b[91m"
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
    ours = {BOLD, DIM, _BLUE, _YELLOW, _RESET, "\x1b[91m"}
    assert coloured.count("\x1b") == len(re.findall(r"\x1b\[[0-9;]*m", coloured))
    assert set(re.findall(r"\x1b\[[0-9;]*m", coloured)) <= ours
