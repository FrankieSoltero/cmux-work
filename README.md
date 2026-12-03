# cmux-work

cmux-work gives you two commands, `cmux-work` and `work-status`, for opening, tracking and stopping Claude Code sessions inside the cmux terminal, with one cmux workspace per project folder. `cmux-work` opens a project with Claude on the left and a shell on the right, can add up to three worker sessions in their own git worktrees, and closes a project only after Claude has written a fresh `HANDOFF.md`, while `work-status` prints a board of every project's state. An optional master Claude session in a pinned `Home` workspace watches that board, tells you when a session finishes or is blocked, and sends instructions to project sessions only inside a goal you give it.

Requirements: macOS, cmux (built against 0.65.2), Claude Code (built against 2.1.335), Python 3.14, git.

Status: a personal tool, tested on one machine. It is not affiliated with cmux or Anthropic.

Every session it starts runs in Claude Code's auto mode (`--permission-mode auto`). Before you use it, read `### What it may and may not do` under `## Home master agent`, which explains what auto mode means here and the master's rules.

License: MIT

## Install

Clone the repository, then run this from its root:

```sh
./setup
```

`./setup` checks for macOS, Python 3.14, git, cmux and Claude Code, installs the two commands into `~/.local/bin`, and asks where your projects live.

Each optional step (installing a missing Python 3.14 or git with Homebrew, adding `~/.local/bin` to your `PATH`, adding the cmux Command Palette entries, opening `Home`) happens only after you answer yes or pass its flag.

`./setup --dry-run` prints what it would do and changes nothing.

```sh
./setup --yes --code-root ~/Projects --palette --fix-path
```

With `--yes` alone, setup asks nothing and says no to every optional step.

When the `python3` on your `PATH` is older than 3.14, setup installs the two commands as small wrapper scripts that name the Python 3.14 it found.

To install by hand with no questions, run `./install.sh` instead; it only makes the two symlinks:

```sh
./install.sh
```

This symlinks `cmux-work` and `work-status` into `~/.local/bin`. Make sure that folder is on your `PATH`. Keep the clone where it is: the two commands are symlinks into it, so moving or deleting it breaks them. It refuses to replace a file there that is not a symlink. Run it again at any time; it is safe to repeat. The two commands run with the `python3` found on your `PATH`, which must be Python 3.14 (macOS's own `/usr/bin/python3` is older). With an older Python they print `cmux-work needs Python 3.14 or newer; <python> is <version>` (or the same for `work-status`) and exit with code 2.

Optional: a cmux configuration change (three command palette entries and one terminal setting) is described in `config/README.md`. The commands work without it. If you make it, back up `~/.config/cmux/cmux.json` first, as that file describes. `./setup --palette` can make this change for you, after a backup.

## Usage

A project is a folder directly inside the code folder, which is `~/Desktop/Code` unless you change it (see `## Configuration`). The code folder itself is not a project. Each open project is one cmux workspace named after its folder, with Claude on the left and a plain shell on the right. Run the commands below in a cmux terminal: cmux refuses commands from processes started outside its own terminals.

- `cmux-work` or `cmux-work pick`: show a list of project folders. Type to filter, Enter to open, Esc to cancel. The last row creates a new folder in the code folder. It needs a terminal.
- `cmux-work <project>`: open the project's workspace and start `claude --permission-mode auto` in it, or focus the workspace if it is already open. The session opens in auto mode whatever your own default mode is. A folder named `pick`, `stop`, `forget`, `home`, `watch` or `add` can only be opened through the picker. These cannot be opened at all: a folder whose name starts with `home-master` (see `## Home master agent`), a folder named exactly `Home` (the board's workspace has that name), and one whose name starts with `-`.
- `cmux-work <project> --resume <session-id>`: start `claude --permission-mode auto --resume <session-id>` instead. The id must be a full session id (a UUID). If the project's workspace is already open, `--resume <session-id>` is ignored and the workspace is only focused.
- `cmux-work stop [project]`: stop a project and close its workspace. With no project it uses the workspace you typed it in; outside a project workspace it shows a numbered list of open projects to choose from. It only works on a workspace that was opened through `cmux-work`; on any other workspace it refuses and does nothing. What it does, in order:
  1. Waits for the session to be idle (up to 30 minutes).
  2. Types the configured handoff request into the session: the config file's `handoff_command`, or by default the built-in request quoted in `## Configuration`.
  3. Waits for a fresh `HANDOFF.md` (up to 10 minutes). It never closes a workspace without a fresh `HANDOFF.md`.
  4. Re-checks every session immediately before typing `/exit`. If a session became active again or a new one appeared, it refuses and types no further `/exit`; tabs that already exited stay exited.
  5. Types `/exit` into each tab, then runs a final check of every tab before closing.
  6. Closes the workspace and records the project as parked.

  It never closes while a `claude` process is still on any tab, even with `--force`.

  Clear Claude's input box before you stop: the handoff request is typed into it, so an unsent draft there would be sent with it.

  If two workspaces have the project's name as their title, it refuses before typing anything, because it cannot tell which one you mean.

  A refusal does not always mean nothing happened. A refusal before the handoff is typed into the first tab changes nothing. After that point the handoff has been requested and `HANDOFF.md` may have been rewritten. A refusal during or after the exit phase (a session became active again, Claude did not exit, or the final check found something running) can come after Claude has already exited in some tabs. In every one of those cases the workspace is left open and the project is not parked.

  If other commands are still running in the workspace, it lists them and refuses. Only a command running in the foreground of a terminal counts; a job you put in the background with `&` or suspended with Ctrl-Z is not listed, and closing the workspace ends it. If the final check finds a command running after Claude has already exited, it refuses without suggesting `--force`: the workspace stays open, the project is not parked, and you stop that command and close the workspace by hand. It never changes git state and never sends a signal to a process; it only types the handoff request and `/exit`.
- `cmux-work stop --force`: the same, except it skips only the check for other running commands. It prints what closing will end, then closes. Every other check still applies.
- `cmux-work add <project>`: add a worker session to an open project. The project must be open in exactly one workspace, be the top folder of a git repository and have a Claude session open in it, and it can have at most 3 workers. The worker gets its own git worktree and branch (see `### Workers`). If that worktree already exists, it is reused. The new pane goes into a two-row grid (see `### Workers`), your selected workspace is shown again afterwards, and the command waits for the worker to start. It prints `Added <worker> to <project> (worktree <worktree name>, branch <branch>)`.
- `cmux-work stop <project> --worker <name>`: stop one worker (`w1`, `w2` or `w3`) of an open project: it hands off, exits that worker's Claude and closes only its pane. The workspace stays open and the worker's worktree and branch are kept. The project's main session cannot be stopped on its own; `cmux-work stop <project>` stops it together with every worker.
- `cmux-work forget <project>`: remove a known project that is not open from cmux-work's own list (`~/.config/cmux-work/projects.json`). The project's folder and files are not touched. It refuses if the project is open.
- `cmux-work home`: create or focus the pinned `Home` workspace, which runs `work-status --dash` on the left and the master agent, in auto mode, on the right (see the next section).
- `cmux-work watch`: print one line each time a project session starts or stops waiting on a prompt: `needs-input <project>` or `resolved <project>`. Projects already waiting when it starts are announced first. It checks every 10 seconds and runs until Ctrl-C. It only reads; it types nothing and closes nothing.
- `cmux-work watch --wait`: the same lines, but the projects waiting at start are a silent baseline. It prints nothing while the set of waiting projects stays the same, and the first time it changes it prints the change and exits with code 0. The Home master agent runs this form.
- `work-status`: print the status board once: each open project's state, what it is doing, last activity, branch, handoff age and flags, then parked projects.
- `work-status --watch`: redraw the board every 10 seconds until Ctrl-C, and set each workspace's description to what its session is doing.
- `work-status --dash`: redraw a dashboard every 10 seconds until Ctrl-C, and set each workspace's description to what its session is doing, as `--watch` does. It has six panels: a bar of the session states with their counts; Needs you, the sessions that wait on you or carry a flag, with the reason and how long; Sessions, one line per session with its state, what it is doing and when it was last active; Activity, a lane of 5-minute cells for each session, showing whether it was working (taller is more tool calls), waiting on you or idle; Repos, each open and parked project's branch, uncommitted files, handoff age and session; and Today, the day's tool calls, prompts and time spent waiting on you.
- `work-status --json`: print the board once as a single line of JSON: `generated_at`, `rows` (one per open project: `project`, `state`, `doing`, `last_active`, `branch`, `dirty`, `handoff_at`, `flags`, `in_cmux`, `instructed`) and `parked`. `instructed` is `true` when the session was started by `cmux-work` with the report-in instruction (see the next section).

In a terminal, `work-status` and `work-status --watch` fit the board to the terminal's width, so it does not wrap (a character that takes two columns, such as most emoji and CJK, can still push a line over). When the board is too wide it gives way in this order, stopping as soon as it fits: the `Doing` text is shortened with `…`; then the `Branch` column is hidden, then the `Handoff` column; then project names are shortened with `…`; anything still too long is cut at the edge with `…`. The `Project`, `State`, `Last active` and `Flags` columns are never hidden, but in a very narrow terminal the cut at the edge can still remove the end of a row, `Flags` first. The Parked list hides its own `Branch` column, then `Handoff`, the same way. When a column is hidden, the board says so in a line under the table that begins `narrow view:` and names the hidden columns (for example `Branch, Handoff`). A terminal narrower than 30 characters is treated as 30 wide. `--watch` picks up a new width at its next refresh. Output that is piped or redirected is not shortened, and `--json` is unchanged.

`work-status --dash` fits the pane's width and height on every redraw. The Activity lanes show as many 5-minute cells as fit the width. Text that fills a column is shortened so a space always separates columns. Under 60 columns Repos drops its Branch column, and under 45 columns its Handoff column too. The Today line leaves out its `(longest …)` part when the pane is too narrow for it. When every project is parked there is no session to list, so the Sessions panel is left out. The dashboard keeps the pane's last row free, so a redraw never scrolls its first line off the screen. When the pane is too short, the panels Today, Repos and Activity are left out in that order, and a line says which. Today and Repos always go together, because the line that says what was left out takes the room Today frees. With `NO_COLOR` set, or when the output is piped, `work-status --dash` prints no escape sequences. Its first draw reads both of cmux's log files once; later draws read only what was added.

Limits of `work-status --dash`:

- The time a session waited on you runs until its state next changes in the log, so it includes the run time of a command you approved.
- History reaches back only as far as cmux's two log files. When they start after midnight, Today is labelled `since HH:MM`.
- Sessions outside cmux have no lane in Activity.
- Past cells come from the log's events alone, so the board's sidebar correction for a session whose state is now `needs input` is not applied to them.
- Today counts every Claude session cmux logged, the master's included.

Do not set `CMUX_WORK_EPHEMERAL=1` when you run these commands by hand inside a cmux terminal. It makes a successful command close the workspace it was run from. It exists for the command palette's temporary launcher workspaces.

`work-status` and `cmux-work add` run git inside each project folder, so that project's own git configuration and hooks apply. Register only repositories you trust: a folder becomes a known project the first time you open it with `cmux-work`.

Not verified at the time of writing: whether the three command palette entries (`New session`, `Stop project`, `Home board`) run their command on cmux 0.64.4. See `config/README.md` for the manual checks.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime failure (also: not a project, not open, Claude did not exit; Claude may already have exited in some tabs) |
| 2 | usage error, `forget` on a project that is still open, or `stop` with no project named when there is no terminal to choose in |
| 3 | a stop guard blocked; the workspace was left open (after the handoff, Claude may already have exited in some tabs) |

Errors are one line on stderr.

## Configuration

`./setup` asks for your code folder and writes `code_root` for you.

Everything works without a config file. To change the defaults, create `~/.config/cmux-work/config.json` (or set `CMUX_WORK_CONFIG_FILE` to another path). It is a JSON object with up to two keys; any other key is ignored. It is read again by every command, so a change applies to the next command you run.

```json
{
  "code_root": "~/Projects",
  "handoff_command": "Write HANDOFF.md at the top of the folder this session was started in, for a fresh session to continue from. Do nothing else."
}
```

- `code_root`: the code folder, whose folders directly inside it are the projects. It must be an absolute path; a leading `~` is expanded. Any other value is ignored with the warning `cmux-work: ignoring code_root in ~/.config/cmux-work/config.json: not an absolute path`, and the default is used. A non-empty `CMUX_WORK_CODE_ROOT` environment variable wins over the file. Without either, the code folder is `~/Desktop/Code`.
- `handoff_command`: the text `stop` types into each Claude session, followed by Enter, to ask for a handoff. Spaces around it are removed. It must be one line of printable text with no backslash, at most 2000 characters long after the surrounding spaces are removed, because it is typed into the session's terminal, where a backslash or a non-printing character would be read as a key. Without it, `stop` types this built-in request:

  > Write a handoff so a fresh session can continue this work: create or update HANDOFF.md at the top of the folder this session was started in, covering the goal and current task, the status and exactly where the work stopped, the decisions made and why, numbered next steps, the files involved with line references, gotchas, open questions, and the commands to resume and verify. Do nothing else.

  Whatever you set, it must make Claude write `HANDOFF.md` at the top of the folder the session was started in (the project folder, or a worker's worktree), or in a `docs` or `Docs` folder there. `stop` waits up to 10 minutes for that file to be rewritten; if it is not, `stop` refuses (exit code 3) and leaves the workspace open.

If `handoff_command` is set but invalid (not a string, empty, longer than 2000 characters, or holding a line break, a backslash or any other character that does not print, such as a no-break space), `stop` refuses before it types anything, exits with code 1 and prints `cmux-work: handoff_command in ~/.config/cmux-work/config.json must be one line of printable text with no backslash (at most 2000 characters)`. Fix or remove the key and run `stop` again.

A file that cannot be used as a whole (it cannot be read, is larger than 65536 bytes, is not valid JSON, or is not a JSON object) is ignored: every setting falls back to its default, including the built-in handoff request, and one warning such as `cmux-work: ignoring ~/.config/cmux-work/config.json: not valid JSON` goes to stderr. A command prints each warning at most once, so `work-status --watch` does not repeat it on every refresh. The board in `--watch` (and in `work-status --dash`) does not show config warnings at all, because it clears the screen after that one print; run `work-status` once in a terminal to see them.

The warnings and the error name the config file actually read, written with `~` for your home folder.

Environment variables: besides `CMUX_WORK_CONFIG_FILE`, `CMUX_WORK_CODE_ROOT` and `CMUX_WORK_EPHEMERAL` (above), a non-empty value of each of these replaces one path: `CMUX_WORK_STATE_FILE` (cmux-work's list of projects, `~/.config/cmux-work/projects.json`), `CMUX_WORK_MASTER_DIR` (the master's folder, `~/.config/cmux-work/home-master`), `CMUX_WORK_CLAUDE_PROJECTS` (Claude Code's transcripts, `~/.claude/projects`, of which only each transcript's working folder and modification time are read) and `CMUX_WORK_CMUXTERM_DIR` (cmux's session records, `~/.cmuxterm`). `CMUX_BUNDLED_CLI_PATH` names the cmux program to run; without it, the `cmux` on your `PATH` is used, else `/Applications/cmux.app/Contents/Resources/bin/cmux`. `CMUX_WORKSPACE_ID`, which cmux sets in its terminals, tells `stop` which workspace it was typed in, and tells a command run with `CMUX_WORK_EPHEMERAL=1` which workspace to close. `NO_COLOR` turns off the board's colours and, in `--watch`, its screen clearing.

The handoff request asks Claude to write a file. Sessions that `cmux-work` starts run in auto mode, which normally writes it without asking. A session in a mode that asks before writing files shows a permission prompt instead and waits on it; `stop` waits with it, up to the 10 minutes above. Answer the prompt in that session's pane.

## Home master agent

The right-hand pane of `Home` runs a second Claude session, the master. The board stays on the left. `cmux-work home` (or the `Home board` palette entry) brings both up. If `Home` already exists with only the board, `cmux-work home` adds the master pane; if it already has two or more panes, it only focuses `Home`. The master's session lives in `~/.config/cmux-work/home-master`, so its name starts with `home-master-`. Because of that, `cmux-work` refuses to open a project whose folder name starts with `home-master` (compared in lower case, with `_` read as `-`).

The master is started with the fixed first message `Start up.`, so it reads the board and starts watching as soon as it opens.

First start: the first time, Claude Code asks whether to trust the master's folder (`~/.config/cmux-work/home-master`) with "No, exit" highlighted. Choose "Yes, I trust this folder" (Down, then Enter). Pressing Enter alone exits.

### Two modes

- Inside a goal you give it (for example "land the API change in one project and update the client in another"), the master acts on its own: it says which sessions it is instructing, sends instructions and follow-ups, reads their reports, and tells you when the goal is done or stuck. A goal lasts until the master reports it done, you cancel it, or the master reports it cannot proceed.
- Outside any goal, it only tells you. When a project session you are driving yourself finishes or gets blocked, the master writes a one-line note in its pane and sends a cmux notification. It sends nothing to that session.

### What it may and may not do

| It may | It may not |
|---|---|
| Read the board (`work-status --json`) and session states | Type into any pane (`cmux send`, `cmux send-key`) |
| Send messages to project sessions that `cmux-work` started with the report-in instruction, and read their replies | Approve or answer a permission prompt in any session |
| Open a project (`cmux-work <project>`) when a goal needs it | Close a workspace except through `cmux-work stop` |
| Stop a project (`cmux-work stop <project>`) only when you said to | Use `stop --force` unless you said so for that stop |
| Add a worker (`cmux-work add <project>`) inside a goal, at most 3 per project | Close a pane except through `cmux-work stop <project> --worker <name>` |
| Notify you (`cmux notify`) | Run git commands that change state, in any repo |
| Keep working on an active goal without being asked at each step | Edit or create files, in project folders or anywhere else |
| | Ask a project session to do anything it could not do itself, or anything you have refused |
| | Send anything to a session that was not started with the report-in instruction |

Every session `cmux-work` starts opens in auto mode (`--permission-mode auto`): project sessions and the master alike. For the master this means a command outside its rules is not put to you first; Claude Code's auto mode decides it. So "anything that changes state needs your yes" does not hold. What stands between the master and an unwanted action is:

- its standing instructions (the table above);
- hard deny rules: typing into panes (`cmux send`, `cmux send-key`); closing workspaces (`cmux close-workspace`); these git commands: `commit`, `push`, `reset`, `checkout`, `merge`, `rebase`, `stash`, `add`, `rm`, `clean`, `restore`; and every `git -C <repo> …` command (read-only ones too). These are refused outright when the command line starts that way (see below), and the file-editing tools are removed;
- more hard deny rules of the same kind, for worktrees, branches and panes: every `git worktree …` and `git branch …` command (listing ones too), `git switch`, `git cherry-pick`, `git revert`, `git pull` and `git update-ref`, and closing a pane (`cmux close-surface`);
- auto mode's own checks.

Other git commands that change state (for example `git tag`, `git config`, `git fetch`, `git apply`) are not denied by a rule. They rest on the master's standing instructions and auto mode's own checks.

In auto mode the allow rules for `work-status`, `cmux-work watch`, `cmux notify`, `cmux tree` and for listing and messaging sessions stay in force, so those run without a prompt. Auto mode switches off the broader rule for `env -u CMUX_WORK_EPHEMERAL cmux-work …`, so opening or stopping a project is decided by auto mode's own checks (not yet seen live). `cmux-work forget` and any `cmux-work stop` with `--force` are covered by "ask" rules, and auto mode still shows a Yes/No prompt for them in the master's pane (seen live with the `env -u CMUX_WORK_EPHEMERAL cmux-work …` spelling; the matching rules for a plain `cmux-work forget` or `cmux-work stop … --force` were added after that check and have not been seen live). All of these rules match how a command line begins: a command spelled another way (a full path to `cmux-work`, `cmux` or `git`, or an option before the subcommand, such as `cmux --id-format both send …` or `git --git-dir <repo>/.git commit`) is not matched, and rests on the master's instructions and auto mode's checks.

The master's rules are written to `~/.config/cmux-work/home-master/.claude/settings.json` (from `cmuxwork/prompts/master-settings.json`, replacing any older copy) each time `cmux-work home` starts a master pane. They are not passed on the command line, so that they do not replace the settings cmux adds to track its sessions; cmux was seen live to track the master this way. The master does not appear on the board.

If the master's pane does show a permission prompt, answer plain Yes or No. Do not pick an "always allow" option: that would give the master standing access. Such a choice is saved in the master folder's `.claude/settings.local.json`, which `cmux-work home` does not replace; delete that file to undo it.

### Reports and the limit

Project sessions opened through `cmux-work <project>` are started with a report-in instruction (`cmuxwork/prompts/project-session.md`). When one finishes a task, needs a decision or cannot continue, it sends the master one short message. If the project-session instruction file is missing, `cmux-work <project>` refuses, even to focus a project that is already open, instead of starting a session without it. If the master's instruction or settings file is missing, `cmux-work home` refuses to add or start a master pane (it still focuses a `Home` that already has two panes).

Sessions that were already open keep running without the instruction until they are stopped and reopened. The master does not instruct them: `work-status --json` shows `"instructed": false` for them, and the master tells you to reopen the project through `cmux-work`. The watcher still covers them.

A project session never does anything destructive, irreversible or outward-facing on the master's word: deleting data, force-pushing, pushing or deploying, sending messages or email to anyone but the master, spending money, or changing credentials. It stops, tells the master that your approval is needed, and waits for you in its own pane. Only you, typing in that pane, can give the approval.

### Watching for blocked sessions

A session waiting on a permission prompt cannot report, so the master also runs `cmux-work watch --wait` as a background command. It is silent while nothing changes. When the set of blocked sessions changes it prints `needs-input <project>` or `resolved <project>` and exits; that wakes the master, which starts it again first, then reads the board and tells you. It alerts you about a `needs-input` line only if the board still shows that project waiting; one that was only briefly blocked gets a note in the master's pane instead. If it ends with no line or with an error twice in a row, the master tells you and stops restarting it.

### Cost

A report from a project session costs the master one turn, and so does each change in which sessions are blocked. Nothing is spent while nothing changes.

### Removing and restarting

There is no off switch. Closing the master's pane ends it. Run `cmux-work home` on a `Home` that then has one pane to add a fresh master. `cmux-work home` takes a `Home` with one pane to be the board: if you close the board and keep the master, it adds a second master. Close the extra one; while two masters run, project sessions report to neither.

### Upgrading

After updating, restart what is already running, because running processes keep their old code and a session reads its instructions only when it starts:

- the board in `Home`: Ctrl-C in its pane, then `work-status --dash`. A `Home` opened before this version keeps `work-status --watch` until its board pane is restarted this way;
- the master: close its pane, then run `cmux-work home`;
- each open project: `cmux-work stop <project>`, then `cmux-work <project>`.

### Not verified

Whether cmux's session restore brings back the sessions `cmux-work` started (project sessions and the master) with their flags has not been tested. cmux was seen to store each one's launch arguments only up to `--append-system-prompt-file`, without the file's path (and, for the master, without `Start up.`). After cmux restores sessions: if a project session did not start, or `work-status --json` shows it `"instructed": false`, stop it and reopen it with `cmux-work <project>`; if the master did not start or does not answer, close its pane and run `cmux-work home`. The master's permission rules are in its folder, so they apply even to a master restored without its instructions.

### Workers

A project can run its main session plus up to three workers, named `w1`, `w2` and `w3`. A worker is a Claude session in its own git worktree, so it can work in parallel without touching the project folder. The worktree is at `<project>/.claude/worktrees/<slug>-<worker>` on the branch `worktree-<slug>-<worker>`, for example `.claude/worktrees/sparkup-w1` on `worktree-sparkup-w1`. `<slug>` is the project folder's name in lower case, with every run of other characters turned into one `-`, and any `-` at the start or end removed. Workers start in auto mode with the report-in instruction, like every other session.

**Adding a worker.** `cmux-work add <project>` refuses, with a one-line error and nothing changed, when:

- the project's name is reserved (`Home`, or a name that starts with `home-master`);
- the project is not open, or is open in more than one workspace;
- the project is not a git repository, or is not the top folder of one;
- no Claude session is open in the project;
- the project already has 3 workers (a worker that is starting but not yet on the board counts);
- `<project>/.claude` or `<project>/.claude/worktrees` is a symbolic link, or the worktree would not be inside the project;
- the worktree's folder exists but git does not list it as a worktree, or git lists it but its folder is gone (run `git worktree prune` in the project, then try again).

Otherwise it uses the lowest free worker name. It creates the worktree and branch, or reuses them if they exist, before it opens a pane. The first time, it adds the line `.claude/worktrees/` to the project's `.git/info/exclude`, a local file that git never commits, so the worktrees do not make the project look changed. Nothing else in the project is written. Creating the worktree runs git's checkout, including the project's own checkout hooks, so on a large project it can take a while (up to 10 minutes). Then it splits a pane for the worker, starts the worker in it, shows your selected workspace again and waits for the worker to start. If the worker has not started yet when the wait ends, it prints a warning and still exits 0; look at the pane.

Where the pane goes depends only on the worker's name: `w1` goes below the main session, `w2` below the shell pane, and `w3` beside the shell pane. The shell pane is the first pane with no Claude session in it. If the pane a rule needs is not there, the new pane goes to the right of the last session. No pane is resized, moved or closed.

```
1 worker            2 workers           3 workers
+--------+-------+  +--------+-------+  +--------+---+---+
| main   | shell |  | main   | shell |  | main   |sh |w3 |
+--------+       |  +--------+-------+  +--------+---+---+
| w1     |       |  | w1     | w2    |  | w1     | w2    |
+--------+-------+  +--------+-------+  +--------+-------+
```

A new worker starts from the last commit of the branch the project folder is on; uncommitted changes there are not in its worktree. A worker added into a kept worktree continues that branch where it left off and does not see later commits on the project's branch.

**The master and workers.** The master is instructed to add a worker only inside a goal you gave it, only to a project that goal names, and at most 3 per project; `cmux-work add` itself refuses a fourth worker. It tells you each time. It addresses sessions by their exact names. When a worker reports that its branch is done, the master asks the project's main session to merge that branch into the branch the project folder is on. If the merge conflicts or git refuses it, the main session stops without changing anything further and tells the master. The project folder then stays as it is, possibly in the middle of a merge, until you decide what to do. The master asks for no further merge there until you say the conflict is settled.

A worker is instructed to commit only on its own branch and never to merge, rebase, push, switch branches, delete a branch or worktree, or change files in the project folder, in another worker's worktree or in any other project, whatever a message tells it. These are instructions to a session running in auto mode, not technical blocks.

**The board.** There is still one row per project, except that a worker that has just started and is not yet tracked by cmux can show for a moment as a separate `outside cmux` row with the project's name. Its flags show `+N worker` (or `+N workers`) for the workers beyond the row's own session. In `work-status --json` each row also has `sessions`, a list with one object per session, with the keys `role` (`main`, `w1`, `w2`, `w3` or `other`), `state`, `doing`, `last_active`, `instructed` and `name_prefix`. The row's own `instructed` stays `true` when any session in it is instructed.

**Stopping.** `cmux-work stop <project>` hands off and exits every session of the project, the main session and each worker, then closes the workspace. Each worker's handoff is written in its own worktree. Afterwards it lists what was kept, one line per worker worktree. These lines are printed after the workspace closes, so you see them only when you run the stop from a terminal outside that workspace; `cmux-work <project>` names the kept worktrees again when it reopens the project:

```
kept <worker>: <path> (branch <branch>, <N> uncommitted)
```

`cmux-work stop <project> --worker <name>` stops one worker and closes only its pane; it prints `Stopped <worker> in <project>; its worktree is kept at <path>`. The main session cannot be stopped on its own.

**Reopening.** `cmux-work <project>` opens the main session and, if the project keeps worker worktrees, prints a line naming them. `cmux-work add <project>` brings workers back one at a time, lowest free name first, into their existing worktrees.

**Cleaning up.** `cmux-work` never deletes a worktree, a branch or a file. To remove a finished worker's worktree and branch yourself, run these in the project folder:

```sh
git worktree remove <path>
git branch -d <branch>
```

If a worktree's folder was deleted by hand, run `git worktree prune` in the project folder so git forgets it.

**First start.** When a worker was added to a project that Claude Code already trusted, no trust prompt appeared for its worktree. A project that was never trusted before was not tested.

**Screen.** With three workers, the shell and `w3` are each a quarter of the window wide. A worker's permission prompt needs its pane wide enough to show the options: widen or zoom the pane before answering.

**Not verified.** Whether workers come back after a full cmux restart has not been tested. cmux was seen to store a session's launch arguments without the instruction file's path, so a restored worker may lack the report-in instruction; if `work-status --json` shows its session `"instructed": false`, stop it with `cmux-work stop <project> --worker <name>` and add it again with `cmux-work add <project>`.

## Migration runbook

Optional, only if you have Claude Code sessions running in VS Code. This moves them into cmux. You do it by hand, one session at a time. Nothing here is done by a script, and no command in this runbook exits or types into a session for you.

For each session:

1. Confirm the session is idle: not running a task and not waiting for you.
2. Note its session id: the newest `*.jsonl` file in that project's folder under `~/.claude/projects`. The id is the file name without `.jsonl`. For example: `basename "$(ls -t ~/.claude/projects/<folder>/*.jsonl | head -1)" .jsonl`. If the folder holds several sessions, the newest file may not be the session you mean; check that its modification time matches the session you are moving.
3. Exit the session in VS Code.
4. Run `cmux-work <project> --resume <id>` in a cmux terminal. cmux only accepts commands from processes started inside its own terminals; run from VS Code's terminal (or any other), it fails with `Error: Failed to write to socket (Broken pipe…)`.

Order: write down the order before you start, idle sessions first and busy ones once they are idle. For example:

1. `sparkUp`.
2. `ledger-service`.
3. The busy `Planning_Budgets_tool` session, once it is idle.

Open point: resuming a session that was started by the VS Code extension from the CLI is unverified until you try it. Try it first on the session that matters least. If `claude --resume` cannot find the session, keep the VS Code session open and open an issue.

## Development

The tests need `pytest` installed and run with `python3 -m pytest` from the repo root. They never reach the live cmux or your real configuration: `tests/conftest.py` points every path at a temporary folder and blocks every call to the real `cmux`.

`Docs/` holds notes on how cmux and Claude Code were observed to behave, and a log of mistakes and fixes.

Labels such as `C17`, `K20` or "Spec Revision 4" in code comments and tests refer to private development plans that are not part of the repository.

## Uninstall

`./setup --uninstall` removes the two commands and the `PATH` line setup added, and lists the `cmux.json` backups setup made with the command that restores one. It does not restore `cmux.json`, does not delete `~/.config/cmux-work` and does not remove anything Homebrew installed.

1. `./install.sh --uninstall` from the repo root. It removes only the two symlinks it made, or the two wrapper scripts setup made.
2. If you made the optional cmux configuration change, restore `~/.config/cmux/cmux.json` from the backup you made before editing `cmux.json` (see `config/README.md`), then run `cmux reload-config`.
3. Delete the state: `rm -rf ~/.config/cmux-work`.

Your projects keep what `cmux-work` added to them. Remove it by hand if you want to:

- the line `.claude/worktrees/` in each project's `.git/info/exclude`;
- kept worker worktrees and their `worktree-…` branches (see **Cleaning up.** under `### Workers`);
- the `HANDOFF.md` files that sessions wrote when you ran `stop`.

The `Home` workspace is pinned. Unpin it before you close it.
