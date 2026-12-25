#!/bin/sh
# Feature 12 pass check: a script makes a workspace, splits it, sends keys.
set -eu
S="${1:-test-3}"
ws=$(cldux --session "$S" new-workspace --name scripted --cwd /tmp | awk '{print $2}')
echo "created $ws"
cldux --session "$S" new-split right --workspace "$ws"
cldux --session "$S" send --workspace "$ws" 'echo hello from a cldux script\n'
cldux --session "$S" send-key --workspace "$ws" ctrl-l
cldux --session "$S" send --workspace "$ws" 'printf "typed by script: %s\\n" "$(pwd)"'
cldux --session "$S" send-key --workspace "$ws" enter
sleep 1
cldux --session "$S" list-panes --workspace "$ws"
cldux --session "$S" read-screen --workspace "$ws" --lines 3
