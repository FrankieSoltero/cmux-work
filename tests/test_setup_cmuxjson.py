import dataclasses
import json

import pytest

from cmuxwork.setup import cmuxjson
from cmuxwork.setup.cmuxjson import Edit
from cmuxwork.setup.common import repo_root

CWD = "~/Desktop/Code"


def _two_keys(cwd: str) -> dict:
    """The two keys an insert adds, as `snippet` gives them."""
    return {"terminal": cmuxjson.snippet(cwd)["terminal"],
            "commands": cmuxjson.snippet(cwd)["commands"]}


def _added_lines(original: str, new: str) -> list[str]:
    """The lines of `new` that are not in `original`, assuming `new` only inserted a block.

    Also checks that every other line of `original` is still there, in order,
    unchanged except that the `schemaVersion` line may have gained a comma.
    """
    # Split at `\n` only, as the file does: `splitlines` also breaks at U+2028.
    old_lines = original.split("\n")
    new_lines = new.split("\n")
    anchor = next(i for i, line in enumerate(old_lines) if '"schemaVersion"' in line)
    assert new_lines[:anchor] == old_lines[:anchor]
    old_anchor, new_anchor = old_lines[anchor], new_lines[anchor]
    assert new_anchor == old_anchor or new_anchor.replace(",", "", 1) == old_anchor
    tail = len(old_lines) - anchor - 1
    assert new_lines[len(new_lines) - tail:] == old_lines[anchor + 1:]
    return new_lines[anchor + 1:len(new_lines) - tail]


def _assert_insert_keeps_the_file(text: str, cwd: str = CWD) -> Edit:
    edit = cmuxjson.plan_edit(text, cwd)
    assert edit.kind == "insert"
    _added_lines(text, edit.new_text)
    assert cmuxjson.parse_jsonc(edit.new_text) == {**cmuxjson.parse_jsonc(text), **_two_keys(cwd)}
    return edit


TEMPLATE = """{
  // cmux configuration. Uncomment a line to change a setting.
  "schemaVersion": 1,
  // "fontSize": 13,
  /* "theme": "dark", */
  "app": { "confirmQuit": false }
}
"""


# --- constants and types ----------------------------------------------------------


def test_entry_names_are_the_three_palette_entries():
    assert cmuxjson.ENTRY_NAMES == ("New session", "Stop project", "Home board")


def test_edit_is_a_frozen_dataclass():
    edit = Edit("present", None, "x")
    assert (edit.kind, edit.new_text, edit.reason) == ("present", None, "x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        edit.kind = "create"


# --- parse_jsonc ------------------------------------------------------------------


def test_parse_jsonc_drops_comments_and_trailing_commas_and_keeps_strings():
    text = r"""{
  // a line comment
  "url": "https://example.com/a//b",   // a comment after a value
  /* a block
     comment */ "glob": "src/*.py /* not a comment */",
  "quote": "say \"hi\" // still the string",
  "slash": "ends in a backslash \\",
  "list": [1, 2, 3,],
  "obj": {"a": 1, /* inside */ },
}
"""
    assert cmuxjson.parse_jsonc(text) == {
        "url": "https://example.com/a//b",
        "glob": "src/*.py /* not a comment */",
        "quote": 'say "hi" // still the string',
        "slash": "ends in a backslash \\",
        "list": [1, 2, 3],
        "obj": {"a": 1},
    }


def test_parse_jsonc_plain_json():
    assert cmuxjson.parse_jsonc('{"schemaVersion": 1}') == {"schemaVersion": 1}


@pytest.mark.parametrize("text", [
    "not json at all",
    "",
    '[{"schemaVersion": 1}]',
    '"a string"',
    '{"schemaVersion": 1} /* never closed',
    '{"a": [1,,]}',
    '{,}',
    '{"a": ' + "[" * 100_000 + "]" * 100_000 + "}",
    "{" * 100_000,
], ids=["not-json", "empty", "array", "string", "unterminated-comment",
        "double-comma", "lone-comma", "deep-nesting", "deep-unclosed"])
def test_parse_jsonc_rejects_with_value_error(text):
    with pytest.raises(ValueError):
        cmuxjson.parse_jsonc(text)


# --- snippet and manual_steps -----------------------------------------------------


def test_snippet_equals_the_documented_snippet_file():
    documented = (repo_root() / "config" / "cmux.json.snippet.jsonc").read_text(encoding="utf-8")
    assert cmuxjson.snippet("~/Desktop/Code") == cmuxjson.parse_jsonc(documented)


def test_snippet_puts_cwd_in_every_entry_and_returns_a_fresh_object():
    first = cmuxjson.snippet("~/P")
    assert [c["workspace"]["cwd"] for c in first["commands"]] == ["~/P"] * 3
    assert [c["name"] for c in first["commands"]] == list(cmuxjson.ENTRY_NAMES)
    first["commands"].clear()
    assert len(cmuxjson.snippet("~/P")["commands"]) == 3


def test_manual_steps_exact_list():
    steps = cmuxjson.manual_steps("~/P")
    json_lines = json.dumps(cmuxjson.snippet("~/P"), indent=2).splitlines()
    assert steps == [
        "back the file up first: cp ~/.config/cmux/cmux.json ~/.config/cmux/cmux.json.bak-<date>",
        "add these keys to ~/.config/cmux/cmux.json (merge them into a commands or terminal key you already have):",
        *json_lines,
        "then run: cmux config validate",
        "then run: cmux reload-config",
    ]
    assert json.loads("\n".join(steps[2:-2])) == cmuxjson.snippet("~/P")


# --- plan_edit: create, invalid, present, manual ----------------------------------


def test_plan_edit_no_file_creates_it():
    edit = cmuxjson.plan_edit(None, CWD)
    assert edit.kind == "create"
    expected = {"schemaVersion": 1, **cmuxjson.snippet(CWD)}
    assert edit.new_text == json.dumps(expected, indent=2) + "\n"
    assert list(json.loads(edit.new_text)) == ["schemaVersion", "terminal", "commands"]


@pytest.mark.parametrize("text", [
    "{ broken",
    "[]",
    '{"schemaVersion": 1 /* open',
    '{"a": ' + "[" * 100_000 + "]" * 100_000 + "}",
])
def test_plan_edit_unparsable_is_invalid(text):
    assert cmuxjson.plan_edit(text, CWD) == Edit(
        "invalid", None, "the file is not valid JSON with comments")


def test_plan_edit_all_three_entries_present():
    existing = cmuxjson.snippet("/elsewhere")
    existing["commands"].insert(1, {"name": "Someone else's entry"})
    text = json.dumps({"schemaVersion": 1, "commands": existing["commands"]}, indent=2)
    edit = cmuxjson.plan_edit("// mine\n" + text, CWD)
    assert edit.kind == "present"
    assert edit.new_text is None


@pytest.mark.parametrize("data,key", [
    ({"schemaVersion": 1, "commands": []}, "commands"),
    ({"schemaVersion": 1, "commands": [{"name": "New session"}, {"name": "Home board"}]}, "commands"),
    ({"schemaVersion": 1, "commands": {"New session": {}}}, "commands"),
    ({"schemaVersion": 1, "terminal": {"autoResumeAgentSessions": False}}, "terminal"),
    ({"schemaVersion": 1, "commands": [{"name": ["x"]}, {"name": {}}, {"name": 3}, "x"]}, "commands"),
], ids=["empty-commands", "two-of-three", "commands-not-a-list", "terminal-only", "names-not-strings"])
def test_plan_edit_foreign_keys_are_left_to_the_user(data, key):
    edit = cmuxjson.plan_edit(json.dumps(data, indent=2), CWD)
    assert edit == Edit("manual", None, f'the file already has a "{key}" key')


# --- deep nesting that the parser still accepts ------------------------------------


def _nested(kind: str, depth: int) -> str:
    """A JSON value `depth` levels deep: objects `{"a": ...}` or lists `[...]`."""
    if kind == "objects":
        return '{"a": ' * depth + "1" + "}" * depth
    return "[" * depth + "1" + "]" * depth


# How deep `json.loads` goes before it gives up depends on the machine's stack,
# so every depth in a wide range is tried rather than one chosen to be "too deep".
DEPTHS = range(10_000, 100_001, 5_000)


@pytest.mark.parametrize("kind", ["objects", "lists"])
def test_deeply_nested_files_never_raise_out_of_plan_edit(kind):
    for depth in DEPTHS:
        value = _nested(kind, depth)
        files = {
            # The insert path: the edited text is parsed and compared again.
            "insert": '{\n  "schemaVersion": 1,\n  "x": ' + value + "\n}\n",
            # The foreign-key path, with the depth inside an entry.
            "manual": '{\n  "schemaVersion": 1,\n  "commands": [{"name": "New session", "x": '
                      + value + "}]\n}\n",
            # The present path, with the depth beside the three entries.
            "present": json.dumps({"schemaVersion": 1, **cmuxjson.snippet(CWD)})[:-1]
                       + ', "x": ' + value + "}",
        }
        for path, text in files.items():
            edit = cmuxjson.plan_edit(text, CWD)
            assert edit.kind in (path, "invalid"), (kind, depth, path, edit)
            if edit.kind == "invalid":
                assert edit == Edit("invalid", None, "the file is not valid JSON with comments")


@pytest.mark.parametrize("kind", ["objects", "lists"])
def test_deeply_nested_files_parse_or_raise_value_error(kind):
    for depth in DEPTHS:
        try:
            data = cmuxjson.parse_jsonc('{"x": ' + _nested(kind, depth) + "}")
        except ValueError:
            continue
        assert list(data) == ["x"]


# --- plan_edit: insert ------------------------------------------------------------


def test_plan_edit_insert_exact_text():
    text = '{\n  "schemaVersion": 1,\n  "app": {}\n}\n'
    edit = cmuxjson.plan_edit(text, "~/P")
    block = []
    for name, value in _two_keys("~/P").items():
        block.extend(f"{json.dumps(name)}: {json.dumps(value, indent=2)}".splitlines())
    # Each key's last line closes it; a comma separates the two keys and
    # follows the block because the anchor line had one.
    lines = [f"  {line}" for line in block]
    second = next(i for i, line in enumerate(lines) if line.startswith('  "commands"'))
    lines[second - 1] += ","
    lines[-1] += ","
    assert edit.kind == "insert"
    assert edit.new_text == '{\n  "schemaVersion": 1,\n' + "\n".join(lines) + '\n  "app": {}\n}\n'


def test_plan_edit_insert_keeps_every_line_and_adds_exactly_the_two_keys():
    _assert_insert_keeps_the_file(TEMPLATE)


def test_plan_edit_insert_keeps_the_comments():
    edit = _assert_insert_keeps_the_file(TEMPLATE)
    for comment in ("  // cmux configuration. Uncomment a line to change a setting.",
                    '  // "fontSize": 13,', '  /* "theme": "dark", */'):
        assert comment in edit.new_text.splitlines()


def test_plan_edit_insert_uses_the_anchor_lines_indentation():
    text = '{\n\t"schemaVersion": 1,\n\t"app": {}\n}\n'
    edit = _assert_insert_keeps_the_file(text)
    added = _added_lines(text, edit.new_text)
    assert added[0] == '\t"terminal": {'
    assert all(line.startswith("\t") for line in added)


def test_plan_edit_insert_after_the_last_key():
    text = '{\n  "app": {},\n  "schemaVersion": 1\n}\n'
    edit = _assert_insert_keeps_the_file(text)
    lines = edit.new_text.splitlines()
    assert lines[2] == '  "schemaVersion": 1,'
    assert not _added_lines(text, edit.new_text)[-1].endswith(",")


def test_plan_edit_insert_comma_goes_before_a_trailing_comment():
    text = '{\n  // template\n  "schemaVersion": 1 // the version\n  // more template\n}\n'
    edit = _assert_insert_keeps_the_file(text)
    assert edit.new_text.splitlines()[2] == '  "schemaVersion": 1, // the version'
    assert not _added_lines(text, edit.new_text)[-1].endswith(",")


def test_plan_edit_insert_anchor_with_comma_and_comment_is_unchanged():
    text = '{\n  "schemaVersion": 1, // the version\n  "app": {}\n}\n'
    edit = _assert_insert_keeps_the_file(text)
    assert edit.new_text.splitlines()[1] == '  "schemaVersion": 1, // the version'
    assert _added_lines(text, edit.new_text)[-1].endswith(",")


def test_plan_edit_insert_keeps_crlf_line_endings():
    text = '{\r\n  "schemaVersion": 1,\r\n  "app": {}\r\n}\r\n'
    edit = _assert_insert_keeps_the_file(text)
    assert "\n" not in edit.new_text.replace("\r\n", "")


def test_plan_edit_insert_splits_lines_only_at_newlines():
    # U+2028 is not a line break in the file, so the comment it sits in must
    # stay one comment on the anchor line rather than be cut in two.
    text = '{\n  "schemaVersion": 1 // the version of the file\n}\n'
    edit = _assert_insert_keeps_the_file(text)
    assert edit.new_text.split("\n")[1] == '  "schemaVersion": 1, // the version of the file'


@pytest.mark.parametrize("text", [
    '{"schemaVersion": 1}',
    '{\n  "app": {}\n}\n',
    '{\n  "schemaVersion": 1,\n  "x": {\n    "schemaVersion": 1\n  }\n}\n',
    '{\n  "schemaVersion": 2\n}\n',
    '{\n  "schemaVersion": 1 /* the version */\n}\n',
], ids=["one-line", "no-schema-version", "two-matches", "other-version", "block-comment-after"])
def test_plan_edit_without_a_single_anchor_is_manual(text):
    assert cmuxjson.plan_edit(text, CWD) == Edit(
        "manual", None, 'cannot find a "schemaVersion" line to insert after')


@pytest.mark.parametrize("text", [
    # The only matching line is in a nested object: the keys would land there.
    '{\n  "schemaVersion": 2,\n  "x": {\n    "schemaVersion": 1\n  }\n}\n',
    # The only matching line is inside a block comment: the keys would be commented out.
    '{ "schemaVersion": 3, "app": {}\n/*\n  "schemaVersion": 1,\n*/\n}\n',
], ids=["nested", "inside-block-comment"])
def test_plan_edit_never_returns_an_insert_that_does_not_parse_as_expected(text):
    assert cmuxjson.plan_edit(text, CWD) == Edit(
        "manual", None,
        "the edited file would not hold exactly the old keys plus the two new ones")


# --- hostile cwd ------------------------------------------------------------------


HOSTILE = 'C:\\a "b"\\", "x": "\x1b[31m'


def test_hostile_cwd_in_a_created_file_stays_one_string():
    edit = cmuxjson.plan_edit(None, HOSTILE)
    assert edit.kind == "create"
    data = json.loads(edit.new_text)
    assert [c["workspace"]["cwd"] for c in data["commands"]] == [HOSTILE] * 3
    assert "\x1b" not in edit.new_text


def test_hostile_cwd_in_an_insert_stays_one_string():
    edit = _assert_insert_keeps_the_file(TEMPLATE, HOSTILE)
    data = cmuxjson.parse_jsonc(edit.new_text)
    assert [c["workspace"]["cwd"] for c in data["commands"]] == [HOSTILE] * 3


def test_hostile_cwd_in_manual_steps_stays_one_string():
    steps = cmuxjson.manual_steps(HOSTILE)
    assert json.loads("\n".join(steps[2:-2])) == cmuxjson.snippet(HOSTILE)
