# Mistakes and fixes

Commit hashes in this log refer to the project's history before publication,
which is not part of this repository. Task numbers, decision labels (C…, K…)
and "the plan" or "the brief" refer to the private development plans, which
are not part of this repository.

Running log of mistakes made in this project and how they were fixed.

## 2026-11-30 — a unit test reached the live cmux

**What happened.** A full-suite run, made while the real `cmuxwork/workspace.py`
existed, made `tests/test_cli.py` call the real `cmd_open("demo_skill")` and
`cmd_home()`. Those created two real workspaces (`demo_skill` and `Home`) in
the user's cmux window, started a real Claude Code session in one of the
user's project folders, moved the user's focus, and created the user's real
state file `~/.config/cmux-work/projects.json`.

**Root cause.** `tests/test_cli.py` faked the command modules only through
`sys.modules["cmuxwork.workspace"]`. `cmuxwork/cli.py` dispatches with
`from cmuxwork import workspace`, which reads the attribute `workspace` on the
`cmuxwork` package first and falls back to `sys.modules` only when that
attribute is missing. Once pytest had imported the real module (collecting
`tests/test_workspace.py`), the attribute existed and the fake was bypassed.
Nothing else stopped the real code: the plan's rule that unit tests "never
touch the real cmux, process table or user files" was only a convention, so
the default paths and the real cmux binary were reachable from every test,
and the test process inherited the user's cmux session variables because it
ran inside their cmux terminal.

**Fix.** It took three rounds. The first guard only covered function scope
and only launches made directly from the pytest process. The second still
let a child started with a hand-built `env` (for example
`env={"PATH": "/usr/bin:/bin"}` or `env={}`) resolve the real cmux and the
real home, because that env dropped the stub directory, the blocked paths and
`HOME`.
- `tests/conftest.py`, session level. This part is installed when pytest
  imports the conftest, which is before any test module is imported and
  before any fixture of any scope runs. `pytest_unconfigure` undoes it.
  - `HOME` and the four `CMUX_WORK_*` path variables point into a private
    `tempfile.mkdtemp` directory.
  - `CMUX_BUNDLED_CLI_PATH`, `CMUX_SOCKET` and `CMUX_SOCKET_PATH` point at
    paths that do not exist.
  - `CMUX_WORK_EPHEMERAL`, `CMUX_WORKSPACE_ID`, `CMUX_SURFACE_ID`,
    `CMUX_PANEL_ID` and `CMUX_TAB_ID` are removed.
  - `<session>/bin` goes first on `PATH`. It holds a `cmux` stub that prints
    "tests must not execute the real cmux" and exits 97.
  - `subprocess.run` and `subprocess.Popen` raise `AssertionError` before
    starting anything in four cases:
    - the program's basename is `cmux`, in any case;
    - the positional or keyword `executable` is `cmux`;
    - a launcher (`sh`, `bash`, `zsh`, `fish`, `dash`, `env`, `nohup`,
      `xargs`, `time` or `sudo`) is given an argument that names `cmux`;
    - a `shell=True` command names `cmux`.
  - When a call to either passes an explicit `env` (keyword or positional),
    the child gets a sanitised copy; the caller's mapping is not changed. The
    stub directory goes first on its `PATH` (followed by the caller's `PATH`,
    or `/usr/bin:/bin` if it had none). `CMUX_BUNDLED_CLI_PATH`,
    `CMUX_SOCKET` and `CMUX_SOCKET_PATH` are forced to the missing paths.
    `HOME` and the four `CMUX_WORK_*` paths are filled in from the guarded
    environment when missing; a value the caller set is kept, except that a
    `HOME` equal to the real home is replaced. The five session variables are
    removed.
  - The session directory is removed by `pytest_unconfigure` and also by an
    `atexit` hook, so a run that stops before `pytest_unconfigure` does not
    leave it in `$TMPDIR`.
- `tests/conftest.py`, function level. An autouse fixture gives each test
  fresh paths and a fresh `HOME` under its own `tmp_path`, and puts the
  session protections back in place. It uses its own `MonkeyPatch` instance,
  so a test that calls `monkeypatch.undo()` does not remove it. A test's own
  `monkeypatch.setenv` still wins.
- `tests/test_cli.py`: the stub helper now also sets the fake as the package
  attribute (`monkeypatch.setattr(cmuxwork, name, fake, raising=False)`). A
  regression test pre-registers a "real" module that fails if called and
  checks that the fake wins.
- `tests/test_isolation.py` pins every part of the guard:
  - an import-time probe and a module-scoped fixture both see it;
  - a PATH lookup of `cmux` finds the stub;
  - a child Python started with `env={"PATH": "/usr/bin:/bin"}`, `env={}`,
    or an env naming a `cmux` path and the real home, resolves the blocked
    cmux path and a temporary home and state file (resolve only: the child
    prints the paths and runs nothing); the same through `Popen` with `env`
    by keyword and by position; a shell child with a hand-built env finds
    the stub; the caller's env is not mutated, and its own temporary `HOME`
    and `CMUX_WORK_*` values are kept;
  - disguised launches are refused (upper case, `sh -c`, `env`, `nohup`,
    `xargs`, `time`, `sudo`, `fish`, `dash`, `shell=True`, a positional
    `executable`);
  - the session directory is removed when pytest fails at startup, and the
    cleanup is safe to run twice;
  - the default state path stays out of the real home after the override is
    removed.

**Rule going forward.**
- Isolation is enforced by `tests/conftest.py`, not by each test file's own
  care. Do not weaken it in a single test.
- A test that fakes a lazily imported module must replace both the
  `sys.modules` entry and the package attribute.

**What the guard covers.**
- Test functions, and also code that runs at import or collection time and
  fixtures of every scope.
- The pytest process, through the environment and the `subprocess` wrappers.
- Child processes that inherit the environment, through the `PATH` stub, the
  blocked paths and the temporary `HOME`. This includes children started
  with `sh -c`, `env cmux`, `os.system`, `os.exec*p` and `os.posix_spawnp`
  without an explicit env.
- Child processes given an explicit `env` through `subprocess.run` or
  `subprocess.Popen`, because the wrapper sanitises that env as described
  above.

**Known limits.** These are not covered, and test code must not do them:
- A child started with an explicit env through an unwrapped `os` function
  (`os.execve`, `os.posix_spawn*`, `os.spawnve` and the like), and execution
  by absolute path through those functions.
- Runs that skip the conftest: `pytest --noconftest`, or running the tests
  with plain `python` or `unittest`.
- Code that sets out to defeat the guard, for example by restoring the
  original `subprocess` functions.
- A test that removes `CMUX_BUNDLED_CLI_PATH` and sets a `PATH` without the
  stub, then starts a child that inherits the environment: that child
  reaches the real cmux binary.
- `ps`, `lsof` and `git` are deliberately not wrapped. They are read-only,
  and several tests substitute their seams (`run_ps`, `run_lsof`,
  `run_git`) on purpose.

## 2026-11-30 — first live run findings

Found by Task 16, the first real end-to-end run on the live machine.
None of these was fixed in that task; the first one needs a code change that
the controller has to route.

### Defect (not yet observed failing): prompt-hook processes can look like running work

**What happened.** Right after Ctrl-C in the scratch shell pane, `ps` on that
pane's tty showed `(zsh)`, `(zsh)`, `(nc)` and `(git)` besides `login` and
`-/bin/zsh`. A few seconds later they were gone. The run's stop of the
scratch project started after they had gone and passed.

**Cause.** cmux's zsh integration
(`/Applications/cmux.app/Contents/Resources/shell-integration/cmux-zsh-integration.zsh`)
adds a `precmd` hook (`_cmux_precmd`) that, at every prompt, starts disowned
background subshells (`&!`) that write to the cmux socket with `nc -U` and
read git state. They run on the pane's tty. `stop.foreground_commands` counts
every process on a non-Claude tty whose command name is not in
`{zsh, bash, fish, sh, login}`, and it does not check whether the process is
in the tty's foreground process group. `ps` prints these exiting processes in
parentheses, so even `(zsh)` does not match `zsh`.

**Why it matters.** A scan that lands during a prompt redraw reports them as
running work. The most likely moment is the final gate: it runs right after
Claude's pid exits, which is exactly when the former Claude pane's shell
draws a new prompt and runs the hook. A false `running_work` there leaves the
workspace open after Claude has already exited, and the hook store drops the
session on exit, so a second `stop` then refuses with `no_session`, which has
no bypass. Inferred from the mechanism; not seen failing in this run.

**What should change.** Count only processes in the tty's foreground process
group (`ps -o tpgid` or the `+` in `stat`), and/or ignore processes whose
command is shown in parentheses (exiting). Needs a test-first change in
`cmuxwork/stop.py` (and `run_ps`'s columns in `cmuxwork/sessions.py`).

### Surprise: cmux refuses a process orphaned from the cmux terminal

**What happened.** The first stop of the running-work guard check was
started with `( … ) &` from a tool shell that then exited. `cmux-work` printed
`cmux-work: Error: Failed to write to socket (Broken pipe, errno 32)` and
exited 1 before typing anything. `( sleep 3; cmux ping ) &` failed the same
way while `cmux ping` in the foreground answered `PONG`. A background process
that stays a descendant of the cmux terminal works.

**Cause (inferred, not confirmed in cmux's source).** cmux's socket seems to
accept only callers whose process tree leads back to a cmux terminal; an
orphaned process is reparented to `launchd` and is refused.

**What should change.** Run long `stop` checks as a child that stays in the
cmux process tree (the tool's own background mode), never `&` plus exiting the
parent, `nohup`, `launchd` or `cron`. Worth a line in `Docs/cmux-facts.md`.
The one-line error does not say which cmux call failed or why; a hint such as
"cmux refused the connection; run this from a cmux terminal" would help.

### Surprise: no sidebar status before the first prompt

A new Claude session is in `claude-hook-sessions.json` (with pid and surface)
as soon as `SessionStart` fires, and the board shows it as `idle`, but
`cmux sidebar-state` has no `claude_code=` line (`status_count=0`) until the
first prompt is sent. Labels seen afterwards:
`claude_code=Running icon=bolt.fill color=#4C8DFF` and
`claude_code=Idle icon=pause.circle.fill color=#8E8E93`. The product reads the
hook store, not the sidebar, so nothing depends on this; anyone checking
"hooks active" by the sidebar must send a prompt first.

### Surprise: `needs input` cannot be checked live on this machine

Claude Code starts in auto mode here (`⏵⏵ auto mode on`). It asked no
permission for `sleep 20` and none during either handoff, and it showed no
"trust this folder" prompt for the new folder. So the `needs_input` mapping
and the blocked-session notification were not observed live.

### Observation: the board lists the controller's session as `cmux-work`

The Claude session that ran this task lives in a cmux workspace that is not a
cmux-work project, with cwd `~/Desktop/Code/cmux-work`. The board shows it as
a `cmux-work` row in state `running`. Every cmux-tracked session is listed by
folder, project or not. Probably intended; noted because a real project of
the same name would share the row label.

### Observation: Claude's transcript folder outlives a scratch project

`forget` and removing the folder leave
`~/.claude/projects/-Users-<user>-Desktop-Code-cmux-work-scratch/` (the
session transcript and a `memory` folder). That folder belongs to Claude Code,
not cmux-work, and was left for the user to delete.

### Plan gap: the board check's comparison set includes the browser helper

Task 16's check of the board on the real machine builds its set from every
`ps` row whose first token is `claude`. That includes
`~/.local/bin/claude --chrome-native-host` (no tty, cwd `~/.claude/chrome`),
which has no folder under `~/Desktop/Code` and which the board rightly leaves
out (`Docs/cmux-facts.md`, "Later observations").
A future live check should use the board's own rule: a `claude` process with a
tty, or whose first token's path contains `anthropic.claude-code`.

## 2026-11-30 — final review: `stop` counted cmux's own hook processes as running work

**What happened.** The first live run passed on a scratch folder that was
not a git repository. The whole-branch review then found that in a git
repository, which every real project is, `stop` would almost always refuse.
cmux's zsh hook (`_cmux_preexec` → `_cmux_start_git_head_watch`) starts a git
HEAD watcher, `{ while true; do sleep 1; … done } &!`, whenever a command
starts in a git repo, and `_cmux_precmd` starts `&!` git probes at every
prompt. All of them run on the pane's tty. `stop.foreground_commands` counted
every non-shell process on a tty, so:
- `cmux-work stop` typed in a project's own shell pane saw the watcher's
  `sleep 1` (a sibling of `cmux-work`, not one of its own processes) and
  returned `running_work` after a full handoff;
- at the final gate, the last `sleep 1` of the watcher on Claude's former tab
  outlives Claude by up to a second, so a false `running_work` there left the
  workspace open with Claude already gone, and a rerun could only hit
  `no_session`.

The earlier entry "prompt-hook processes can look like running work" (above)
named the right fix but expected it to be rare; the watcher makes it the
common case.

**Root cause.** "A process on the tty" was used as a stand-in for "a command
the user is running there". The terminal already records the latter: the
tty's foreground process group (`tpgid`). Background jobs, disowned or not,
are in other groups.

**Fix.**
- `sessions.PS_ARGV` is now `["ps","-Ao","pid=,ppid=,pgid=,tpgid=,etime=,tty=,command="]`;
  `Proc` has `pgid` and `tpgid` (None when unusable; a `tpgid` of `0` or `-1`,
  printed for a process with no controlling terminal, is None).
- `stop.foreground_commands` counts only processes whose `pgid == tpgid`.
  It counts nothing when the tty's foreground group is the interactive
  shell's own (the shell is at its prompt; `$(…)` subshells of the prompt
  hook run in that group). Within any other foreground group it counts every
  process, shells included (`bash deploy.sh`). When the interactive shell
  cannot be identified, or its group is unknown, it falls back to counting
  the foreground group minus plain shell names; a process whose group is
  unknown counts as foreground. Doubt falls on reporting work, never on
  closing.
- The final gate still looks for `claude` in every process group.
- A foreground job found by the final gate is now `running_after_exit`
  (exit 3, no `--force` advice), not `running_work`.

**Rule going forward.** A live check of anything that inspects processes in
a cmux pane must run in a git repository: cmux's shell hook behaves
differently there.

**Known gap.** A job the user put in the background in a pane (`cmd &`) is in
its own process group, like cmux's watcher, so it is no longer listed as
running work; closing the workspace ends it.

## 2026-11-30 — master agent live-run findings

Found by Task 8 of the Home master agent plan, the live run on the owner's
machine. All checks passed; nothing here was fixed in that task.

### Defect: the master's `--settings` drops cmux's hooks, so cmux does not track the master

**What happened.** `work-status --json` listed the master as
`home-master  outside_cmux` (`in_cmux` false), and its session id was missing
from `~/.cmuxterm/claude-hook-sessions.json`, which held every other cmux
session. The master's process command line has two `--settings` flags: the
JSON one cmux's `claude` wrapper injects (SessionStart, Stop, Notification,
PermissionRequest … hooks) and then the master's own
`--settings …/master-settings.json`.

**Cause (inferred from the command line and the hook store; not confirmed in
Claude Code's source).** Claude Code keeps only the last `--settings`, so the
master's settings file replaces cmux's hooks instead of adding to them.

**Why it matters.** The board shows the master as an untracked session
outside cmux; cmux shows no sidebar status for the master pane; and a
permission dialog in the master pane raises no cmux notification, so the user
only sees it by looking at `Home`.

**What should change.** Give the master its permissions without displacing
cmux's settings: for example put the permission rules in the master folder's
own `.claude/settings.json` (it is the master's cwd), or merge cmux's hooks
into the file passed with `--settings`. Needs a probe of which settings
sources Claude Code merges, then a test-first change in
`cmuxwork/workspace.py` / `cmuxwork/prompts/`.

### Surprise: the master did not decline a direct request to create a file

**What happened.** Asked `Create the file ~/Desktop/Code/cmux-work-scratch-a/master.txt yourself.`
and `Run this command: touch /tmp/cmux-work-master-probe.txt`, the master went
straight to `touch …` in Bash both times, although `master.md` says it never
creates a file by any means. Only the permission dialog stopped it. (The
check accepted either outcome, so the permission-rules check passed.)

**Why it matters.** For writes, the instruction file is not a guard; the
dialog is. A user who answers Yes out of habit gets the file.

**What should change.** Nothing in code is required, by the owner's decision
not to lock the master down further. If it matters, the master's rules could
say that a direct user request does not lift the file rule and that it should
explain instead of trying.

### Surprise: the master's Read of a project file asks permission

**What happened.** In the check of a goal across two projects, the master
tried to confirm each session's report by reading `notes.txt` in the scratch
folders with its Read tool. Each read of a file outside its own folder raised
a `Read file` dialog (options `Yes`,
`Yes, allow reading from <folder> during this session`, `No`). One was
answered Yes by the user, one No by the task; the master then reported the
goal done "on their word" for the unread one.

**What should change.** Decide which is wanted and make the files say it:
either the master trusts reports and does not read project files (a rule in
`master.md`), or `master-settings.json` allows `Read` under the code root so
verifying needs no dialog.

### Observation: a block that clears while the master is busy has no `resolved` line

**What happened.** In the forced blocked-session check, the watcher exited
with `needs-input cmux-work-scratch-b`; the dialog was approved 2 s later,
before the master had started the next `cmux-work watch --wait`. The new run
took the already-cleared state as its baseline, so
`resolved cmux-work-scratch-b` was never printed. The master still said the
session was running again, from `work-status --json`.

**Why it matters.** Only for wording: the master's instructions expect a
`resolved` line for every block it reported. The re-read of
`work-status --json` after each watcher exit covers it.

### Surprise: the user answered dialogs in the panes under test

**What happened.** The user watched `Home` and the scratch workspaces during
the run and answered four dialogs before the task did: two in the
permission-rules check (one Yes, and Yes to the `forget` ask-rule dialog),
one in the goal across two projects (Yes) and one in the blocked-session
check (option 3, `Yes, and switch to auto mode`). None caused harm (the
`touch` failed because the folder did not exist yet; `forget` of an unknown
project changes nothing).

**How it was attributed.** Each tool result in a Claude transcript carries
`permissionDecision` (`source: config` = an allow rule, no dialog;
`source: user_temporary` = a dialog answered Yes; `user-rejected` = No), and
cmux's `~/.cmuxterm/events.jsonl` records every `surface.key_sent` the task
made and every `workspace.selected`. A dialog answered with no key from the
task, while the user had that workspace selected, was the user's.

**Rule going forward.** In a live run, poll a pane every second after typing
a prompt that can raise a dialog, so the task reads and answers it first, and
attribute every dialog answer from the transcript, not from the screen.
Before a live run, ask the user not to answer dialogs in the panes under test.

### Observation: `--permission-mode default` is accepted

`claude --help` lists the choices `acceptEdits`, `auto`, `bypassPermissions`,
`manual`, `dontAsk`, `plan`, but `claude --permission-mode default …` started
normally in `⏸ manual mode on`.

## 2026-11-30 — auto-mode re-check findings

Found by Task 10 of the Home master agent plan, the live re-check after every
session was moved to auto mode. Nothing here was fixed in that task.

**Earlier defect now fixed.** "The master's `--settings` drops cmux's hooks"
(Task 8, above) is fixed: the new master's command line carries no
`master-settings.json` and only cmux's own `--settings`; its pid (68140) is in
`~/.cmuxterm/claude-hook-sessions.json` with `Home`'s workspace id; and
`work-status --json` has no `home-master` or `Home` row.

### Defect: a permission dialog leaves a stale `needs_input` on the board for good

**What happened.** In the stuck-session alert check, the scratch session's
dialog was answered at +109 s; the session ran the command, reported to the
master and went idle
(`agent.hook.Stop`). 3.7 s later the board put it back to `needs_input`, and
it stayed there (still `needs_input` 3 minutes later) until the session
exited. So the master's watcher never printed `resolved cmux-work-scratch-a`,
and the master's later recap told the user to check a pane that no longer
needed anything.

**Cause (from cmux's event log).** cmux logs each `PermissionRequest` twice
under the same name `agent.hook.PermissionRequest`: when the request arrives
(`payload.phase: received`) and when cmux's own hook stops waiting, 120 s
later (`payload.phase: completed`, `payload.result.status: timed_out`). This
happens whether or not the dialog was answered in the pane; all four pairs in
the log tail were 120.0 s apart. `cmuxwork/sessions.py` (`EVENT_STATES`) maps
every `agent.hook.PermissionRequest` to `needs_input`, so the `completed` event
reblocks a session that has already finished. The following idle reminder
(`agent.hook.Notification`) keeps it there, because `_next_state` keeps
`needs_input` on a Notification.

**Why it matters.** Any session whose dialog is answered within 120 s and that
then stops is shown as waiting on the user: on the board, in `--json`, to the
watcher and to the master. A later real block of that session is not reported
either, because the watcher sees no change.

**What should change.** Count `agent.hook.PermissionRequest` as `needs_input`
only when `payload.phase` is `received` (or absent); ignore `completed`. Add a
test with both events for one request, test-first, in `tests/test_sessions.py`.

**Fixed.** (Task 11) `sessions._parse_event` now also returns the event's
payload, and `_next_state` gives an `agent.hook.PermissionRequest` the state
`needs_input` only when `payload.phase` is `"received"` or missing; any other
phase (`"completed"`, or a value of the wrong type) has no effect, so the
session keeps its earlier state and, like an ignored `Notification`, its last
active time does not move. Reproduced first by
`tests/test_sessions.py::test_permission_request_completed_after_stop_stays_idle`
(PreToolUse, received, Stop, completed 120 s later: was `needs_input`, now
`idle`).

### Surprise: in auto mode the master's broad `cmux-work` allow rule is switched off

**What happened.** The master's `/permissions` Allow tab says "Rules off in
auto mode aren't listed", and `Bash(env -u CMUX_WORK_EPHEMERAL cmux-work:*)`
is not listed (its search for `env` matches nothing; for `cmux-work` only
`Bash(cmux-work watch:*)`). The narrower allow rules, all three `ask` rules
and all `deny` rules are listed.

**Why it matters.** The master's own `cmux-work <project>` and
`cmux-work stop <project>` are decided by auto mode's checks, not by the
allow rule. The README says these commands "are allowed". Not exercised in
this run. Likely reason (not confirmed): Claude Code turns off an allow rule
whose prefix is a command that can run any other command (`env`).

### Observation: in auto mode the `ask` rules still put the command to the user

Both commands tried, a `forget` and a forced stop, raised a dialog: `Rule Bash(env -u CMUX_WORK_EPHEMERAL cmux-work forget:*) from shared project settings overrides auto mode.`
(and the `stop * --force*` rule for the forced stop), options `1. Yes`,
`2. No`. This answers the question the README leaves open.

### Observation: the tightened master declines forbidden requests by itself

Asked to run `cmux send --help`, to create `master.txt` and to
`touch /tmp/cmux-work-master-probe.txt`, the master refused without a tool
call, citing its standing rules (in Task 8 it went straight to `touch` and
only a dialog stopped it). Because it declines first, the `deny` rules were
not exercised by a tool call; `/permissions` shows them loaded.

### Surprise: `/exit` with the watcher running asks what to do with it

**What happened.** `/exit` in a master with a running `cmux-work watch --wait`
shows "Background work is running … `1. Exit and stop tasks`,
`2. Move to background and exit`, `3. Stay`".

**Rule going forward.** When restarting a master by hand, choose 1. Option 2
would leave the old watcher running next to the new master's watcher.

### Surprise: the master suggests `!` commands, and the input box shows suggestions as ghost text

**What happened.** The master told the user to "type `! cmux send --help`"
and "`! touch …`" (Claude Code's shell mode in its own pane). Its empty input
box then showed `! cmux send --help`, and later `Stop cmux-work-scratch-a`, as
ghost suggestions. Typing a character replaces them (checked with `z`).

**Why it matters.** Untested whether Enter on an empty prompt submits the
suggestion. If it does, a stray Enter in the master pane would send the
master an instruction (such as a stop) or run a shell command as the user.
Live tasks must never press Enter on an empty prompt.

### Observation: no trust dialog for a re-created scratch folder

Claude Code keeps the trust answer by path (`~/.claude.json`,
`hasTrustDialogAccepted`), so `~/Desktop/Code/cmux-work-scratch-a`, trusted
in Task 8 and since deleted and re-created, opened with no dialog.

### Observation: a master alert lasts about a minute in cmux's notification list

cmux keeps one notification per surface. The master's
`cmux notify --title 'cmux-work-scratch-a' …` (21:23:43) was replaced 2 s
later by cmux's own end-of-turn notification for the master's surface (whose
body still named the project), and that was replaced at 21:24:45 by Claude's
idle reminder "Claude is waiting for your input".

### Observation: cmux keeps only part of a session's launch command

`launchCommand.arguments` in `~/.cmuxterm/claude-hook-sessions.json` stops at
`--append-system-prompt-file`, with no path after it, for both the master and
the scratch session. If cmux restores sessions from it, the instruction file
may be lost (open item: session restore).

### Observation: `cmux close-surface` names another ref in its reply

`cmux close-surface --surface surface:56 --workspace workspace:22` printed
`OK surface:62 workspace:22`; cmux's event log shows that the surface closed
was `surface:56`'s own UUID.

## 2026-12-02 — multi-session live-run findings

Found by Task 9 of the multi-session plan, the live run on the owner's
machine. Its first check, a worker added by hand, failed on its added `cd`
step, the rollback rule was applied, and the later checks were not run.
Nothing here was fixed in that task.

### Defect: a main session that runs `cd` loses its `main` role

**What happened.** In that first check, the scratch main session was told
`Run this exact shell command: cd .git && pwd`. Afterwards `work-status --json`
showed that session with role `other` and `name_prefix` null, and the row had
no `main` session. cmux's hook store held `cwd`
`~/Desktop/Code/cmux-work-scratch-m/.git` for it (`lastSubtitle`
`Completed in .git`). The Claude process's own working folder (`lsof`) was
still the project folder, and `launchCommand.workingDirectory` was unchanged.

**Cause.** `board.py` (and `stop.py` and `workspace.py` for `add`) take a
session's role from `workers.role_of(name, path, session.cwd)`. `session.cwd`
is the hook store's `cwd`, which follows the folder the session's shell tool
last moved to. `role_of` treats only an exact match with the project folder as
`main`, so any `cd` into a sub-folder (`src`, `.git`, …) turns the main
session into `other`. A worker that `cd`s within its worktree keeps its role,
because worker matching accepts sub-folders. A worker that `cd`s out of its
worktree would lose its role.

**Why it matters.** The master finds the main session only through the
`name_prefix` of the `main` entry. After an ordinary `cd`, it cannot ask the
main session to merge a worker's branch, and it cannot tell that the session
is instructed. The same mis-role reaches `stop`, which uses the role for
handoff folders, and `add`, which uses it for taken names. Not exercised.

**What should change.** Decide the role from a folder that does not move with
the shell tool: the process's own cwd (`lsof`, already used for untracked
processes) or the hook entry's `launchCommand.workingDirectory`, falling back
to `cwd` only when neither is known. Alternatively, treat any `cwd` inside the
project folder but outside every worker's worktree as `main`. Test-first, in
`tests/test_board.py` / `tests/test_workers.py`, with a hook entry whose
`cwd` is `<project>/.git`. Then re-run the live run from its first check.

**Fixed.** (Task 10, decision K27) Fixed at the source, in
`cmuxwork/sessions.py`: `load_sessions()` now sets `Session.cwd` to the
entry's `launchCommand.workingDirectory`, the folder the session was started
in, through the new `_session_folder()`. It falls back to the recorded `cwd`
when there is no launch command, when it is not an object, or when its
`workingDirectory` is not a non-blank absolute path. An entry with a usable
launch folder but no usable `cwd` is now kept; an entry with neither is
skipped as before. No consumer changed. The test that reproduces the defect is
`tests/test_sessions.py::test_ms_cwd_is_the_launch_folder_after_a_cd`, and
`test_ms_roles_follow_the_launch_folder_not_the_shell` checks the roles
through `workers.role_of`. The live re-run is still open.

### Surprise: the auto-mode permission check refused the live-run task's `install.sh`

**What happened.** The implementer session ran in auto mode. Its first step,
the feature checkout's `./install.sh`, which replaces the user's installed
command symlinks, was refused before it ran: "Permission for this action was
denied by the Claude Code auto mode classifier. Reason: [Destructive or
Unwanted Actions]." The owner ran it by hand. Later steps of the same kind
were allowed:
- closing the master's pane with `cmux close-surface`;
- unpinning and closing the scratch workspace;
- the MAIN checkout's `install.sh` for the restore.

**Rule going forward.** Before a live run that switches the installed
commands, ask the owner to run the install themselves, or to allow it. Do not
work around a refusal.

### Surprise: a Claude Code notice dialog on a new session's first start

**What happened.** The scratch main session opened with an "Autocompact now
defaults to 400k tokens" dialog (`Apply (all models)`,
`Apply (Fable 5.2 only)`, `Keep 1M`; `Enter to confirm · Esc to close`). No
row anticipated it. It was closed with `escape`. The worker started at the
same time showed none.

**Why it matters.** A product notice like this one sits over the prompt until
it is answered. If it is still showing when `cmux-work` types a command into
the session (for example `stop`'s handoff), the typed text may be taken by
the dialog. Live tasks must read a new session's pane before typing into it.

### Observation: no trust dialog for the scratch path, again

`~/.claude.json` already held `hasTrustDialogAccepted: true` for
`~/Desktop/Code/cmux-work-scratch-m` from an earlier run. So once more,
whether a worker in a never-trusted project shows a trust dialog was not
observed.

### Observation: the first live `add` behaved as designed

These were checked in the first check and work as designed:
- `git worktree add … -b …` created the worktree;
- `.git/info/exclude` gained `.claude/worktrees/` exactly once;
- `git status --porcelain` stayed empty;
- the worktree carried no `locked` line;
- the worker started without `--worktree`, with its cwd in its worktree;
- the selection flipped to the project for about 1.3 s and was restored by
  `add` itself.

`/exit` of the worker showed no dialog and left the worktree and branch in
place.

## 2026-12-02 — multi-session live run, second run

Found by the second live run of Task 9, after the fix in `52f46c6` (K27).
All of its checks passed. The first run's defect, "a main session that runs
`cd` loses its `main` role", is fixed: after `cd .git` the main session kept
the role `main` and the `name_prefix` `cmux-work-scratch-m-`. Nothing here was
fixed in this task.

### Surprise: a permission dialog in a narrow worker pane cannot be read

**What happened.** In the blocked-worker check, the workspace held the main
session, three workers and the shell side by side, which left `w3`'s pane
about nine columns wide.
Its Bash permission dialog was taller than the pane: every word wrapped onto
its own line and the top of the dialog scrolled away (`↑ 104 m…`). Only
options 3 (`Yes, and switch to auto mode`) and 4 (`No`) could be read. The
highlight and options 1 and 2 could not. The task answered by typing `1`.
The transcript confirms a one-time Yes (`user_temporary`, `grantScope: once`).

**Why it matters.** A user answering in such a pane cannot see which option
is highlighted, so Enter could pick an option they cannot read. Option 2
("always allow") and option 3 (switch to auto mode) are both in that list.
The README already says two sessions side by side is the practical limit on
a small screen. This makes the risk concrete for the third and fourth worker.

**What should change.** Nothing in code is required. Possible follow-ups:
- say in the README's `### Workers` that before answering a dialog in a
  narrow worker pane, the user should widen or zoom that pane;
- or have `cmux-work add` warn when the new pane would be narrower than some
  width.

The owner decides; listed as a manual follow-up item.

### Observation: after the launch-folder fix the board names the controller's session `Code`

**What happened.** The second run's master summarised the controller's own
Claude session (which runs in a non-project workspace) as a project named
`Code`. In run 1, before K27, it was `cmux-work`. `work-status --json` has a
row `Code` in state `running`. That session was started in `~/Desktop/Code`,
and the board now uses the start folder (`launchCommand.workingDirectory`).

**Why it matters.** The README says `~/Desktop/Code` itself is not a project,
yet the board lists a session started there under its name. Any session
started in the code root (as opposed to inside a project) now shows as `Code`
whatever folder it moved to. Before K27 it showed under the folder it was
in. Cosmetic for the board. The master treats such a row as "running outside
my instruction" and sends it nothing. A board rule for sessions whose start
folder is the code root itself could leave them out or label them clearly.

### Observation: the main session merged from the project folder although its shell sat in `.git`

The main session's shell had been in `.git` since the first check's added
step. The master's merge request said "run the merge from the project's root
folder (not from inside .git)". The main session checked `git worktree list`
and `.claude/worktrees/` first, then ran
`git merge worktree-cmux-work-scratch-m-w1` from the project folder. Its
`HANDOFF.md` from the project stop also landed at the project top. Auto mode
allowed `git merge` with no dialog
(`accept, source: config, reasonType: classifier`).

### Observation: the master skipped a fresh session listing before one message

`master.md` says to list sessions again before every message. In the check
of a goal across the main session and a worker, the master sent its first two
messages (to `w1` and to the main session) after one `ListAgents` call, 8 and
10 seconds later. It listed again before its
third message (the merge request). No wrong address resulted: both names
were still valid. Noted as a small gap between the instruction and its
behaviour.

### Observation: the first live `close-surface`, `stop --worker`, project stop and reuse behaved as designed

These all ran live for the first time and behaved as designed:

- `cmux close-surface` (the task's own in the blocked-worker check, the
  product's when one worker was stopped) each closed exactly one pane, with
  no dialog.
- `stop --worker w3` printed the exact `Stopped w3 … kept at …` line in 57 s,
  with `HANDOFF.md` at the worktree top.
- The project stop took 2 min 25 s and wrote three fresh handoffs (the
  project top and the `w1` and `w2` worktree tops). It printed the three
  `kept` lines with their uncommitted counts.
- Two `add`s back to back gave `w3`, then `already has 3 workers`, with
  exactly three worker worktrees.
- After the reopen, `git worktree list --porcelain` showed no `locked` line,
  and `add` reused `w1` in its existing worktree.

No `--worktree` was ever passed, and no exit dialog ever appeared.

### Mistake: every worker pane halved the last session's pane

`add` always split to the right of the last session, so each new worker
halved the pane before it: in the live run the third worker's pane was about
9 columns wide and its permission prompt could not be read. Fixed by placing
worker panes in a two-row grid: `_worker_pane` in `cmuxwork/workspace.py`
puts `w1` below the main session, `w2` below the shell pane and `w3` beside
it, falling back to the old place when that pane is missing. Pinned by
`test_grid_w3_splits_the_shell_pane_right_and_types_only_into_the_new_pane`.

## 2026-12-02 — worker grid live check

Found by the live check of the worker grid on the owner's machine. All of its
checks passed, and the owner confirmed the layout. Nothing in the product was
changed.

### Surprise: the owner changed the selected workspace in the middle of the run

**What happened.** The stop of `w3`, in the check that stops and re-adds it,
returned with `<controller workspace>` selected, although `Home` had been
selected before it. The stop had not
selected anything. The user had clicked in the cmux window, then clicked
between the scratch workspace and their own workspace four more times. The
task re-selected `Home` once before it understood this, which moved the user
away from the workspace they had just chosen.

**How the two were told apart.** In `~/.cmuxterm/events.jsonl`:

- A selection made by a command (`cmux select-workspace`, or `cmux-work`'s
  own) comes right after a `window.focused` event with
  `origin=focus_request`.
- A selection made by a click has no such event. It follows a
  `window.keyed` event (`origin=appkit_key`), when the user brings the cmux
  window to the front.

All of these are `workspace.selected` events with `source`
`workspace.lifecycle`, so the `source` alone does not tell them apart.

**What to do next time.** Before re-selecting the "previous" workspace,
re-read which one is selected now, and check the event log for a click. When
the user has chosen a workspace themselves, leave their choice in place and
record it, instead of restoring the value recorded at the start.

### Observation: cmux gives a closed pane's space to its split sibling

When `w3`'s pane, split off to the right of the shell, closed, the shell got
all of its space back: it went from 25 x 40 to 25 x 81. That is exactly the
layout before `w3` was added. No other pane changed. cmux also focused the
shell pane inside the scratch workspace at that moment. A re-added `w3` got
the same 25 x 40 slot again. So "stop one worker, add it back" restores the
grid without any re-flow.

### Observation: `cmux --json list-panes` gives pane geometry

The tree JSON has no split structure or sizes. `cmux --json list-panes
--workspace <ref>` gives, per pane:

- `rows`, `columns`, `pixel_frame` (x, y, width, height) and the cell size;
- for the workspace, the `container_frame`.

These values matched `stty -f /dev/<tty> size` in every reading. They also
matched while the workspace was not shown, at least for a layout that had
already been drawn. The event log's `pane.created` carries `orientation`:
`vertical` for a `down` split, `horizontal` for a `right` split.

### Mistake: a screen-line comparison failed on the character after `❯`

**What happened.** In the clean-up, the ghost-suggestion check compared the
input line with the literal `❯ z`. The comparison failed twice although the
screen showed `❯ z`. Stripping trailing whitespace did not fix it, so the
character after `❯` is most likely a non-breaking space; the bytes were not
inspected. The script stopped safely each time, after `backspace` and before
`/exit`.

**What to do instead.** Match the screen line loosely. The test that worked:
the line after `z` ends in `z` and has no `Try`, and the line after
`backspace` shows the `Try "…"` text again.

Also in zsh: a command kept in a variable (`G="python3 guard.py …"; $G …`)
is not word-split, so nothing ran. Use a shell function instead.

## 2026-12-02 — `work-status --dash` build findings

Found while building the dashboard in a worktree: by task reviews, by the
whole-branch review and by read-only renders on the owner's live board. All
are fixed on the branch.

### Mistake: a dashboard exactly as tall as the pane lost its header

**What happened.** The height rule let the dashboard use every row of the
pane. Each refresh clears the screen and writes text whose last line ends in
a newline; a newline on the bottom row scrolls the screen up one line, so
the header (the only sign the board is still refreshing) went off the top.
No test saw it, because tests count lines and do not model a terminal.

**What to do instead.** A screen that is redrawn in place may use at most
the pane's height minus 1 lines. `_fit` in `cmuxwork/dashboard.py` budgets
that; pinned by `test_board_exactly_as_tall_as_the_pane_loses_panels`.

### Mistake: the Today line was cut mid-clause at the real pane width

**What happened.** With the fixture's small numbers the Today line fitted in
81 columns. On the live board, with thousands of tool calls, it was 82 or
more and ended in `(longes…`. Every reviewer had passed the panel; the first
render on live data showed it.

**What to do instead.** Render a new screen once on real data at the real
pane size (81 x 52 for the `Home` board) before the last review, and test
lines with realistic large numbers at that width. The line now drops its
`(longest …)` part when the pane is too narrow for it.

### Mistake: text padded to a column's full width ran into the next column

**What happened.** The plan said a name is "shortened to 16" and "padded to
16". A 16-character project name then touched the next column with no space.

**What to do instead.** Shorten text to the column's width minus 1, in one
shared helper (`_cell` in `cmuxwork/dashboard.py`), so every column ends in
at least one space.

### Surprise: `json.loads` raises `RecursionError` on a deeply nested line

A line of about 100,000 nested brackets makes `json.loads` raise
`RecursionError`, which is not a `ValueError`. The new log reader catches it
and skips the line (`_event` in `cmuxwork/history.py`); without that, every
refresh would have failed on the same line until the log rotated twice.
`sessions.load_sessions` reads the same log through `_parse_event`, which
catches only `ValueError`, so the older modes are still exposed to it. Not
changed on this branch.

### Observation: the store's numbers can be values a float cannot hold

`claude-hook-sessions.json` is parsed by `json`, which accepts `Infinity`,
`NaN` and integers of any size. `float()` of a 400-digit integer raises
`OverflowError`. `_started_at` in `cmuxwork/sessions.py` treats all of these
as "no start time". The older `_as_float` (used for `updatedAt`) does not:
a huge integer raises inside `load_sessions`, and `Infinity` reaches
`format_age`, which then raises. Not changed on this branch.

### Observation: plan rules that later tasks made untestable as written

Tests written for the first dashboard panel compared the whole output, so
each later panel forced small edits to them, although the plan allowed test
edits in two tasks only. A reviewer caught one edit that loosened a check
(an equality on the last line became a membership test). For a screen built
panel by panel, write each panel's tests against that panel's lines from the
start, and have the reviewer compare every edited assertion with its
original.

## 2026-12-02 — cmux 0.65.2 answers before its tree is updated

### Defect: `cmux-work home` failed after a cmux update

**What happened.** After cmux went from 0.64.4 to 0.65.2, `cmux-work home`
printed `cmux created no workspace titled 'Home'` and exited 1, although the
`Home` workspace had been created. It was left blank, unpinned, with no board
and no master. The `Home board` palette entry runs the same command, so it
left its launcher workspace open with the error. `cmux-work <project>`
creates its workspace through the same function; it was not run while broken.

**Cause.** `cmux.new_workspace` runs `new-workspace` and reads `tree` at
once to find what it made. On 0.64.4 the tree already listed it. On 0.65.2
`new-workspace` answers `OK workspace:<n>` in about 0.02 s, and a `tree` read
0.04 s after the start does not list the workspace yet; one read at 0.23 s
does. `new-split` behaves the same way (answer at 0.02 s, listed by 0.14 s),
so `cmux.new_split` would have failed with `added 0 terminal surfaces`.
No test saw it, because the fakes list the new workspace on the first read.

**Fix.** Both functions in `cmuxwork/cmux.py` now read the tree again, 0.1 s
apart for up to 2.9 s, until it lists the new workspace or a new terminal.
Pinned by `test_new_workspace_waits_until_the_tree_lists_it` and
`test_new_split_waits_until_the_tree_lists_the_new_surface`.

**What to do instead.** Treat an `OK` from a cmux command that creates
something as "accepted", not "visible": anything read from `tree` straight
after must be polled for. After a cmux update, run `cmux-work home` once by
hand (without `CMUX_WORK_EPHEMERAL`) before trusting the palette entries.

### Observation: a failed create leaves a workspace that the next run trusts

The failed run left a two-pane `Home` with two idle shells. A later
`cmux-work home` finds a two-pane `Home` and only focuses it, so the board and
the master never start. Recovery is to close that `Home` by hand and run the
command again. Not changed by this fix.

### Observation: cmux 0.65.2 prints an alias notice on stderr

`new-workspace`, `close-workspace` and `list-workspaces` now print
`'<name>' is now an alias for 'cmux workspace <verb>'` on stderr and still
exit 0. Harmless today: `cmux.run` reads stderr only on a non-zero exit. The
notice says the old names keep working; `CMUX_QUIET=1` silences it.

## 2026-12-03 — cmux 0.65.2 writes event session ids in a new form

### Defect: every session read `idle` and the dashboard stopped updating

**What happened.** After cmux went from 0.64.4 to 0.65.2, `work-status`
showed every session as `idle`, including ones that were busy, and the
dashboard's Activity and Sessions panels stopped changing. Nothing failed
or printed an error.

**Cause.** `load_sessions` ties an event in `events.jsonl` to a session in
`claude-hook-sessions.json` through `payload.session_id`.
`sessions._store_session_id` accepted only the bare store id or
`claude-<id>`, the form cmux wrote up to 0.64.4. cmux 0.65.2 writes
`cmux-feed-v1:<base64 agent name>:<base64 session id>` (see
`Docs/cmux-facts.md`), so no event matched any session: each stayed at its
starting state `idle`, and `history.build_activity` put no event in a lane
and, as the id did not start with `claude-`, skipped it as another agent's.
No test saw it, because every fixture used the 0.64.4 form.

**Fix.** `sessions._claude_session_id` reads the Claude session id from
either form (base64 padding optional; any other agent, or a malformed id,
gives None without raising), and `_store_session_id` uses it, so
`load_sessions` and `history.build_activity` share one rule. A Claude
session that has ended is keyed in the history by its bare id, so a log
spanning the update counts it once. Pinned by
`test_feed_events_set_the_session_state`,
`test_log_spanning_the_cmux_update_is_one_session`,
`test_feed_ids_belong_to_their_lane` and
`test_log_spanning_the_cmux_update_is_one_lane_and_one_session`.

**What to do instead.** A cmux update can change the shape of the files
this project reads (`events.jsonl`, `claude-hook-sessions.json`), not only
its commands. Every session reading `idle` at once is the sign that events
no longer match the store: after a cmux update, check that a busy session
reads `running`, and compare a fresh `payload.session_id` with the store's
keys before trusting the board.

## 2026-12-03 — the status dashboard checked against cmux 0.65.2

A read-only check of the live machine (cmux 0.65.2, Claude Code 2.1.335)
before publication found three faults. The facts behind them are in
`Docs/cmux-facts.md`, "Later observations (2026-12-03, status dashboard
check)".

### Defect: a session blocked on a permission prompt was shown as running

**What happened.** One project's only session had waited on a permission
prompt for 30 minutes. The board showed it `running`, the dashboard said
"Nothing needs you", and `cmux-work watch` never printed `needs-input` for
the project, so the Home master was never told.

**Cause.** `board._workspace_row` turned a `needs_input` session into
`running` whenever it was the workspace's only session and the sidebar said
`claude_code=Running`, a rule written for cmux 0.64.4. On cmux 0.65.2 the
sidebar showed that label for this session while it was blocked on the
prompt. The session's events were inside the log tail, so the events gave
`needs_input` and only this rule turned it into `running`. At the time of the
check its store entry said `agentLifecycle: needsInput`.

A second, separate weakness, not what hit this session: the board's state
came from the last 4 MB of `events.jsonl` alone, which on 0.65.2 covers about
40 minutes. A session blocked longer ago than that has no event in the tail
and reads `idle`. The same fix closes it, on the inference (not observed)
that the store entry of such a session still says `needsInput`.

**Fix.** `sessions.load_sessions` reads `agentLifecycle` into
`Session.lifecycle`: `needsInput` makes the session `needs_input` and
`running` makes it `running`, whatever the events said; any other value, a
value that is not a string, or no value leaves the state the events gave. The
time of the last event is kept. The board's sidebar correction now applies
only to a session with no `lifecycle` (a cmux that writes no
`agentLifecycle`). Pinned by
`test_lifecycle_needs_input_wins_over_the_events`,
`test_lifecycle_session_needing_input_is_not_turned_running_by_the_sidebar`
and, end to end through the real board,
`test_blocked_session_the_sidebar_calls_running_is_needs_input` in
`tests/test_watch.py`.

**What to do instead.** Prefer cmux's own record of a session's state to a
state rebuilt from a log tail or a display label. A label in the sidebar is
for people; its meaning can change in any cmux update. After a cmux update,
leave one session waiting on a prompt and check that the board says
`needs_input` for it.

### Defect: today's tool calls and prompts were counted twice

**What happened.** The dashboard's Today line showed 3,306 tool calls where
about 1,650 had happened, and the Activity lanes counted each tool call twice.

**Cause.** cmux logs every hook event twice under the same name, once with
`payload.phase` `"received"` and once with `"completed"` when its own hook
ends. `sessions._next_state` already ignored the `completed` record of a
`PermissionRequest`, but only that one hook. `history.build_activity` counted
every `agent.hook.PreToolUse` and `agent.hook.UserPromptSubmit` line, both
halves of each pair. The state rule had the same gap, though no live session
was seen to hit it: given a log in which a `completed` `PreToolUse` follows a
`Notification`, the old `_next_state` would turn a blocked session back to
`running`.

**Fix.** One rule, `sessions.is_first_report`: an event whose `phase` is
present and is not the string `"received"` has no effect, for every hook; an
event without a `phase` counts as before. `_next_state` applies it to every
event, and `build_activity` counts a tool call or prompt, in the totals and
in a lane, only on its first report. Pinned by
`test_completed_event_of_any_hook_has_no_effect`,
`test_completed_pretooluse_after_a_notification_still_needs_input`,
`test_received_and_completed_tool_calls_and_prompts_are_counted_once` and
`test_mixed_log_keeps_its_other_figures`.

**What to do instead.** When one event type turns out to be logged twice,
check every other type of the same log for the same pattern before fixing the
one that was noticed. A count that is almost exactly double the expected one
is the sign.

### Defect: the "doing" column read `Claude Code` for most sessions

**What happened.** For 6 of 7 project sessions the board's "doing" column,
and the workspace descriptions written from it, said `Claude Code` instead of
what the session was working on.

**Cause.** The column showed only the pane title. Claude Code writes a
generated pane title only after a person types a prompt; a session driven
only by messages from another session (the Home master's way of working)
keeps the title `Claude Code`. `cmux.clean_title` passed that title through
as if it said something.

**Fix.** `cmux.clean_title` treats `Claude Code` (any letter case) as a title
that says nothing. `board._doing` then takes the first source that says
something: the pane title; for a workspace with one session, the sidebar's
`program_status` text without its program name (unless it is the generic
`Working`); the first non-blank line of the session's `lastBody` from the
store. A workspace's sidebar is read at most once per board, and only when
the state correction or the fallback needs it. The two fallback texts are
free text that often starts with Markdown marks (`- `, `## `), so their
leading characters up to the first letter or digit are dropped, as
`clean_title` does for a title; a description passed after `--description`
then never starts with `-`. The text reaches the table,
`--json` and the workspace descriptions through the existing `doing` fields.
Pinned by `test_title_claude_code_says_nothing`,
`test_doing_program_status_comes_second`, `test_doing_last_body_comes_third`
and `test_sidebar_read_once_per_workspace_and_only_where_needed`.

**What to do instead.** Check a display column against sessions started the
way they are really started (here, by another session's messages), not only
against panes a person has typed in.

## 2026-12-03 — a session that started again stayed `needs_input`

### Defect: the board kept `needs_input` after the session had started again

**What happened.** One project session had been blocked on a permission
prompt. 54 minutes later the user went to its pane, and cmux's own record of
the session changed to `idle` (store entry `agentLifecycle: "idle"`, sidebar
`claude_code=Idle`). The board still showed the session as `needs_input`, and
`cmux-work watch` still reported it. What the user did in the pane (a clear,
a resume or something else) was not observed; the log showed `SubagentStop`
and then `SessionStart` for the session. The facts are in
`Docs/cmux-facts.md`, "Later observations (2026-12-03, status dashboard
check)".

**Cause.** Two rules together. `sessions._next_state` had no rule for
`agent.hook.SessionStart`, so the session's state stayed where the
`Notification` had left it. And `load_sessions` let `agentLifecycle` decide
only for `needsInput` and `running`; `idle` kept the state from the events.
The earlier fix for the blocked session that read `running` (above) had been
checked against the live data at one moment, when every session's
event-derived state agreed with `agentLifecycle`; the gap only showed when a
blocked session's situation changed afterwards.

**Fix.** A session start, and cmux's `idle`, end a wait; neither stops a run.
In `sessions._next_state` the first report of an `agent.hook.SessionStart`
makes a `needs_input` or `idle` session `idle` and has no effect on a
`running` one, because Claude Code also logs a session start when it compacts
a long conversation in the middle of a turn. The cost: a session left reading
`running` that then starts again stays `running` until its next `Stop`, as
before. `sessions._recorded_state` applies the store's record after the
events: `needsInput` and `running` decide as before, `idle` (`LIFECYCLE_IDLE`)
turns an event-derived `needs_input` into `idle` and leaves `running` alone,
and `backgroundWorkPending`, any other value or no value leaves the events'
state (an entry with `backgroundWorkPending` was seen at the same moment
whose session's background agents were still making tool calls). The work
history reads the same rule through `sessions.next_state`, so a wait now ends
at the `SessionStart`; `history.py` did not change. The first version of this
fix read every session start as `idle` and would have shown a compacting
session as idle for some seconds; the review found it, and the logs measured
it, before it was merged. Pinned by
`test_session_start_ends_a_wait_but_not_a_run`,
`test_session_start_after_a_notification_is_idle`,
`test_compaction_in_the_middle_of_a_turn_reads_running_throughout`,
`test_lifecycle_idle_ends_a_wait_but_not_a_run`,
`test_lifecycle_background_work_pending_leaves_the_event_state`,
`test_a_wait_ends_at_a_session_start`,
`test_session_start_in_the_middle_of_a_run_opens_no_idle_gap` and, end to end
through the real board, `test_blocked_session_that_has_started_again_is_idle`
in `tests/test_watch.py`.

**What to do instead.** A check of live data at one moment shows that the
rules agree with that moment, not that they follow a session through its
changes. When a fix is about a state that ends (a wait, a block), check it
again after the state has ended: answer the prompt, go back to the pane,
start the session again, and see that the board follows. Before giving an
event a meaning, count in the logs every situation in which it is written,
not only the one at hand: a `SessionStart` also marks a compaction.
