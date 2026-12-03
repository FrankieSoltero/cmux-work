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


def _width(width: int | None) -> int:
    """The width the screen is drawn at: DEFAULT_WIDTH when unknown, never under MIN_WIDTH."""
    return DEFAULT_WIDTH if width is None else max(status_cli.MIN_WIDTH, width)


def lane_cells(width: int | None) -> int:
    """How many 5-minute Activity cells fit a pane `width` columns wide (at most a day)."""
    return min(history.MAX_CELLS, max(_LANE_MIN, _width(width) - _LANE_MARGIN))


def _paint(text: str, colour: str, color: bool) -> str:
    """`text` wrapped in `colour` and its reset when colour is on, else `text` as is."""
    return f"{colour}{text}{status_cli._RESET}" if color else text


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
    lines = []
    for panel in panels:
        if lines:
            lines.append("")
        lines.extend(status_cli._cut(line, w) for line in panel)
    return "\n".join(lines) + "\n"
