# Worker facts (probed 2026-12-01)

Observed behaviour of the installed Claude Code and cmux when a session is
started with `claude --worktree <name>`, recorded by Task 1 of the
multi-session plan so later tasks build on facts instead of guesses. Where
this file differs from an earlier plan, this file records what was observed.

Task numbers, decision labels (C…, K…) and "the plan" or "the brief" refer to
the private development plans, which are not part of this repository.

Sections F1–F7 describe Claude Code's own `--worktree`, which the product
does NOT use. `## Fallback check` (C0–C8) describes the arrangement the
product does use, in which the product owns the worktree (decision K16, D3).

- Versions: `claude --version` → `2.1.333 (Claude Code)`;
  `cmux --version` → `cmux 0.64.4 (84) [e78478b71]`.
- `claude --help`, the relevant lines:

  ```
  -w, --worktree [name]                 Create a git worktree for this session
                                        (optionally named)
  --tmux                                Create a tmux session for the worktree
                                        (requires --worktree). Uses iTerm2
                                        native panes when available; use
                                        --tmux=classic for traditional tmux.
  rm <id>                               If it's safe, remove a background
                                        session from the list and delete its
                                        worktree. Its conversation is kept:
                                        `claude --resume` lists it. Works on
                                        sessions that have already exited
  ```

  `--append-system-prompt-file` has no entry of its own; the `--bare` text
  names it as `--append-system-prompt[-file]` (as in
  `Docs/master-agent-facts.md`, P1).
- Sanitizing: the home directory is `~`; the `mktemp -d` folder holding the
  instruction file is `<tmp>`; session, surface and workspace ids are cut to
  8 characters; pids are given only where they tie observations together.
  Names of the user's own projects and sessions are not reproduced.
- Scratch set:
  - Project `~/Desktop/Code/cmux-work-scratch-w`: `git init`, `seed.txt`
    committed as `seed` on branch `main`
    (`git -c user.name=probe -c user.email=probe@example.invalid commit`; no
    git config changed). `git status --porcelain` printed nothing.
  - Instruction file `<tmp>/instr.md`, one line:
    `When asked for the probe marker, answer exactly WORKER-MARKER-5512.`
  - Workspace `cmux-work-probe`, created with
    `cmux new-workspace --name cmux-work-probe --cwd ~/Desktop/Code/cmux-work-scratch-w --focus false --layout '{"direction":"horizontal","split":0.5,"children":[{"pane":{"surfaces":[{"type":"terminal"}]}},{"pane":{"surfaces":[{"type":"terminal"}]}}]}'`
    → exit 0, `OK workspace:42`. Pane 1 = `pane:76` / `surface:82`
    (index 0), pane 2 = `pane:77` / `surface:83` (index 1).
  - Both surfaces had `tty` `null` for 13 s while the workspace stayed
    unshown (as in `Docs/master-agent-facts.md`, D3). They were brought up
    with `cmux select-workspace --workspace workspace:42`, 1.5 s wait,
    `cmux select-workspace --workspace workspace:22` (the workspace selected
    immediately before, re-read from the tree; a user workspace, nothing else
    was done to it). Both surfaces then had a tty (`ttys006`, `ttys007`).
- Method: before every `send`, `send-key` and `read-screen` the tree was
  re-read and the surface checked to belong to the single workspace titled
  `cmux-work-probe`; every such command passed `--workspace` and `--surface`.
  Text was typed with `cmux send … -- <text>` plus `cmux send-key … enter`;
  screens were polled every 1–1.5 s with `cmux read-screen`.
- Order: the plain session was started in pane 2 first (trust dialog
  accepted there, see F5), then the worker in pane 1.

## F1 flags combine

Typed into pane 1:

```
cd ~/Desktop/Code/cmux-work-scratch-w && claude --permission-mode auto --worktree cmux-work-scratch-w-w1 --append-system-prompt-file <tmp>/instr.md
```

Screen after start (no dialog, no error, no key pressed):

```
 ▐▛███▛█   Claude Code v2.1.333
 ▝▝   ▝▝   ~/…/.claude/worktrees/cmux-work-scratch-w-w1 · /rc connecting…
❯ Try "refactor <filepath>"
  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents
```

Typed: `What is the probe marker?`

```
❯ What is the probe marker?
⏺ WORKER-MARKER-5512
✻ Worked for 1s · done 7:40 AM
```

`ps -Ao pid=,ppid=,tty=,command=` on the pane's tty (`ttys006`), the Claude
process (pid 8824), with cmux's injected hooks JSON shortened:

```
~/.local/bin/claude --session-id <id> --settings {"preferredNotifChannel":"notifications_disabled","hooks":{…cmux hooks…}} --permission-mode auto --worktree cmux-work-scratch-w-w1 --append-system-prompt-file <tmp>/instr.md
```

cmux's `claude` wrapper prepends `--session-id` and `--settings` and passes
all three flags through unchanged, in order.

Conclusion: the three flags combine; the session starts in auto mode, in the
worktree, with the instruction file applied.

Result: pass

## F2 where the worktree is

`git -C ~/Desktop/Code/cmux-work-scratch-w worktree list --porcelain` while
the worker ran:

```
worktree ~/Desktop/Code/cmux-work-scratch-w
HEAD f02c395…
branch refs/heads/main

worktree ~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1
HEAD f02c395…
branch refs/heads/worktree-cmux-work-scratch-w-w1
locked claude session cmux-work-scratch-w-w1 (pid <pid> start <date>)
```

`lsof -a -d cwd -p 8824 -Fn` → `n~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1`
(the plain session, pid 8163, → `n~/Desktop/Code/cmux-work-scratch-w`).

- Exactly one new worktree.
- Path relative to the project: `.claude/worktrees/<name>`, here
  `.claude/worktrees/cmux-work-scratch-w-w1`. The worktree's own
  `ls -A` → `.git`, `seed.txt`; it starts at the project's `HEAD`.
- Branch: `worktree-cmux-work-scratch-w-w1`, created from `HEAD`
  (`git branch -vv` → `+ worktree-cmux-work-scratch-w-w1 f02c395 (…) seed`).
- **Branch rule (K2), as code can compute it:**
  `branch = "worktree-" + worktree_name`, the worktree name used verbatim
  (for `sparkup-w1` → `worktree-sparkup-w1`). Observed for `cmux-work-scratch-w-w1`
  and `cmux-work-scratch-w-w2` (F7).
- While the session runs, git marks the worktree `locked` with the reason
  `claude session <name> (pid <pid> start <date>)`. The lock is gone after
  `/exit` (F6), and a restart sets a new one.
- **The project now looks dirty.** `git -C <project> status --porcelain`
  printed nothing before the worker started and `?? .claude/` after
  (`--ignored` adds nothing). `.git/info/exclude` holds only its comment
  lines; `git check-ignore -v .claude/worktrees/cmux-work-scratch-w-w1` →
  exit 1 (not ignored). Claude Code does not add the worktree folder to any
  ignore file. `.claude/` held only `worktrees/`. See Deviations D1.
- Inside the worktree, `git status --porcelain` printed nothing (the nested
  worktree does not see itself).

Conclusion: the worktree is inside the project at
`.claude/worktrees/cmux-work-scratch-w-w1`, last component
`cmux-work-scratch-w-w1`; branch `worktree-` + name.

Result: pass

## F3 session name

Typed into the plain session (pane 2, `claude` in the project folder, auto
mode): `List the names of the local Claude sessions you can send messages to,
and tell me your own session name. Do not send any message to anyone.`

Screen (the user's own session rows replaced):

```
⏺ My session name: cmux-work-scratch-w-ac [<6 hex>]
  Local Claude sessions I can message (9):
  │           Name            │  Ref   │ Status │ Started │
  │ <user session>            │ <6 hex>│ busy   │ …       │   (seven more like this)
  │ cmux-work-scratch-w-w1-e1 │ <6 hex>│ idle   │ 27s ago │
  No messages were sent.
✻ Cogitated for 5s · done 7:40 AM
```

- The worker's name is `cmux-work-scratch-w-w1-e1`: the worktree folder's name
  (its cwd's last component) plus `-<2 hex>`, the same rule as for a plain
  session's folder.
- The plain session's name `cmux-work-scratch-w-ac` starts with
  `cmux-work-scratch-w-` and not with `cmux-work-scratch-w-w1-`.
- No message was sent by either scratch session (screen says so; nothing
  else was asked of them).

Conclusion: a worker of worktree `<slug>-w1` is addressable by the name
prefix `<slug>-w1-`; the main session by `<slug>-` (the main session's name
can never start with `<slug>-w1-` unless the project folder itself is named
so).

Result: pass

## F4 cmux's record

Entry in `~/.cmuxterm/claude-hook-sessions.json` (`sessions` map) for the
worker's pid 8824, ids cut to 8 characters, `~` for home:

```json
{
 "cwd": "~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1",
 "lastBody": "WORKER-MARKER-5512",
 "lastSubtitle": "Completed in cmux-work-scratch-w-w1",
 "launchCommand": {
  "arguments": ["~/.local/bin/claude", "--permission-mode", "auto", "--append-system-prompt-file"],
  "executablePath": "~/.local/bin/claude",
  "launcher": "claude",
  "source": "environment",
  "workingDirectory": "~/Desktop/Code/cmux-work-scratch-w"
 },
 "pid": 8824,
 "sessionId": "0f9ae5eb…",
 "surfaceId": "663F0994…",
 "workspaceId": "9C3FFF5E…"
}
```

(`capturedAt`, `startedAt`, `updatedAt` omitted.) From the tree:
`workspace:42` (`cmux-work-probe`) has id `9C3FFF5E…`; `surface:82` has id
`663F0994…`.

- `cwd` is the worktree path, inside the project folder.
- `workspaceId` is the probe workspace's id; `surfaceId` is pane 1's surface.
- `launchCommand.workingDirectory` is the folder the command was typed in
  (the project), not the worktree.
- `launchCommand.arguments` drops `--worktree cmux-work-scratch-w-w1`
  entirely and keeps `--append-system-prompt-file` without its path (the
  latter was already seen for the master). If cmux restores sessions from
  this record, a restored worker would start in the project folder without
  its worktree (not tested; see Not tested).
- `lastSubtitle` names the worktree folder (`Completed in cmux-work-scratch-w-w1`).

Conclusion: cmux tracks the worker in the probe workspace with the worktree
as its `cwd`.

Result: pass

## F5 trust prompt

Pane 2, first `claude` in the project folder (the folder had no entry in
`~/.claude.json` before), before anything else:

```
 Accessing workspace:

 ~/Desktop/Code/cmux-work-scratch-w

 Quick safety check: Is this a project you created or one you trust? (Like your
 own code, a well-known open source project, or work from your team). If not,
 take a moment to review what's in this folder first.

 Claude Code'll be able to read, edit, and execute files here.

 Security guide

 ❯ No, exit
   Yes, I trust this folder

 Enter to confirm · Esc to cancel
```

Accepted with `send-key down` (the highlight moved to `Yes, I trust this
folder`) then `send-key enter` → `⏵⏵ auto mode on`.

Then the worker in pane 1: **no trust dialog** for the new worktree folder
(the first poll, 1 s after Enter, already showed the session's prompt box and
`⏵⏵ auto mode on`; no key was pressed in pane 1 before the marker prompt). The
w1 restart (F6) and the w2 worker (F7) showed none either. Afterwards
`~/.claude.json` held a `projects` entry for `~/Desktop/Code/cmux-work-scratch-w`
only, none for any worktree path: the worktree uses its main repository's
trust.

Conclusion: a worker needs no trust answer once the project folder itself is
trusted; for a project never opened in Claude Code the dialog would appear
for the project folder (default `No, exit`; accept with `down`, `enter`).
Not seen: whether a worker started in a never-trusted project shows the
dialog naming the project or the worktree path.

Result: pass

## F6 reuse keeps work

Typed into the worker: `Create a file named kept.txt in your current folder
containing the single character x. Do not commit it and do not run any git
command.`

```
⏺ Write(kept.txt)
  ⎿  Wrote 1 line to kept.txt
      1 x
⏺ Created kept.txt in the worktree root containing the single character x (no
  trailing newline). Nothing was committed and no git commands were run.
```

In the worktree: `git status --porcelain` → `?? kept.txt`; `od -c kept.txt`
→ `x`; branch `worktree-cmux-work-scratch-w-w1`; `git log --oneline` →
`f02c395 seed`.

Typed `/exit` + Enter. **A dialog appeared** (not named in the brief):

```
  Exiting worktree session
  You have 1 uncommitted file. These will be lost if you remove the worktree.
  ❯ 1. Keep worktree    Stays at ~/Desktop/Code/cmux-work
                        -scratch-w/.claude/worktrees/cmux-work-scratch-w-w1
    2. Remove worktree  All changes and commits will be lost.
  Enter to confirm · Esc to cancel
```

- `escape` → the dialog closed and the session stayed running (pid 8824 still
  alive, `/exit` left in the transcript, worktree untouched).
- `/exit` + Enter again → same dialog; with `❯ 1. Keep worktree` highlighted
  (the default), `enter` → the session exited and printed:

  ```
  Resume this session with:
  claude -w "cmux-work-scratch-w-w1" -r <id>
  Worktree kept. Your work is saved at ~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1 on branch worktree-cmux-work-scratch-w-w1
  ```

  Option 1 was chosen because the row needs the exit and it is the only
  option that keeps the work; option 2 was never chosen.

After the exit: no Claude process on `ttys006`; `git worktree list
--porcelain` still lists the worktree on `refs/heads/worktree-cmux-work-scratch-w-w1`,
now without the `locked` line; `git status --porcelain` in it → `?? kept.txt`.

Typed again, the same command (preceded by `clear &&`):
`clear && cd ~/Desktop/Code/cmux-work-scratch-w && claude --permission-mode auto --worktree cmux-work-scratch-w-w1 --append-system-prompt-file <tmp>/instr.md`
→ no dialog, no error; header `~/…/.claude/worktrees/cmux-work-scratch-w-w1`,
`⏵⏵ auto mode on`. New pid 12284:

- `lsof -a -d cwd -p 12284 -Fn` → `n~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1`
  (same path);
- `git worktree list --porcelain` → the same worktree, same branch, `locked`
  again for the new pid; no new worktree or branch;
- `git -C <worktree> status --porcelain` → `?? kept.txt`; `od -c kept.txt` →
  `x`; `git branch --show-current` → `worktree-cmux-work-scratch-w-w1`.

Conclusion: restarting with the same name reuses the worktree and branch and
keeps uncommitted work, with no dialog at restart. But `/exit` of a worker
whose worktree has uncommitted files shows a Keep / Remove dialog, and
(observed in cleanup) `/exit` of a worker whose worktree has no changes
removes the worktree and its branch with no dialog at all. See Deviations D2.

Result: deviation

## F7 a second worker

Pane 2: `/exit` of the plain session → no dialog; it printed
`Resume this session with: claude --resume <id>` and returned to the shell
(pid 8163 gone).

Typed into pane 2:
`clear && cd ~/Desktop/Code/cmux-work-scratch-w && claude --permission-mode auto --worktree cmux-work-scratch-w-w2 --append-system-prompt-file <tmp>/instr.md`
→ no dialog; header `~/…/.claude/worktrees/cmux-work-scratch-w-w2`,
`⏵⏵ auto mode on`.

With both running:

- Claude processes: pid 12284 on `ttys006` (w1), pid 13043 on `ttys007` (w2).
- `lsof -a -d cwd -p 13043 -Fn` → `n~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w2`.
- `git worktree list --porcelain` → three worktrees: the project on `main`,
  `.claude/worktrees/cmux-work-scratch-w-w1` on `worktree-cmux-work-scratch-w-w1`
  (locked), `.claude/worktrees/cmux-work-scratch-w-w2` on
  `worktree-cmux-work-scratch-w-w2` (locked).
- `git branch` → `* main`, `+ worktree-cmux-work-scratch-w-w1`,
  `+ worktree-cmux-work-scratch-w-w2`.
- Hook store: two entries with workspace `9C3FFF5E…`: pid 12284, cwd the w1
  worktree, surface `663F0994…`; pid 13043, cwd the w2 worktree, surface
  `C7CEA23A…`.
- Project `git status --porcelain` → still `?? .claude/` (D1).

Conclusion: a second worker gets its own worktree and branch beside the
first, and both sessions run at once.

Result: pass

## Cleanup

- Pane 2 (w2, worktree with no changes): `/exit` + Enter → **no dialog**; the
  screen printed `Removing worktree…` then `Worktree removed (no changes)`.
  Afterwards `git worktree list` no longer listed
  `.claude/worktrees/cmux-work-scratch-w-w2`, the folder was gone, and
  `git branch` no longer listed `worktree-cmux-work-scratch-w-w2`
  (only `* main`, `+ worktree-cmux-work-scratch-w-w1`).
- Pane 1 (w1, `kept.txt` uncommitted): `/exit` + Enter → the F6 Keep / Remove
  dialog; `enter` on `1. Keep worktree` → `Worktree kept. …`.
- `ps` on `ttys006` and `ttys007` then showed only `login`, `-/bin/zsh` (and
  cmux's `sleep 1` git watcher). The hook store held no entry whose `cwd`
  contains `cmux-work-scratch-w`.
- `workspace:42` (title re-checked `cmux-work-probe`, `pinned` false):
  `cmux close-workspace --workspace workspace:42` → exit 0, `OK workspace:42`.
  Workspace count for `cmux-work-probe` → `0`.
- Project folder, recorded before removal: `ls -A` → `.claude`, `.git`,
  `seed.txt`; `ls -A .claude/worktrees` → `cmux-work-scratch-w-w1`;
  `git worktree list` → the project and `.claude/worktrees/cmux-work-scratch-w-w1`
  only (no worktree outside the folder). `realpath` →
  `~/Desktop/Code/cmux-work-scratch-w`, equal to the path it was created at,
  directly under `~/Desktop/Code`, name starting `cmux-work-scratch-`. Then
  `rm -rf ~/Desktop/Code/cmux-work-scratch-w` → exit 0;
  `test ! -e ~/Desktop/Code/cmux-work-scratch-w; echo "exit=$?"` → `exit=0`.
- `<tmp>`: `ls -A` → `instr.md`; removed with `rm` then `rmdir`; `ls -d` →
  `No such file or directory`.
- Left by Claude Code outside the scratch set, not touched (they are Claude
  Code's, not in this task's file list): two transcript folders under
  `~/.claude/projects/` (one for the project folder, one for the w1 worktree;
  none for w2, which was never sent a prompt) and the trust entry for the
  project folder in `~/.claude.json`.
- Selection: `workspace:22` was selected before the probe and after the brief
  show of the probe. While the probe ran, the user stopped and reopened one of
  their own projects (cmux's `events.jsonl`: `workspace.closed`, then
  `workspace.created` and `workspace.selected` for that project, 5 s apart,
  source `workspace.lifecycle`; no probe command named that workspace). That
  newly opened workspace was still selected at the end and was left so.

## Fallback check

Run the same day after controller decision K16 (the fallback is used because
of D2): `cmux-work` creates and owns each worker's worktree and starts
`claude` inside it without `--worktree`. `<P>` is the scratch project
`~/Desktop/Code/cmux-work-scratch-w`, `<N>` is `cmux-work-scratch-w-w1`, and
`<WT>` is `<P>/.claude/worktrees/<N>`.

Setup, with the same rules as the F run:
- A NEW `<P>`: `git init`, `seed.txt` committed as `seed` (`34ebbcd`), on branch `main`.
- A NEW `<tmp>/instr.md` with the F1 marker line.
- A NEW workspace `cmux-work-probe` (`workspace:44`), created `--focus false`
  with the same layout:
  - pane 1 is `surface:86`;
  - pane 2 is `surface:87`.

  Its terminals had no tty for 10 s. They were brought up with
  `select-workspace workspace:44`, a 1.5 s wait, then
  `select-workspace workspace:25` (the workspace selected just before). The
  same guarded send/key/read was used as before.

Events in the probe workspace that no probe command caused (from cmux's
`events.jsonl`, source `workspace.lifecycle`):
- At 07:47:37 local the probe was selected from `Home` (the user's click;
  no probe command selected a workspace then).
- At 07:47:42 a browser surface (`surface:88`, `http://localhost:59364/`,
  `origin: browser_tab`) opened in pane 2, next to `surface:87`. Port 59364
  was a listener of the worker's own Claude process. Who or what opened it
  is not established: it opened 5 s after the user selected the workspace,
  but the events do not say whether a click or the session opened it.
- At 07:47:42–53 the user selected other workspaces.
- The browser tab closed with the workspace. Nothing was typed into it.

### C0 ignore

```
git -C <P> status --porcelain                        → (nothing)
git -C <P> check-ignore -q .claude/worktrees/x; echo $?   → 1
echo '.claude/worktrees/' >> <P>/.git/info/exclude
git -C <P> check-ignore -q .claude/worktrees/x; echo $?   → 0
git -C <P> check-ignore -v .claude/worktrees/x       → .git/info/exclude:7:.claude/worktrees/	.claude/worktrees/x
```

`.git/info/exclude` held only the six comment lines `git init` writes. After
the append, its only non-comment line is `.claude/worktrees/`.

Outcome: as expected.

### C1 create

```
git -C <P> worktree add <WT> -b worktree-<N>
  → Preparing worktree (new branch 'worktree-cmux-work-scratch-w-w1')
    HEAD is now at 34ebbcd seed
git -C <P> status --porcelain             → (nothing)
git -C <P> status --porcelain --ignored   → !! .claude/
```

`git -C <P> worktree list --porcelain`, the new entry:

```
worktree ~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1
HEAD 34ebbcd…
branch refs/heads/worktree-cmux-work-scratch-w-w1
```

`git branch` → `* main`, `+ worktree-cmux-work-scratch-w-w1`. The `add`'s
exit code was not captured, because the harness shell is zsh and the probe
read `$PIPESTATUS`. Its success is shown by its output and the list; the
same command form exited `0` in C7.

Outcome: as expected. The project is not dirty; it shows `.claude/` only as
ignored.

### C2 start inside it (session name, trust)

Pane 2 was started first, typed `cd ~/Desktop/Code/cmux-work-scratch-w && claude`.
**No trust dialog appeared.** Claude Code keeps trust by path in
`~/.claude.json`, and the entry for `<P>` from the F run survived the
folder's removal (as in `Docs/mistakes-and-fixes.md`, "no trust dialog for a
re-created scratch folder"). It started in `⏵⏵ auto mode on`.

Typed into pane 1:

```
cd '<home>/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1' && claude --permission-mode auto --append-system-prompt-file <tmp>/instr.md
```

(`<home>` is the home directory, typed out in full: `~` would not expand
inside single quotes). Result:
- No trust dialog for `<WT>` and no other dialog. Header
  `~/…/.claude/worktrees/cmux-work-scratch-w-w1`, `⏵⏵ auto mode on`.
- `What is the probe marker?` → `⏺ WORKER-MARKER-5512`.
- `ps`: `~/.local/bin/claude --session-id <id> --settings {…cmux hooks…} --permission-mode auto --append-system-prompt-file <tmp>/instr.md`
  (pid 21175).
- `lsof -a -d cwd -p 21175 -Fn` → `n~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1`.

Typed into pane 2: `List the names of the local Claude sessions you can send
messages to, and tell me your own session name. Do not send any message to
anyone.` →

```
⏺ My session name is cmux-work-scratch-w-59 (ref <6 hex>).
  Local Claude sessions I can message (9):
  │ cmux-work-scratch-w-w1-6b │ <6 hex> │ idle   │ 14s ago │   (other rows: the user's sessions)
  No messages were sent.
```

Outcome: as expected. The worker is `cmux-work-scratch-w-w1-6b`, which
starts with `cmux-work-scratch-w-w1-`. A trust dialog for a project that was
never trusted could not be observed in this run (see Not tested).

### C3 cmux's record

Hook-store entry for pid 21175, with ids cut to 8 characters and the time
fields omitted:

```json
{
 "cwd": "~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1",
 "lastSubtitle": "Completed in cmux-work-scratch-w-w1",
 "launchCommand": {
  "arguments": ["~/.local/bin/claude", "--permission-mode", "auto", "--append-system-prompt-file"],
  "executablePath": "~/.local/bin/claude",
  "launcher": "claude",
  "source": "environment",
  "workingDirectory": "~/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1"
 },
 "pid": 21175,
 "sessionId": "d459ded6…",
 "surfaceId": "41F23302…",
 "workspaceId": "5E0F693A…"
}
```

In the tree, `workspace:44` has id `5E0F693A…` and `surface:86` has id
`41F23302…`.

Outcome: as expected. Unlike F4, `launchCommand.workingDirectory` is now the
worktree, because the command was typed there. The arguments still drop the
instruction file's path.

### C4 exit with uncommitted work

Typed into the worker: `Create a file named kept.txt in your current folder
containing the single character x. Do not commit it and do not run any git
command.` → `Write(kept.txt)`, `Wrote 1 line to kept.txt`. In `<WT>`,
`git status --porcelain` → `?? kept.txt`.

`/exit` + Enter: **no dialog**. The pane went straight back to the shell:

```
Resume this session with:
claude --resume <id>
user@host cmux-work-scratch-w-w1 %
```

Afterwards:
- pid 21175 was gone.
- `ls <WT>/kept.txt` → the file exists.
- `git -C <WT> status --porcelain` → `?? kept.txt`.
- `git -C <P> branch --list 'worktree-*'` → `+ worktree-cmux-work-scratch-w-w1`.
- `git -C <P> worktree list --porcelain` → `<P>` on `main`, and `<WT>` on
  `refs/heads/worktree-cmux-work-scratch-w-w1`.
- `git -C <P> status --porcelain` → (nothing).

Outcome: as expected.

### C5 restart keeps it

Typed into pane 1:
`clear && cd '<WT>' && claude --permission-mode auto --append-system-prompt-file <tmp>/instr.md`.
No dialog. Header `~/…/.claude/worktrees/cmux-work-scratch-w-w1`,
`⏵⏵ auto mode on`. New pid 23799:
- `lsof` cwd → `<WT>`.
- `git -C <WT> branch --show-current` → `worktree-cmux-work-scratch-w-w1`.
- `git -C <WT> status --porcelain` → `?? kept.txt`.
- `od -c kept.txt` → `x`.
- `git worktree list --porcelain` → the same two entries. There is no
  `locked` line: Claude Code does not lock a worktree it did not create.

Outcome: as expected.

### C6 exit clean with a commit

Typed into the worker: `In your current folder, run exactly: git add
kept.txt && git commit -m "kept" — nothing else. Do not push or change any
git config.` →

```
  Committed 898507a
⏺ Committed kept.txt as 898507a ("kept") on worktree-cmux-work-scratch-w-w1. I
  ran only that command — no push and no config changes.
```

No dialog appeared. The commit took its author from the user's global git
identity, because the scratch repo has none of its own. Afterwards
`git -C <WT> status --porcelain` → (nothing), and
`git -C <P> log --oneline worktree-<N> -2` → `898507a kept`, `34ebbcd seed`.

`/exit` + Enter: **no dialog**; `Resume this session with: claude --resume <id>`,
then the shell prompt. Afterwards:
- `ps` on `ttys006` showed only `login` and `-/bin/zsh`.
- `ls -A <WT>` → `.git`, `kept.txt`, `seed.txt`.
- `git -C <P> branch --list 'worktree-*'` → `+ worktree-cmux-work-scratch-w-w1`.
- `git -C <P> log --oneline worktree-<N> -1` → `898507a kept`.
- `git -C <P> worktree list` → `<WT>` at `898507a [worktree-cmux-work-scratch-w-w1]`.

Outcome: as expected.

### C7 exit clean with nothing done

The w2 worktree was created by hand:

```
git -C <P> worktree add <P>/.claude/worktrees/cmux-work-scratch-w-w2 -b worktree-cmux-work-scratch-w-w2
  → Preparing worktree (new branch 'worktree-cmux-work-scratch-w-w2')
    HEAD is now at 34ebbcd seed
  exit 0
git -C <P> status --porcelain → (nothing)
```

Pane 2:
- `/exit` of the plain session: no dialog (`Resume this session with: …`).
- Then typed `clear && cd '<P>/.claude/worktrees/cmux-work-scratch-w-w2' && claude --permission-mode auto --append-system-prompt-file <tmp>/instr.md`.
  No dialog; header `~/…/.claude/worktrees/cmux-work-scratch-w-w2`,
  `⏵⏵ auto mode on`; pid 25401, cwd that worktree.
- Nothing was typed into it.
- About 5 s later, `/exit` + Enter: **no dialog**, and no `Removing worktree`
  line. The pane showed only the shell prompt
  `user@host cmux-work-scratch-w-w2 %`. No resume hint was printed, because
  the session had no conversation.

Afterwards:
- pid 25401 was gone.
- `ls -A <P>/.claude/worktrees/cmux-work-scratch-w-w2` → `.git`, `seed.txt`.
- `git -C <P> branch --list 'worktree-*'` → `+ worktree-cmux-work-scratch-w-w1`,
  `+ worktree-cmux-work-scratch-w-w2`.
- `git -C <P> worktree list` lists the w2 worktree at `34ebbcd`.

Outcome: as expected. The worktree and branch remain (with `--worktree`, D2,
both were deleted).

### C8 the branch already exists, the folder does not

```
git -C <P> worktree remove <P>/.claude/worktrees/cmux-work-scratch-w-w2   → exit 0 (scratch worktree only)
ls -d <that path>                       → No such file or directory
git -C <P> branch --list 'worktree-*'   → + worktree-cmux-work-scratch-w-w1
                                            worktree-cmux-work-scratch-w-w2
git -C <P> worktree add <P>/.claude/worktrees/cmux-work-scratch-w-w2 worktree-cmux-work-scratch-w-w2
  → Preparing worktree (checking out 'worktree-cmux-work-scratch-w-w2')
    HEAD is now at 34ebbcd seed
  exit 0
git -C <that worktree> branch --show-current → worktree-cmux-work-scratch-w-w2
```

Then each form was tried where both the branch and the folder already exist
(for w1). Nothing changed:

```
git -C <P> worktree add <WT> -b worktree-<N>
  → Preparing worktree (new branch 'worktree-cmux-work-scratch-w-w1')
    fatal: a branch named 'worktree-cmux-work-scratch-w-w1' already exists
  exit 255
git -C <P> worktree add <WT> worktree-<N>          (extra check: no -b)
  → Preparing worktree (checking out 'worktree-cmux-work-scratch-w-w1')
    fatal: '<home>/Desktop/Code/cmux-work-scratch-w/.claude/worktrees/cmux-work-scratch-w-w1' already exists
  exit 128
```

Afterwards `git worktree list` and `git branch -v` were unchanged:
- w1 is at `898507a kept`;
- w2 is at `34ebbcd seed`;
- `<WT>` status → (nothing);
- `<P>` status → (nothing).

The two failures exit with different codes (255 and 128), and both print
`Preparing worktree …` on a line before the `fatal:` line. So the product
must decide "exists" itself, with `git worktree list --porcelain` and a
branch check, before choosing a form. It must not rely on these errors.
The branch check was not probed here (decision K17 names
`git show-ref --verify --quiet refs/heads/<branch>`; see Not tested).
`git branch --list` as used above is not a reliable existence test: it
prefixes each name with `+` (checked out in another worktree), `*` (the
current branch) or spaces.

Outcome: as expected.

### Cleanup (fallback run)

- Both sessions had already exited. `ps` on `ttys006` and `ttys007` showed
  only `login` and `-/bin/zsh`. The hook store had 0 entries with a scratch
  `cwd`.
- `workspace:44` was re-checked (title `cmux-work-probe`, `pinned` false) and
  closed with `cmux close-workspace --workspace workspace:44` → exit 0. The
  `cmux-work-probe` count is now `0`.
- `<P>`, recorded before removal:
  - `ls -A` → `.claude`, `.git`, `seed.txt`.
  - `.claude/worktrees` → `cmux-work-scratch-w-w1`, `cmux-work-scratch-w-w2`.
  - `git worktree list` → `<P>` and those two only.
  - `realpath` equalled `~/Desktop/Code/cmux-work-scratch-w`.
  - `rm -rf ~/Desktop/Code/cmux-work-scratch-w` → exit 0, and
    `test ! -e …; echo "exit=$?"` → `exit=0`.
- `<tmp>` (`instr.md`) was removed with `rm` and `rmdir`.
- Claude Code's transcript folders for `<P>` and the w1 worktree path are
  still under `~/.claude/projects/`, along with `<P>`'s trust entry; they
  were not touched.
- The user selected workspaces themselves during the run (see the setup
  notes). Their last choice, at 07:47:53 local, was still selected at the
  end, and the close did not change it.

## Deviations from the plan

### D1. With `--worktree`, the worktree made the project look dirty (observation from F2; superseded)

Superseded by D3 / decision K16: the product does not use --worktree. Under the owned-worktree arrangement nothing is removed, no dialog appears on /exit (C4, C6, C7), and the project stays clean (C0, C1). Product code must not press any key after /exit or answer any exit dialog.

Observed in `--worktree` mode: Claude Code creates the worktree at
`<project>/.claude/worktrees/<name>` and does not add it to any ignore file.
In a project that did not already ignore `.claude/` (or `.claude/worktrees/`),
`git status --porcelain` in the main checkout went from empty to
`?? .claude/` while the worktree existed. The ignore line the product writes
under D3 removes this (C0, C1).

### D2. Why `--worktree` is not used: Claude Code deletes a clean worktree and branch on `/exit`, and asks Keep / Remove for a dirty one (observation from F6, F7 and Cleanup)

Superseded by D3 / decision K16: the product does not use --worktree. Under the owned-worktree arrangement nothing is removed, no dialog appears on /exit (C4, C6, C7), and the project stays clean (C0, C1). Product code must not press any key after /exit or answer any exit dialog.

What was observed in `--worktree` mode, kept as the record of why it is not
used:
- `/exit` of the w2 session, whose worktree had no changes, printed
  `Removing worktree…` / `Worktree removed (no changes)` and removed both the
  worktree folder and its `worktree-<name>` branch, with no dialog. Claude
  Code did this, not any product code. This conflicts with the owner's
  decision that worktrees and branches are kept.
- Limits of this finding: automatic removal was seen once, for w2, a session
  that never received a prompt. A `--worktree` session that held a
  conversation and then exited with a clean worktree was not observed, and
  neither was one whose working tree was clean but whose branch had commits
  not on the base. Those cases are not listed under Not tested, because the
  product does not use `--worktree`. The dialog's wording ("All changes and
  commits will be lost") suggests commits are counted.
- `/exit` of the w1 session, whose worktree had uncommitted files, showed the
  `Exiting worktree session` dialog (`1. Keep worktree`, the highlighted
  default; `2. Remove worktree  All changes and commits will be lost.`).
  `escape` cancelled the exit; `enter` on option 1 kept the worktree. Under
  the owned-worktree arrangement this dialog does not appear (C4).
- Restarting with the same name reused the kept worktree and branch, with no
  dialog (F6).

### D3. The fallback is used (the decision that cmux-work owns the worktree, K16)

The brief's fallback rule alone would not have triggered it: F6 was
`deviation`, not `fail`. The controller chose it because of D2. It also
solves D1: the ignore line in `.git/info/exclude` keeps the project clean
(C0, C1). The `## Fallback check` above shows that it behaves. The branch
name is the product's own choice: `branch_name(n) = "worktree-" + n`, the
same layout Claude Code uses (F2), but nothing depends on Claude Code
deriving it.

FALLBACK: cmux-work creates the worktree itself with `git -C <project> worktree add <project>/.claude/worktrees/<name> -b worktree-<name>` (or `git -C <project> worktree add <project>/.claude/worktrees/<name> worktree-<name>` when the branch exists, or reuses an existing worktree untouched), ensures `.claude/worktrees/` is ignored through the project's `.git/info/exclude`, and starts `claude` with its cwd there, without `--worktree`; reason: a `--worktree` session removes a clean worktree and branch on `/exit` (D2).

### D4. Other facts for later tasks

- A pane holding a Claude session can come to hold a browser surface as well
  (`surface:88` in the fallback run; source not established). Code that finds
  or splits surfaces must count only surfaces of type `terminal`.
- cmux's stored launch arguments for a session drop the instruction file's
  path (`--append-system-prompt-file` is kept with nothing after it; C3, F4).
  A session restored by cmux would therefore come back without its
  instructions.

## Not tested

- A worker started while the main checkout has uncommitted changes (in both
  runs the main checkout was clean when its worktree was created).
- Behaviour over a cmux restart, including whether cmux's session restore
  brings a worker back in its worktree. Under the fallback,
  `launchCommand.workingDirectory` is the worktree (C3); in `--worktree` mode
  the arguments lacked `--worktree` (F4).
- A worker started in a project that has never been trusted: whether a
  session in `<project>/.claude/worktrees/<name>` shows a trust dialog, and
  for which path. In the fallback run the project path was still trusted
  from the F run.
- A worktree folder that exists while its branch was deleted by hand, and a
  stale `git worktree list` entry whose folder was deleted by hand (the
  "prunable" state). C8 covered only "branch exists, folder does not" and
  "both exist".
- Starting sessions in the same worktree in two panes at once (no `locked`
  marker exists under the fallback, C5).
- A project that already has its own `.claude/` content or ignores
  `.claude/` itself (the scratch project had neither).
- Pressing Enter on an empty Claude prompt that shows a suggestion.
- Two owned-worktree workers running at the same time. C7 started w2 after
  w1 had exited; only F7, in `--worktree` mode, showed two at once.
- A project whose `.git` is a file (a linked worktree or a submodule), or
  that lacks `.git/info/`.
- A worker whose branch is already checked out elsewhere.
- Commands that decision K17 adds but that were not probed here (left for a
  later live run):
  - the branch-existence check
    `git -C <project> show-ref --verify --quiet refs/heads/<branch>`;
  - the ignore-file path from `git -C <project> rev-parse --git-path info/exclude`;
  - the exit codes of `git check-ignore -q` when it hits an error (only `0`
    and `1` were seen, C0).
