"""Repository hygiene checks over every tracked file.

Three rules, each a pure helper that takes data and returns a list of
problems (empty when the rule holds):

- paths: no tracked text file holds a `/Users/<name>` home path, except the
  invented names `synthetic`, `u` and `x` that tests and examples use;
- references: every relative mention of `Docs/<name>.md` (or, from a
  subfolder, `../Docs/<name>.md`) names a tracked file;
- license: `LICENSE` is tracked and its first line is exactly `MIT License`.

The real-tree tests list files with `git ls-files` run in the repository root
found from this file's path; outside a git checkout of this repository (a
source archive, no git) they are skipped. Each rule also has seeded tests that feed its
helper a bad input, so every rule is shown to be able to fail. The seeded
strings are assembled from parts, so this file does not trip its own rules.
"""
import functools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GIT_TIMEOUT_SECONDS = 30
# Why the real-tree tests are skipped when this folder's tracked files cannot be listed.
NOT_A_CHECKOUT = "not a git checkout: cannot list tracked files"
# Git variables that would point `git ls-files` at another repository or index.
_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")

ALLOWED_USER_NAMES = frozenset({"synthetic", "u", "x"})
LICENSE_PATH = "LICENSE"
LICENSE_FIRST_LINE = "MIT License"

# `/Users/` followed by the next path component.
_USER_PATH = re.compile(r"/Users/([A-Za-z0-9._-]+)")
# A relative `Docs/<name>.md` mention, written either from the repository root
# or from a subfolder as `../Docs/<name>.md`; group 1 is the repository path.
# The lookbehind leaves out any mention with something path-like right before
# it (a directory component, `~`, `.`, `-` or a word character), such as
# `<path>/Docs/x.md`, `~/y/Docs/x.md` or `foo/../Docs/x.md`: those name a
# folder other than this repository's root. The name is one path component
# holding `.md`; any further `.ext` suffixes stay in the captured path (a
# `<name>.md.bak` mention is checked as itself, never as `<name>.md`), and a
# sentence's closing `.` stays out.
_DOCS_MENTION = re.compile(r"(?<![\w./~-])(?:\.\./)?(Docs/[\w.-]+\.md(?:\.[\w-]+)*)(?![\w-])")
# The one mention the references rule exempts, matched exactly. It is a file in
# a session's own project that the session instructions name (a worker is told
# not to commit it), not a document of this repository.
EXEMPT_DOCS_MENTION = "Docs/HANDOFF.md"


# --- pure helpers -------------------------------------------------------------


def user_path_problems(files: Iterable[tuple[str, str]]) -> list[str]:
    """One problem per line holding a `/Users/<name>` path outside the invented set."""
    problems = []
    for path, text in files:
        for lineno, line in enumerate(text.splitlines(), start=1):
            # A closing full stop is punctuation, not part of the name.
            if any(m.group(1).rstrip(".") not in ALLOWED_USER_NAMES for m in _USER_PATH.finditer(line)):
                # The matched name is left out of the message on purpose: it may be private.
                problems.append(f"{path}:{lineno}: home path of a user outside {sorted(ALLOWED_USER_NAMES)}")
    return problems


def docs_reference_problems(files: Iterable[tuple[str, str]], tracked: set[str]) -> list[str]:
    """One problem per relative `Docs/<name>.md` mention that is not a tracked file.

    A `../Docs/<name>.md` mention is checked as `Docs/<name>.md`; the problem
    quotes the mention as written. `EXEMPT_DOCS_MENTION` is never reported, in
    either form; only that exact path is exempt.
    """
    problems = []
    for path, text in files:
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in _DOCS_MENTION.finditer(line):
                target = match.group(1)
                if target != EXEMPT_DOCS_MENTION and target not in tracked:
                    problems.append(f"{path}:{lineno}: mentions {match.group(0)}, which is not a tracked file")
    return problems


def license_problems(tracked: set[str], license_text: str | None) -> list[str]:
    """Problems with `LICENSE`: not tracked, missing, or a first line other than `MIT License`."""
    if LICENSE_PATH not in tracked:
        return [f"{LICENSE_PATH} is not tracked"]
    if license_text is None:
        return [f"{LICENSE_PATH} is tracked but cannot be read as UTF-8 text"]
    first_line = license_text.splitlines()[0] if license_text else ""
    if first_line != LICENSE_FIRST_LINE:
        return [f"{LICENSE_PATH} does not start with the line {LICENSE_FIRST_LINE!r}"]
    return []


# --- reading the real tree ----------------------------------------------------


def run_git(root: Path, *args: str) -> bytes:
    """Standard output of `git <args>` run in `root`; raises when git fails or cannot start."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        capture_output=True,
        check=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    return result.stdout


def tracked_paths(root: Path = REPO_ROOT) -> set[str]:
    """Repository-relative paths that `git ls-files` lists in `root`.

    Skips the calling test with `NOT_A_CHECKOUT` when git fails or cannot
    start, or when `root` is not the top folder of its repository (a source
    archive unpacked inside an unrelated repository must not have that
    repository's files checked).
    """
    try:
        top = run_git(root, "rev-parse", "--show-toplevel").removesuffix(b"\n")
        listing = run_git(root, "ls-files", "-z")
    except (subprocess.SubprocessError, OSError):
        pytest.skip(NOT_A_CHECKOUT)
    if Path(os.fsdecode(top)).resolve() != root.resolve():
        pytest.skip(NOT_A_CHECKOUT)
    return {os.fsdecode(p) for p in listing.split(b"\0") if p}


def read_text(root: Path, path: str) -> str | None:
    """The file's text, or None when it is missing, not a file, or not valid UTF-8."""
    try:
        return (root / path).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def tracked_text_files(root: Path, tracked: set[str]) -> list[tuple[str, str]]:
    """`(path, text)` for every tracked file that reads as UTF-8 text."""
    files = []
    for path in sorted(tracked):
        text = read_text(root, path)
        if text is not None:
            files.append((path, text))
    return files


@functools.cache
def real_tree() -> tuple[frozenset[str], tuple[tuple[str, str], ...]]:
    """The tracked paths and the tracked text files of this repository, read once.

    The tests below call this rather than taking fixtures, so a failure shows
    only the problem lines, never the files' text.
    """
    paths = tracked_paths()
    return frozenset(paths), tuple(tracked_text_files(REPO_ROOT, paths))


# --- the real tree --------------------------------------------------------------


def test_listing_finds_the_repository():
    # Guards the tests below against a vacuous pass on an empty listing.
    paths, files = real_tree()
    assert {"pyproject.toml", "README.md", "tests/test_repo_hygiene.py"} <= paths
    assert "pyproject.toml" in {path for path, _ in files}


def test_tracked_files_hold_no_real_home_path():
    _, files = real_tree()
    assert user_path_problems(files) == []


def test_docs_mentions_name_tracked_files():
    paths, files = real_tree()
    assert docs_reference_problems(files, set(paths)) == []


def test_license_is_tracked_and_mit():
    paths, _ = real_tree()
    assert license_problems(set(paths), read_text(REPO_ROOT, LICENSE_PATH)) == []


# --- each rule can fail -----------------------------------------------------------

# Assembled from parts so this file holds neither a home path nor a Docs mention.
_HOME_ROOT = "/" + "Users"
_DOCS = "Do" + "cs"


def test_paths_rule_reports_a_home_path_outside_the_invented_set():
    files = [
        ("notes.md", f"line one\nsee {_HOME_ROOT}/jdoe/project for details\n"),
        ("clean.py", f"ROOT = '{_HOME_ROOT}/synthetic/code'\n"),
    ]
    problems = user_path_problems(files)
    assert len(problems) == 1
    assert problems[0].startswith("notes.md:2:")
    assert "jdoe" not in problems[0]


def test_paths_rule_allows_only_the_invented_names():
    allowed = "\n".join(f"{_HOME_ROOT}/{name}/a" for name in ("synthetic", "u", "x"))
    assert user_path_problems([("ok.txt", allowed)]) == []
    # A name that only starts with an invented one is still reported.
    assert user_path_problems([("bad.txt", f"{_HOME_ROOT}/xavier/a")]) == ["bad.txt:1: home path of a user outside ['synthetic', 'u', 'x']"]


def test_references_rule_reports_a_mention_of_an_untracked_doc():
    files = [("README.md", f"intro\nas `{_DOCS}/missing.md` records\n")]
    problems = docs_reference_problems(files, tracked={"README.md", f"{_DOCS}/present.md"})
    assert problems == [f"README.md:2: mentions {_DOCS}/missing.md, which is not a tracked file"]


def test_references_rule_ignores_the_session_handoff_file():
    text = f"never commit `{EXEMPT_DOCS_MENTION}` in the project\n"
    assert docs_reference_problems([("prompt.md", text)], tracked=set()) == []


def test_references_rule_still_reports_another_doc_next_to_the_handoff_file():
    text = f"`{EXEMPT_DOCS_MENTION}` and `{_DOCS}/missing.md`\n"
    problems = docs_reference_problems([("prompt.md", text)], tracked=set())
    assert problems == [f"prompt.md:1: mentions {_DOCS}/missing.md, which is not a tracked file"]


@pytest.mark.parametrize("name", ["HANDOFFS.md", "HANDOFF2.md", "handoff.md", "HANDOFF.md.bak"])
def test_references_rule_reports_near_misses_of_the_handoff_file(name):
    problems = docs_reference_problems([("prompt.md", f"see `{_DOCS}/{name}`\n")], tracked=set())
    assert problems == [f"prompt.md:1: mentions {_DOCS}/{name}, which is not a tracked file"]


def test_references_rule_accepts_tracked_docs_and_ignores_other_folders():
    text = "\n".join([
        f"see `{_DOCS}/present.md`",          # tracked: fine
        f"`~/Code/{_DOCS}/plans/elsewhere.md`",  # another folder: outside the rule
        f"`~/{_DOCS}/elsewhere.md`",           # home folder: outside the rule
        f"`<path>/{_DOCS}/HANDOFF.md`",        # a directory before it: outside the rule
        f"`$HOME/{_DOCS}/elsewhere.md`",       # a variable before it: outside the rule
        f"`foo/../{_DOCS}/elsewhere.md`",      # `..` after a directory: outside the rule
    ])
    assert docs_reference_problems([("a.md", text)], tracked={f"{_DOCS}/present.md"}) == []


def test_paths_rule_reads_a_closing_full_stop_as_punctuation():
    text = f"under {_HOME_ROOT}/x.\nand under {_HOME_ROOT}/u.\n"
    assert user_path_problems([("ok.md", text)]) == []
    # A dot inside the name makes it another name.
    assert user_path_problems([("bad.md", f"see {_HOME_ROOT}/x.y\n")]) == ["bad.md:1: home path of a user outside ['synthetic', 'u', 'x']"]


def test_references_rule_checks_a_mention_from_a_subfolder():
    text = "\n".join([
        f"see `../{_DOCS}/present.md`",     # tracked: fine
        f"see `../{_DOCS}/missing.md`",     # untracked: reported
        f"see `../{EXEMPT_DOCS_MENTION}`",  # the exempt name: ignored here too
        f"see `foo/{_DOCS}/missing.md`",    # another folder: outside the rule
    ])
    problems = docs_reference_problems([("config/README.md", text)], tracked={f"{_DOCS}/present.md"})
    assert problems == [f"config/README.md:2: mentions ../{_DOCS}/missing.md, which is not a tracked file"]


# --- outside a git checkout ---------------------------------------------------------

_THIS_MODULE = sys.modules[__name__]


def _skip_reason(call) -> str:
    """The reason `call()` skips with; fails the test when it does not skip."""
    with pytest.raises(pytest.skip.Exception) as skipped:
        call()
    return skipped.value.msg


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(128, ["git", "ls-files"]),
    FileNotFoundError("git"),
    subprocess.TimeoutExpired(["git", "ls-files"], GIT_TIMEOUT_SECONDS),
    PermissionError("git"),
])
def test_listing_skips_when_git_cannot_list_files(monkeypatch, error):
    def failing_git(root, *args):
        raise error

    monkeypatch.setattr(_THIS_MODULE, "run_git", failing_git)
    assert _skip_reason(lambda: tracked_paths(REPO_ROOT)) == NOT_A_CHECKOUT


def test_listing_skips_in_a_folder_with_no_git(tmp_path):
    assert _skip_reason(lambda: tracked_paths(tmp_path)) == NOT_A_CHECKOUT


def test_listing_skips_inside_another_repository(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    other = tmp_path / "other"
    unpacked = other / "unpacked-archive"
    unpacked.mkdir(parents=True)
    run_git(other, "init", "-q")
    (other / "theirs.txt").write_text("not ours\n")
    run_git(other, "add", "theirs.txt")
    assert _skip_reason(lambda: tracked_paths(unpacked)) == NOT_A_CHECKOUT


def test_seeded_checks_do_not_run_git(monkeypatch):
    def no_subprocess(*args, **kwargs):
        raise AssertionError("the seeded checks must not run a program")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    monkeypatch.setattr(_THIS_MODULE, "run_git", no_subprocess)
    test_paths_rule_reports_a_home_path_outside_the_invented_set()
    test_references_rule_reports_a_mention_of_an_untracked_doc()
    test_references_rule_checks_a_mention_from_a_subfolder()
    test_license_rule_reports_missing_untracked_or_wrong_license()


def test_license_rule_reports_missing_untracked_or_wrong_license():
    assert license_problems(set(), None) == ["LICENSE is not tracked"]
    assert license_problems({"LICENSE"}, None) == ["LICENSE is tracked but cannot be read as UTF-8 text"]
    assert license_problems({"LICENSE"}, "Apache License\n") == ["LICENSE does not start with the line 'MIT License'"]
    assert license_problems({"LICENSE"}, "") == ["LICENSE does not start with the line 'MIT License'"]
    assert license_problems({"LICENSE"}, "MIT License\n\nCopyright (c) 2026 Someone\n") == []
