# cmux configuration for cmux-work

This file describes an optional change to your global cmux configuration,
`~/.config/cmux/cmux.json`, how it was made and checked on the author's
machine on 2026-11-30 (cmux 0.64.4), and how to undo it. Only `./setup`,
after you answer yes or pass `--palette`, edits `cmux.json`; `install.sh`
and the two commands never do.

Task numbers, decision labels (C…, K…) and "the plan" or "the brief" refer to
the private development plans, which are not part of this repository.

`cmux.json.snippet.jsonc` holds exactly the keys that were added, as one
complete JSON object with no comments.

The change is optional: `cmux-work` and `work-status` work without it. To
make it yourself, back up `~/.config/cmux/cmux.json` first (see "Backup and
restore" below), add the keys from `cmux.json.snippet.jsonc` to it (if your
file already has a `commands` or `terminal` key, merge the entries into it),
then run `cmux config validate` and `cmux reload-config`.

`./setup --palette` makes this change when your file has no `commands` or
`terminal` key of its own. It first copies the file to
`cmux.json.bak-cmux-work-<date>-<time>` beside it. In any other case it
changes nothing and prints the manual steps below.

## What was added

Two top-level keys, inserted directly after the `"schemaVersion": 1,` line.
No existing line was removed or changed; the commented-out template lines are
all still there.

- `"terminal": { "autoResumeAgentSessions": true }` - cmux re-runs the resume
  command of each saved agent session when it reopens after a quit.
- `"commands"` - three Command Palette entries: `New session`, `Stop project`
  and `Home board`.

Each of the three entries is workspace-type: it defines `workspace` and has no
entry-level `command` key. A `command` entry types its text into whichever
terminal has focus, which could be a Claude session; a workspace entry opens
its own new workspace instead. Each workspace has `cwd` `~/Desktop/Code` (the
default code folder; if your code folder is elsewhere, change these `cwd`
values to it) and a single pane with one terminal surface whose `command`
holds the command line (the form in the plan):

| Entry | layout surface `command` |
|---|---|
| `New session` | `CMUX_WORK_EPHEMERAL=1 $HOME/.local/bin/cmux-work pick` |
| `Stop project` | `CMUX_WORK_EPHEMERAL=1 $HOME/.local/bin/cmux-work stop` |
| `Home board` | `CMUX_WORK_EPHEMERAL=1 $HOME/.local/bin/cmux-work home` |

for example
`"layout": { "pane": { "surfaces": [ { "type": "terminal", "command": "CMUX_WORK_EPHEMERAL=1 $HOME/.local/bin/cmux-work home" } ] } }`.

`CMUX_WORK_EPHEMERAL=1` tells cmux-work to close the temporary workspace it
was started in once it has finished.

## History: `setup` was tried first and is ignored by cmux 0.64.4

The first version (commit `6b4b5b4`, in the history before publication) put
each command line in the workspace definition's `setup` key and left the
layout terminal bare. Reason: the Task 2 probe (`Docs/cmux-facts.md`,
deviation D1) had found that a layout surface's `command` never ran when the
layout was given to `cmux new-workspace --layout`, and the upstream schema
and docs (https://cmux.com/docs/custom-commands) describe `setup` as "a
bootstrap command sent to the workspace's first terminal before that
terminal's own command".

That did not work on 0.64.4, established two ways:

1. The user ran `Home board` from the Command Palette: it opened a workspace
   titled `Home board` showing only a login banner and a prompt in
   `~/Desktop/Code`; nothing was typed into it. (The three entries did appear
   in the palette, so `commands` itself was loaded.)
2. The installed app binary contains the config key names `layout`,
   `surfaces`, `keywords`, `confirm`, `recreate` and `ignore`, but not
   `setup`. The upstream docs describe a newer cmux.

So the command lines were moved back into the layout surface's `command`
(the plan's form). The `setup` keys were removed; nothing else in the file
changed.

### Inference about D1 (not verified)

The app binary also contains the message
`[CmuxConfig] surface not ready after 3s, dropping command (%d chars)`.
The reading is that on this version a layout surface's `command` is sent to
the terminal once the surface is ready, and dropped if it is not ready within
3 seconds. That would also explain D1: the Task 2 probe created its
workspaces with `--focus false`, so the surface was never shown, never became
ready, and the command was dropped. A palette entry opens and shows its
workspace, so its surface should become ready in time. This is an inference
from the binary's strings and the observed behaviour, not a tested fact.

## What was and was not verified live

Verified on the author's machine (after the switch to the layout `command` form):

- `cmux config validate` exits `0`, reports the primary file OK with valid
  JSONC syntax, and its `keys:` line is `$schema, commands, schemaVersion, terminal`.
- `cmux reload-config` exits `0` (`OK Reloaded config`); cmux kept answering
  (`cmux ping` → `PONG`) and the workspace tree was unchanged by the reload.
- Compared with the original file (first backup), every original line is still
  present; only keys were added.
- `~/.local/bin/cmux-work home` run twice printed `Opened Home`, then
  `Focused Home`; exactly one `Home` workspace exists, pinned, coloured
  Charcoal, first in the sidebar, running `work-status --watch`.

NOT verified:

- **The layout `command` form is NOT yet verified from the palette.** cmux
  0.64.4 offers no CLI or socket method to run a named config command
  (`cmux capabilities` lists none), and the palette was not driven by any
  other means. If the command does not run, an entry opens a workspace with a
  bare shell in `~/Desktop/Code`; close it by hand.
- `cmux config validate` on 0.64.4 checks JSONC syntax only. Checked with
  scratch copies and `--path`: it also reported OK for an entry with no
  `name` and for an entry with both `workspace` and `command`. So it cannot
  tell whether the running app accepts the entries.
- If the app finds a schema error in cmux.json it falls back to the previous
  valid config and shows a `cmux.json Schema Error` row in the Command
  Palette. That row can only be seen in the app.

## Check by hand

1. The Command Palette (cmd+shift+p) lists `New session`, `Stop project` and
   `Home board`, and shows no `cmux.json Schema Error` row.
2. `New session` opens a temporary workspace that shows the project picker.
3. `Stop project` opens a temporary workspace that shows the numbered list of
   open projects to choose from.
4. `Home board` focuses the pinned `Home` workspace, and its temporary
   `Home board` workspace closes itself.

## Backup and restore

Before you edit `cmux.json`, make a backup and check that it is identical
(`cmp` prints nothing and exits `0`):

    cp ~/.config/cmux/cmux.json ~/.config/cmux/cmux.json.bak-<date>
    cmp ~/.config/cmux/cmux.json ~/.config/cmux/cmux.json.bak-<date>

To restore the original configuration, copy back the backup you made before
editing `cmux.json`:

    cp ~/.config/cmux/cmux.json.bak-<date> ~/.config/cmux/cmux.json
    cmux reload-config

Then `cmux config validate` should list the same keys it listed before you
made the change.

## Uninstall

1. `./install.sh --uninstall` from the repo root (removes the
   `~/.local/bin/cmux-work` and `~/.local/bin/work-status` symlinks).
2. If you changed `cmux.json`, restore the backup you made before editing
   `cmux.json`, as above.
3. Delete cmux-work's state: `rm -rf ~/.config/cmux-work`.

The `Home` workspace is pinned; to close it, unpin it first (right-click →
Unpin, or `cmux workspace-action --workspace <ref> --action unpin`), then
close it.
