# Claude Hub

A small Mac app that keeps track of your [Claude Code](https://code.claude.com) conversations and
reopens any of them in Terminal with one click, in the right folder, without retyping anything.

It runs entirely on your Mac. Nothing is sent anywhere.

> An unofficial personal project. Not made by, or affiliated with, Anthropic.

## What it does

- **Lists every conversation** on this Mac with its title, folder, size and where you left off.
- **Resume in one click**: opens a Terminal window in the folder the conversation was started in
  and runs `claude --resume` for you. **Show window** brings an open one to the front.
- **Reopen after a restart**: remembers which conversations were open when the Mac shut down and
  offers to bring them all back.
- **Tell windows apart**: each conversation gets its own window colour and a readable title in the
  title bar. Pick the colour and rename it in the hub; an open window changes straight away.
  The title shows `◐` while Claude is working and `●` when it is waiting for you.
- **Context meter**: how full each conversation's memory is, so you can see when one is close to
  being compacted.
- **Search everything said**, by you or by Claude, across all conversations.
- **Tidy up**: pin, hide, compress old conversations into one small file (resume still works),
  or move them to the Trash.
- **Menu bar icon and alerts** when a conversation needs you or finishes.
- **Terminal look**: a dark, larger-text Terminal profile ("Claude Dark") with controls in the hub
  for text size and the colour of bold text.

## What you need

- macOS 13 or newer, using Apple's own Terminal app
- Claude Code installed (`claude` works in Terminal)
- Apple's Command Line Tools, which the installer uses to build the app on your Mac:
  `xcode-select --install`

## Install

```sh
git clone https://github.com/NoahDemi/claude-hub.git ~/Projects/claude-hub
cd ~/Projects/claude-hub
./install.sh
```

Keep the folder somewhere permanent, and not inside Desktop, Documents or Downloads: macOS keeps
background helpers out of those. `./install.sh --dry-run` shows what it would do without changing
anything.

The installer:

1. builds `Claude Hub.app` into `~/Applications`,
2. adds the "Claude Dark" look to Terminal (your own default look is left alone),
3. installs a small background helper that starts at login and serves the hub at
   `http://127.0.0.1:8777`, reachable from this Mac only.

The first time the hub opens or recolours a window, macOS asks whether it may control Terminal,
and the app asks about notifications. Allow both.

### Optional: shell extras

```sh
./install.sh --shell
```

This also makes Claude Dark the default look for new Terminal windows and adds a line to
`~/.zshrc` (your old file is saved first) that gives plain shell windows:

- a two-line prompt with the folder and git branch,
- `name Budget planning blue` to title and tint the window, `unname` to clear it,
- bold typed commands and coloured `ls` / `grep`.

## Settings

At the bottom of the hub page:

- **Open Claude Hub after a restart** when conversations were open
- **Keep Claude Hub in the menu bar**
- **Turn on Remote Control when resuming**: off by default. It adds `--remote-control` so you can
  carry on from your phone or claude.ai, and needs a Claude plan that includes Remote Control.
- **Terminal text size** and **bold text colour** for Claude Dark windows

## Good to know

- **Deleting is safe**: "Delete" moves a conversation to the Trash with a note on how to put it
  back. Nothing is erased until you empty the Trash.
- **Compressed conversations live in this folder** (`archive/`). Unpack them in the hub before
  deleting the folder.
- **Your data stays local**: the hub reads `~/.claude` and keeps its own index, including the text
  it searches, in `state/`. That folder is in `.gitignore`; do not commit it.
- **Window titles**: windows the hub opens run Claude Code with its own title turned off, so the
  hub can keep the title in step with the name you gave. Windows you start by typing `claude`
  yourself keep Claude Code's own title.
- **The context meter is an estimate**: it reads what the latest reply was sent with. The size at
  which Claude Code compacts comes from your Claude Code settings when set there, and is
  otherwise assumed.
- **Only Apple's Terminal** is supported, not iTerm or others.

## Update or remove

```sh
git pull && ./install.sh     # update
./uninstall.sh               # remove the helper, the app and the ~/.zshrc line
```

Uninstalling never touches your conversations.

## What is in here

| Path | What it is |
| --- | --- |
| `hub.py` | The background helper: indexes conversations and serves the page. Python standard library only. |
| `index.html` | The hub page. |
| `app/` | The Mac app (a window on that page, plus the menu bar icon and alerts) and its build script. |
| `terminal/` | The Claude Dark look, the window tint tool and the shell extras. |
| `install.sh`, `uninstall.sh` | Set it up, take it away. |
