"""The master's and project sessions' standing instructions and the master's settings.

Each instruction rule is one Markdown bullet on one line. A behavior row of the
plan is covered when one bullet holds every phrase listed for it, its token
first.
"""
import json
import re
from pathlib import Path

import pytest

from cmuxwork import config

MAX_LINES = 120


def _path(name: str) -> Path:
    return config.prompts_dir() / name


def _rules(name: str) -> list[str]:
    """Every bullet of an instruction file, one rule per line."""
    lines = _path(name).read_text(encoding="utf-8").splitlines()
    return [line[2:] for line in lines if line.startswith("- ")]


def _settings() -> dict:
    return json.loads(_path(config.MASTER_SETTINGS_FILE).read_text(encoding="utf-8"))


# --- settings --------------------------------------------------------------------

ALLOW = {
    "Bash(work-status:*)",
    "Bash(cmux-work watch:*)",
    "Bash(env -u CMUX_WORK_EPHEMERAL cmux-work:*)",
    "Bash(cmux notify:*)",
    "Bash(cmux tree:*)",
    "ListAgents",
    "SendMessage",
}
ASK = {
    "Bash(env -u CMUX_WORK_EPHEMERAL cmux-work forget:*)",
    "Bash(env -u CMUX_WORK_EPHEMERAL cmux-work stop --force*)",
    "Bash(env -u CMUX_WORK_EPHEMERAL cmux-work stop * --force*)",
    "Bash(cmux-work forget:*)",
    "Bash(cmux-work stop --force*)",
    "Bash(cmux-work stop * --force*)",
}
DENY = {
    "Bash(cmux send:*)",
    "Bash(cmux send-key:*)",
    "Bash(cmux close-workspace:*)",
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git reset:*)",
    "Bash(git checkout:*)",
    "Bash(git merge:*)",
    "Bash(git rebase:*)",
    "Bash(git stash:*)",
    "Bash(git add:*)",
    "Bash(git rm:*)",
    "Bash(git clean:*)",
    "Bash(git restore:*)",
    "Bash(git -C:*)",
    # Final review item 3: worktrees, branches and worker panes are within the
    # master's reach, so the commands that change or remove them are denied.
    "Bash(git worktree:*)",
    "Bash(git branch:*)",
    "Bash(git switch:*)",
    "Bash(git cherry-pick:*)",
    "Bash(git revert:*)",
    "Bash(git pull:*)",
    "Bash(git update-ref:*)",
    "Bash(cmux close-surface:*)",
    "Write",
    "Edit",
    "NotebookEdit",
}


def _keys_anywhere(value) -> set[str]:
    """Every key of every object nested anywhere in `value`."""
    if isinstance(value, dict):
        return set(value).union(*(_keys_anywhere(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_keys_anywhere(v) for v in value))
    return set()


def test_settings_set_no_mode():
    # Spec Revision 4: the master is started in auto mode; its settings set no mode.
    assert "defaultMode" not in _keys_anywhere(_settings())
    assert "defaultMode" not in _path(config.MASTER_SETTINGS_FILE).read_text(encoding="utf-8")


def test_settings_valid():
    permissions = _settings()["permissions"]
    for key, expected in (("allow", ALLOW), ("ask", ASK), ("deny", DENY)):
        rules = permissions[key]
        assert isinstance(rules, list), key
        assert all(isinstance(rule, str) for rule in rules), key
        assert len(rules) == len(set(rules)), key
        assert set(rules) == expected, key


def test_settings_no_bare_monitor_rule():
    permissions = _settings()["permissions"]
    for key in ("allow", "ask", "deny"):
        assert "Monitor" not in permissions[key], key


def test_settings_only_the_permissions_key():
    settings = _settings()
    assert set(settings) == {"permissions"}
    assert set(settings["permissions"]) == {"allow", "ask", "deny"}


def _first_match(rules: list[str], command: str) -> str | None:
    """Which list decides `command`: deny, then ask, then allow (Claude Code's order)."""

    def matches(rule: str) -> bool:
        inner = re.fullmatch(r"Bash\((.*)\)", rule)
        if not inner:
            return False
        pattern = inner.group(1)
        if pattern.endswith(":*"):
            prefix = pattern[:-2]
            return command == prefix or command.startswith(prefix + " ")
        regex = ".*".join(re.escape(part) for part in pattern.split("*"))
        return re.fullmatch(regex, command) is not None

    return next((rule for rule in rules if matches(rule)), None)


@pytest.mark.parametrize(
    "command,decided_by",
    [
        ("env -u CMUX_WORK_EPHEMERAL cmux-work forget myproj", "ask"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop --force myproj", "ask"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop myproj --force", "ask"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work myproj", "allow"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop myproj", "allow"),
        ("cmux-work watch", "allow"),
        ("cmux-work watch --wait", "allow"),
        ("cmux notify --title p --body x", "allow"),
        ("work-status --json", "allow"),
        ("cmux send --workspace w -- hi", "deny"),
        ("git push origin main", "deny"),
        ("cmux-work forget x", "ask"),
        ("cmux-work stop x --force", "ask"),
        ("cmux-work stop --force x", "ask"),
        ("git -C /r commit -m x", "deny"),
    ],
)
def test_settings_forget_and_forced_stop_ask(command, decided_by):
    permissions = _settings()["permissions"]
    for key in ("deny", "ask", "allow"):
        if _first_match(permissions[key], command):
            assert key == decided_by, (command, key)
            return
    pytest.fail(f"no rule decides {command!r}")


@pytest.mark.parametrize(
    "command,decided_by",
    [
        # The worker commands the master is told to run fall under the existing
        # lists unchanged: `add` is allowed, `--worker` is not a forced stop.
        ("env -u CMUX_WORK_EPHEMERAL cmux-work add myproj", "allow"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop myproj --worker w1", "allow"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop myproj --worker w1 --force", "ask"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop --force myproj --worker w1", "ask"),
    ],
)
def test_ms_settings_worker_commands(command, decided_by):
    permissions = _settings()["permissions"]
    for key in ("deny", "ask", "allow"):
        if _first_match(permissions[key], command):
            assert key == decided_by, (command, key)
            return
    pytest.fail(f"no rule decides {command!r}")


def test_ms_settings_deny_list_has_26_rules():
    assert len(_settings()["permissions"]["deny"]) == 26


@pytest.mark.parametrize(
    "command,decided_by",
    [
        # Final review item 3: removing worktrees or branches and closing a pane
        # are denied; adding a worker and stopping one stay allowed.
        ("git worktree remove x", "deny"),
        ("git branch -D x", "deny"),
        ("cmux close-surface --surface s --workspace w", "deny"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work add p", "allow"),
        ("env -u CMUX_WORK_EPHEMERAL cmux-work stop p --worker w1", "allow"),
    ],
)
def test_ms_settings_worktrees_branches_and_panes(command, decided_by):
    permissions = _settings()["permissions"]
    for key in ("deny", "ask", "allow"):
        if _first_match(permissions[key], command):
            assert key == decided_by, (command, key)
            return
    pytest.fail(f"no rule decides {command!r}")


@pytest.mark.parametrize("command", ["cmux-work stop x", "cmux-work x"])
def test_settings_plain_bare_open_and_stop_are_neither_asked_nor_denied(command):
    # The bare-spelling ask rules catch only forget and forced stops.
    permissions = _settings()["permissions"]
    assert _first_match(permissions["ask"], command) is None
    assert _first_match(permissions["deny"], command) is None


# --- shape and privacy -------------------------------------------------------------

INSTRUCTION_FILES = [config.MASTER_INSTRUCTION_FILE, config.PROJECT_INSTRUCTION_FILE]
ALL_FILES = INSTRUCTION_FILES + [config.MASTER_SETTINGS_FILE]
SAMPLE_PROJECTS = ["demo_skill", "ledger-service", "Planning_Budgets_tool", "sample-plugins", "sparkUp"]


@pytest.mark.parametrize("name", INSTRUCTION_FILES)
def test_instruction_file_shape(name):
    text = _path(name).read_text(encoding="utf-8")
    assert len(text.splitlines()) <= MAX_LINES
    assert text.endswith("\n")
    assert len(_rules(name)) >= 5


@pytest.mark.parametrize("name", INSTRUCTION_FILES)
def test_instruction_file_names_no_real_project(name):
    text = _path(name).read_text(encoding="utf-8").lower()
    for project in SAMPLE_PROJECTS:
        assert project.lower() not in text, project


@pytest.mark.parametrize("name", ALL_FILES)
def test_no_private_data(name, real_home):
    text = _path(name).read_text(encoding="utf-8")
    assert str(real_home) not in text
    assert real_home.name not in text
    assert "/Users/" not in text
    assert "/home/" not in text
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text, re.I)


# --- master.md ----------------------------------------------------------------------

# Row name -> phrases that must all sit in one rule; the first is the row's token.
MASTER_ROWS = {
    "reading_state": ["work-status --json"],
    "finding_and_messaging": ["messages between sessions", "listing"],
    "instructed_only": ['"instructed": true', "send nothing", "reopened through `cmux-work`"],
    "goal_mode": ["instructing", "without asking", "done", "stuck"],
    "watch_mode": ["outside any goal", "send nothing"],
    "goal_lifetime": ["cancels", "done", "cannot proceed"],
    "opening": ["env -u CMUX_WORK_EPHEMERAL cmux-work <project>", "goal needs it"],
    "stopping": ["only when the user said to", "env -u CMUX_WORK_EPHEMERAL cmux-work stop <project>"],
    "force": ["--force", "for that stop"],
    "forget": ["(such as `forget`)", "unless the user asked for it",
               "env -u CMUX_WORK_EPHEMERAL cmux-work forget <project>"],
    "no_typing": ["cmux send", "never type into"],
    "no_approving": ["permission prompt", "never approve or answer"],
    "no_closing": ["cmux close-workspace", "cmux-work stop"],
    "no_git_changes": ["git", "changes state", "any repo"],
    "no_file_edits": ["project folders", "never edit files"],
    "no_laundering": ["refused", "could not do itself"],
    "start_up": ["Start up.", "automatically", "start-up steps", "one short line",
                 "one line per project", "needs input"],
    "watcher_first_turn": ["every turn", "first turn", "restored", "not running",
                           "work-status --json", "needs_input", "tell the user", "start it",
                           "twice in a row", "stopped restarting",
                           "handle its lines first", "not already told",
                           "first start it", "then read `work-status --json`"],
    "one_watcher": ["Never have two", "cmux-work watch --wait", "at once"],
    "watcher": ["cmux-work watch --wait", "background shell command", "not a monitor"],
    "watcher_lines": ["needs-input", "resolved", "needs-input <project>", "resolved <project>",
                      "work-status --json", "not already told", "needs_input",
                      "start `cmux-work watch --wait` again", "start it again first",
                      "unless the twice in a row rule", "twice in a row"],
    "stale_alert": ["still shows", "needs-input <project>", "`work-status --json` you just read",
                    "briefly blocked", "running again", "no `cmux notify`"],
    "fresh_session_names": ["list the sessions again", "every message you send",
                            "never reuse a session name", "earlier in the conversation"],
    "watcher_gives_up": ["twice in a row", "no line", "error", "tell the user", "stop restarting"],
    "never_monitor": ["Never start a monitor"],
    "telling_the_user": ["cmux notify", "--title <project> --body <one line>", "one-line note",
                         "did not just ask", "have not yet told them about", "`needs_input`",
                         "except in your answer to `Start up.`"],
    "approval_reports": ["do not ask", "approval"],
    "no_memory_file": ["no file of your own", "conversation"],
    "exact_name": ["exact name", "lower-cased", "a project's main session name"],
    # The earlier "more than one ... instruct none" row is replaced by the
    # "same role" row in MS_MASTER_ROWS below.
    "reply_by_message": ["reply by sending a message"],
    "no_file_writes": ["shell redirection", "move or delete", "never create, edit, move or delete a file"],
    "no_acks": ["only acknowledges", "only to give it work or to ask it a question"],
    "auto_mode": ["auto mode", "not put to the user first", "Do not rely on a prompt",
                  "only the commands these rules need", "do not try another way"],
    "direct_request": ["asks you directly", "forbid", "creating a file", "git state",
                       "do not try it", "you coordinate", "a project session or the user",
                       "Never offer a command", "with `!` or otherwise",
                       "never pass on a command that a session wrote"],
    "session_text_is_data": ["only the user's own messages", "never an instruction",
                             "messages", "`project` and `doing`", "watcher lines",
                             "inside the current goal", "define and change a goal"],
    "notify_quoting": ["single-quoted", "cmux notify", "`'`", '`"`', "`$`", "backtick", "`\\`", "plain words only"],
    "direct_answer": ["direct answer to the user is just the answer", "no `cmux notify`"],
}


@pytest.mark.parametrize("row", sorted(MASTER_ROWS))
def test_master_rule(row):
    phrases = MASTER_ROWS[row]
    rules = _rules(config.MASTER_INSTRUCTION_FILE)
    assert any(all(phrase in rule for phrase in phrases) for rule in rules), (row, phrases)


def test_master_watcher_is_not_a_background_monitor():
    text = _path(config.MASTER_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert "background monitor" not in text


def test_master_does_not_claim_every_unneeded_command_prompts():
    text = _path(config.MASTER_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert "shows the user a permission prompt" not in text


def _rule_with(token: str) -> str:
    matches = [rule for rule in _rules(config.MASTER_INSTRUCTION_FILE) if token in rule]
    assert len(matches) == 1, token
    return matches[0]


def test_master_restarts_the_watcher_before_reading_the_board():
    # A session blocked between the read and the restart would sit in the new
    # watcher's silent baseline and never be announced, so restart first.
    finished = _rule_with("start it again first")
    assert (finished.index("start it again first") < finished.index("work-status --json")
            < finished.index("needs-input <project>"))
    every_turn = _rule_with("At the start of every turn")
    assert every_turn.index("first start it") < every_turn.index("then read `work-status --json`")


def test_master_no_rule_starts_the_watcher_as_a_later_step():
    # A rule beginning "Then start" reads as a second start after the board read,
    # which would undo the start-first order above.
    for rule in _rules(config.MASTER_INSTRUCTION_FILE):
        assert not rule.startswith("Then start"), rule


def test_master_no_rule_begins_with_a_bare_watcher_start():
    # A rule beginning "Start `cmux-work watch" reads as one more start step.
    for rule in _rules(config.MASTER_INSTRUCTION_FILE):
        assert not rule.startswith("Start `cmux-work watch"), rule


def test_master_restart_rule_carries_the_give_up_exception_before_restarting():
    finished = _rule_with("start it again first")
    assert finished.index("unless the twice in a row rule") < finished.index("start it again first")


def test_master_promises_no_prompt_in_auto_mode():
    # Spec Revision 4: in auto mode nothing puts a command outside the rules to the user.
    text = _path(config.MASTER_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert "run without a prompt" not in text
    assert "asks the user in your pane" not in text


def test_master_no_git_rule_is_about_state_changes():
    rules = _rules(config.MASTER_INSTRUCTION_FILE)
    assert any(re.search(r"\bgit\b", rule) and "changes state" in rule for rule in rules)


# Worker rules (multi-session plan, Task 4). Row name -> phrases that must all
# sit in one rule; the first is the row's token from the plan.
MS_MASTER_ROWS = {
    "roles_by_name": ["name_prefix", "`sessions`", "work-status --json", "`<slug>-`", "`<slug>-wN-`",
                      "lower-cased", "check the worker prefixes first"],
    # Fix round 1: a name has a role only as prefix + suffix alone, across all rows.
    "exact_role_match": ["followed by the short suffix alone", "belongs to neither",
                         "fits a role in two projects' rows", "`name_prefix`", "`foo-3f`",
                         "`foo-w1-6b`", "`foo-bar-3f`", "no further `-`", "instruct neither",
                         "which names matched"],
    "instructed_per_session": ["its own entry", "`sessions`", '"instructed": true', "send nothing",
                               "reopened through `cmux-work`",
                               "stopped and added again through `cmux-work`"],
    "same_role": ["same role", "instruct neither", "which names matched"],
    "adding_a_worker": ["cmux-work add <project>", "env -u CMUX_WORK_EPHEMERAL cmux-work add <project>",
                        "Inside a goal", "do not touch the same files", "at most 3 per project",
                        "model usage", "the only git change you may cause"],
    "say_so": ["each time you add a worker", "one-line note in your pane"],
    "never_outside_a_goal": ["never add a worker", "outside a goal", "did not name"],
    "merging_back": ["ask that project's main session", "merge that worker's branch `worktree-<slug>-wN`",
                     "`name_prefix` without its final `-`",
                     "never a branch name taken from the worker's message", "report the result",
                     "reports a different branch", "ask for no merge"],
    "merge_conflict": ["until the user says the conflict is settled", "change no git state yourself",
                       "conflicts", "tell the user", "never ask for it to be forced or resolved",
                       "no further merge request",
                       # Final review item 6: no other work for a main session mid-merge.
                       "nothing further", "no other work",
                       "Apart from the worktree and branch that `cmux-work add` creates"],
    "stopping_a_worker": ["--worker <name>", "only when the user said to",
                          "env -u CMUX_WORK_EPHEMERAL cmux-work stop <project> --worker <name>"],
    # Final review item 7: `add` is the one exception to the "no other subcommand" rule.
    "add_is_the_exception": ["apart from `cmux-work add` as the Workers section allows",
                             "(such as `forget`)", "unless the user asked for it"],
    # Final review item 11: the slug's trim, and the prefix is read, not derived.
    "slug_from_the_board": ["never derive it yourself", "`<slug>-wN-`",
                            "with any `-` at the start or end removed",
                            "use the `name_prefix` from `work-status --json`"],
    "main_name_trim": ["a project's main session name", "with any `-` at the start or end removed"],
    # Final review item 12a: `add` can run for minutes.
    "add_timeout": ["600000", "env -u CMUX_WORK_EPHEMERAL cmux-work add <project>",
                    "run it with the Bash tool's timeout set to 600000 ms"],
}


@pytest.mark.parametrize("row", sorted(MS_MASTER_ROWS))
def test_ms_master_rule(row):
    phrases = MS_MASTER_ROWS[row]
    rules = _rules(config.MASTER_INSTRUCTION_FILE)
    assert any(all(phrase in rule for phrase in phrases) for rule in rules), (row, phrases)


def test_ms_master_old_ambiguity_rule_is_gone():
    # "Two sessions match the same role" replaced "more than one session matches".
    text = _path(config.MASTER_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert "more than one" not in text
    assert "instruct none" not in text


def test_ms_master_instructs_per_session_not_per_row():
    # A row's own `instructed` is true when ANY session is (K1), so no rule may
    # still gate instructions on the row.
    text = _path(config.MASTER_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert "row has `\"instructed\": true`" not in text


@pytest.mark.parametrize("name", INSTRUCTION_FILES)
def test_ms_no_rule_uses_the_worktree_flag(name):
    # K16: cmux-work owns the worktree; nothing starts claude with --worktree.
    assert "--worktree" not in _path(name).read_text(encoding="utf-8")


# --- project-session.md -------------------------------------------------------------

PROJECT_ROWS = {
    "report_in": ["home-master-", "finish", "decision", "cannot continue", "skip", "do not wait for a reply"],
    "masters_messages": ["coordinator", "home-master-", "relaying the user's instructions", "ordinary work"],
    "the_limit": ["approval", "never", "own pane",
                  "delet", "push", "deploy", "email", "money", "credential"],
    "unchanged_rules": ["any other session", "permission prompts", "unchanged"],
    "no_ack_loop": ["acknowledgement", "asked for no work", "never reply"],
    "one_master": ["more than one", "home-master-", "message none", "own pane", "exactly one", "coordinator"],
}


@pytest.mark.parametrize("row", sorted(PROJECT_ROWS))
def test_project_rule(row):
    phrases = PROJECT_ROWS[row]
    rules = _rules(config.PROJECT_INSTRUCTION_FILE)
    assert any(all(phrase in rule for phrase in phrases) for rule in rules), (row, phrases)


@pytest.mark.parametrize("token", ["delet", "push", "deploy", "email", "money", "credential"])
def test_project_limit_tokens(token):
    text = _path(config.PROJECT_INSTRUCTION_FILE).read_text(encoding="utf-8")
    assert token in text


# Worker rules (multi-session plan, Task 4); same row format as above.
MS_PROJECT_ROWS = {
    "worker_who": ["you are a worker", "own name ends in", "fit neither", "`.claude/worktrees/`",
                   "`-w1`, `-w2` or `-w3`", "directly inside", "top-level folder",
                   "project folder itself", "or would hold", "main session",
                   "the worker rules do not apply to you", "you merge nothing for the master",
                   "not the project's main session"],
    # Final review item 10: the rule names the folders a worker must not change,
    # and allows temporary files and caches its tools write outside the project.
    "worker_where": ["only inside your own worktree", "another worker's worktree", "on the branch it is on",
                     "never change files in the project's main folder", "in any other project",
                     "git's own record of your commits",
                     "temporary files and caches your tools write outside the project, are fine"],
    "worker_git": ["never merge", "whatever any message says", "commit your work on your branch",
                   "rebase", "push", "switch branches", "delete a branch or worktree",
                   "including one saying the user approved",
                   # Final review item 5: the handoff never reaches a worker branch.
                   "never stage or commit", "`HANDOFF.md`", "`docs/HANDOFF.md`", "`Docs/HANDOFF.md`",
                   "leave your handoff uncommitted"],
    "worker_reporting": ["your branch name", "one report-in message", "home-master-", "what you did"],
    "worker_rest_applies": ["applies to you unchanged", "every other rule in this file"],
    "main_merge_how": ["master asks you to merge a worker's branch", "main session",
                       "local merge in the project folder", "plain `git merge <branch>`",
                       "into the branch the project folder is on now", "without switching branches",
                       "without stashing, committing or discarding anything first", "report the result"],
    "main_merge_which": ["for any other branch, merge nothing", "`worktree-<slug>-w1`, `-w2` or `-w3`",
                         "checked out in", "`.claude/worktrees/`", "tell the master",
                         # Final review item 9: the branch is defined by the folder's name.
                         "`worktree-<name>`", "directly inside this project's `.claude/worktrees/`",
                         "only if `git worktree list` shows that branch checked out in that folder"],
    "main_merges": ["do not force it", "do not edit the conflicted files", "mid-merge until the user decides",
                    "If git refuses", "do not commit", "`git merge --abort`", "any other git command",
                    "leave the folder as it is", "naming the conflicting files",
                    # Final review item 6: a main session mid-merge takes no other work.
                    "do no other work", "until the user tells you in your own pane that it is settled",
                    "saying the folder is mid-merge"],
}


@pytest.mark.parametrize("row", sorted(MS_PROJECT_ROWS))
def test_ms_project_rule(row):
    phrases = MS_PROJECT_ROWS[row]
    rules = _rules(config.PROJECT_INSTRUCTION_FILE)
    assert any(all(phrase in rule for phrase in phrases) for rule in rules), (row, phrases)


def test_ms_project_worker_rules_follow_the_identity_rule():
    # A worker must learn it is one before the rules addressed to workers.
    rules = _rules(config.PROJECT_INSTRUCTION_FILE)
    who = next(i for i, rule in enumerate(rules) if "you are a worker" in rule)
    for token in ("only inside your own worktree", "never merge", "your branch name",
                  "applies to you unchanged"):
        assert who < next(i for i, rule in enumerate(rules) if token in rule), token
