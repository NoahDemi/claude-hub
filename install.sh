#!/bin/zsh
# Installs Claude Hub on this Mac. Safe to run again (after an update, or after moving the folder).
#
#   ./install.sh            the hub, its app and the "Claude Dark" Terminal look
#   ./install.sh --shell    also the shell extras: the prompt and the `name` command in ~/.zshrc,
#                           and Claude Dark as Terminal's default look
#   ./install.sh --dry-run  show what would be done, change nothing
emulate -L zsh
set -e

HERE=${0:A:h}
LABEL=com.claudehub.server
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$HOME/Applications/Claude Hub.app"
PYTHON=/usr/bin/python3
LOOK="Claude Dark"
DRY=0
SHELL_EXTRAS=0

for arg in "$@"; do
  case $arg in
    --dry-run) DRY=1 ;;
    --shell) SHELL_EXTRAS=1 ;;
    -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -u2 "Unknown option: $arg (try --help)"; exit 2 ;;
  esac
done

step() { print -P "\n%B==> $*%b" }
note() { print "    $*" }
fail() { print -u2 "\nCould not install: $*"; exit 1 }
run() { if (( DRY )); then note "would run: $*"; else "$@"; fi }

# ---- checks ------------------------------------------------------------------
[[ $(uname) == Darwin ]] || fail "Claude Hub only runs on macOS."
if ! xcode-select -p >/dev/null 2>&1 || ! command -v swiftc >/dev/null; then
  fail "Apple's Command Line Tools are needed to build the app. Run this, wait for it to finish, then try again:
    xcode-select --install"
fi
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null \
  || fail "$PYTHON is missing or older than 3.9. The Command Line Tools provide it."
case $HERE in
  "$HOME"/Desktop/*|"$HOME"/Documents/*|"$HOME"/Downloads/*|/tmp/*|/private/tmp/*)
    fail "this folder is in a place macOS keeps background helpers out of ($HERE).
Move the folder somewhere like ~/Projects/claude-hub and run ./install.sh there." ;;
esac
if ! command -v claude >/dev/null && [[ ! -x $HOME/.local/bin/claude ]]; then
  note "Claude Code (the 'claude' command) was not found. The hub installs anyway, but it only"
  note "has something to show once Claude Code is installed and has been used."
fi
(( DRY )) && note "Dry run: nothing will be changed."

# ---- 1. the app --------------------------------------------------------------
step "Building the Claude Hub app into ~/Applications"
if pgrep -f "$APP/Contents/MacOS/ClaudeHub" >/dev/null; then
  run osascript -e 'tell application id "com.claudehub.app" to quit'
  (( DRY )) || sleep 1
fi
run sh "$HERE/app/build.sh"

# ---- 2. the Terminal look ----------------------------------------------------
step "Adding the \"$LOOK\" look to Terminal"
if [[ $(osascript -e "tell application \"Terminal\" to exists settings set \"$LOOK\"" 2>/dev/null) == true ]]; then
  note "Already there."
else
  run open "$HERE/terminal/$LOOK.terminal"
  note "A Terminal window in the new look opens. You can close it."
  note "Your own default look is not changed; windows the hub opens use this one."
fi

# ---- 3. the background helper ------------------------------------------------
step "Installing the background helper (starts at login, serves http://127.0.0.1:8777)"
xml() { print -r -- "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' }
PLIST="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>-u</string>
    <string>$(xml "$HERE/hub.py")</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$(xml "$HERE/state/hub.log")</string>
  <key>StandardErrorPath</key><string>$(xml "$HERE/state/hub.log")</string>
</dict>
</plist>"
if (( DRY )); then
  note "would write $AGENT:"
  print -r -- "$PLIST" | sed 's/^/      /'
else
  mkdir -p "$HOME/Library/LaunchAgents" "$HERE/state"
  print -r -- "$PLIST" > "$AGENT"
  plutil -lint "$AGENT" >/dev/null || fail "the helper's settings file came out invalid ($AGENT)."
fi
run launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
(( DRY )) || sleep 1
run launchctl bootstrap "gui/$UID" "$AGENT"
if (( ! DRY )); then
  for i in {1..20}; do
    curl -s -o /dev/null -m 2 http://127.0.0.1:8777/ && break
    sleep 1
  done
  curl -s -o /dev/null -m 2 http://127.0.0.1:8777/ \
    || fail "the helper did not start. Its log is $HERE/state/hub.log"
  note "Running."
fi

# ---- 4. optional shell extras ------------------------------------------------
if (( SHELL_EXTRAS )); then
  step "Adding the shell extras"
  LINE="[ -f \"$HERE/terminal/friendly.zsh\" ] && . \"$HERE/terminal/friendly.zsh\""
  if grep -qF "terminal/friendly.zsh" "$HOME/.zshrc" 2>/dev/null; then
    note "~/.zshrc already loads them."
  elif (( DRY )); then
    note "would add to ~/.zshrc: $LINE"
  else
    [[ -f $HOME/.zshrc ]] && cp "$HOME/.zshrc" "$HOME/.zshrc.before-claude-hub"
    print -r -- $'\n# Claude Hub: prompt, window names, colour tints\n'"$LINE" >> "$HOME/.zshrc"
    note "Added to ~/.zshrc (your old file is saved as ~/.zshrc.before-claude-hub)."
  fi
  run osascript -e "tell application \"Terminal\" to set default settings to settings set \"$LOOK\"" \
                -e "tell application \"Terminal\" to set startup settings to settings set \"$LOOK\""
  note "New Terminal windows now use $LOOK. Type 'name' in one to see what it can do."
fi

# ---- done --------------------------------------------------------------------
step "Opening Claude Hub"
run open "$APP"
(( DRY )) && { print "\nDry run finished. Nothing was changed."; exit 0 }
print "
Installed. Things to know:
  - The first time the hub opens or recolours a window, macOS asks whether it may control
    Terminal, and the app asks about notifications. Allow both.
  - Keep this folder where it is. If you move it, run ./install.sh again.
  - Deleting a conversation in the hub moves it to the Trash; nothing is erased.
  - To remove everything: ./uninstall.sh
"
