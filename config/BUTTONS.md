# Tab-bar buttons for cmux-work

On the author's machine the buttons were added; they were not checked.

On 2026-11-30 (cmux 0.64.4) one key, `surfaceTabBarButtons`, was added to the
global cmux configuration, `~/.config/cmux/cmux.json`, directly before the
`commands` key. Nothing else in the file changed: no line was removed or
edited. `buttons.snippet.jsonc` holds exactly that key.

The buttons are optional and need the palette entries from `README.md` here.
To add them yourself, back up `cmux.json` first, then add the
`surfaceTabBarButtons` key from `buttons.snippet.jsonc` directly before the
`commands` key, and run `cmux config validate` and `cmux reload-config` (see
"What was run" below).

The key lists six buttons. The first four are cmux's own default buttons,
named explicitly; the last two are new:

| # | Entry | Button |
|---|---|---|
| 1 | `"cmux.newTerminal"` | New Terminal (terminal icon) - default |
| 2 | `"cmux.newBrowser"` | New Browser (globe icon) - default |
| 3 | `"cmux.splitRight"` | Split Right (two side-by-side squares) - default |
| 4 | `"cmux.splitDown"` | Split Down (two stacked squares) - default |
| 5 | `{ "type": "workspaceCommand", "commandName": "New session", ... }` | New session (plus in a circle) |
| 6 | `{ "type": "workspaceCommand", "commandName": "Stop project", ... }` | Stop project (square in a circle) |

Buttons 5 and 6 run the Command Palette entries `New session` and
`Stop project` from `cmux.json.snippet.jsonc` (see `README.md` here) - the
same entries, run the same way as from the palette.

## Why it has this shape

The installed app is cmux 0.64.4, build `e78478b71`. The upstream tag
`v0.64.4` points at that exact commit, so its source describes this app. From
that source:

- **A configured list REPLACES the default buttons; it is not appended.**
  `Sources/CmuxConfig.swift`: `configuredSurfaceTabBarButtons ?? CmuxSurfaceTabBarButton.defaults`.
  That is why the four defaults are named first. The defaults are exactly
  `newTerminal`, `newBrowser`, `splitRight`, `splitDown`, in that order
  (`CmuxSurfaceTabBarButton.defaults`, and the same list in the bundled
  Bonsplit library); the documentation at that commit
  (`web/app/[locale]/docs/custom-commands/page.tsx`) lists them as
  `cmux.newTerminal`, `cmux.newBrowser`, `cmux.splitRight`, `cmux.splitDown`.
- **A button that runs a named workspace command is
  `{ "type": "workspaceCommand", "commandName": "<name>" }`.** An entry with
  `"command": "New session"` - the form first proposed in the plan - would
  instead TYPE the text `New session` into a new terminal tab. Optional keys:
  `id`, `title`, `icon` (`{ "type": "symbol", "name": "<SF Symbol>" }`),
  `tooltip`, `confirm`.
- Tab-bar buttons show only an icon. The `title` is shown as the hover
  tooltip. Without an `icon` both new buttons would show the same default
  icon, so each has its own.
- A button whose `commandName` matches no workspace command is hidden, not
  an error. A button that fails to decode would make the app ignore the WHOLE
  file (the palette entries too), so the six entries were decoded before the
  change with the decoder code copied verbatim from the v0.64.4 source,
  compiled locally: all six decoded, and the first four came out equal to
  cmux's own default list.
- Commands from the global config run without a trust prompt.

## What was run

    cp ~/.config/cmux/cmux.json ~/.config/cmux/cmux.json.bak-<date>
    cmp  ...                                    -> exit 0
    (edit: add the key)
    cmux config validate                        -> exit 0, "JSONC syntax is valid",
                                                   keys: $schema, commands, schemaVersion,
                                                   surfaceTabBarButtons, terminal
    cmux reload-config                          -> exit 0, "OK Reloaded config"
    cmux ping                                   -> PONG

The workspace list was the same before and after the reload. One attempt was
made; no variant was tried after it. `cmux config validate` on this version
checks JSON syntax only, so it cannot tell whether the app accepted the
buttons. Nothing but looking at the window can.

## Please check (only you can)

1. **Defaults still there.** At the right end of each pane's tab bar there
   should be six small icons: the four you had before (New Terminal, New
   Browser, Split Right, Split Down - hover to see each name), followed by two
   new ones: a plus in a circle (`New session`) and a square in a circle
   (`Stop project`).
2. **New session** - click the plus-in-a-circle icon. A temporary workspace
   named `New session` opens and shows the project picker, exactly as the
   palette entry does.
3. **Stop project** - click the square-in-a-circle icon. A temporary
   workspace named `Stop project` opens and shows the numbered list of open
   projects. Pressing Enter on an empty line, or typing `q`, cancels
   without stopping anything.
4. The Command Palette (cmd+shift+p) still lists `New session`,
   `Stop project` and `Home board`, and shows no `cmux.json Schema Error` row.

## Undo

If any default button is missing, the palette entries have gone, a
`cmux.json Schema Error` row appears, or anything else looks wrong, put back
the backup you made just before adding the buttons:

    cp ~/.config/cmux/cmux.json.bak-<date> ~/.config/cmux/cmux.json && cmux reload-config

That keeps the three palette entries and removes only the buttons. To go all
the way back to your original file, restore the backup you made before
editing `cmux.json` (see "Backup and restore" in `README.md`).

## Dock fallback (not used)

`~/.config/cmux/dock.json` was NOT created. The Dock is a different part of
the window (the right sidebar), and making it at the same time would have been
a second change nobody could see. `dock.json.example` holds a ready file, in
the format described by the Dock documentation of cmux 0.64.4
(`docs/dock.md` at the `v0.64.4` tag). For the global file, a relative `cwd`
is taken from your home folder, so `Desktop/Code` means `~/Desktop/Code`
(change it if your code folder is elsewhere).

Unlike a button, a Dock control is a terminal section that starts its command
as soon as the Dock shows it, and drops to a shell when the command ends. So
the picker and the stop list would start on their own whenever the Dock
opens. Neither does anything until you choose; the Dock controls do not set
`CMUX_WORK_EPHEMERAL`, so they never close a workspace.

To try it yourself, only if the buttons do not work for you:

    python3 -m json.tool config/dock.json.example        # check it parses
    cp config/dock.json.example ~/.config/cmux/dock.json  # from the repo root

then open the Dock in the right sidebar. To remove it:
`rm ~/.config/cmux/dock.json`.
