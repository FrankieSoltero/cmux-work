"""Checks that the sanitized cmux fixtures recorded in Task 2 have the shape
later tasks rely on, and that no real cmux id leaked into them."""

import json
import re
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_ID = re.compile(r"^00000000-0000-0000-0000-0000000000\d\d$")


def _tree():
    return json.loads((FIXTURES / "tree.json").read_text())


def _workspaces(tree):
    return [ws for win in tree["windows"] for ws in win["workspaces"]]


def _panes(tree):
    return [pane for ws in _workspaces(tree) for pane in ws["panes"]]


def _ids(node):
    """Yield every value stored under an "id" key anywhere in the tree."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "id":
                yield value
            else:
                yield from _ids(value)
    elif isinstance(node, list):
        for item in node:
            yield from _ids(item)


def test_tree_fixture_parses_as_json():
    assert isinstance(_tree(), dict)


def test_tree_fixture_has_at_least_two_workspaces():
    assert len(_workspaces(_tree())) >= 2


def test_tree_fixture_has_a_workspace_with_two_panes():
    assert any(len(ws["panes"]) == 2 for ws in _workspaces(_tree()))


def test_tree_fixture_has_a_pane_with_two_surfaces():
    assert any(len(pane["surfaces"]) == 2 for pane in _panes(_tree()))


def test_tree_fixture_ids_are_all_fake():
    ids = list(_ids(_tree()))
    assert ids, "tree fixture holds no ids at all"
    for value in ids:
        assert FAKE_ID.match(value), value


def test_sidebar_state_fixture_has_status_count_line():
    text = (FIXTURES / "sidebar_state.txt").read_text()
    assert any(line.startswith("status_count=") for line in text.splitlines())
