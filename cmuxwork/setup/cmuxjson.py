"""Working out how to add the palette entries to cmux's `cmux.json` (spec D7, steps 2 to 4).

This module only turns text into text: it reads and writes no file and runs
no command. The caller reads the file, asks `plan_edit` what to do with it,
and writes (or prints) the result.

The file is JSON with comments, and the comments matter: a fresh cmux.json is
mostly commented-out settings the user may want later. So an existing file is
never re-serialised. The two keys are inserted as text after the
`"schemaVersion"` line, and the result is parsed again before it is returned:
an edit that does not parse to the original plus exactly the two keys is never
handed out, whatever the file looked like.
"""
import json
import re
from dataclasses import dataclass

# The `name` of each palette entry setup adds, in the order they appear.
ENTRY_NAMES = ("New session", "Stop project", "Home board")

# The `cmux-work` subcommand each entry runs, by entry name, and the words the
# palette matches it on. `config/cmux.json.snippet.jsonc` is the documented
# copy; a test keeps the two equal.
_ENTRIES = (
    ("New session", ("project", "claude", "open"), "pick"),
    ("Stop project", ("handoff", "park", "close"), "stop"),
    ("Home board", ("status", "board"), "home"),
)

# A line that holds only the top-level schema version (optionally with a
# comma and a line comment), the one place a key can be inserted as text
# without understanding the rest of the file.
_ANCHOR = re.compile(r'^\s*"schemaVersion"\s*:\s*1\s*,?\s*(//.*)?$')
# The same line split at the end of the `1`, so a comma can go right after it.
_ANCHOR_VALUE = re.compile(r'^(\s*"schemaVersion"\s*:\s*1)(.*)$')

_INVALID = "the file is not valid JSON with comments"
_NO_ANCHOR = 'cannot find a "schemaVersion" line to insert after'
_UNEXPECTED = "the edited file would not hold exactly the old keys plus the two new ones"


@dataclass(frozen=True)
class Edit:
    """What to do with cmux.json.

    `kind` is one of:
    - `create`: there is no file; write `new_text` as the new file.
    - `insert`: write `new_text` over the file (the old text plus two keys).
    - `present`: the three entries are already there; change nothing.
    - `manual`: setup must not edit this file; `reason` says why, and the
      user is shown `manual_steps`.
    - `invalid`: the file cannot be parsed; change nothing.
    `new_text` is None for every kind but `create` and `insert`.
    """
    kind: str
    new_text: str | None
    reason: str


def parse_jsonc(text: str) -> dict:
    """The object in `text`, a JSON document that may hold comments and trailing commas.

    `//` and `/* */` comments are dropped and so is a comma that is directly
    followed by `}` or `]`; text inside strings is left exactly as it is.
    Anything else that is not a JSON object raises `ValueError`, including
    nesting too deep for the parser (which would otherwise raise
    `RecursionError`).
    """
    plain = _strip_comments_and_trailing_commas(text)
    try:
        data = json.loads(plain)
    except RecursionError:
        raise ValueError("the JSON is nested too deeply") from None
    if not isinstance(data, dict):
        raise ValueError("the JSON is not an object")
    return data


def _strip_comments_and_trailing_commas(text: str) -> str:
    """`text` with comments replaced by a space and trailing commas by a space.

    One pass that steps over strings whole, so a `//`, `/*` or comma inside a
    string is never touched. Iterative, so deep nesting cannot exhaust the
    stack here. Raises `ValueError` for a block comment that never closes.
    """
    out: list[str] = []
    pending_comma = -1      # index in `out` of a comma that may yet be trailing
    last = ""               # the last character that was not whitespace or comment
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)   # past the closing quote; an unclosed string is left to json
            out.append(text[i:j])
            pending_comma, last, i = -1, '"', j
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end   # keep the newline itself
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                raise ValueError("a /* comment is never closed")
            out.append(" ")
            i = end + 2
        elif ch.isspace():
            out.append(ch)
            i += 1
        else:
            if ch in "}]" and pending_comma >= 0:
                out[pending_comma] = " "
            # A comma right after `[`, `{` or another comma is an error the
            # JSON parser should still see, so only a comma after a value
            # may be dropped.
            pending_comma = len(out) if ch == "," and last not in "[{," else -1
            out.append(ch)
            last = ch
            i += 1
    return "".join(out)


def snippet(cwd: str) -> dict:
    """The `terminal` and `commands` keys setup adds, with every entry starting in `cwd`.

    A new object on every call, so the caller may change it freely.
    """
    commands = []
    for name, keywords, subcommand in _ENTRIES:
        commands.append({
            "name": name,
            "keywords": list(keywords),
            "workspace": {
                "name": name,
                "cwd": cwd,
                "layout": {"pane": {"surfaces": [{
                    "type": "terminal",
                    "command": f"CMUX_WORK_EPHEMERAL=1 $HOME/.local/bin/cmux-work {subcommand}",
                }]}},
            },
        })
    return {"terminal": {"autoResumeAgentSessions": True}, "commands": commands}


def manual_steps(cwd: str) -> list[str]:
    """The steps a user follows to add the entries by hand, one printed line per item.

    The snippet is written with `json.dumps`, so whatever `cwd` holds stays
    inside its string and control characters come out escaped.
    """
    return [
        "back the file up first: cp ~/.config/cmux/cmux.json ~/.config/cmux/cmux.json.bak-<date>",
        "add these keys to ~/.config/cmux/cmux.json (merge them into a commands or terminal key you already have):",
        *json.dumps(snippet(cwd), indent=2).splitlines(),
        "then run: cmux config validate",
        "then run: cmux reload-config",
    ]


def plan_edit(text: str | None, cwd: str) -> Edit:
    """What to do with cmux.json, whose current text is `text` (None when there is no file).

    The checks run in this order: no file, unparsable, entries already there,
    a `commands` or `terminal` key that is not ours, and then the insert,
    which needs exactly one line holding `"schemaVersion": 1` and must parse
    back to the original plus the two keys.
    """
    if text is None:
        created = {"schemaVersion": 1, **snippet(cwd)}
        return Edit("create", json.dumps(created, indent=2) + "\n", "the file does not exist")
    try:
        data = parse_jsonc(text)
    except ValueError:
        return Edit("invalid", None, _INVALID)
    if _has_all_entries(data):
        return Edit("present", None, "the palette entries are already there")
    for key in ("commands", "terminal"):
        if key in data:
            return Edit("manual", None, f'the file already has a "{key}" key')
    new_text = _insert_after_anchor(text, cwd)
    if new_text is None:
        return Edit("manual", None, _NO_ANCHOR)
    try:
        edited = parse_jsonc(new_text)
    except ValueError:
        return Edit("manual", None, _UNEXPECTED)
    try:
        unexpected = edited != {**data, **snippet(cwd)}
    except RecursionError:
        # `json.loads` can accept nesting deeper than `==` can then walk, so
        # the comparison may run out of stack where the parse did not. Such a
        # file is reported as unparsable, as it would be a little deeper.
        return Edit("invalid", None, _INVALID)
    if unexpected:
        return Edit("manual", None, _UNEXPECTED)
    return Edit("insert", new_text, 'the entries go after the "schemaVersion" line')


def _has_all_entries(data: dict) -> bool:
    """True when `commands` is a list holding an object named for each of `ENTRY_NAMES`."""
    commands = data.get("commands")
    if not isinstance(commands, list):
        return False
    # Only string names count: a list or object there could not go in a set,
    # and cannot be one of ours anyway.
    names = {entry["name"] for entry in commands
             if isinstance(entry, dict) and isinstance(entry.get("name"), str)}
    return all(name in names for name in ENTRY_NAMES)


def _insert_after_anchor(text: str, cwd: str) -> str | None:
    """`text` with the two keys added as lines after its one `"schemaVersion": 1` line.

    None when no line, or more than one, matches. The added lines take the
    anchor line's indentation and line ending. The anchor line gains a comma
    right after the `1` if it had none (so before any trailing comment); the
    added block ends in a comma only if the anchor line already had one,
    because then more keys follow it.
    """
    # Split on `\n` alone: `str.splitlines` also splits on characters such as
    # U+2028 that JSON allows inside a string.
    lines = text.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    matches = [i for i, line in enumerate(lines) if _ANCHOR.match(_body(line))]
    if len(matches) != 1:
        return None
    index = matches[0]
    line = lines[index]
    body = _body(line)
    ending = line[len(body):] or "\n"
    value, rest = _ANCHOR_VALUE.match(body).groups()
    had_comma = rest.lstrip().startswith(",")
    anchor = body if had_comma else f"{value},{rest}"
    indent = body[:len(body) - len(body.lstrip())]

    block: list[str] = []
    keys = snippet(cwd)
    for position, (key, val) in enumerate(keys.items()):
        key_lines = f"{json.dumps(key)}: {json.dumps(val, indent=2)}".splitlines()
        if position < len(keys) - 1 or had_comma:
            key_lines[-1] += ","
        block.extend(indent + key_line + ending for key_line in key_lines)
    return "".join(lines[:index] + [anchor + ending] + block + lines[index + 1:])


def _body(line: str) -> str:
    """`line` without its line ending (`\\n` or `\\r\\n`)."""
    if line.endswith("\r\n"):
        return line[:-2]
    return line[:-1] if line.endswith("\n") else line
