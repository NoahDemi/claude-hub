#!/bin/zsh
# Removes Claude Hub from this Mac: the background helper, the app and the ~/.zshrc lines.
# Your Claude Code conversations are not touched.
emulate -L zsh

HERE=${0:A:h}
LABEL=com.claudehub.server
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$HOME/Applications/Claude Hub.app"

# Compressed conversations live inside this folder. Stop before anything is removed.
if [[ -n "$(ls -A "$HERE/archive" 2>/dev/null)" ]]; then
  print -u2 "Some conversations are compressed inside $HERE/archive."
  print -u2 "Open the hub, unpack them (Compressed > Unpack), then run this again."
  exit 1
fi

osascript -e 'tell application id "com.claudehub.app" to quit' 2>/dev/null
launchctl bootout "gui/$UID/$LABEL" 2>/dev/null
rm -f "$AGENT"
rm -rf "$APP"
print "Removed the background helper and the app."

if grep -qF "terminal/friendly.zsh" "$HOME/.zshrc" 2>/dev/null; then
  cp "$HOME/.zshrc" "$HOME/.zshrc.before-claude-hub-removal"
  grep -vF -e "terminal/friendly.zsh" -e "# Claude Hub: prompt, window names, colour tints" \
    "$HOME/.zshrc.before-claude-hub-removal" > "$HOME/.zshrc"
  print "Removed the shell extras from ~/.zshrc (the old file is ~/.zshrc.before-claude-hub-removal)."
fi

print "
Left for you, if you want them gone too:
  - The \"Claude Dark\" look: Terminal > Settings > Profiles, select it and press the minus button.
    If it is your default, pick another default first.
  - This folder ($HERE), which also holds the hub's own notes in state/.
"
