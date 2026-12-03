"""`work-status`: the status board as a text table, once or every minute, or as JSON."""
import json
import os
import re
import subprocess
import sys
import time

from cmuxwork import board, cmux, config, sessions, workers

COLUMNS = ("Project", "State", "Doing", "Last active", "Branch", "Handoff", "Flags")
PARKED_COLUMNS = ("Project", "Stopped", "Handoff", "Branch")
STATE_LABELS = {
    board.NEEDS_INPUT: "needs input",
    board.RUNNING: "running",
    board.IDLE: "idle",
    board.NO_SESSION: "no session",
    board.OUTSIDE_CMUX: "outside cmux",
}
LEGEND = (
    "stale        idle for more than 3 days",
    "stuck shell  a background command running for more than 24 hours",
    "untracked    a Claude session running outside cmux",
)
EMPTY = "No projects open."
PARKED_HEADING = "Parked"
NONE_CELL = "—"
DOING_MAX = 40
GAP = "  "

# Fitting the board to the terminal width (see `render`).
DOING_MIN = 12       # Doing is not shortened below this (or its longest text, if shorter)
PROJECT_MIN = 12     # project names are not shortened below this (or the longest name)
MIN_WIDTH = 30       # a narrower terminal is treated as this wide
ELLIPSIS = "…"
NARROW_NOTE = "narrow view: {names} hidden"

# Colours are fixed entries of the xterm 256-colour palette, not the theme's
# 16 colours (30-37, 90-97), whose values each theme sets: each one has a
# contrast of at least 4.5 on black and 3 on white, so it reads on a dark
# terminal and on a light one.
_YELLOW = "\x1b[38;5;136m"  # dark yellow, #af8700
_BLUE = "\x1b[38;5;33m"  # #0087ff
_RESET = "\x1b[0m"
_STATE_COLOURS = {board.NEEDS_INPUT: _YELLOW, board.RUNNING: _BLUE}
_CLEAR_SCREEN = "\x1b[2J\x1b[H"
# The board's own colour sequences; external text never contains ESC (see `_clean`).
_COLOUR_SEQUENCE = re.compile(r"(\x1b\[[0-9;]*m)")
# The columns that give way to a narrow terminal, in both tables, in the order they are hidden.
_HIDE_ORDER = ("Branch", "Handoff")
_REPLACEMENT = "?"

PROG = "work-status"
USAGE = "usage: work-status [--watch | --json | --dash]"
_WATCH_FLAG = "--watch"
_JSON_FLAG = "--json"
_DASH_FLAG = "--dash"
# What build_board raises when cmux or the process table cannot be read.
_BOARD_ERRORS = (cmux.CmuxError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError)

# Seams that tests replace so watch mode runs without real time passing.
_now = time.time
_sleep = time.sleep


def format_age(seconds: float) -> str:
    """`now`, `N min ago`, `N h ago` or `N d ago` (floored)."""
    total = max(0, int(seconds))
    if total < 60:
        return "now"
    if total < 3600:
        return f"{total // 60} min ago"
    if total < 86400:
        return f"{total // 3600} h ago"
    return f"{total // 86400} d ago"


def _clean(text: str) -> str:
    """`text` with every non-printable character (ESC, CR, LF, TAB, NUL, ...) replaced by `?`.

    Surface titles, folder names and branch names are set by other programs;
    printed raw, an escape or newline in them could drive the user's terminal
    or forge table rows, and would throw off the column padding.
    """
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in text)


def _visible_len(line: str) -> int:
    """The number of columns `line` takes on screen: colour sequences take none."""
    return len(_COLOUR_SEQUENCE.sub("", line))


def _shorten(text: str, limit: int) -> str:
    """`text` if at most `limit` long, else its first `limit - 1` characters and ELLIPSIS."""
    return text if len(text) <= limit else text[:limit - 1] + ELLIPSIS


def _cut(line: str, width: int) -> str:
    """`line` cut to `width` visible characters, the last one ELLIPSIS, if it is longer.

    Colour sequences are kept up to the cut and not counted; a colour still
    open at the cut is closed with its reset after the ELLIPSIS.
    """
    if _visible_len(line) <= width:
        return line
    keep = width - 1
    out = []
    shown = 0
    colour_open = False
    for part in _COLOUR_SEQUENCE.split(line):
        if _COLOUR_SEQUENCE.fullmatch(part):
            if shown < keep:
                out.append(part)
                colour_open = part != _RESET
            continue
        taken = part[:keep - shown]
        out.append(taken)
        shown += len(taken)
    out.append(ELLIPSIS)
    if colour_open:
        out.append(_RESET)
    return "".join(out)


def _doing(doing: str | None) -> str:
    if doing is None:
        return NONE_CELL
    doing = _clean(doing)
    return doing if len(doing) <= DOING_MAX else doing[:DOING_MAX - 1] + "…"


def _last_active(row: board.Row, now: float) -> str:
    if row.state == board.RUNNING:
        return "now"
    if row.last_active is None:
        return NONE_CELL
    return format_age(now - row.last_active)


def _branch(branch: str | None, dirty: int) -> str:
    text = _clean(branch) if branch is not None else NONE_CELL
    return f"{text} +{dirty} uncommitted" if dirty > 0 else text


def _handoff(handoff_at: float | None, now: float) -> str:
    if handoff_at is None:
        return "none"
    days = max(0, int(now - handoff_at)) // 86400
    if days == 0:
        return "today"
    return f"{days} day old" if days == 1 else f"{days} days old"


def _flags(flags: tuple[str, ...]) -> str:
    return ", ".join(_clean(flag) for flag in flags) if flags else "none"


def _table(lines: list[list[tuple[str, str | None]]]) -> list[str]:
    """Lines of (text, colour) cells, each column padded to its widest uncoloured text."""
    widths = [max(len(line[i][0]) for line in lines) for i in range(len(lines[0]))]
    out = []
    for line in lines:
        parts = []
        for width, (text, colour) in zip(widths, line):
            shown = f"{colour}{text}{_RESET}" if colour else text
            parts.append(shown + " " * (width - len(text)))
        out.append(GAP.join(parts).rstrip())  # no trailing padding after the last column
    return out


def _fit_main(
    lines: list[list[tuple[str, str | None]]], width: int
) -> tuple[list[str], tuple[str, ...]]:
    """The main table (header line first, all of COLUMNS) fitted to `width`, and what it hid.

    Unchanged if it fits. Otherwise, stopping as soon as it fits: Doing is
    shortened down to its floor; Branch is hidden, then Handoff (Doing then
    gets the room left, but never more than its longest text); project names
    are shortened down to their floor; lines still too long are cut.
    """
    table = _table(lines)
    if max(_visible_len(line) for line in table) <= width:
        return table, ()
    natural = {name: max(len(line[i][0]) for line in lines) for i, name in enumerate(COLUMNS)}
    texts = {name: [len(line[i][0]) for line in lines[1:]] for i, name in enumerate(COLUMNS)}
    doing_floor = max(len("Doing"), min(DOING_MIN, max(texts["Doing"], default=0)))
    project_floor = max(len("Project"), min(PROJECT_MIN, max(texts["Project"], default=0)))

    for count in range(len(_HIDE_ORDER) + 1):
        hidden = _HIDE_ORDER[:count]
        shown = [name for name in COLUMNS if name not in hidden]
        gaps = len(GAP) * (len(shown) - 1)
        room = width - gaps - sum(natural[name] for name in shown if name != "Doing")
        if room >= doing_floor:
            doing_width = min(room, natural["Doing"])
            project_width = natural["Project"]
            break
    else:
        # Branch and Handoff are hidden (`shown` and `gaps` are the last pass's) and
        # Doing is at its floor: project names give way, down to theirs.
        doing_width = doing_floor
        room = width - gaps - doing_width - sum(
            natural[name] for name in shown if name not in ("Doing", "Project"))
        project_width = min(natural["Project"], max(project_floor, room))

    limits = {"Doing": doing_width, "Project": project_width}
    fitted = [
        [(_shorten(text, limits[name]) if name in limits else text, colour)
         for name, (text, colour) in zip(COLUMNS, line) if name in shown]
        for line in lines
    ]
    return [_cut(line, width) for line in _table(fitted)], hidden


def _main_line(row: board.Row, now: float, color: bool) -> list[tuple[str, str | None]]:
    flags = _flags(row.flags)
    return [
        (_clean(row.project), None),
        (STATE_LABELS.get(row.state, row.state), _STATE_COLOURS.get(row.state) if color else None),
        (_doing(row.doing), None),
        (_last_active(row, now), None),
        (_branch(row.branch, row.dirty), None),
        (_handoff(row.handoff_at, now), None),
        (flags, _YELLOW if color and row.flags else None),
    ]


def _parked_line(row: board.ParkedRow, now: float) -> list[tuple[str, str | None]]:
    return [
        (_clean(row.project), None),
        (format_age(now - row.parked_at), None),
        (_handoff(row.handoff_at, now), None),
        (_branch(row.branch, row.dirty), None),
    ]


def _watch_header(now: float) -> str:
    updated = time.strftime("%H:%M", time.localtime(now))
    return (
        f"work-status  updated {updated}  "
        f"refreshes every {config.WATCH_INTERVAL_SECONDS} s"
    )


def _fit_parked(
    lines: list[list[tuple[str, str | None]]], width: int
) -> tuple[list[str], tuple[str, ...]]:
    """The parked table (header line first) fitted to `width`, and the columns it hid.

    Unchanged if it fits; else Branch is hidden, then Handoff; lines still too
    long are cut.
    """
    for count in range(len(_HIDE_ORDER) + 1):
        hidden = _HIDE_ORDER[:count]
        kept = [i for i, name in enumerate(PARKED_COLUMNS) if name not in hidden]
        table = _table([[line[i] for i in kept] for line in lines])
        if max(_visible_len(line) for line in table) <= width:
            return table, hidden
    return [_cut(line, width) for line in table], hidden


def render(
    rows: list[board.Row],
    parked: list[board.ParkedRow],
    now: float,
    *,
    color: bool,
    watching: bool,
    width: int | None = None,
) -> str:
    """The board as text: optional watch header, table, Parked section, legend.

    With a `width` (a narrower one counts as MIN_WIDTH) every line fits in it
    (see `_fit_main` and `_fit_parked`); a line naming the hidden columns
    follows the main table, and any other line too long is cut with ELLIPSIS.
    Without one the output is the full board.
    """
    fit = None if width is None else max(width, MIN_WIDTH)
    blocks = []
    if watching:
        blocks.append(_watch_header(now))
    if not rows and not parked:
        blocks.append(EMPTY)
        return _fit_lines(blocks, fit)

    header = [(name, None) for name in COLUMNS]
    main = [header] + [_main_line(r, now, color) for r in rows]
    table, hidden = (_table(main), ()) if fit is None else _fit_main(main, fit)
    blocks.append("\n".join(table))
    parked_block = None
    if parked:
        parked_header = [(name, None) for name in PARKED_COLUMNS]
        lines = [parked_header] + [_parked_line(p, now) for p in parked]
        table, parked_hidden = (_table(lines), ()) if fit is None else _fit_parked(lines, fit)
        hidden += parked_hidden
        parked_block = "\n".join([PARKED_HEADING] + table)
    if hidden:
        names = ", ".join(name for name in _HIDE_ORDER if name in hidden)
        blocks.append(NARROW_NOTE.format(names=names))
    if parked_block is not None:
        blocks.append(parked_block)
    blocks.append("\n".join(LEGEND))
    return _fit_lines(blocks, fit)


def _fit_lines(blocks: list[str], width: int | None) -> str:
    """The blocks joined by blank lines, each line cut to `width` when one is given."""
    text = "\n\n".join(blocks)
    if width is not None:
        text = "\n".join(_cut(line, width) for line in text.split("\n"))
    return text + "\n"


def sync_descriptions(rows: list[board.Row]) -> None:
    """Set each open workspace's description to what its session is doing.

    The cleaned text is both sent and compared, so a title with control
    characters is synced once, not on every refresh. A cmux failure for one
    workspace is skipped; the next refresh retries it.
    """
    for row in rows:
        if row.workspace_ref is None or row.doing is None:
            continue
        doing = _clean(row.doing)
        if doing == row.description:
            continue
        try:
            cmux.workspace_action(row.workspace_ref, "set-description", description=doing)
        except cmux.CmuxError:
            continue


def _is_instructed(pid: int | None, commands: dict[int, str]) -> bool:
    """True when `pid`'s command line contains `config.PROJECT_INSTRUCTION_FILE`."""
    return pid is not None and config.PROJECT_INSTRUCTION_FILE in commands.get(pid, "")


def instructed_refs(table: list[sessions.Proc] | None = None) -> set[str]:
    """Refs of workspaces holding a cmux-tracked session started with the report-in instruction.

    A session counts when its pid's command line in the process table contains
    `config.PROJECT_INSTRUCTION_FILE`. A session with no pid, or whose pid is
    not in the table, does not count. `table` is the process table already
    read, if any; without one it is read here. Raises what `cmux.tree`,
    `sessions.load_sessions` and `sessions.process_table` raise.
    """
    ref_by_id = {workspace.id: workspace.ref for workspace in cmux.tree()}
    all_sessions = sessions.load_sessions()
    if table is None:
        table = sessions.process_table()
    commands = {proc.pid: proc.command for proc in table}
    return {
        ref_by_id[session.workspace_id]
        for session in all_sessions
        if session.workspace_id in ref_by_id and _is_instructed(session.pid, commands)
    }


def _instructed_pids(rows: list[board.Row], table: list[sessions.Proc]) -> set[int]:
    """Pids of the rows' sessions started with the report-in instruction."""
    commands = {proc.pid: proc.command for proc in table}
    return {
        info.pid for row in rows for info in row.sessions if _is_instructed(info.pid, commands)
    }


def _clean_or_none(text: str | None) -> str | None:
    return None if text is None else _clean(text)


def _name_prefix(project: str, role: str) -> str | None:
    """How a session of this role is named: `<slug>-` for main, `<slug>-wN-` for a worker.

    None for any other role, or when the project name has no slug.
    """
    if role != workers.MAIN and role not in workers.WORKER_NAMES:
        return None
    try:
        prefix = workers.slug(project) + "-"
    except ValueError:
        return None
    return prefix if role == workers.MAIN else f"{prefix}{role}-"


def _json_session(info: board.SessionInfo, project: str, instructed: set) -> dict:
    return {
        "role": info.role,
        "state": info.state,
        "doing": _clean_or_none(info.doing),
        "last_active": info.last_active,
        "instructed": info.pid is not None and info.pid in instructed,
        "name_prefix": _name_prefix(project, info.role),
    }


def _json_row(row: board.Row, instructed: set) -> dict:
    return {
        "project": _clean(row.project),
        "state": row.state,
        "doing": _clean_or_none(row.doing),
        "last_active": row.last_active,
        "branch": _clean_or_none(row.branch),
        "dirty": row.dirty,
        "handoff_at": row.handoff_at,
        "flags": [_clean(flag) for flag in row.flags],
        "in_cmux": row.workspace_ref is not None,
        "instructed": row.workspace_ref is not None and row.workspace_ref in instructed,
        "sessions": [_json_session(info, row.project, instructed) for info in row.sessions],
    }


def _json_parked(row: board.ParkedRow) -> dict:
    return {
        "project": _clean(row.project),
        "parked_at": row.parked_at,
        "handoff_at": row.handoff_at,
        "branch": _clean_or_none(row.branch),
        "dirty": row.dirty,
    }


def to_json(
    rows: list[board.Row], parked: list[board.ParkedRow], instructed: set[str | int], now: float
) -> str:
    """The board as one line of ASCII-only JSON (no trailing newline).

    `instructed` holds the refs (str) of workspaces with an instructed session,
    which set a row's `instructed`, and the pids (int) of instructed sessions,
    which set each session's. Externally sourced strings are cleaned like the
    text board; workspace refs, descriptions and pids are left out.
    """
    document = {
        "generated_at": now,
        "rows": [_json_row(row, instructed) for row in rows],
        "parked": [_json_parked(row) for row in parked],
    }
    return json.dumps(document, ensure_ascii=True)


def _width() -> int | None:
    """The terminal's column count, or None when stdout is not a terminal or has no size.

    A seam: tests replace it. It is read each time the board is drawn.
    """
    if not sys.stdout.isatty():
        return None
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns
    except (OSError, ValueError):  # io.UnsupportedOperation is both
        return None


def _height() -> int | None:
    """The terminal's row count, or None when stdout is not a terminal or has no size.

    A seam like `_width`: tests replace it, and it is read each time the
    dashboard is drawn. A size of 0 rows or fewer counts as no size.
    """
    if not sys.stdout.isatty():
        return None
    try:
        lines = os.get_terminal_size(sys.stdout.fileno()).lines
    except (OSError, ValueError):  # io.UnsupportedOperation is both
        return None
    return lines if lines > 0 else None


def _use_colour() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _error(exc: BaseException) -> None:
    print(f"{PROG}: {_clean(str(exc))}", file=sys.stderr, flush=True)


def _one_shot() -> int:
    now = _now()
    try:
        rows, parked = board.build_board(now)
    except _BOARD_ERRORS as exc:
        _error(exc)
        return config.EXIT_FAIL
    sys.stdout.write(render(rows, parked, now, color=_use_colour(), watching=False,
                            width=_width()))
    sys.stdout.flush()
    return config.EXIT_OK


def _json_once() -> int:
    """Print the board as one JSON line; descriptions are not synced.

    The process table is read once here for every `instructed` flag.
    """
    now = _now()
    try:
        rows, parked = board.build_board(now)
        table = sessions.process_table()
        instructed = instructed_refs(table) | _instructed_pids(rows, table)
    except _BOARD_ERRORS as exc:
        _error(exc)
        return config.EXIT_FAIL
    sys.stdout.write(to_json(rows, parked, instructed, now) + "\n")
    sys.stdout.flush()
    return config.EXIT_OK


def _watch() -> int:
    """Redraw the board, sync descriptions and sleep, until Ctrl-C."""
    first = True
    try:
        while True:
            try:
                now = _now()
                rows, parked = board.build_board(now)
            except _BOARD_ERRORS as exc:
                _error(exc)
            else:
                # Escape sequences, the screen clear included, only where colour is allowed.
                escapes = _use_colour()
                width = _width()  # read on every redraw, so a resize shows at the next one
                if escapes:
                    sys.stdout.write(_CLEAR_SCREEN)
                elif not first:
                    sys.stdout.write("\n")
                sys.stdout.write(render(rows, parked, now, color=escapes, watching=True,
                                        width=width))
                sys.stdout.flush()
                first = False
                sync_descriptions(rows)
            _sleep(config.WATCH_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        return config.EXIT_OK


def _dash() -> int:
    """Redraw the dashboard, sync descriptions and sleep, until Ctrl-C.

    Like `_watch`, but the screen is `dashboard.render`, with the day's
    activity from cmux's event log. The dashboard and history modules are
    imported here, not at the top: the other modes never need them, and
    `dashboard` imports this module.
    """
    from cmuxwork import dashboard, history

    reader = history.Reader()  # one for the whole run: it reads the log incrementally
    first = True
    try:
        while True:
            try:
                now = _now()
                rows, parked = board.build_board(now)
            except _BOARD_ERRORS as exc:
                _error(exc)
            else:
                escapes = _use_colour()
                width = _width()  # both read on every redraw, so a resize shows at the next one
                height = _height()
                started = {
                    info.session_id: info.started_at
                    for row in rows for info in row.sessions if info.session_id is not None
                }
                activity = reader.activity(started, now, dashboard.lane_cells(width))
                text = dashboard.render(rows, parked, activity, now, color=escapes,
                                        width=width, height=height)
                if escapes:
                    sys.stdout.write(_CLEAR_SCREEN)
                elif not first:
                    sys.stdout.write("\n")
                sys.stdout.write(text)
                sys.stdout.flush()
                first = False
                # The same workspace-description update `--watch` makes, on purpose.
                sync_descriptions(rows)
            _sleep(config.WATCH_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        return config.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        return _one_shot()
    if args == [_WATCH_FLAG]:
        return _watch()
    if args == [_JSON_FLAG]:
        return _json_once()
    if args == [_DASH_FLAG]:
        return _dash()
    flags = (_WATCH_FLAG, _JSON_FLAG, _DASH_FLAG)
    unknown = next((a for a in args if a not in flags), None)
    if unknown is None:
        problem = f"give at most one of {', '.join(flags)}"
    else:
        problem = f"unknown argument {_clean(unknown)}"
    print(f"{PROG}: {problem}\n{USAGE}", file=sys.stderr)
    return config.EXIT_USAGE
