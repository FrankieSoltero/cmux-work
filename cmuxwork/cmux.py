"""Typed wrapper around the cmux CLI.

Every cmux call in the package goes through `run` (the test seam). The argv
forms follow `Docs/cmux-facts.md`, which records what cmux 0.64.4 accepts.
"""
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from cmuxwork import config

TREE_ARGS = ["--id-format", "both", "tree", "--all", "--json"]
# Global options that take a value and come before the subcommand.
_GLOBAL_VALUE_OPTIONS = {"--id-format"}
# Titles that name only the program, compared in lower case. Claude Code titles
# its pane `Claude Code` until a person types a prompt, so a session driven
# only by messages from another session keeps that title.
_BARE_PROGRAMS = {"claude", "claude code", "zsh", "bash", "fish"}
_PATH_PREFIXES = ("~", "/", "…")
# cmux 0.65.2 answers `new-workspace` and `new-split` before `tree` lists what
# they made (seen live: listed 0.04 s to 0.23 s later), so both poll the tree.
_LISTED_TRIES = 30
_LISTED_INTERVAL = 0.1
_sleep = time.sleep  # test seam: tests replace it so they do no real waiting


class CmuxError(RuntimeError):
    """A cmux command failed, timed out or answered with something unusable."""


@dataclass(frozen=True)
class Surface:
    id: str
    ref: str
    title: str
    tty: str | None
    type: str
    pane_ref: str


@dataclass(frozen=True)
class Workspace:
    id: str
    ref: str
    title: str
    description: str | None
    pinned: bool
    surfaces: tuple[Surface, ...]
    # Whether cmux shows this workspace in its window (the tree's `selected` key).
    selected: bool = False


def _subcommand(args: list[str]) -> str:
    """The cmux subcommand named in `args`, skipping leading global options."""
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
        elif arg in _GLOBAL_VALUE_OPTIONS:
            skip_next = True
        elif not arg.startswith("-"):
            return arg
    return "(none)"


def run(args: list[str], *, check: bool = True, timeout: float = 15) -> str:
    """Run `cmux <args>` and return its stdout.

    Raises `CmuxError` with the first line of stderr on a non-zero exit (unless
    `check` is false), and on a timeout or when the binary cannot be started.
    """
    binary = str(config.cmux_bin())
    try:
        result = subprocess.run(
            [binary, *args], capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise CmuxError(f"cmux {_subcommand(args)} timed out after {timeout:g}s") from None
    except OSError as exc:
        raise CmuxError(f"cannot run cmux at {binary}: {exc.strerror or exc}") from None
    if check and result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        message = lines[0] if lines else f"cmux {_subcommand(args)} exited with code {result.returncode}"
        raise CmuxError(message)
    return result.stdout


def _bare_tty(tty: str | None) -> str | None:
    if tty and tty.startswith("/dev/"):
        return tty[len("/dev/"):]
    return tty


def _parse_surface(raw: dict) -> Surface:
    return Surface(
        id=raw["id"],
        ref=raw["ref"],
        title=raw["title"],
        tty=_bare_tty(raw.get("tty")),
        type=raw["type"],
        pane_ref=raw["pane_ref"],
    )


def _parse_workspace(raw: dict) -> Workspace:
    surfaces = tuple(
        _parse_surface(surface) for pane in raw["panes"] for surface in pane["surfaces"]
    )
    return Workspace(
        id=raw["id"],
        ref=raw["ref"],
        title=raw["title"],
        description=raw.get("description"),
        pinned=bool(raw["pinned"]),
        surfaces=surfaces,
        selected=raw.get("selected") is True,
    )


def tree() -> list[Workspace]:
    """Every workspace in every window, in sidebar order."""
    output = run(TREE_ARGS)
    try:
        document = json.loads(output)
        return [
            _parse_workspace(workspace)
            for window in document["windows"]
            for workspace in window["workspaces"]
        ]
    except (ValueError, KeyError, TypeError) as exc:
        raise CmuxError(f"cmux tree returned unexpected output: {exc}") from None


def find_workspace(title: str, workspaces: list[Workspace] | None = None) -> Workspace | None:
    """The first workspace whose title equals `title` exactly, or None."""
    if workspaces is None:
        workspaces = tree()
    return next((workspace for workspace in workspaces if workspace.title == title), None)


def new_workspace(name: str, cwd: Path, layout: dict, *, focus: bool = True) -> Workspace:
    """Create a workspace titled `name` and return it as `tree` reports it."""
    run(
        [
            "new-workspace",
            "--name",
            name,
            "--cwd",
            str(cwd),
            "--layout",
            json.dumps(layout),
            "--focus",
            "true" if focus else "false",
        ]
    )
    for attempt in range(_LISTED_TRIES):
        if attempt:
            _sleep(_LISTED_INTERVAL)
        created = find_workspace(name)
        if created is not None:
            return created
    waited = (_LISTED_TRIES - 1) * _LISTED_INTERVAL
    raise CmuxError(f"cmux created no workspace titled {name!r} (not listed after {waited:g}s)")


def _terminal_refs(workspace_ref: str, workspaces: list[Workspace]) -> dict[str, Surface]:
    """The terminal surfaces of one workspace, by ref (empty if it is not listed)."""
    return {
        surface.ref: surface
        for workspace in workspaces
        if workspace.ref == workspace_ref
        for surface in workspace.surfaces
        if surface.type == "terminal"
    }


def new_split(workspace_ref: str, surface_ref: str, direction: str = "right") -> Surface:
    """Split `surface_ref` in `direction` without moving focus; return the new terminal.

    The new surface is the one terminal in the workspace that the tree did not
    list before the split (`Docs/master-agent-facts.md`, P7). The tree is read
    again until it lists a new terminal, because cmux answers first.
    """
    before = _terminal_refs(workspace_ref, tree())
    run(
        [
            "new-split",
            direction,
            "--workspace",
            workspace_ref,
            "--surface",
            surface_ref,
            "--focus",
            "false",
        ]
    )
    added: list[Surface] = []
    for attempt in range(_LISTED_TRIES):
        if attempt:
            _sleep(_LISTED_INTERVAL)
        after = _terminal_refs(workspace_ref, tree())
        added = [surface for ref, surface in after.items() if ref not in before]
        if added:
            break
    if len(added) != 1:
        waited = (_LISTED_TRIES - 1) * _LISTED_INTERVAL
        note = "" if added else f" (waited {waited:g}s)"
        raise CmuxError(
            f"cmux new-split in {workspace_ref} added {len(added)} terminal surfaces, "
            f"expected 1{note}"
        )
    return added[0]


def workspace_action(
    ref: str,
    action: str,
    *,
    title: str | None = None,
    color: str | None = None,
    description: str | None = None,
) -> None:
    args = ["workspace-action", "--workspace", ref, "--action", action]
    for flag, value in (("--title", title), ("--color", color), ("--description", description)):
        if value is not None:
            args += [flag, value]
    run(args)


def select_workspace(ref: str) -> None:
    run(["select-workspace", "--workspace", ref])


def close_workspace(ref: str) -> None:
    """Close a workspace; it is unpinned first because cmux refuses to close a pinned one.

    The unpin's outcome is ignored entirely (exit code, timeout, start failure):
    the close is always attempted and reports any real problem itself.
    """
    try:
        run(["workspace-action", "--workspace", ref, "--action", "unpin"], check=False)
    except CmuxError:
        pass
    run(["close-workspace", "--workspace", ref])


def close_surface(workspace_ref: str, surface_ref: str) -> None:
    """Close one surface (pane) of a workspace; the workspace itself stays open."""
    run(["close-surface", "--surface", surface_ref, "--workspace", workspace_ref])


def _workspace_ref_of_surface(surface_ref: str) -> str:
    for workspace in tree():
        if any(surface.ref == surface_ref for surface in workspace.surfaces):
            return workspace.ref
    raise CmuxError(f"no cmux workspace contains surface {surface_ref}")


def send_text(surface_ref: str, text: str) -> None:
    """Type `text` into a terminal surface (no Enter)."""
    # The rule is `config.typeable` (shared with the handoff command's check):
    # non-printable characters reach the terminal as control keys, and cmux
    # `send` turns the escapes `\n`, `\r` and `\t` into keys, so backslash is
    # refused too. Checked before any cmux call, so nothing at all is run.
    if not text:
        raise ValueError("text sent to cmux may not be empty")
    if not config.typeable(text):
        raise ValueError("text sent to cmux may contain only printable characters and no backslash")
    workspace_ref = _workspace_ref_of_surface(surface_ref)
    run(["send", "--workspace", workspace_ref, "--surface", surface_ref, "--", text])


def send_key(surface_ref: str, key: str) -> None:
    """Press `key` (for example `enter`) in a terminal surface."""
    workspace_ref = _workspace_ref_of_surface(surface_ref)
    run(["send-key", "--workspace", workspace_ref, "--surface", surface_ref, key])


def sidebar_status(workspace_ref: str) -> dict[str, str]:
    """The sidebar status entries of a workspace, as key → value."""
    statuses: dict[str, str] = {}
    in_statuses = False
    for line in run(["sidebar-state", "--workspace", workspace_ref]).splitlines():
        indented = line[:1].isspace()
        if not indented:
            in_statuses = line.startswith("status_count=")
            continue
        if in_statuses and "=" in line:
            key, value = line.strip().split("=", 1)
            statuses[key] = value.split(" icon=", 1)[0]
    return statuses


def strip_leading_marks(text: str) -> str:
    """`text` from its first letter or digit on; empty when it has none.

    Drops a title's spinner glyph and the Markdown marks (`- `, `## `, `**`)
    that free text often starts with. Marks later in the text are kept.
    """
    start = next((index for index, char in enumerate(text) if char.isalnum()), len(text))
    return text[start:]


def clean_title(raw: str | None) -> str | None:
    """A surface title fit to show as a session name, or None if it says nothing."""
    if raw is None or not raw.strip():
        return None
    title = raw.strip()
    if title.startswith(_PATH_PREFIXES):
        return None
    title = strip_leading_marks(title).strip()
    if not title or title.lower() in _BARE_PROGRAMS:
        return None
    return title


def close_ephemeral_launcher() -> None:
    """Close the temporary workspace this command was launched in, if it is one."""
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID")
    if os.environ.get("CMUX_WORK_EPHEMERAL") != "1" or not workspace_id:
        return
    try:
        close_workspace(workspace_id)
    except CmuxError:
        pass
