# Claude Code runs this before every shell command of a role (CLAUDE_ENV_FILE, set by cli_env in coordinator.py). The shell starts with the
# operator's aliases, but a role expects the standard tools: `ls` as eza waits for input without end when it gets no path.
unalias ls cat cp mv rm mkdir ln touch grep egrep fgrep find sed awk sort head tail less more diff du df ps top tree xargs tar curl git 2>/dev/null || true
