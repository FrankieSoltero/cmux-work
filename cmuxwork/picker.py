"""`cmux-work pick`: a keyboard-driven list of project folders to open."""
import curses
import sys
import time
from dataclasses import dataclass

from cmuxwork import cmux, config, discovery, projects, workspace
from cmuxwork.discovery import Candidate
from cmuxwork.projects import Project

HEADER = "New session: type to filter, Enter to open, Esc to cancel"
CREATE_ROW = "Create new folder…"
NAME_PROMPT = "New folder name: "
FILTER_PROMPT = "Filter: "
NOT_A_TERMINAL = "cmux-work pick needs a terminal"
CANCEL = "cancel"
KEYS_BACKSPACE = (curses.KEY_BACKSPACE, 127, 8)
KEYS_ENTER = (10, 13, curses.KEY_ENTER)
KEY_ESCAPE = 27
KEY_CTRL_C = 3

_FIRST_PRINTABLE, _LAST_PRINTABLE = 32, 126
_ESCAPE_DELAY_MS = 25
_DAY_SECONDS = 86400
_REPLACEMENT = "?"


@dataclass(frozen=True)
class Selection:
    kind: str  # "existing" or "create"
    name: str


def _clean(text: object) -> str:
    """`text` as a string with every non-printable character replaced by `?`.

    Folder names, typed text and error messages come from outside the
    program; drawn or printed raw, an escape or newline could drive the terminal.
    """
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in str(text))


def filter_candidates(candidates: list[Candidate], query: str) -> list[Candidate]:
    """Candidates whose name contains `query`, ignoring case, in their original order."""
    needle = query.casefold()
    return [c for c in candidates if needle in c.name.casefold()]


def candidate_status(c: Candidate, state: dict[str, Project], open_titles: set[str]) -> str:
    """`open` if a workspace has the project's title, `parked` if parked, else empty."""
    if c.name in open_titles:
        return "open"
    project = state.get(c.name)
    if project is not None and project.parked_at is not None:
        return "parked"
    return ""


def format_row(c: Candidate, status: str, now: float) -> str:
    """One list row: name, session count, last use and status, in fixed columns."""
    if c.has_history:
        sessions_text = f"{c.sessions} session{'' if c.sessions == 1 else 's'}"
    else:
        sessions_text = "no history"
    if c.last_used is None:
        last_used_text = ""
    elif now - c.last_used < _DAY_SECONDS:
        last_used_text = "today"
    else:
        last_used_text = f"{int((now - c.last_used) // _DAY_SECONDS)} d ago"
    return f"{_clean(c.name):<32} {sessions_text:<14} {last_used_text:<12} {status}"


def _key_code(key: int | str) -> int | str:
    """A one-character non-printable string (as `get_wch` returns it) as its code."""
    if isinstance(key, str) and len(key) == 1 and not key.isprintable():
        return ord(key)
    return key


def _typed_char(key: int | str) -> str | None:
    """The character a printable key types, or None."""
    if isinstance(key, int) and _FIRST_PRINTABLE <= key <= _LAST_PRINTABLE:
        return chr(key)
    if isinstance(key, str) and len(key) == 1 and key.isprintable():
        return key
    return None


class PickerModel:
    """The pick-list's state and all of its key handling (no curses in here).

    In list mode the rows are `visible()` followed by the create row, so
    `index == len(visible())` is the create row. In name mode the keys edit
    `new_name`.
    """

    def __init__(self, candidates: list[Candidate]):
        self.candidates = list(candidates)
        self.query = ""
        self.index = 0
        self.mode = "list"
        self.new_name = ""
        self.error: str | None = None

    def visible(self) -> list[Candidate]:
        return filter_candidates(self.candidates, self.query)

    def handle_key(self, key: int | str) -> Selection | str | None:
        """Apply one key: a Selection or "cancel" when done, None to keep going."""
        key = _key_code(key)
        if key == KEY_CTRL_C:
            return CANCEL
        if self.mode == "name":
            return self._name_key(key)
        return self._list_key(key)

    def _list_key(self, key: int | str) -> Selection | str | None:
        rows = self.visible()
        char = _typed_char(key)
        if char is not None:
            self.query += char
            self.index = 0
        elif key in KEYS_BACKSPACE:
            if self.query:
                self.query = self.query[:-1]
                self.index = 0
        elif key == curses.KEY_UP:
            self.index = max(self.index - 1, 0)
        elif key == curses.KEY_DOWN:
            self.index = min(self.index + 1, len(rows))  # len(rows) is the create row
        elif key in KEYS_ENTER:
            if self.index < len(rows):
                return Selection("existing", rows[self.index].name)
            self.mode = "name"
        elif key == KEY_ESCAPE:
            return CANCEL
        return None

    def _name_key(self, key: int | str) -> Selection | None:
        char = _typed_char(key)
        if char is not None:
            self.new_name += char
        elif key in KEYS_BACKSPACE:
            self.new_name = self.new_name[:-1]
        elif key in KEYS_ENTER:
            try:
                return Selection("create", projects.validate_new_folder_name(self.new_name))
            except ValueError as exc:
                self.error = str(exc)
        elif key == KEY_ESCAPE:
            self.mode = "list"
            self.new_name = ""
            self.error = None
        return None


def _screen_lines(model: PickerModel, rows: dict[str, str], height: int, width: int
                  ) -> list[tuple[str, bool]]:
    """The (text, highlighted) lines to draw: at most `height`, each under `width` chars.

    `rows` maps a candidate's name to its `format_row` text. The list scrolls
    so the highlighted row is always on screen.
    """
    if model.mode == "name":
        lines = [(HEADER, False), (NAME_PROMPT + model.new_name, False)]
        if model.error:
            lines.append((model.error, False))
    else:
        entries = [rows[c.name] for c in model.visible()] + [CREATE_ROW]
        list_height = max(height - 2, 0)
        offset = max(model.index - list_height + 1, 0)
        lines = [(HEADER, False), (FILTER_PROMPT + model.query, False)]
        for i in range(offset, min(offset + list_height, len(entries))):
            selected = i == model.index
            lines.append((("> " if selected else "  ") + entries[i], selected))
    limit = max(width - 1, 0)  # never write the last column: curses raises there
    return [(_clean(text)[:limit], selected) for text, selected in lines[:max(height, 0)]]


def _draw(screen, model: PickerModel, rows: dict[str, str]) -> None:
    screen.erase()
    height, width = screen.getmaxyx()
    for y, (text, selected) in enumerate(_screen_lines(model, rows, height, width)):
        try:
            screen.addnstr(y, 0, text, max(width - 1, 0), curses.A_REVERSE if selected else 0)
        except curses.error:
            pass  # a wide character can still overflow the line; skip just that line
    screen.refresh()


def _loop(screen, model: PickerModel, rows: dict[str, str]) -> Selection | str:
    for setting, value in ((curses.curs_set, 0), (curses.set_escdelay, _ESCAPE_DELAY_MS)):
        try:
            setting(value)
        except curses.error:
            pass  # cosmetic: an invisible cursor and a quick Escape are not required
    while True:
        _draw(screen, model, rows)
        result = model.handle_key(screen.get_wch())
        if result is not None:
            return result


def run_picker(candidates: list[Candidate], state: dict[str, Project], open_titles: set[str],
               now: float) -> Selection | None:
    """Show the pick-list; the chosen Selection, or None when cancelled.

    `curses.wrapper` restores the terminal before this returns or raises.
    """
    model = PickerModel(candidates)
    rows = {c.name: format_row(c, candidate_status(c, state, open_titles), now) for c in candidates}
    try:
        result = curses.wrapper(_loop, model, rows)
    except KeyboardInterrupt:
        return None
    return result if isinstance(result, Selection) else None


def _is_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _create_folder(name: str) -> None:
    """Make `code_root()/name` (never its parents); an existing folder is left as is.

    Raises ValueError (one printable line) for an invalid name or a failed mkdir.
    """
    path = config.code_root() / projects.validate_new_folder_name(name)
    try:
        path.mkdir()
    except FileExistsError:
        return
    except OSError as exc:
        raise ValueError(_clean(f"cannot create folder {path}: {exc.strerror or exc}")) from None


def cmd_pick() -> int:
    """`cmux-work` / `cmux-work pick`: choose a folder and open its workspace.

    A ValueError or CmuxError from opening propagates to `cli.main` (one line,
    exit 1); the temporary launcher workspace is then left open so the message
    stays readable.
    """
    if not _is_terminal():
        print(NOT_A_TERMINAL, file=sys.stderr)
        return config.EXIT_USAGE
    candidates = discovery.list_candidates()
    state = projects.load_state()
    open_titles = {ws.title for ws in cmux.tree()}
    selection = run_picker(candidates, state, open_titles, time.time())
    if selection is None:
        cmux.close_ephemeral_launcher()
        return config.EXIT_OK
    if selection.kind == "create":
        workspace.refuse_reserved(selection.name)
        _create_folder(selection.name)
    _, created = workspace.open_project(selection.name)
    print(f"{'Opened' if created else 'Focused'} {_clean(selection.name)}")
    cmux.close_ephemeral_launcher()
    return config.EXIT_OK
