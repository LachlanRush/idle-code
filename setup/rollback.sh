#!/usr/bin/env bash
# idle-code-rollback.service (OnFailure of idle-code.service): the deployed version won't start, so go back to the
# last one that did (marked 30 s after starting), and leave a note that idle-code passes to the change's thread.
# Installed outside the repository (~/.config/idle-code/rollback.sh) by setup/self-host.sh, so a build can't break it.
set -u
data=${IDLE_CODE_DATA:-$HOME/.local/share/idle-code}
app=$data/app
good=$(cat "$data/app-good" 2>/dev/null) || { echo "no version known to start"; exit 1; }
bad=$(git -C "$app" rev-parse HEAD)
[ "$good" = "$bad" ] && { echo "$bad started before: not a code problem, nothing to roll back"; exit 1; }
journalctl --user -u idle-code.service -n 80 --no-pager -o cat > "$data/rolled-back.log" 2>&1
echo "$bad $good" > "$data/rolled-back"
git -C "$app" checkout -q --detach "$good"
(cd "$app" && uv sync -q --frozen --no-dev)
rm -f "$data/restart"
systemctl --user reset-failed idle-code.service
systemctl --user start idle-code.service
echo "rolled back ${bad:0:7} -> ${good:0:7}"
