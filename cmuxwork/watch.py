"""`cmux-work watch`: print when a project session becomes blocked on a prompt.

Read-only: it polls the status board every WATCH_EVENTS_INTERVAL_SECONDS and
prints one line per change in the set of blocked projects,
`needs-input <project>` or `resolved <project>`, flushed at once so a reader
(the Home master agent) gets it immediately. Nothing else goes to stdout.

Two modes:
- streaming (`cmux-work watch`): the projects blocked at start-up are
  announced, then every change, until Ctrl-C.
- wait (`cmux-work watch --wait`): the set at start is a silent baseline; the
  first time the set differs from it, the change is printed and the command
  exits 0, so a background shell command that runs it ends on a change.
"""
import subprocess
import sys
import time

from cmuxwork import board, cmux, config

PROG = "cmux-work watch"
NEEDS_INPUT_EVENT = "needs-input"
RESOLVED_EVENT = "resolved"
_REPLACEMENT = "?"
# What build_board raises when cmux or the process table cannot be read.
_BOARD_ERRORS = (cmux.CmuxError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError)

# Seams that tests replace so the loop runs without real time passing.
_now = time.time
_sleep = time.sleep


def _clean(text: str) -> str:
    """`text` with every non-printable character replaced by `?`.

    Project names are folder names and exception text can echo cmux's output;
    printed raw, an escape or newline in them could drive the reader's
    terminal or forge an event line.
    """
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in text)


def blocked_projects(rows: list[board.Row]) -> set[str]:
    """Projects whose cmux-tracked session waits on a prompt (state `needs_input`)."""
    return {row.project for row in rows
            if row.state == board.NEEDS_INPUT and row.workspace_ref is not None}


def transitions(before: set[str], after: set[str]) -> list[str]:
    """Event lines for a change from `before` to `after`.

    `resolved` lines first, then `needs-input` lines, each group sorted by name.
    """
    resolved = [f"{RESOLVED_EVENT} {_clean(name)}" for name in sorted(before - after)]
    needs_input = [f"{NEEDS_INPUT_EVENT} {_clean(name)}" for name in sorted(after - before)]
    return resolved + needs_input


def _emit(lines: list[str]) -> None:
    for line in lines:
        print(line, flush=True)


class _Poller:
    """Reads the blocked set; reports a failed read on stderr, once per run of the same message."""

    def __init__(self):
        self._last_error: str | None = None

    def poll(self) -> set[str] | None:
        """The blocked set now, or None when the board could not be read."""
        try:
            rows, _parked = board.build_board(_now())
        except _BOARD_ERRORS as exc:
            message = _clean(str(exc))
            if message != self._last_error:
                print(f"{PROG}: {message}", file=sys.stderr, flush=True)
            self._last_error = message
            return None
        self._last_error = None
        return blocked_projects(rows)


def _stream(poller: _Poller) -> None:
    """Announce the blocked set, then every change, until interrupted."""
    current: set[str] = set()
    while True:
        after = poller.poll()
        if after is not None:            # on a failed read the previous set is kept
            _emit(transitions(current, after))
            current = after
        _sleep(config.WATCH_EVENTS_INTERVAL_SECONDS)


def _wait(poller: _Poller) -> None:
    """Take a silent baseline, then return after printing the first change from it."""
    baseline: set[str] | None = None     # taken from the first read that succeeds
    while True:
        after = poller.poll()
        if after is not None:
            if baseline is None:
                baseline = after
            elif after != baseline:
                _emit(transitions(baseline, after))
                return
        _sleep(config.WATCH_EVENTS_INTERVAL_SECONDS)


def cmd_watch(wait: bool = False) -> int:
    """`cmux-work watch [--wait]`. Exits 0 on a change (wait mode) or on Ctrl-C."""
    try:
        if wait:
            _wait(_Poller())
        else:
            _stream(_Poller())
    except KeyboardInterrupt:
        pass
    return config.EXIT_OK
