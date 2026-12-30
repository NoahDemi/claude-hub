# Friendly terminal: readable prompt, window names in the title bar, colour tints.
# Loaded from ~/.zshrc. Commands it adds:
#   name Unity Build          name this window (colour picked from the name)
#   name Unity Build blue     name it and pick the colour
#   unname                    remove the name and tint
#   restyle                   switch this window to the "Claude Dark" look
# Colours: orange blue green purple red yellow teal pink gray

[[ -o interactive && -t 1 ]] || return 0

zmodload zsh/datetime 2>/dev/null
autoload -Uz add-zsh-hook vcs_info
setopt prompt_subst

# ---- colours -------------------------------------------------------------
typeset -gA _ft_pill
_ft_pill=(orange 173 blue 75 green 114 purple 141 red 203 yellow 221 teal 80 pink 211 gray 247)
typeset -ga _ft_auto=(blue green purple teal pink yellow orange red)

# ---- window tint and look (Apple Terminal only) ---------------------------
_ft_tool=${${(%):-%x}:A:h}/bin/termtint
_ft_tint() {  # _ft_tint blue | reset | restyle   (runs in the background so the prompt never waits)
  [[ $TERM_PROGRAM == Apple_Terminal && -x $_ft_tool ]] || return 0
  "$_ft_tool" --tty $TTY "$@" >/dev/null 2>&1 &!
}
restyle() { _ft_tint restyle; [[ -n $TERMCOLOR ]] && { sleep 0.5; _ft_tint $TERMCOLOR } }

# ---- naming --------------------------------------------------------------
name() {
  if (( $# == 0 )); then
    [[ -n $TERMNAME ]] && print "This window is \"$TERMNAME\" ($TERMCOLOR)." || print "This window has no name."
    print "  name Unity Build         name it (colour picked for you)"
    print "  name Unity Build blue    name it and pick the colour"
    print "  unname                   remove the name"
    print "  colours: ${(k)_ft_pill}"
    return 0
  fi
  local colour=
  if (( $# >= 2 )) && [[ -n ${_ft_pill[${(L)@[-1]}]} ]]; then
    colour=${(L)@[-1]}; set -- "${@[1,-2]}"
  fi
  export TERMNAME="$*"
  if [[ -z $colour ]]; then  # same name always gets the same colour
    local -i sum=0 i
    local ch
    for (( i = 1; i <= ${#TERMNAME}; i++ )); do ch=$TERMNAME[i]; (( sum += #ch * i )); done
    colour=$_ft_auto[$(( sum % ${#_ft_auto} + 1 ))]
  fi
  export TERMCOLOR=$colour
  _ft_tint $colour
}
alias title=name

unname() { unset TERMNAME TERMCOLOR; _ft_tint reset }

# ---- title bar -----------------------------------------------------------
_ft_title() {  # optional $1 = the command that is running
  local where=${PWD:t}; [[ $PWD == $HOME ]] && where=Home
  local t=${TERMNAME:-$where}
  if [[ -n $1 ]]; then t+=" — ${1[1,50]}"; elif [[ -n $TERMNAME ]]; then t+=" — $where"; fi
  printf '\e]0;%s\a' "${t//[[:cntrl:]]/ }"
}

# ---- prompt --------------------------------------------------------------
zstyle ':vcs_info:*' enable git
zstyle ':vcs_info:git:*' formats '  %b'
zstyle ':vcs_info:git:*' actionformats '  %b (%a)'

_ft_preexec() { _ft_start=$EPOCHSECONDS; _ft_title "$1" }
_ft_precmd() {
  _ft_took=
  if [[ -n $_ft_start ]]; then
    local -i d=$(( EPOCHSECONDS - _ft_start ))
    (( d >= 5 )) && _ft_took="  took $(( d >= 60 ? d / 60 : d ))$( (( d >= 60 )) && print "m $(( d % 60 ))s" || print s)"
    unset _ft_start
  fi
  vcs_info
  _ft_badge=
  [[ -n $TERMNAME ]] && _ft_badge="%K{$_ft_pill[${TERMCOLOR:-gray}]}%F{16}%B ${TERMNAME//\%/%%} %b%f%k "
  _ft_title
}
add-zsh-hook preexec _ft_preexec
add-zsh-hook precmd _ft_precmd

PROMPT=$'\n''${_ft_badge}%B%F{111}%~%f%b%F{245}${vcs_info_msg_0_}${_ft_took}%f'$'\n''%(?.%F{173}.%F{203})❯%f '

# ---- small comforts ------------------------------------------------------
autoload -Uz compinit && compinit -C
zstyle ':completion:*' menu select                          # Tab shows a list you can arrow through
zstyle ':completion:*' matcher-list 'm:{a-z}={A-Za-z}'      # "doc<Tab>" finds Documents
autoload -Uz up-line-or-beginning-search down-line-or-beginning-search
zle -N up-line-or-beginning-search; zle -N down-line-or-beginning-search
bindkey '^[[A' up-line-or-beginning-search                  # type "git" then Up: only earlier git commands
bindkey '^[[B' down-line-or-beginning-search
setopt hist_ignore_dups auto_cd

# ---- text variation --------------------------------------------------------
zle_highlight=(default:bold)                 # what you type is bold, so each command stands out from its output
export CLICOLOR=1                            # ls: folders and programs in colour
alias grep='grep --color=auto'               # grep: the matching words in colour

# A window started with TERMNAME already set (e.g. by a launcher) gets its tint.
[[ -n $TERMNAME && -n $TERMCOLOR ]] && _ft_tint $TERMCOLOR
:
