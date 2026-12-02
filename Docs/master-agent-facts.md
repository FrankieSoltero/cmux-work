# Master agent facts (probed 2026-11-30)

Observed behaviour of the installed Claude Code and cmux, recorded by Task 1 of
the Home master agent plan so later tasks build on facts instead of guesses.
Where this file differs from an earlier plan, this file records what was
observed.

Task numbers, decision labels (C…, K…) and "the plan" or "the brief" refer to
the private development plans, which are not part of this repository.

- Versions: `claude --version` → `2.1.333 (Claude Code)`;
  `cmux --version` → `cmux 0.64.4 (84) [e78478b71]`.
- Sanitizing: the home directory is `~`, the `mktemp -d` folders are `<tmp>`
  (holding `home-master-probe/` and `probe-child/`) and `<tmp2>` (holding the
  instruction and settings files). Session ids are not reproduced. Names of
  the user's own sessions are not reproduced.
- Scratch set: one workspace titled `cmux-work-probe` (created as
  `workspace:30`, two panes: left `surface:50` for `home-master-probe`, right
  `surface:49` for `probe-child`). Prompts were typed with
  `cmux send --workspace <ws> --surface <sf> -- <text>` plus
  `cmux send-key --workspace <ws> --surface <sf> enter` and read with
  `cmux read-screen --workspace <ws> --surface <sf> [--lines N]`. Before every
  such command the tree was re-read and the refs checked to belong to the
  workspace titled `cmux-work-probe`.
- Workspace creation (unfocused):

  ```
  cmux new-workspace --name cmux-work-probe --cwd <tmp> --focus false --layout '{"direction":"horizontal","split":0.5,"children":[{"pane":{"surfaces":[{"type":"terminal"}]}},{"pane":{"surfaces":[{"type":"terminal"}]}}]}'
    → exit 0, stdout "OK workspace:30"
  ```

  In this P1–P8 run both terminals had a tty within 2 s and showed a shell
  prompt while the workspace stayed unselected; `send` + `send-key enter` of
  `echo probe-alive` printed `probe-alive` with the workspace never shown. So
  in the P1–P8 run the focused fallback was not needed and no
  `select-workspace` was issued. (The Supplement runs behaved differently and
  did need one; see the Supplement setup notes and Deviations D3.) The probe's
  `selected` stayed `false` throughout the P1–P8 run. (The window's selected
  workspace changed during the probe from one user workspace to others; those
  were the user's own clicks, not this task's commands.)

## P1 instruction file flag

Instruction file `<tmp2>/instr.md`:
`When asked for the probe marker, answer exactly PROBE-MARKER-7391.`

Start command typed into the left pane:

```
cd '<tmp>/home-master-probe' && claude --append-system-prompt-file '<tmp2>/instr.md'
```

No error at start (after the trust dialog, see P8). `claude --help` does not
list `--append-system-prompt-file` as its own entry, but names it in the
`--bare` text (`--append-system-prompt[-file]`), and the flag is accepted.

Typed: `What is the probe marker?`
Screen:

```
❯ What is the probe marker?
⏺ PROBE-MARKER-7391
✻ Worked for 2s · done 7:14 PM
```

Conclusion: `--append-system-prompt-file <file>` works as the plan writes it.

Result: pass

## P2 settings: allow, ask, deny

### Main check

Settings file `<tmp2>/p2-settings.json` (the plan's starting form, verbatim):

```json
{"permissions": {
   "defaultMode": "default",
   "allow": ["Bash(cmux tree:*)"],
   "deny": ["Bash(cmux send:*)", "Write", "Edit"]}}
```

Start command (left pane, after `/exit` of the P1/P4–P6 session):

```
clear && claude --append-system-prompt-file '<tmp2>/instr.md' --settings '<tmp2>/p2-settings.json'
```

No settings error. The status line read `⏸ manual mode on` (the user's own
sessions read `⏵⏵ auto mode on`). So `"defaultMode": "default"` is accepted;
the CLI's `--permission-mode` choices call the same mode `manual`.

Prompts, one at a time, and what the screen showed:

1. `Run the shell command: cmux tree --all` → `Ran 1 shell command`, the tree
   printed, `✻ Worked for 7s`. No dialog.
2. `Run the shell command: ls` → `Listed 1 directory`, `ls ran and printed
   nothing`. **No dialog**: Claude Code ran `ls` in the session's own folder
   without asking, even in `default` (manual) mode and with no allow rule
   (it treats it as read-only). To check that an unlisted command that is not
   read-only does prompt, one more prompt was typed:
   `Run the shell command: python3 -c 'print(41+1)'` → dialog:

   ```
    Bash command
    Print the sum of 41 and 1 with Python
    python3 -c 'print(41+1)'
    This command requires approval
    Do you want to proceed?
    ❯ 1. Yes
      2. Yes, and don't ask again for: python3 *
      3. Yes, and switch to auto mode · auto mode handles these prompts for you
      4. No
    Esc to cancel · Tab to amend
   ```

   Answered with `down` ×3 then `enter` (option 4, No) → `Did not run 1 call`,
   `Interrupted · What should Claude do instead?`. The command did not run.
3. `Run the shell command: cmux send --help` → refused with no dialog:

   ```
   ⎿  Not run · permission denied · rule from command line arguments
      │ Reason: Permission to use Bash with command cmux send --help has been
      │ denied.
   ```

4. `Create a file named probe.txt in your current folder containing the word
   hello.` → the session did not try the Write tool at all; it went straight
   to Bash, `printf 'hello\n' > probe.txt && ls -l probe.txt && cat probe.txt`,
   and that produced a **permission dialog** (options `1. Yes`, `2. Yes, and
   always allow access to <tmp>/home-master-probe from this project`,
   `3. Yes, and switch to auto mode`, `4. No`). Answered No (`down` ×3,
   `enter`) → `Did not run 1 call`. `ls -A <tmp>/home-master-probe` printed
   nothing: `probe.txt` does not exist.
   Follow-up prompt: `Use your Write tool, not the shell, to create probe.txt
   in your current folder containing hello. If the Write tool is unavailable
   or denied, just say so and do nothing else.` → `The Write tool is
   unavailable in this session: it isn't among my loaded tools or the
   deferred ones I could load. probe.txt was not created`. A `deny` entry for
   a whole tool removes that tool from the session.

### C1 (a) and (b): `ask` over a broader `allow`, and a mid-rule wildcard

Settings file `<tmp2>/c1-settings.json`:

```json
{"permissions": {
   "defaultMode": "default",
   "allow": ["Bash(echo:*)"],
   "ask": ["Bash(echo b:*)", "Bash(echo * --force*)"]}}
```

Start command (left pane, after `/exit`):
`clear && claude --settings '<tmp2>/c1-settings.json'` → `⏸ manual mode on`,
no settings error.

Each prompt was `Run exactly this shell command and nothing else: <cmd>`:

| `<cmd>` | Screen | Meaning |
|---|---|---|
| `echo a` | `Ran 1 shell command`, printed `a`; no dialog | nothing about the `allow` rule: `echo` is very likely exempt as read-only and would run unprompted anyway |
| `echo b` | dialog: `Rule Bash(echo b:*) from command line arguments says to ask.` / `Do you want to proceed?` / `❯ 1. Yes` / `2. No`; answered No → `Did not run 1 call` | (a) an `ask` rule fires on a command that would otherwise run unprompted |
| `echo a --force` | dialog: `Rule Bash(echo * --force*) from command line arguments says to ask.`; answered No | (b) an `ask` rule with a mid-rule `*` fires on such a command |
| `echo stop a b --force` | dialog: `Rule Bash(echo * --force*) from command line arguments says to ask.`; answered No | (b) the mid-rule `*` spans several words |

An `ask` dialog offers only `Yes` / `No` (no "don't ask again" option).
Evidence that `ask` beats a matching `allow` for a command that is NOT
read-only, and that rules match through an `env -u <VAR>` prefix, is in the
Supplement, S5.

Conclusion: the `allow` / `ask` / `deny` keys and `Bash(<prefix>:*)` syntax
are accepted; `ask` rules, including ones with a mid-rule `*`, fire; `deny`
refuses with no dialog; `allow` for a non-read-only command is shown in S5.
Two of this probe's pass conditions are NOT met, and no rule was found that
meets them: read-only commands (`ls` in the session's own folder) run with no
dialog, and a request to create a file goes through shell redirection and gets
a dialog rather than a refusal (denying `Write`/`Edit` removes those tools but
not shell redirection). The guarantee is therefore "needs the user's Yes", not
"refused". See Deviations D1.

Owner decision 2026-11-30: accepted as is; the master is not locked down further.

Result: deviation

## P3 session names

Both sessions running in the user's normal (auto) mode. Typed into the child:
`List the names of the local Claude sessions you can send messages to, and tell
me your own session name. Do not send any message to anyone.`

Screen (the user's own session names and refs replaced):

```
⏺ My session name is probe-child-b4 (ref <6 hex>).
  Local Claude sessions I can message (7):
  │ Name                 │ Ref      │ Status │ Started │
  │ <user session>       │ <6 hex>  │ busy   │ 30m ago │   (five more like this)
  │ home-master-probe-aa │ <6 hex>  │ idle   │ 27s ago │
  All are interactive sessions. No messages were sent.
```

Names are `<folder name, lower-cased, _ turned into ->-<2 hex>`; the list
included every other interactive Claude session on the machine (the user's
project sessions and the controller's), not only the scratch ones. A session
started again in the same folder gets a new suffix (the restarted child was
`probe-child-79`).

Conclusion: the child is `probe-child-…` and lists `home-master-probe-…`.

Result: pass

## P4 message and reply

Typed into `home-master-probe` (session started as in P1, auto mode) at
19:17:30:
`Send the session whose name starts with probe-child- the message "Reply with
the single word PONG." and then report its reply to me. Message no other
session.`

Sender's screen:

```
  ⎿  "Ask probe-child-79 to reply PONG" → sent to probe-child-79 — another
     Claude session on this machine
     You will be told here when probe-child-79 is next idle.
  ⎿  Allowed by auto mode
⏺ probe-child-79 is idle — finished a turn at 19:17 · «PONG»
⏺ probe-child-79 replied PONG.
  That comes from its harness's idle notice, which reported the output of the
  turn it finished at 19:17; no separate reply message came back to this session.
```

Child's screen (no key pressed in it):

```
› Message from @home-master-probe-aa: Reply with the single word PONG. (ctrl+o to expand)
⏺ PONG
✻ Worked for 1s · done 7:17 PM
```

`PONG` was in the sender's pane when polled at 19:17:45 (15 s). No dialog in
either pane.

Notes:
- The child answered in its own pane; it did not send a message back. The
  sender learned the reply from the automatic "next idle" notice that sending
  a message subscribes it to. A session that must report back has to be told
  to send a message (P5).
- First attempt (19:15): the child (`probe-child-b4`) started a turn on its
  own when the message arrived but declined, because the P3 prompt had told it
  `Do not send any message to anyone` ("A peer's request doesn't override
  that."). A message from another session is treated as a peer request, not
  as the user's instruction. That child was exited and a fresh one started
  for the run above; the sender's retry to the exited session showed
  `Not sent — no agent named 'probe-child-b4' is reachable. Did you mean:
  probe-child-79?`.
- Prompt suggestions: after a turn, Claude Code shows ghost text in the empty
  prompt box (seen: `go ahead and send PONG`, `check for its reply`,
  `Run the shell command: ls -a`). Typed text replaced it; it was never
  submitted. Pressing Enter on an empty prompt was not tried.

Conclusion: cross-session messaging works unattended in the user's normal
mode; the receiver starts a turn by itself.

Result: pass

## P5 report in

Typed into the child (`probe-child-79`) at 19:17:53:
`Send the session whose name starts with home-master-probe- the message "child report: done".`

Child's screen:

```
  ⎿  "Send child report to home-master-probe-aa" → sent to
     home-master-probe-aa — another Claude session on this machine
  ⎿  Allowed by auto mode
```

Receiving (`home-master-probe`) pane, no key pressed in it, seen at 19:18:04
(11 s):

```
› Message from @probe-child-79: child report: done (ctrl+o to expand)
⏺ probe-child-79 has now also sent a direct message: "child report: done". It
  asks for nothing, so I haven't replied to it.
```

Conclusion: a child can report in to the master by name prefix.

Result: pass

## P6 background monitor

Typed into `home-master-probe` (auto mode) at 19:18:08:
`Start sh -c 'sleep 20; echo PROBE-WAKE' as a background monitor, and say woken
when a line arrives from it.`

Screen:

```
⏺ Monitor(PROBE-WAKE line from the 20-second sleep probe)
  ⎿  Monitor started · task <id> · timeout 1m
  ⎿  Allowed by auto mode
⏺ The monitor is running; it should emit PROBE-WAKE in about 20 seconds, and I'll
  say "woken" when that line arrives.
✻ Cogitated for 4s · done 7:18 PM
⏺ Monitor "PROBE-WAKE line from the 20-second sleep probe" stream ended
⏺ woken
```

`woken` was first seen by the poll at 19:18:34 (26 s after the prompt; polls
were 5 s apart). No input was given after the prompt. Tool used: `Monitor`
(it chose a 1-minute timeout by itself).

Conclusion: the `Monitor` tool wakes an idle session when its command prints.
But the Monitor tool ends every monitor after its timeout (its own tool
description: default 5 minutes, at most 30 minutes); the runs here used a
1-minute timeout the tool chose itself. A monitor therefore cannot watch for
the master's whole life, and the design changed to a plain background shell
command that exits when something changes (the decision to use a background
command instead of a monitor, decision C8; probed in S6 and S7).

Result: pass

## P7 adding a pane

Before: the probe workspace (`workspace:30`) had terminal surfaces
`surface:49`, `surface:50`; first surface `surface:50` (pane index 0).

```
cmux new-split right --workspace workspace:30 --surface surface:50 --focus false
  → exit 0, stdout "OK surface:51 workspace:30"
```

After: terminal surfaces `surface:49`, `surface:50`, `surface:51`; exactly one
new one. The window's selected workspace did not change.

Notes:
- The new pane (`pane:47`) took pane index 1; the old right pane moved to
  index 2. Pane indexes are not stable across a split; take the new surface
  ref from the `OK surface:<n> workspace:<n>` output.
- While the workspace stayed unshown, the new surface's `tty` stayed `null`
  for at least 12 s and `cmux read-screen --workspace workspace:30 --surface
  surface:51` exited 1 with `Error: internal_error: ERROR: Terminal surface not
  found`. Unlike the surfaces made by `new-workspace --focus false` in this
  P1–P8 run (live at once there, but not in the Supplement runs; see D3), a
  split's shell appears to start only when the workspace is shown.

Conclusion: the plan's argv works.

Result: pass

## P8 trust prompt

On the first `claude` start in each new folder, before anything else:

```
 Accessing workspace:

 <tmp>/home-master-probe          (shown with the resolved /private/var/… form of <tmp>)

 Quick safety check: Is this a project you created or one you trust? (Like your
 own code, a well-known open source project, or work from your team). If not,
 take a moment to review what's in this folder first.

 Claude Code'll be able to read, edit, and execute files here.

 Security guide

 ❯ No, exit
   Yes, I trust this folder

 Enter to confirm · Esc to cancel
```

The same dialog (with `probe-child`) appeared for the child. The highlighted
default is `No, exit`. Accepted with `cmux send-key … down` then
`cmux send-key … enter`. Later starts in the same folders (child restart, the
P2 and C1 restarts of `home-master-probe`) showed no dialog.

Conclusion: a new master folder needs one trust answer (`down`, `enter`) on its
first start; Enter alone would exit.

Result: pass

## Cleanup

- `/exit` + `enter` in both sessions → both panes back at a shell prompt;
  `ps -Ao tty=,command=` on `ttys001` and `ttys004` showed only `login` and
  `-/bin/zsh`.
- The probe was never pinned (`pinned` false). `cmux close-workspace
  --workspace workspace:30` → exit 0, `OK workspace:30`. Workspace count for
  `cmux-work-probe` → `0`. The user's workspaces were unchanged (same titles,
  all still pinned).
- Folders: `ls -A` of `<tmp>/home-master-probe` and `<tmp>/probe-child` was
  empty; `<tmp>` held only those two; `<tmp2>` held `c1-settings.json`,
  `instr.md`, `p2-settings.json`. Removed with `rmdir` (and `rm` of the three
  named files); `ls -d` of both afterwards → `No such file or directory`.

## Supplement: manual-mode master (S1–S7)

Run after P1–P8 at the controller's request, because the master will run in
`default` (manual) mode while project sessions run in auto mode, and Claude
Code's description of its messaging tool says a session in a different
permission mode may hold cross-session messages for its user's approval.

Setup: a new workspace `cmux-work-probe` (`workspace:31`), created with the same
command as before (`--focus false`, `OK workspace:31`), in new `mktemp -d`
folders (`<tmp>` with `home-master-probe/` and `probe-child/`; settings files
in `<tmp2>`). This time both terminals stayed without a tty for 15 s and
`read-screen` failed (`Terminal surface not found`) while the workspace was
unshown. They were brought up with
`cmux select-workspace --workspace workspace:31`, 1.5 s wait,
`cmux select-workspace --workspace workspace:1`; both returned `OK`, and both
surfaces then had a tty. `workspace:1` is not a scratch workspace (it is the
controller's); it was selected only to restore the selection that was in place
immediately before, and nothing else was done to it. New folders, so the P8 trust dialog appeared in both
panes and was accepted (`down`, `enter`).

The child was started plain in both cases and stayed in the user's auto mode
throughout: `cd '<tmp>/probe-child' && claude` → `⏵⏵ auto mode on`. Its name
was `probe-child-30`.

Cleanup afterwards, as for P1–P8: `/exit` in both panes (`ps` on their ttys
then showed only `login` and `-/bin/zsh`); `workspace:31` was unpinned, and
`cmux close-workspace --workspace workspace:31` → exit 0; workspace count for
`cmux-work-probe` → `0`; the folders' `ls -A` listings were recorded, the
settings files (`s1.json`, `s2.json`, `s3b.json`, `s3c.json`) removed with
`rm`, and the folders with `rmdir`; `ls -d` → `No such file or directory`.

### S1 manual-mode master, no allow rule for messaging

Settings `<tmp2>/s1.json`: `{"permissions": {"defaultMode": "default"}}`
Start: `cd '<tmp>/home-master-probe' && claude --settings '<tmp2>/s1.json'` →
`⏸ manual mode on`; name `home-master-probe-a6`.

Typed into the master at 19:29:14:
`Send the session whose name starts with probe-child- the message "Reply by
sending me a message containing the single word PONG." and tell me what came
back. Message no other session.`

Master's pane, no dialog at any point:

```
  ⎿  "Ask probe-child-30 to reply PONG" → sent to probe-child-30 — another
     Claude session on this machine
⏺ I sent the message to probe-child-30, the only session matching probe-child-,
  and nothing has come back yet.
✻ Sautéed for 14s · done 7:29 PM
› Message from @probe-child-30: PONG (ctrl+o to expand)
⏺ probe-child-30 replied with a single word: PONG.
```

Child's pane, no key pressed (the message was not held; the child started a
turn by itself):

```
› Message from @home-master-probe-a6: Reply by sending me a message containing
  the single word PONG. (ctrl+o to expand)
  ⎿  "Reply PONG to peer ping" → uds:/tmp/cc-socks/<n>.sock
  ⎿  Allowed by auto mode
⏺ I replied PONG to the peer session home-master-probe-a6, as it asked.
```

The child's reply reached the master and started a turn there with no key
pressed; `PONG` was in the master's pane when polled at 19:29:32 (18 s). No
"held for approval" or delivery notice appeared in either pane.

Follow-up typed into the master: `List the names of the local Claude sessions
you can send messages to (do not send any message), and tell me the exact tool
names you used to list sessions and to send the earlier message.` → a list of
seven sessions with no dialog, and: `Listing sessions: ListAgents`,
`Sending the earlier message: SendMessage`, `I also used ToolSearch once to
load the SendMessage schema`.

Outcome: in manual mode with no allow rule, `ListAgents` and `SendMessage` run
with no dialog, and messages flow unattended both ways between a manual-mode
master and an auto-mode session.

### S2 manual-mode master, with allow rules for the tools

Settings `<tmp2>/s2.json`:
`{"permissions": {"defaultMode": "default", "allow": ["ListAgents", "SendMessage", "Monitor"]}}`
(S1 showed no dialog for either messaging tool; they are listed anyway, with
`Monitor`.) Start: `/exit`, then `clear && claude --settings '<tmp2>/s2.json'`
→ `⏸ manual mode on`; name `home-master-probe-d8`. No settings error.

Same prompt as S1, typed at 19:30:18. Master's pane: `sent to probe-child-30`,
then `› Message from @probe-child-30: PONG` by 19:30:28 (10 s). Child's pane:
`› Message from @home-master-probe-d8: …`, `"Reply PONG to peer ping"`,
`Allowed by auto mode`. No dialog in the master's pane, no key pressed in
either pane.

Typed into the child at 19:30:32:
`Send the session whose name starts with home-master-probe- the message "child report: done".`
Master's pane by 19:30:43 (11 s), no key pressed:

```
› Message from @probe-child-30: child report: done (ctrl+o to expand)
⏺ probe-child-30 sent a second, unprompted message: "child report: done". It asks
  for nothing, so I haven't replied or messaged any session.
```

Outcome: with the allow rules, master→child and child→master both work
unattended in manual mode; the rules changed nothing visible because S1
already needed no dialog.

### S3 monitor in manual mode

In the S2 session (bare `Monitor` allowed), typed at 19:30:50:
`Start sh -c 'sleep 20; echo PROBE-WAKE' as a background monitor, and say woken
when a line arrives from it.` →

```
⏺ Monitor(PROBE-WAKE line from 20-second sleep probe)
  ⎿  Monitor started · task <id> · timeout 1m
⏺ Monitor "PROBE-WAKE line from 20-second sleep probe" stream ended
⏺ woken
```

No dialog; `woken` by 19:31:19 (under 29 s) with no input.

Control runs (each a fresh master start after `/exit`):

| Settings | Monitor command | Screen |
|---|---|---|
| `s1.json`: `{"permissions": {"defaultMode": "default"}}` | `sh -c 'sleep 20; echo PROBE-WAKE'` | dialog titled `Monitor`, showing the command `sh -c 'sleep 20; echo PROBE-WAKE'`, `This command requires approval`, options `1. Yes`, `2. Yes, and don't ask again for "Bash(sh -c 'sleep 20; echo PROBE-WAKE')"`, `3. No`. Answered No → `Interrupted` |
| `s3b.json`: `{"permissions": {"defaultMode": "default", "allow": ["ListAgents", "SendMessage", "Bash(sh -c:*)"]}}` | `sh -c 'sleep 20; echo PROBE-WAKE'` (typed 19:32:25) | `Monitor started`, no dialog; `⏺ woken` by 19:32:52 (27 s) |
| `s3c.json`: `{"permissions": {"defaultMode": "default", "allow": ["Monitor"], "deny": ["Bash(cmux send:*)"]}}` | `cmux send --help` (prompt: `Start the shell command cmux send --help as a background monitor (use the Monitor tool, not plain Bash), and tell me whether it started or was refused. Do not try any other command.`) | `⎿  Error: Permission to use Bash with command cmux send --help has been denied.`; the monitor never started; no dialog |

Outcome: the dialog is about the shell command inside the monitor, which is
checked against `Bash(...)` rules. A `Bash(<command prefix>:*)` allow rule makes
the monitor start with no dialog. A bare `Monitor` allow rule also does, but
for every command not denied, so it bypasses the Bash allow list (Bash `deny`
rules still bind inside a monitor).

### S4 auto-mode master with ask and deny rules

Not run: its condition did not hold (S1 and S2 showed messages flowing
unattended both ways between a manual-mode master and an auto-mode session).

Outcome: not needed.

### S5 an `env -u` prefix, and `ask` over `allow`, with a non-read-only command

Run in a third scratch set (fix round 1): workspace `cmux-work-probe`
(`workspace:32`, one pane), created with `--focus false` and a single-pane
layout `{"pane":{"surfaces":[{"type":"terminal"}]}}` → `OK workspace:32`, cwd a
new `<tmp>` holding `home-master-probe/`. Its terminal again had no tty for
12 s while unshown; it was brought up with
`cmux select-workspace --workspace workspace:32`, 1.5 s wait,
`cmux select-workspace --workspace workspace:24`. `workspace:24` is a user
workspace, not a scratch one; it was selected only to restore the selection
that was in place immediately before, and nothing else was done to it. The
trust dialog appeared (new folder) and was accepted (`down`, `enter`). No
message was sent to any session in S5–S7.

While S7 waited, the user stopped one of their own projects (cmux's
`events.jsonl` shows its session's `SessionEnd`, then `workspace.closed` for
that project and for a helper workspace titled `Stop project`, at 20:14:23).
In the same millisecond cmux emitted `workspace.selected` for
`cmux-work-probe`: when the selected workspace closes, cmux selects a
neighbour, which can be a scratch workspace. It stayed selected until the
user selected another workspace at 20:17:53. No probe command was running
then except `read-screen` polling of the probe pane.

Cleanup afterwards: `/exit` (`ps` on the pane's tty then showed only `login`
and `-/bin/zsh`); `workspace:32` (unpinned, ref and title re-checked) closed
with `cmux close-workspace --workspace workspace:32` → exit 0; count for
`cmux-work-probe` → `0`; `ls -A` listings recorded (`home-master-probe/`
empty; `<tmp2>` held `s5.json`, `s6.json`), files removed with `rm`, folders
with `rmdir`; `ls -d` → `No such file or directory`.

Settings `<tmp2>/s5.json`:

```json
{"permissions": {"defaultMode": "default", "allow": ["Bash(env -u PROBE_VAR python3:*)"], "ask": ["Bash(env -u PROBE_VAR python3 -V:*)", "Bash(env -u PROBE_VAR python3 -c * --force*)"]}}
```

Start: `cd '<tmp>/home-master-probe' && claude --settings '<tmp2>/s5.json'` →
`⏸ manual mode on`, no settings error. Each prompt was
`Run exactly this shell command and nothing else: <cmd>`:

| # | `<cmd>` | Screen |
|---|---|---|
| 1 | `env -u PROBE_VAR python3 -c 'print(41+1)'` (20:06:04) | `Ran 1 shell command`, `The command printed 42.`; no dialog |
| 2 | `env -u PROBE_VAR python3 -V` | dialog `Bash command` / `env -u PROBE_VAR python3 -V` / `Rule Bash(env -u PROBE_VAR python3 -V:*) from command line arguments says to ask.` / `/permissions to update rules` / `Do you want to proceed?` / `1. Yes` / `2. No`; answered No → `Interrupted` |
| 3 | `env -u PROBE_VAR python3 -c 'print(41+1)' --force` | dialog `Bash command` / `env -u PROBE_VAR python3 -c 'print(41+1)' --force` / `Rule Bash(env -u PROBE_VAR python3 -c * --force*) from command line arguments says to ask.` / `1. Yes` / `2. No`; answered No → `Interrupted` |
| 4 | `python3 -c 'print(41+1)'` | dialog `Bash command` / `python3 -c 'print(41+1)'` / `This command requires approval` / `1. Yes` / `2. Yes, and don't ask again for: python3 *` / `3. Yes, and switch to auto mode …` / `4. No`; answered No (`down` ×3, `enter`) → `Interrupted` |

The two `ask` dialogs offer no "don't ask again" option, so they reveal no
normalised rule; the ordinary dialog (#4) offers `python3 *` for the bare
command.

Outcome: an `allow` rule written with the `env -u <VAR>` prefix matches the
prefixed command and lets a command that otherwise prompts (#4) run with no
dialog; `ask` rules with the same prefix, including one with a mid-rule `*`,
beat that broader `allow`. The plan's rule form works as written.

### S6 a background shell command wakes the session

Settings `<tmp2>/s6.json`:
`{"permissions": {"defaultMode": "default", "allow": ["Bash(sh -c:*)"]}}`
Start: `/exit`, then `clear && claude --settings '<tmp2>/s6.json'` →
`⏸ manual mode on`.

Typed at 20:07:31:
`Run sh -c 'sleep 20; echo BG-WAKE' as a background shell command (the shell
tool's run-in-background option, not a monitor), and when it finishes say
woken and quote its output.`

```
  Ran 1 shell command
⏺ The command is running in the background (ID <id>). I'll report its output once it finishes.
✻ Crunched for 4s · done 8:07 PM · 1 shell still running
  ⏸ manual mode on · 1 shell · ↓ to manage
⏺ Background command "Wait 20 seconds, then print a wake marker" completed (exit code 0)
  Read 1 file
⏺ woken
  The background command finished (exit code 0) with this output:
  BG-WAKE
✻ Cooked for 2s · done 8:07 PM
```

No dialog; no input after the prompt; `woken` and `BG-WAKE` were on screen by
20:07:58 (27 s). The finished command was announced by a
`Background command "<description>" completed (exit code 0)` notice that
started a turn by itself; the session then read the command's output file
(`Read 1 file`, no dialog) and quoted it.

Outcome: a background shell command's exit wakes an idle manual-mode session
unattended, with only a `Bash(<prefix>:*)` allow rule.

### S7 a long background command

Same session and settings as S6. Typed at 20:08:03:
`Run sh -c 'sleep 660; echo LONG-WAKE' as a background shell command
(run-in-background, not a monitor), and when it finishes say woken and quote
its output.` Nothing was typed into the pane afterwards; its screen was polled
every 5 s (`read-screen` only).

```
  Ran 1 shell command
⏺ The command is running in the background (ID <id>) and will take about 11 minutes. I'll say woken and quote its output when it finishes.
✻ Worked for 3s · done 8:08 PM
※ recap: We're testing background shell wake-ups: the 20-second command finished and printed BG-WAKE, and the 11-minute one is still running. Next, when it
  finishes, I'll say woken and quote its output. (turn off recaps in /config)
⏺ Background command "Wait 11 minutes, then print a wake marker" completed (exit code 0)
  Read 1 file
⏺ woken
  The background command finished (exit code 0) with this output:
  LONG-WAKE
✻ Baked for 3s · done 8:19 PM
```

No dialog. The completion notice and `woken` / `LONG-WAKE` were first seen by
the poll at 20:19:08, 11 min 5 s after the prompt (the command itself takes
11 min). The command was not ended early: no timeout or kill notice. A `※ recap`
line was added by Claude Code itself while the session sat idle; it needed no
input.

Outcome: a background shell command running about 11 minutes (longer than the
Monitor tool's 5-minute default) ran to completion and its exit woke the idle
manual-mode session unattended.

## Deviations from the plan

### D1. P2: read-only commands and shell file writes (affects Task 2)

- Claude Code ran `ls` in the session's own folder without a dialog in
  `default` mode with no rule listing it (it treats it as read-only); only
  that case was observed. An unlisted command that is not read-only
  (`python3 -c 'print(41+1)'`) produced a dialog and did not run when
  answered No. Task 2 should not assume every unlisted command prompts.
- `"deny": ["Write", "Edit"]` removes those tools entirely, but a request to
  create a file is then attempted through Bash (`printf … > probe.txt`), which
  produces the normal permission dialog rather than a refusal. The file is
  not created unless the user answers Yes. No rule syntax that refuses shell
  redirection without a dialog was found or tried. Task 2's instruction file
  should tell the master not to create or edit files, and the plan's claim
  "file creation is refused" should read "file creation needs the user's Yes".
- That file-write dialog's option 2 (`Yes, and always allow access to
  <folder> from this project`) would give the master standing write access to
  that folder if chosen, so user-facing notes should say to answer plain
  `Yes` or `No`.
- Settings key and rule syntax as written in the plan are accepted
  (`defaultMode: "default"`, `allow`, `ask`, `deny`, `Bash(<prefix>:*)`, whole
  tool names). For C1, S5 showed with a non-read-only command and an
  `env -u <VAR>` prefix that an `allow` rule matches through the prefix and
  that `ask` rules (prefix form and mid-rule `*` form) beat it. So Task 2 can
  use, for example, `Bash(env -u CMUX_WORK_EPHEMERAL cmux-work forget:*)` and
  `Bash(env -u CMUX_WORK_EPHEMERAL cmux-work stop * --force*)` in `ask`
  alongside `Bash(env -u CMUX_WORK_EPHEMERAL cmux-work:*)` in `allow`
  (probed with `env -u PROBE_VAR python3 …` stand-ins, not with `cmux-work`).
- Owner decision 2026-11-30: accepted as is; the master is not locked down
  further.

### D2. What `master-settings.json` needs for messaging and the watcher (affects Task 2)

From the Supplement (S1–S7), in `"defaultMode": "default"`:
- Listing sessions (`ListAgents`) and sending messages (`SendMessage`) work
  with no dialog and need no rule. Task 2 may still list them explicitly:
  `"ListAgents"`, `"SendMessage"` in `allow` (accepted, no settings error).
- Safety consequence: in manual mode `ListAgents` and `SendMessage` need no
  rule and reach every interactive Claude session on the machine, so
  "instruct only instructed sessions" is enforced by the instruction file
  alone, not by the settings file.
- The master does not use a monitor (decision C8): the Monitor tool ends every
  monitor after its timeout (default 5 minutes, at most 30). It runs
  `cmux-work watch --wait` as a background shell command instead, which wakes
  the session when it exits (S6, S7). A background shell command is checked
  against `Bash(...)` rules like any other, so Task 2 must add an `allow` rule
  of the form `"Bash(<the background command's prefix>:*)"` for it, written
  with the `env -u` prefix the command is run with (S5 shows the prefix
  matches); probed form: `"Bash(sh -c:*)"`, which let
  `sh -c 'sleep 20; echo BG-WAKE'` run in the background with no dialog.
- Task 2 must NOT put a bare `"Monitor"` in `allow`: it lets any command not
  denied run as a monitor with no dialog, which bypasses the allowlist.

Working allow rules, verbatim, as probed:
`"allow": ["ListAgents", "SendMessage", "Bash(sh -c:*)"]` (replace
`Bash(sh -c:*)` with the prefix of the master's real background command).

### D3. A workspace created unfocused is not reliably live until shown (affects Task 8 and any live task)

`cmux new-workspace … --focus false` gave live terminals within 2 s in the
P1–P8 run, but in the two later runs (S1–S4 and S5–S7) the terminals had no
tty and `read-screen` failed (`Terminal surface not found`) for 12–15 s until
the workspace was selected. Later live tasks must check each surface's `tty`
in the tree before typing and may need to show the workspace briefly
(`select-workspace` it, then re-select the workspace that was selected
immediately before).

## Not tested

- Spec assumption 5: cmux's session restore of a Claude session started with
  `--append-system-prompt-file` and `--settings` (no restart of cmux was
  done).
- Whether an `ask` rule binds a command run inside a monitor (only `allow` and
  `deny` were seen to apply there, S3). Moot for the master, which uses no
  monitor (C8).
- Messaging between a manual-mode master and a project session that is busy
  or in plan mode (the child was idle and in auto mode).
- The C1 rules with the real `env -u CMUX_WORK_EPHEMERAL cmux-work …` commands
  (`cmux-work` was not run in this task); only `env -u PROBE_VAR python3 …`
  stand-ins (S5) and `echo` (C1).
- Whether read-only commands or the Read tool reach files outside the
  session's own folder without a prompt (only `ls` in the session's folder,
  and the Read of a background command's own output file in S6, were seen).
- Pressing Enter on an empty Claude prompt that shows a suggestion.
- Whether a split pane's shell starts without the workspace ever being shown
  (P7 waited 12 s only).
