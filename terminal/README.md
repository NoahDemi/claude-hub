# Terminal pieces

- `Claude Dark.terminal`: the Terminal look (dark, SF Mono 15 pt, 120×36, a title bar that shows
  only the window's name, soft body text and gold bold text). Built by `makeprofile.swift`:
  `swiftc -O makeprofile.swift -o makeprofile && ./makeprofile "Claude Dark.terminal" 15`.
  Double-click the file to add it to Terminal.
- `bin/termtint`: tints one Terminal window so windows are easy to tell apart
  (`termtint blue`, `termtint auto:SEED`, `termtint reset`, `termtint restyle`). The hub calls it
  for every conversation window it opens.
- `friendly.zsh`: optional shell extras, loaded from `~/.zshrc` by `./install.sh --shell`:
  a readable prompt, `name` / `unname` / `restyle`, the window title, bold typed commands.
