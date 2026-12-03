# cmux facts (probed 2026-11-30)

Observed behaviour of the installed cmux, recorded by Task 2 so later tasks build
on facts instead of guesses. Where this file differs from an earlier plan,
this file records what was observed.

Task numbers, decision labels (C…, K…) and "the plan" or "the brief" refer to
the private development plans, which are not part of this repository.

- Version: `cmux --version` → `cmux 0.64.4 (84) [e78478b71]`.
- Probe workspaces: `cmux-work-probe` and `cmux-work-probe-home`, created with
  `--focus false` and a `mktemp -d` directory as cwd (shown below as `<tmp>`).
  Both were closed at the end (see F8).
- Sanitizing: real UUIDs are shown as `<UUID>`, the home directory as `~`, the
  temp directory as `<tmp>`, the shell prompt's user and host as `user@host`.
  Titles of the user's own workspaces and surfaces are not reproduced.
- Probe harness note: the shell used for probing was zsh, which does not
  word-split an unquoted `$var`. A first F5 attempt passed `"--action pin"` as
  one argument and cmux answered `Error: invalid_params: Unknown workspace
  action` (exit 1). That was the harness, not cmux; every command below passed
  each flag as its own argument (as `cmuxwork.cmux.run` will, via an argv list).

## F1 tree JSON

Command: `cmux --id-format both tree --all --json`
Exit code: `0`

Observed key structure (every key present on every object of that kind):

```
<root>                               active, caller, windows
caller / active                      is_browser_surface, pane_id, pane_ref, surface_id, surface_ref,
                                     surface_type, tab_id, tab_ref, window_id, window_ref,
                                     workspace_id, workspace_ref
windows[]                            active, current, id, index, key, ref, selected_workspace_id,
                                     selected_workspace_ref, visible, workspace_count, workspaces
windows[].workspaces[]               active, description, id, index, panes, pinned, ref, selected, title
windows[].workspaces[].panes[]       active, focused, id, index, ref, selected_surface_id,
                                     selected_surface_ref, surface_count, surface_ids, surface_refs,
                                     surfaces
...panes[].surfaces[]                active, focused, here, id, index, index_in_pane, pane_id,
                                     pane_ref, ref, selected, selected_in_pane, title, tty, type, url
```

Confirms Task 3's tree shape: workspaces have `id`, `ref`, `title`,
`description`, `pinned`, `panes[]`; surfaces have `id`, `ref`, `title`, `tty`,
`type`, `pane_ref`.

Value facts:
- IDs are upper-case UUIDs; refs look like `window:1`, `workspace:2`, `pane:5`,
  `surface:9`, `tab:4`.
- `description` is `null` when unset, a string when set; `pinned` is a boolean.
- `tty` is the bare form (`"ttys011"`, no `/dev/`). It is `null` right after a
  workspace is created and is filled in once the shell has started (about 1 s).
- A new terminal surface's `title` is `"Terminal"`; once the shell runs it
  becomes the abbreviated cwd (for example `"…/T/tmp.XXXXXXXX"`).
- The workspace colour is NOT in the tree JSON (no colour key at any level);
  it shows in `sidebar-state` as `color=`.
- A surface's `type` is `"terminal"`; `url` is `null` for terminals.
- The order of `workspaces[]` is sidebar order. A workspace created with
  `--focus false` is inserted directly after the selected workspace (observed:
  `[A]` → create probe → `[A, probe]` → create probe-home → `[A, probe-home, probe]`).

A sanitized capture (two probe workspaces plus the user's one, hand-extended
with a second surface in one pane) is `tests/fixtures/tree.json`.

## F2 sidebar state

Command: `cmux sidebar-state`
Exit code: `0`
Output (verbatim apart from ids and the home path):

```
tab=<UUID>
color=none
cwd=~/Desktop/Code
focused_cwd=~/Desktop/Code
focused_panel=<UUID>
git_branch=none
pr=none
pr_label=none
ports=none
progress=none
status_count=1
  claude_code=Running icon=bolt.fill color=#4C8DFF
meta_block_count=0
log_count=0
```

- `tab=` holds the workspace's UUID (it equals `$CMUX_WORKSPACE_ID`).
- With no `--workspace` it reports `$CMUX_WORKSPACE_ID`. Task 3's form
  `cmux sidebar-state --workspace <ref>` also works for another workspace:
  `cmux sidebar-state --workspace workspace:2` on the probe → exit `0`, with
  `color=#A04000` (after F5's set-color), `cwd=<tmp>`, `status_count=0` and no
  indented status lines.

Saved as `tests/fixtures/sidebar_state.txt` with ids replaced by fakes.

## F3 project layout

Command:

```
cmux new-workspace --name cmux-work-probe --cwd <tmp> --focus false --layout '{"direction": "horizontal", "split": 0.6, "children": [{"pane": {"surfaces": [{"type": "terminal", "command": "echo probe-left"}]}}, {"pane": {"surfaces": [{"type": "terminal"}]}}]}'
```

Exit code: `0`
Stdout: `OK workspace:2` (stderr empty). The new workspace's ref is the text
after `OK `.

`tree` afterwards: one workspace titled `cmux-work-probe` with two panes
(`pane:5` holding `surface:9`, `pane:6` holding `surface:10`), each one
terminal surface; `selected` false; the previously selected workspace stayed
selected.

The layout surface's `command` did NOT run; see Deviations D1.

## F4 single-pane layout

Command:

```
cmux new-workspace --name cmux-work-probe-home --cwd <tmp> --focus false --layout '{"pane": {"surfaces": [{"type": "terminal", "command": "echo probe-home"}]}}'
```

Exit code: `0`
Stdout: `OK workspace:3`

`tree` afterwards: `cmux-work-probe-home` with one pane holding one terminal
surface. A bare `pane` root is accepted.

The layout `command` did not run (D1). The brief's fallback form was also
tried: `cmux new-workspace --name cmux-work-probe-home --cwd <tmp> --focus false
--command "touch <tmp>/cmd-ran"` → exit `0`, stdout `OK workspace:5`. That
command does run, but only when the workspace is first shown (D1).

## F5 workspace actions

Commands (on the probe, `workspace:2`), each exit `0`:

```
cmux workspace-action --workspace workspace:2 --action pin
  → OK action=pin workspace=workspace:2 window=window:1
cmux workspace-action --workspace workspace:2 --action set-color --color Orange
  → OK action=set_color workspace=workspace:2 window=window:1 color=#A04000
cmux workspace-action --workspace workspace:2 --action set-description --description probe
  → OK action=set_description workspace=workspace:2 window=window:1
cmux workspace-action --workspace workspace:2 --action move-top
  → OK action=move_top workspace=workspace:2 window=window:1 index=0
```

`tree` afterwards: the probe has `"pinned": true`, `"description": "probe"`,
`"index": 0` and is first in `workspaces[]`. The user's workspace was
unchanged (`pinned` false, `description` null).

Also observed (during F8): `cmux workspace-action --workspace workspace:2
--action unpin` → exit `0`, `OK action=unpin workspace=workspace:2 window=window:1`.

## F6 select

Selected workspace before: `workspace:1` (from `windows[0].selected_workspace_ref`).

```
cmux select-workspace --workspace workspace:2   → exit 0, stdout "OK workspace:2"
  tree: selected_workspace_ref = workspace:2
cmux select-workspace --workspace workspace:1   → exit 0, stdout "OK workspace:1"
  tree: selected_workspace_ref = workspace:1
```

The original workspace was selected again.

## F7 send and key

Target: the probe's plain-shell surface `surface:10` in `workspace:2`.

```
cmux send --surface surface:10 -- "echo probe-typed"   → exit 0, stdout "OK surface:10 workspace:2"
cmux send-key --surface surface:10 enter               → exit 0, stdout "OK surface:10 workspace:2"
cmux read-screen --surface surface:10                  → exit 0
```

Screen text (non-empty lines):

```
Last login: <date> on ttys000
You have mail.
user@host tmp.XXXXXXXX % echo probe-typed
probe-typed
user@host tmp.XXXXXXXX %
```

`probe-typed` appears on its own output line. The key name accepted for Enter
is `enter`.

These three commands succeeded ONLY because `$CMUX_WORKSPACE_ID` was set to
the probe workspace's id for this step. Without that, each one fails; see
Deviations D2.

## F8 close

```
cmux close-workspace --workspace workspace:6      (cmux-work-probe-home, unpinned)
  → exit 0, stdout "OK workspace:6"
cmux close-workspace --workspace workspace:2      (cmux-work-probe, pinned in F5)
  → exit 1, "Error: protected: Pinned workspaces can't be closed while pinned. Unpin the workspace first."
cmux workspace-action --workspace workspace:2 --action unpin
  → exit 0
cmux close-workspace --workspace workspace:2
  → exit 0, stdout "OK workspace:2"
```

Workspace count for `cmux-work-probe` → `0`; for `cmux-work-probe-home` → `0`.
The window was left with its original single workspace, selected, unpinned,
no description. (While the probe was investigated, probe-home was closed and
recreated with the same title three times, `workspace:3` → `:4` → `:5` → `:6`;
each `close-workspace` of an unpinned probe exited `0`.)

See Deviations D3.

## F9 config validate

Command: `cmux config validate` (read-only)
Exit code: `0`
Output (baseline for Task 13):

```
cmux config doctor
OK primary: ~/.config/cmux/cmux.json
  path: ~/.config/cmux/cmux.json
  bytes: 6796
  keys: $schema, schemaVersion
  JSONC syntax is valid

Docs: https://cmux.com/docs/configuration#cmux-json
Schema: https://raw.githubusercontent.com/manaflow-ai/cmux/main/web/data/cmux.schema.json
Reload: cmux reload-config
```

`validate`, `check` and `doctor` are aliases (`cmux config --help`); it accepts
`--path <path>` to check another file. It checks JSONC syntax only.

## F10 colour names

Command: `cmux workspace-action --help`
Exit code: `0`
"Named colors" section, verbatim:

```
Named colors:
  Red, Crimson, Orange, Amber, Olive, Green, Teal, Aqua,
  Blue, Navy, Indigo, Purple, Magenta, Rose, Brown, Charcoal
```

All sixteen names match the brief's list, so every name in Task 5's
`HOME_COLOR` (Charcoal) and `COLOR_ORDER` (Orange, Teal, Magenta, Amber, Aqua,
Indigo, Olive, Rose, Navy, Brown, Crimson, Red, Green, Purple, Blue) is
accepted. `--color` also takes
`#RRGGBB`; `set-color Orange` stores and reports `#A04000`.

Actions listed by the same help: `pin | unpin`, `rename | clear-name`,
`set-description | clear-description`, `move-up | move-down | move-top`,
`close-others | close-above | close-below`, `mark-read | mark-unread`,
`set-color | clear-color`.

## Deviations from the plan

### D1. A layout surface's `command` does not run (affects Tasks 9 and 13)

Observed: in three separate trials the `command` of a layout surface never
executed: `echo probe-left` (F3, two-pane layout), `echo probe-home` (F4), and
`touch <tmp>/home-ran` (single-pane layout; no file appeared, not even after
the workspace was selected and shown for 4 s). The terminal opened as a plain
login shell, and `ps` on its tty showed only `login` and `-zsh`.
`new-workspace` still exits `0`, so the failure is silent.

What does work:
- `cmux new-workspace --name <n> --cwd <cwd> --focus false --command "<text>"`
  (no layout) types `<text>` and Enter into the single terminal, but only
  when the workspace is first shown (selected). Nothing ran while it stayed
  hidden.
- `cmux send --workspace <ws_ref> --surface <surface_ref> -- "<text>"` then
  `cmux send-key --workspace <ws_ref> --surface <surface_ref> enter` on a
  never-shown workspace both exit `0`; the text is queued and runs when the
  workspace is first shown. Observed with `touch <tmp>/send-ran`: no file
  while hidden, file present after `select-workspace`.

Recorded form for later tasks: create the workspace with the layout with no
`command` keys (`{"type": "terminal"}` only), take the surface refs from
`tree`, then start the command with `send --workspace <ws_ref> --surface
<surface_ref> -- <command>` plus `send-key --workspace <ws_ref> --surface
<surface_ref> enter`. The command starts when the workspace is first shown.

Not tested: whether a layout `command` runs under `--focus true` (the probe
was limited to `--focus false` so the user's window was not taken over).

### D2. `send`, `send-key` and `read-screen` need `--workspace` (affects Task 3 and its callers)

Observed: these commands resolve `--surface` inside `--workspace`, which
defaults to `$CMUX_WORKSPACE_ID` (the caller's workspace). When the surface
belongs to another workspace they fail with exit `1` and
`Error: invalid_params: Surface is not a terminal`:

```
cmux read-screen --surface surface:9                             → exit 1 (surface in another workspace)
cmux read-screen --surface <surface UUID>                        → exit 1 (a UUID does not help)
cmux read-screen --workspace workspace:2 --surface surface:9     → exit 0
cmux send --surface surface:10 -- "echo probe-mismatch"          → exit 1 (default workspace was another probe)
cmux send-key --surface surface:10 enter                         → exit 1
```

Recorded argv for Task 3 (replaces the plan's forms):

| Function | argv after `cmux_bin()` |
|---|---|
| `send_text` | `send --workspace <workspace_ref> --surface <surface_ref> -- <text>` |
| `send_key` | `send-key --workspace <workspace_ref> --surface <surface_ref> <key>` (Enter is `enter`) |

`sidebar-state --workspace <ref>` already takes the workspace and works across
workspaces (F2).

### D3. A pinned workspace cannot be closed (affects Tasks 11 and 13, anything that closes a project)

Observed: `cmux close-workspace --workspace <ref>` on a pinned workspace exits
`1` with `Error: protected: Pinned workspaces can't be closed while pinned.
Unpin the workspace first.` and leaves it open.

Recorded form: before closing a pinned workspace, run `cmux workspace-action
--workspace <ref> --action unpin` (exit `0`), then `close-workspace`.

## Later observations (2026-11-30)

Found on the first live run of the status board (affects Task 4,
`cmuxwork/sessions.py`).

- **Event session ids carry a `claude-` prefix.** In `events.jsonl`, an
  `agent.hook.*` event's `payload.session_id` is `claude-<sessionId>`, where
  `<sessionId>` is the key in `claude-hook-sessions.json`, and its
  `payload._source` is `claude`. An event belongs to store session
  `<sessionId>` when `payload.session_id` is `claude-<sessionId>` or the bare
  `<sessionId>`. Any other prefix (for example `codex-<sessionId>`) does not
  match. This was true up to cmux 0.64.4.
- **cmux 0.65.2 writes event session ids in a feed form** (observed
  2026-12-03 with `cmux 0.65.2 (113)`). `payload.session_id` is now
  `cmux-feed-v1:<base64 of the agent name>:<base64 of the sessionId>`, for
  example `cmux-feed-v1:Y2xhdWRl:MTExMTExMTEtMjIyMi00MzMzLTg0NDQtNTU1NTU1NTU1NTU1`,
  whose parts decode to `claude` and `11111111-2222-4333-8444-555555555555`.
  All 3,104 events in the last 4 MB of the live file had exactly this shape:
  three `:`-separated parts, standard base64, no padding needed at these
  lengths; each decoded id was a key of `claude-hook-sessions.json`. The
  store is still keyed by the bare `<sessionId>`. A log that spans the update
  can hold both forms for one session (not observed: the live tail held only
  the new form). `sessions._claude_session_id` reads both
  (padding optional); an agent part that does not decode to `claude` is
  another agent, and a malformed id names no session.
- **Not every `claude` process is an interactive session.** Terminal sessions
  have a tty. The VS Code extension's session has no tty but runs the
  extension's bundled binary,
  `/Users/<user>/.vscode/extensions/anthropic.claude-code-<version>/resources/native-binary/claude --output-format stream-json …`,
  and is a real session. Other `claude` processes with no tty are not sessions:
  the browser extension's helper `/Users/<user>/.local/bin/claude --chrome-native-host`
  (cwd `~/.claude/chrome`) and headless children another program starts, such as
  `claude --output-format stream-json --verbose --system-prompt …`.
  An untracked `claude` process is therefore reported only if it has a tty or
  its first argv token's path contains `anthropic.claude-code`.

## Later observations (2026-11-30, final review)

Found by the whole-branch review. These supersede two exact argvs in the plan.

- **The plan's `ps` argv is superseded.** `cmuxwork.sessions.run_ps` runs
  `ps -Ao pid=,ppid=,pgid=,tpgid=,etime=,tty=,command=`, not
  `ps -Ao pid=,ppid=,etime=,tty=,command=`: the stop guard needs each
  process's group and its tty's foreground group. macOS prints a `tpgid` of
  `0` (or `-1`) for a process with no controlling terminal.
- **The plan's `git status` argv is superseded.** `cmuxwork.discovery.git_info`
  runs `git --no-optional-locks -C <path> status --porcelain`. Without the
  option, `git status` takes `.git/index.lock` and may rewrite the index, which
  can collide with a `git commit` made in the project at the same moment.
  `git -C <path> branch --show-current` is unchanged; it takes no lock.
- **cmux's zsh hook keeps short-lived processes on a pane's tty in a git
  repository.** In
  `/Applications/cmux.app/Contents/Resources/shell-integration/cmux-zsh-integration.zsh`,
  `_cmux_preexec` starts `_cmux_start_git_head_watch` whenever a command starts
  in a git repository: a disowned loop, `{ while true; do sleep 1; … done } &!`,
  that runs for the whole life of that command. `_cmux_precmd` stops it at the
  next prompt and starts disowned (`&!`) git probes. All of these run on the
  pane's tty in background process groups (their `pgid` is not the tty's
  `tpgid`); `ps` shows exiting ones in parentheses, for example `(zsh)`,
  `(git)`, `(nc)`. The prompt's synchronous `$(…)` subshells run in the shell's
  own group, which is the foreground group while the shell is at its prompt.
  A cmux pane's process chain is `login -flp <user> /bin/bash --noprofile --norc -c exec -l /bin/zsh`
  → `-/bin/zsh`, each leading its own group.
- **cmux's socket refuses a caller outside the cmux terminal's process tree.**
  A process orphaned from it (started with `( … ) &` from a shell that then
  exits, or run from another terminal application such as VS Code's) gets
  `Failed to write to socket (Broken pipe)` from every `cmux` command, while
  the same command run inside a cmux terminal works. So `cmux-work` must be
  run in a cmux terminal (or by a process that stays a descendant of one).

## Later observations (2026-12-03, status dashboard check)

A read-only check of the live machine on 2026-12-03, with cmux 0.65.2 and
Claude Code 2.1.335, while 8 Claude sessions were open. Status texts the user's
sessions wrote are not reproduced, apart from generic ones; ids and folders are
shown as placeholders.

- **The store entry carries cmux's own state of the session** (observed
  2026-12-03, cmux 0.65.2). Each entry of `claude-hook-sessions.json` →
  `sessions` has `agentLifecycle`; the values seen were `running`, `idle`,
  `needsInput` and `backgroundWorkPending` (a turn has ended while background
  work it started is still running). Entries also have `hookEventName`, the
  name of the last hook (for example `Notification`). Once a turn has ended or
  a notification was shown they have `lastBody`, the text of that last message
  (for example `Claude needs your permission`, or the first part of the
  session's closing message), and `lastSubtitle` (for example `Permission`, or
  `Completed in <folder>`). The entry of a session that has not ended a turn
  yet has no `lastBody`. For all 8 sessions the state the board worked out
  from the events agreed with `agentLifecycle` (`running` with `running`,
  `needs_input` with `needsInput`, `idle` with `idle` or
  `backgroundWorkPending`). Not observed: what `agentLifecycle` shows in the
  seconds after a permission prompt is answered. That it changes back to
  `running` at once is inferred, not seen. `sessions.load_sessions` lets
  `needsInput` and `running` decide; `idle` turns an event-derived
  `needs_input` into `idle` but leaves an event-derived `running` alone (see
  the session-start fact below); `backgroundWorkPending` and any other value
  leave the state to the events.
- **The sidebar's `Running` label does not mean the session is running**
  (observed 2026-12-03, cmux 0.65.2). A workspace whose only session had
  waited on a permission prompt for 30 minutes (store entry: `agentLifecycle`
  `needsInput`, `hookEventName` `Notification`; its last events
  `agent.hook.Notification` and nothing after) printed, for
  `cmux sidebar-state --workspace <ref>`:

  ```
  status_count=2
    program_status=claude-code · <status text> icon=checkmark.circle.fill priority=1
    claude_code=Running icon=bolt.fill color=#4C8DFF
  ```

  A session that was running printed
  `claude_code=Running icon=bolt.fill color=#4C8DFF work=running`, one waiting
  on background work `claude_code=Waiting icon=hourglass color=#8E8E93 work=waiting`,
  and an idle one `claude_code=Idle icon=pause.circle.fill color=#8E8E93`. The
  board corrects a blocked session to `running` from this label only when its
  store entry has no `agentLifecycle` (a cmux that writes none). Whether cmux
  0.64.4 wrote `agentLifecycle` was not checked, and nothing records what its
  sidebar showed for a blocked session.
- **The sidebar has a line that says what the session is doing** (observed
  2026-12-03, cmux 0.65.2):
  `program_status=<program> · <text> icon=<icon> priority=<n>`, with
  `claude-code` as the program. Texts seen after `claude-code · ` were short
  summaries of the session's work, such as (an invented example of the same
  shape) `mid-task: 3 reviewers dispatched, 12 shell calls so far`, a
  sentence about work waiting on a person, and the generic `Working`. The
  event log has `program_status.changed` events whose `source` is
  `terminal.program_status`; who composes the text (the session, Claude Code
  or cmux) was not established. Two idle workspaces had no `program_status`
  line at all. `cmux.sidebar_status` cuts the value at ` icon=`. Saved as
  `tests/fixtures/sidebar_state_065.txt` with invented ids and an invented
  status text.
- **A pane is titled `Claude Code` until a person types a prompt** (observed
  2026-12-03, Claude Code 2.1.335; this is Claude Code's behaviour, not
  cmux's). Claude Code writes a generated pane title only after a typed
  prompt, so a session driven only by messages from another session keeps the
  title `Claude Code` (6 of 7 project panes). `cmux.clean_title` treats it as
  a title that says nothing, and the board falls back to the sidebar's
  program status, then to the first line of `lastBody`.
- **Every hook event is logged twice** (observed 2026-12-03, cmux 0.65.2).
  Each `agent.hook.*` event appears once with `payload.phase` `"received"`
  and once more, under the same name, with `"completed"` when cmux's own hook
  ends: for most hooks in the same second, for `AskUserQuestion` and
  `PermissionRequest` up to minutes later. Counts in the live log:
  `PreToolUse` 888 received and 888 completed, `UserPromptSubmit` 84 and 84,
  `Stop` 87 and 87. Pairs were seen under both event id forms (`claude-<id>`
  and `cmux-feed-v1:…`), from which it is inferred that the doubling is older
  than 0.65.2. Only the first report is the event
  (`sessions.is_first_report`); an event with no `phase` counts as received.
- **The part of the log the board reads covers about 40 minutes** (observed
  2026-12-03, cmux 0.65.2). The last 4 MB of `events.jsonl`
  (`sessions.EVENTS_TAIL_BYTES`) held about 40 minutes of events: besides the
  hook pairs, cmux 0.65.2 writes a `feed.item.received` /
  `feed.item.completed` pair beside each hook event. A session whose last
  event is older than that has no event in the tail and, from the events
  alone, starts and stays `idle` at the store's `updatedAt`. Not observed: no
  session blocked for longer than the tail was seen (the one blocked session
  had waited 30 minutes, inside it). That its `agentLifecycle` still says
  `needsInput` then is inferred from the entry of that one session; the
  board's use of `agentLifecycle` relies on it.
- **Going back to a blocked session logs a `SessionStart`** (observed
  2026-12-03, cmux 0.65.2). One project session had been blocked on a
  permission prompt: its last hook events were `agent.hook.PreToolUse` then
  `agent.hook.Notification`, each logged twice (`phase` `received`, then
  `completed`). 54 minutes later the user went to its pane, and the log got,
  for the same session, `agent.hook.SubagentStop` and one second later
  `agent.hook.SessionStart` (again `received`, then `completed`). The
  `SessionStart` payload has no field that says why the session started
  (`extra_fields` is null). After that the session's store entry read
  `hookEventName: "SessionStart"` and `agentLifecycle: "idle"` and had no
  `lastBody` any more; `cmux sidebar-state` printed `claude_code=Idle` and no
  `program_status` line. Not observed: what the user did in that pane (a
  clear, a resume or something else); only the events and the store entry
  that followed were seen.

  A session start is not always a return to a waiting session (measured
  2026-12-03 in both of cmux's event log files). They held 20 first reports
  of `agent.hook.SessionStart`. 6 came in the middle of a turn: the session's
  previous hook event was a `PreToolUse` 0 to 1 s before, and its next one a
  `PreToolUse` 2 to 19 s after. One more came right after a `SubagentStop`,
  with the next `PreToolUse` 51 s later. Claude Code also fires
  `SessionStart` when it compacts a long conversation; that these were
  compactions is inferred from their timing, not seen. Not observed: what
  `agentLifecycle` says during those seconds. So `sessions._next_state` reads
  a session start as `idle` only for a session that was `needs_input` or
  `idle`, and leaves a `running` one running.
- **An entry with `backgroundWorkPending` can have later tool-call events**
  (observed 2026-12-03, cmux 0.65.2). At the same moment another session's
  entry said `agentLifecycle: "backgroundWorkPending"` while its events gave
  `running`: its turn had ended, and background agents were still making
  tool calls, which are logged under the session's own id. So
  `backgroundWorkPending` does not say whether the session is running or
  idle, and `sessions.load_sessions` leaves that value to the events.
