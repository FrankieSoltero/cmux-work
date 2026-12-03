"""`work-status --dash`: the status board drawn as panels of terminal text.

Pure rendering: `render` turns board rows, parked rows and event-log history
into the screen's text and touches nothing else. Each panel is a function
that returns its lines; `render` joins the panels with one blank line.
"""
import time

from cmuxwork import board, config, history, status_cli

DEFAULT_WIDTH = 100
EMPTY = "No projects open."

_BOLD = "\x1b[1m"
_DIM = "\x1b[90m"
# Bright red: the flags in Needs you.
_RED = "\x1b[91m"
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


def render(rows: list[board.Row], parked: list[board.ParkedRow],
           activity: history.Activity | None, now: float, *, color: bool,
           width: int | None, height: int | None) -> str:
    """The dashboard as text: the panels in order, one blank line apart, ending in a newline.

    `width` None means unknown (DEFAULT_WIDTH is used). No line is wider than
    the width: a longer one is cut with an ellipsis. `activity` and `height`
    are not used yet.
    """
    w = _width(width)
    panels = [_header(now, color, w)]
    if not rows and not parked:
        panels.append([_INDENT + EMPTY])
    else:
        panels.append(_state_bar(rows, parked, color, w))
        panels.append(_needs_you(rows, now, color))
        # With only parked projects there is no session to list: no heading over nothing.
        if rows:
            panels.append(_sessions(rows, now, color, w))
    lines = []
    for panel in panels:
        if lines:
            lines.append("")
        lines.extend(status_cli._cut(line, w) for line in panel)
    return "\n".join(lines) + "\n"
