"""`work-status --dash`: the status board drawn as panels of terminal text.

Pure rendering: `render` turns board rows, parked rows and event-log history
into the screen's text and touches nothing else. Each panel is a function
that returns its lines; `render` joins the panels with one blank line.
"""
import time
from typing import NamedTuple

from cmuxwork import board, config, history, status_cli

DEFAULT_WIDTH = 100
EMPTY = "No projects open."

_BOLD = "\x1b[1m"
# Fixed xterm 256-colour palette entries, readable on black and on white, as
# status_cli's colours are. A mid grey (#808080) for the dim text.
_DIM = "\x1b[38;5;244m"
# Red (#ff0000): the flags in Needs you.
_RED = "\x1b[38;5;196m"
_TITLE = "work-status"
_REFRESH = "updated {clock} · refreshes every {seconds} s"
_INDENT = " "
_COUNT_GAP = " " * 5

# The bar is at most this wide, however wide the pane.
_BAR_MAX = 72
# The Activity lanes leave this many columns for the lane label and margins.
_LANE_MARGIN = 19
_LANE_MIN = 6

# The states a live session can be in, in the bar's order, with each one's
# bar glyph when colour is off, its counts-line glyph and label, and its colour.
_BAR_STATES = (board.RUNNING, board.NEEDS_INPUT, board.IDLE, board.OUTSIDE_CMUX)
_FULL_BLOCK = "█"
_BAR_GLYPHS = {
    board.RUNNING: "█",
    board.NEEDS_INPUT: "▓",
    board.IDLE: "░",
    board.OUTSIDE_CMUX: "▒",
}
_GLYPHS = {
    board.RUNNING: "●",
    board.NEEDS_INPUT: "▲",
    board.IDLE: "○",
    board.OUTSIDE_CMUX: "◇",
    board.NO_SESSION: "–",
}
_PARKED_GLYPH = "◌"
_PARKED_LABEL = "parked"
_COLOURS = {
    board.RUNNING: status_cli._BLUE,
    board.NEEDS_INPUT: status_cli._YELLOW,
    board.IDLE: _DIM,
    board.OUTSIDE_CMUX: _DIM,
    board.NO_SESSION: _DIM,
}

# Needs you: a glyph, the name, the reason and its detail.
_NEEDS_TITLE = "NEEDS YOU"
_NOTHING = "Nothing needs you."
_WAITING_GLYPH = "▲"
_FLAG_GLYPH = "!"
_NAME_WIDTH = 16
_REASON_WIDTH = 20
_WAITING = "waiting"
_STALE = "stale"
_STUCK_PREFIX = "stuck shell "
_STUCK_REASON = "stuck shell"
_STUCK_DETAIL = "a command running for "
# Flags whose reason is the flag itself, with their fixed detail.
_FLAG_DETAILS = {
    "handoff incomplete": "the last stop did not finish its handoff",
    "untracked": "a Claude session running outside cmux",
}

# Sessions: the headings and the column widths. Doing takes what the pane
# leaves after `_DOING_MARGIN` columns, never under `_DOING_MIN`.
_SESSIONS_TITLE = "SESSIONS"
_SESSION_HEADINGS = ("STATE", "DOING", "ACTIVE")
_LEAD_WIDTH = 18
_STATE_WIDTH = 13
_ROLE_WIDTH = 14
_FURTHER = "  └ "
_DOING_MIN = 12
_DOING_MARGIN = 45

# Activity: a lane label takes 18 columns (the indent and the project in 17,
# or `   └ ` and the role in 13); the cells and the axis labels follow it.
_ACTIVITY_TITLE = "ACTIVITY"
_CELL_MINUTES = history.CELL_SECONDS // 60
_SPAN = "last {span} · one cell is {minutes} min"
_LANE_PROJECT_WIDTH = 17
_LANE_FURTHER = "   └ "
_LANE_ROLE_WIDTH = 13
_LANE_LABEL_WIDTH = len(_INDENT) + _LANE_PROJECT_WIDTH
_HOUR_LABEL_WIDTH = len("00:00")
_BLOCKS = "▁▂▃▄▅▆▇█"
# Each cell state's glyph and colour; a running cell's glyph is a block (None
# here) whose height is its tool calls. Any other state is drawn as a space.
_CELL_GLYPHS = {
    board.RUNNING: (None, status_cli._BLUE),
    board.NEEDS_INPUT: ("━", status_cli._YELLOW),
    board.IDLE: ("·", _DIM),
}
_BLANK_CELL = (" ", None)
# The legend as (text, colour) pieces; None leaves a piece uncoloured.
_LEGEND = (
    ("▂▄▆█", status_cli._BLUE), (" ", None), ("working, taller is more tool calls", _DIM),
    ("   ", None), ("━", status_cli._YELLOW), (" ", None), ("waiting on you", _DIM),
    ("   ", None), ("· idle", _DIM),
)

# Today, or `SINCE HH:MM` when the logs start after local midnight.
_TODAY_TITLE = "TODAY"
_SINCE_TITLE = "SINCE {clock}"
_UNKNOWN_CLOCK = "--:--"
_UNAVAILABLE = "activity unavailable: cannot read cmux's event log"

# Repos: the name in 16 columns, the branch in 20 and two spaces, a 12-column
# bar of uncommitted files on one shared scale with the count, the handoff's
# age in 12 columns, and the session. Narrow panes drop Branch, then Handoff.
_REPOS_TITLE = "REPOS"
_REPO_HEADINGS = ("BRANCH", "UNCOMMITTED", "HANDOFF", "SESSION")
_BRANCH_WIDTH = 20
_GAP = "  "
_REPO_BAR_WIDTH = 12
_HANDOFF_WIDTH = 12
_COUNT_MIN = 2
# A bar is drawn in eighths of a column: 96 eighths fill its 12 columns.
_EIGHTHS = " ▏▎▍▌▋▊▉"
_BRANCH_FROM = 60
_HANDOFF_FROM = 45
# Counts above this are shown as it: no repository has that many files, and a
# far longer number could not even be turned into text.
_COUNT_MAX = 999_999_999_999
_OPEN = "open"

# Fitting the height: the panels that may be left out, in the order they go.
_TODAY_PANEL = "Today"
_REPOS_PANEL = "Repos"
_ACTIVITY_PANEL = "Activity"
_DROP_ORDER = (_TODAY_PANEL, _REPOS_PANEL, _ACTIVITY_PANEL)
_NOT_SHOWN = "not shown, pane too short: "


def _width(width: int | None) -> int:
    """The width the screen is drawn at: DEFAULT_WIDTH when unknown, never under MIN_WIDTH."""
    return DEFAULT_WIDTH if width is None else max(status_cli.MIN_WIDTH, width)


def lane_cells(width: int | None) -> int:
    """How many 5-minute Activity cells fit a pane `width` columns wide (at most a day)."""
    return min(history.MAX_CELLS, max(_LANE_MIN, _width(width) - _LANE_MARGIN))


def _paint(text: str, colour: str, color: bool) -> str:
    """`text` wrapped in `colour` and its reset when colour is on, else `text` as is."""
    return f"{colour}{text}{status_cli._RESET}" if color else text


def _cell(text: str, size: int, colour: str | None = None, color: bool = False) -> str:
    """`text` cleaned, shortened to `size - 1` and padded to `size` columns.

    Every padded column goes through here, so its text can never touch the
    next column (at least one space always follows it) and an outside
    character can never widen the line. The padding stays outside any colour,
    so columns line up with colour on and off.
    """
    text = status_cli._shorten(status_cli._clean(text), size - 1)
    shown = _paint(text, colour, color) if colour else text
    return shown + " " * (size - len(text))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _header(now: float, color: bool, width: int) -> list[str]:
    """`work-status` on the left; the refresh time and interval right-aligned to `width - 1`."""
    clock = time.strftime("%H:%M", time.localtime(now))
    right = _REFRESH.format(clock=clock, seconds=config.WATCH_INTERVAL_SECONDS)
    pad = max(1, width - 1 - len(_INDENT) - len(_TITLE) - len(right))
    return [_INDENT + _paint(_TITLE, _BOLD, color) + " " * pad + _paint(right, _DIM, color)]


def _session_counts(rows: list[board.Row]) -> dict[str, int]:
    """Live sessions per bar state: each session once, and a session-less row outside cmux as one."""
    counts = dict.fromkeys(_BAR_STATES, 0)
    for row in rows:
        if row.sessions:
            for info in row.sessions:
                if info.state in counts:
                    counts[info.state] += 1
        elif row.state == board.OUTSIDE_CMUX:
            counts[board.OUTSIDE_CMUX] += 1
    return counts


def _shares(counts: list[int], columns: int) -> list[int]:
    """`columns` split in proportion to `counts` (all positive).

    Each gets the floor of its share, at least 1; the columns left over go one
    at a time to the largest fractional remainders, the earlier one on a tie.
    """
    total = sum(counts)
    sizes = [max(1, columns * count // total) for count in counts]
    remainders = [columns * count % total for count in counts]
    leftover = columns - sum(sizes)
    for index in sorted(range(len(counts)), key=lambda i: (-remainders[i], i))[:max(0, leftover)]:
        sizes[index] += 1
    return sizes


def _bar(counts: dict[str, int], color: bool, width: int) -> str:
    """One segment per state that has sessions, sharing at most `_BAR_MAX` columns."""
    states = [state for state in _BAR_STATES if counts[state]]
    columns = min(width - 2, _BAR_MAX) - (len(states) - 1)
    sizes = _shares([counts[state] for state in states], columns)
    segments = []
    for state, size in zip(states, sizes):
        glyph = _FULL_BLOCK if color else _BAR_GLYPHS[state]
        segments.append(_paint(glyph * size, _COLOURS[state], color))
    return _INDENT + " ".join(segments)


def _state_bar(rows: list[board.Row], parked: list[board.ParkedRow], color: bool,
               width: int) -> list[str]:
    """The session summary, the bar of live sessions by state, and the counts under it."""
    counts = _session_counts(rows)
    sessions = sum(counts.values())
    lines = [f"{_INDENT}{_plural(sessions, 'session')} in {_plural(len(rows), 'project')}"]
    if sessions:
        lines.append(_bar(counts, color, width))
    items = [(_GLYPHS[state], _COLOURS[state], counts[state], status_cli.STATE_LABELS[state])
             for state in _BAR_STATES]
    no_session = sum(1 for row in rows if row.state == board.NO_SESSION)
    items.append((_GLYPHS[board.NO_SESSION], _DIM, no_session,
                  status_cli.STATE_LABELS[board.NO_SESSION]))
    items.append((_PARKED_GLYPH, _DIM, len(parked), _PARKED_LABEL))
    shown = [f"{_paint(glyph, colour, color)} {count} {label}"
             for glyph, colour, count, label in items if count]
    if shown:
        lines.append(_INDENT + _COUNT_GAP.join(shown))
    return lines


def _waited(last_active: float | None, now: float) -> str:
    """How long a session has waited: `waiting N min`, `N h` or `N d` (floored), or under a minute."""
    if last_active is None:
        return _WAITING
    total = max(0, int(now - last_active))
    if total < 60:
        return f"{_WAITING} <1 min"
    if total < 3600:
        return f"{_WAITING} {total // 60} min"
    if total < 86400:
        return f"{_WAITING} {total // 3600} h"
    return f"{_WAITING} {total // 86400} d"


def _flag_reason(flag: str, row: board.Row, now: float) -> tuple[str, str] | None:
    """(reason, detail) for a cleaned flag Needs you lists, or None for any other flag."""
    if flag == _STALE:
        if row.last_active is None:
            return _STALE, "idle"
        return _STALE, f"idle {board.format_duration(now - row.last_active)}"
    if flag.startswith(_STUCK_PREFIX):
        return _STUCK_REASON, _STUCK_DETAIL + flag[len(_STUCK_PREFIX):]
    if flag in _FLAG_DETAILS:
        return flag, _FLAG_DETAILS[flag]
    return None


def _need_line(glyph: str, colour: str, name: str, reason: str, detail: str,
               detail_colour: str | None, color: bool) -> str:
    """One Needs-you line: the glyph, the name in 16 columns, the reason in 20, the detail."""
    shown_detail = _paint(detail, detail_colour, color) if detail_colour else detail
    return (_INDENT + _paint(glyph, colour, color) + " " + _cell(name, _NAME_WIDTH)
            + _cell(reason, _REASON_WIDTH, colour, color) + shown_detail).rstrip(" ")


def _needs_you(rows: list[board.Row], now: float, color: bool) -> list[str]:
    """Every session waiting for the user, then every row flagged for attention.

    A session other than the row's first is named `project role`. Names and
    reasons are cleaned by `_cell`; a flag is cleaned before it is read and a
    detail before it is printed, so outside text only reaches the screen clean.
    """
    lines = [_INDENT + _paint(_NEEDS_TITLE, _BOLD, color)]
    for row in rows:
        for index, info in enumerate(row.sessions):
            if info.state != board.NEEDS_INPUT:
                continue
            name = row.project
            if index and info.role is not None:
                name = f"{row.project} {info.role}"
            doing = status_cli.NONE_CELL if info.doing is None else status_cli._clean(info.doing)
            lines.append(_need_line(_WAITING_GLYPH, status_cli._YELLOW, name,
                                    _waited(info.last_active, now), doing, None, color))
    for row in rows:
        for flag in row.flags:
            found = _flag_reason(status_cli._clean(flag), row, now)
            if found is not None:
                reason, detail = found
                lines.append(_need_line(_FLAG_GLYPH, _RED, row.project, reason, detail, _DIM,
                                        color))
    if len(lines) == 1:
        lines.append(_INDENT + _paint(_NOTHING, _DIM, color))
    return lines


def _session_columns(state: str, doing: str | None, last_active: float | None, now: float,
                     color: bool, doing_width: int) -> str:
    """The state label, doing and last-active columns for one session (or session-less row)."""
    label = status_cli.STATE_LABELS.get(state, state)
    text = status_cli.NONE_CELL if doing is None else doing
    if state == board.RUNNING:
        active = "now"
    elif last_active is None:
        active = status_cli.NONE_CELL
    else:
        active = status_cli.format_age(now - last_active)
    active_colour = None if state in (board.RUNNING, board.NEEDS_INPUT) else _DIM
    shown_active = _paint(active, active_colour, color) if active_colour else active
    return (_cell(label, _STATE_WIDTH, _COLOURS.get(state, _DIM), color)
            + _cell(text, doing_width) + shown_active)


def _sessions(rows: list[board.Row], now: float, color: bool, width: int) -> list[str]:
    """Every open project with its first session's state, then one line per further session.

    A row without sessions (no session, outside cmux) shows its own state,
    doing and last activity.
    """
    doing_width = max(_DOING_MIN, width - _DOING_MARGIN)
    state, doing, active = _SESSION_HEADINGS
    lines = [_INDENT + _cell(_SESSIONS_TITLE, _LEAD_WIDTH, _BOLD, color)
             + _cell(state, _STATE_WIDTH, _DIM, color) + _cell(doing, doing_width, _DIM, color)
             + _paint(active, _DIM, color)]
    for row in rows:
        lead = row.sessions[0] if row.sessions else row
        glyph = _GLYPHS.get(lead.state, " ")
        lines.append((_INDENT + _paint(glyph, _COLOURS.get(lead.state, _DIM), color) + " "
                      + _cell(row.project, _NAME_WIDTH)
                      + _session_columns(lead.state, lead.doing, lead.last_active, now, color,
                                         doing_width)).rstrip(" "))
        for info in row.sessions[1:]:
            role = status_cli.NONE_CELL if info.role is None else info.role
            lines.append((_INDENT + _FURTHER + _cell(role, _ROLE_WIDTH)
                          + _session_columns(info.state, info.doing, info.last_active, now,
                                             color, doing_width)).rstrip(" "))
    return lines


def _local(at: float) -> time.struct_time | None:
    """The local time of `at`, or None when it is outside what the platform can convert."""
    try:
        return time.localtime(at)
    except (OverflowError, OSError, ValueError):
        return None


def _whole(value: float) -> int:
    """`value` as a whole number of at least 0; 0 when it is not a finite number."""
    try:
        return max(0, int(value))
    except (OverflowError, ValueError):
        return 0


def _lanes(rows: list[board.Row], activity: history.Activity) -> list[tuple[str, tuple]]:
    """(label, cells) for each session with a lane: rows in order, sessions in order.

    A row's first session is labelled with the project, a further one with
    `└` and its role (`—` when it has none). Both go through `_cell`, which
    cleans them and keeps one space before the first cell.
    """
    found = []
    for row in rows:
        for index, info in enumerate(row.sessions):
            cells = activity.lanes.get(info.session_id) if info.session_id is not None else None
            if cells is None:
                continue
            if index == 0:
                label = _INDENT + _cell(row.project, _LANE_PROJECT_WIDTH)
            else:
                role = status_cli.NONE_CELL if info.role is None else info.role
                label = _LANE_FURTHER + _cell(role, _LANE_ROLE_WIDTH)
            found.append((label, cells))
    return found


def _span(drawn: int) -> str:
    """How long `drawn` cells last: `N h` (floored) from an hour on, else `N min`."""
    minutes = drawn * _CELL_MINUTES
    return f"{minutes // 60} h" if minutes >= 60 else f"{minutes} min"


def _axis(first: float, drawn: int, color: bool) -> str | None:
    """`HH:00` over each drawn cell that starts on a full local hour; None when there is none.

    `first` is the start of the first drawn cell. A label is left out when it
    would touch or overlap the previous one, or run past the last cell.
    """
    text = ""
    for index in range(drawn - _HOUR_LABEL_WIDTH + 1):
        if text and index <= len(text):
            continue
        moment = _local(first + index * history.CELL_SECONDS)
        if moment is None or moment.tm_min or moment.tm_sec:
            continue
        text += " " * (index - len(text)) + f"{moment.tm_hour:02d}:00"
    if not text:
        return None
    lead = len(text) - len(text.lstrip(" "))
    return " " * (_LANE_LABEL_WIDTH + lead) + _paint(text[lead:], _DIM, color)


def _lane_line(label: str, cells: tuple, drawn: int, most: int, color: bool) -> str:
    """One lane: its label, then its cells right-aligned to the newest drawn cell.

    Neighbouring cells of one colour share one colour sequence.
    """
    parts = [label, " " * (drawn - len(cells))]
    run: list[str] = []
    run_colour = None
    for item in cells:
        glyph, colour = _CELL_GLYPHS.get(item.state, _BLANK_CELL)
        if glyph is None:
            if most:
                level = (max(0, item.tool_calls) * 8 - 1) // most
                glyph = _BLOCKS[max(0, min(len(_BLOCKS) - 1, level))]
            else:
                glyph = _BLOCKS[0]
        if colour != run_colour and run:
            parts.append(_paint("".join(run), run_colour, color) if run_colour else "".join(run))
            run = []
        run_colour = colour
        run.append(glyph)
    if run:
        parts.append(_paint("".join(run), run_colour, color) if run_colour else "".join(run))
    return "".join(parts).rstrip(" ")


def _activity(rows: list[board.Row], activity: history.Activity, color: bool,
              width: int) -> list[str]:
    """The title, the hour axis, one lane per session with a lane, and the legend.

    Each lane shows its newest `lane_cells(width)` cells at most. Lanes are
    expected to hold the same number of cells; a shorter one is drawn
    right-aligned to the newest cell. No panel (an empty list) when no
    session has a lane or no lane has a cell.
    """
    lanes = _lanes(rows, activity)
    longest = max((len(cells) for _, cells in lanes), default=0)
    drawn = min(longest, lane_cells(width))
    if not drawn:
        return []
    shown = [(label, cells[-drawn:]) for label, cells in lanes]
    # Block heights are scaled to the busiest running cell on screen.
    most = max((max(0, item.tool_calls) for _, cells in shown for item in cells
                if item.state == board.RUNNING), default=0)
    span = _SPAN.format(span=_span(drawn), minutes=_CELL_MINUTES)
    lines = [_INDENT + _paint(_ACTIVITY_TITLE, _BOLD, color) + "  " + _paint(span, _DIM, color)]
    first = activity.start + (longest - drawn) * history.CELL_SECONDS
    axis = _axis(first, drawn, color)
    # Without a label the axis would be a blank line, which separates panels.
    if axis is not None:
        lines.append(axis)
    lines.extend(_lane_line(label, cells, drawn, most, color) for label, cells in shown)
    lines.append(_INDENT + "".join(_paint(text, colour, color) if colour else text
                                   for text, colour in _LEGEND))
    return lines


def _counted(count: int, word: str) -> str:
    """`count` with thousands separators and `word`, plural unless the count is 1."""
    return f"{count:,} {word}" if count == 1 else f"{count:,} {word}s"


def _wait(seconds: int) -> str:
    """A wait as `M min` under an hour (floored), else `H h M min`."""
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def _today(totals: history.Totals, color: bool, width: int) -> list[str]:
    """The day's tool calls, prompts and waits, titled `SINCE HH:MM` when the logs start later.

    The `(longest …)` clause is left out when the whole line would be wider
    than `width`, so a narrow pane loses that detail rather than the line's
    end. The choice is made on the visible text, so colour on and off agree.
    """
    if totals.partial:
        moment = _local(totals.since)
        clock = _UNKNOWN_CLOCK if moment is None else time.strftime("%H:%M", moment)
        title = _SINCE_TITLE.format(clock=clock)
    else:
        title = _TODAY_TITLE
    longest = _whole(totals.longest_wait_seconds)
    text = (f"{_counted(_whole(totals.tool_calls), 'tool call')} · "
            f"{_counted(_whole(totals.prompts), 'prompt')} · "
            f"waited on you {_wait(_whole(totals.waited_seconds))}")
    if longest >= 60:
        clause = f" (longest {_wait(longest)})"
        if len(_INDENT + title + "  " + text + clause) <= width:
            text += clause
    return [_INDENT + _paint(title, _BOLD, color) + "  " + text]


class _Repo(NamedTuple):
    """One Repos entry: an open or parked project's repository.

    `dirty` is None when the folder is not a git repository.
    """
    name: str
    branch: str | None
    dirty: int | None
    handoff_at: float | None
    session: str
    parked: bool


def _dirty(value: int | None) -> int | None:
    """An uncommitted count as shown: at least 0 and at most `_COUNT_MAX`; None stays None."""
    return None if value is None else min(_COUNT_MAX, _whole(value))


def _parked_for(seconds: float) -> str:
    """`parked N d`, `N h` or `N min` (floored, the largest unit that is not zero)."""
    total = _whole(seconds)
    if total >= 86400:
        return f"{_PARKED_LABEL} {total // 86400} d"
    if total >= 3600:
        return f"{_PARKED_LABEL} {total // 3600} h"
    return f"{_PARKED_LABEL} {total // 60} min"


def _handoff_age(handoff_at: float | None, now: float) -> str:
    """`status_cli._handoff`'s age of the handoff; a time that is not a number counts as none."""
    try:
        return status_cli._handoff(handoff_at, now)
    except (OverflowError, ValueError):
        return status_cli._handoff(None, now)


def _repo_entries(rows: list[board.Row], parked: list[board.ParkedRow],
                  now: float) -> list[_Repo]:
    """Each open project once (its first row), then each parked row; most uncommitted first.

    A count of None sorts as 0; equal counts go by name, ignoring case.
    """
    entries = []
    seen = set()
    for row in rows:
        if row.project in seen:
            continue
        seen.add(row.project)
        session = (status_cli.STATE_LABELS[board.OUTSIDE_CMUX]
                   if row.state == board.OUTSIDE_CMUX else _OPEN)
        entries.append(_Repo(row.project, row.branch, _dirty(row.dirty), row.handoff_at,
                             session, False))
    for item in parked:
        entries.append(_Repo(item.project, item.branch, _dirty(item.dirty), item.handoff_at,
                             _parked_for(now - item.parked_at), True))
    entries.sort(key=lambda entry: (-(entry.dirty or 0), entry.name.casefold()))
    return entries


def _repo_bar(count: int, most: int) -> str:
    """`count` as a share of `most` in eighths of 12 columns, padded to 12.

    A count above 0 shows at least one eighth; all spaces when `most` is 0.
    """
    if not most:
        return " " * _REPO_BAR_WIDTH
    eighths = int(count / most * _REPO_BAR_WIDTH * 8 + 0.5)
    if count > 0:
        eighths = max(1, eighths)
    bar = _FULL_BLOCK * (eighths // 8) + (_EIGHTHS[eighths % 8] if eighths % 8 else "")
    return f"{bar:<{_REPO_BAR_WIDTH}}"


def _repos(rows: list[board.Row], parked: list[board.ParkedRow], now: float, color: bool,
           width: int) -> list[str]:
    """Every open and parked project's branch, uncommitted files, handoff age and session.

    The bar shares one scale: the largest count fills it. Below `_BRANCH_FROM`
    columns there is no Branch column, below `_HANDOFF_FROM` no Handoff either.
    A parked entry is dim but for its bar and count; an open entry's handoff
    older than `config.STALE_SECONDS` is red. No panel when there is no entry.
    """
    entries = _repo_entries(rows, parked, now)
    if not entries:
        return []
    most = max(entry.dirty or 0 for entry in entries)
    digits = max(_COUNT_MIN, len(str(most)))
    with_branch = width >= _BRANCH_FROM
    with_handoff = width >= _HANDOFF_FROM
    branch, uncommitted, handoff, session = _REPO_HEADINGS
    heading = [_INDENT, _cell(_REPOS_TITLE, _NAME_WIDTH, _BOLD, color)]
    if with_branch:
        heading.append(_cell(branch, _BRANCH_WIDTH + len(_GAP), _DIM, color))
    heading.append(_cell(uncommitted, _REPO_BAR_WIDTH + 1 + digits + len(_GAP), _DIM, color))
    if with_handoff:
        heading.append(_cell(handoff, _HANDOFF_WIDTH, _DIM, color))
    heading.append(_paint(session, _DIM, color))
    lines = ["".join(heading)]
    for entry in entries:
        faded = _DIM if entry.parked else None
        parts = [_INDENT, _cell(entry.name, _NAME_WIDTH, faded, color)]
        if with_branch:
            text = (status_cli.NONE_CELL if entry.branch is None
                    else status_cli._shorten(status_cli._clean(entry.branch), _BRANCH_WIDTH))
            shown = _paint(text, faded, color) if faded else text
            parts.append(shown + " " * (_BRANCH_WIDTH - len(text)) + _GAP)
        count = status_cli.NONE_CELL if entry.dirty is None else str(entry.dirty)
        shown = _paint(count, _DIM, color) if entry.dirty == 0 else count
        parts.append(_repo_bar(entry.dirty or 0, most) + " " + " " * (digits - len(count))
                     + shown + _GAP)
        if with_handoff:
            age = _handoff_age(entry.handoff_at, now)
            colour = faded
            if (not entry.parked and entry.handoff_at is not None
                    and now - entry.handoff_at > config.STALE_SECONDS):
                colour = _RED
            parts.append(_cell(age, _HANDOFF_WIDTH, colour, color))
        parts.append(_paint(entry.session, faded, color) if faded else entry.session)
        lines.append("".join(parts).rstrip(" "))
    return lines


def _line_count(panels: list[tuple[str | None, list[str]]]) -> int:
    """How many lines `panels` print as: their lines and one blank line between each two."""
    return sum(len(lines) for _, lines in panels) + max(0, len(panels) - 1)


def _fit(panels: list[tuple[str | None, list[str]]], height: int | None) -> list[list[str]]:
    """The panels' lines, with whole panels left out until they fit `height - 1` rows.

    The pane's last row stays free: the screen is printed after a clear and
    ends in a line feed, and a line feed on the bottom row would scroll the
    header off. `panels` are (name, lines), the name None for a panel that
    always stays. When they do not fit, panels go in `_DROP_ORDER` (one not
    present is passed over) until the rest and the closing note (a blank line
    and one line naming what went) fit, or all of them are gone. `height`
    None, 0 or below means the pane's size is unknown: nothing is left out.
    """
    if height is None or height <= 0:
        return [lines for _, lines in panels]
    rows = height - 1
    if _line_count(panels) <= rows:
        return [lines for _, lines in panels]
    removed = []
    for name in _DROP_ORDER:
        if _line_count(panels) + 2 <= rows:
            break
        if any(found == name for found, _ in panels):
            panels = [(found, lines) for found, lines in panels if found != name]
            removed.append(name)
    kept = [lines for _, lines in panels]
    if removed:
        kept.append([_INDENT + _NOT_SHOWN + ", ".join(removed)])
    return kept


def render(rows: list[board.Row], parked: list[board.ParkedRow],
           activity: history.Activity | None, now: float, *, color: bool,
           width: int | None, height: int | None) -> str:
    """The dashboard as text: the panels in order, one blank line apart, ending in a newline.

    `width` None means unknown (DEFAULT_WIDTH is used). No line is wider than
    the width: a longer one is cut with an ellipsis. `activity` None means
    cmux's event log could not be read: one line says so in place of the
    Activity and Today panels. `height` is the pane's rows: when the panels
    do not fit, Today, Repos and Activity are left out in that order (see
    `_fit`); None, 0 or below means unknown.
    """
    w = _width(width)
    # (name, lines): a named panel may be left out to fit the height.
    panels: list[tuple[str | None, list[str]]] = [(None, _header(now, color, w))]
    if not rows and not parked:
        panels.append((None, [_INDENT + EMPTY]))
    else:
        panels.append((None, _state_bar(rows, parked, color, w)))
        panels.append((None, _needs_you(rows, now, color)))
        # With only parked projects there is no session to list: no heading over nothing.
        if rows:
            panels.append((None, _sessions(rows, now, color, w)))
        if activity is None:
            panels.append((None, [_INDENT + _paint(_UNAVAILABLE, _DIM, color)]))
        else:
            chart = _activity(rows, activity, color, w)
            if chart:
                panels.append((_ACTIVITY_PANEL, chart))
        repos = _repos(rows, parked, now, color, w)
        if repos:
            panels.append((_REPOS_PANEL, repos))
        if activity is not None:
            panels.append((_TODAY_PANEL, _today(activity.totals, color, w)))
    lines = []
    for panel in _fit(panels, height):
        if lines:
            lines.append("")
        lines.extend(status_cli._cut(line, w) for line in panel)
    return "\n".join(lines) + "\n"
