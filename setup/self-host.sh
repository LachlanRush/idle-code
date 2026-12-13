#!/usr/bin/env bash
# idle-code works on itself, like any project: builds land on dev in ~/Projects/idle-code, and scripts/deploy.sh puts
# each one live. The service runs from its own copy (a detached worktree), so the folder Claude works in isn't the
# running code. Safe to run again.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
data=$HOME/.local/share/idle-code
app=$data/app

docker network inspect idle-idle-code >/dev/null 2>&1 ||
  docker network create idle-idle-code --subnet 10.201.3.0/24 -o com.docker.network.bridge.name=idl-ic >/dev/null

if [ ! -e "$app/.git" ]; then
  git -C "$repo" worktree add -q --detach "$app" dev
  git -C "$repo" worktree lock --reason "idle-code's live copy" "$app"   # never pruned (containers can't see it)
fi
(cd "$app" && uv sync -q --frozen --no-dev)
git -C "$app" rev-parse HEAD > "$data/app-good"

install -m 755 "$repo/setup/rollback.sh" "$HOME/.config/idle-code/rollback.sh"
install -m 644 "$repo/setup/idle-code.service" "$repo/setup/idle-code-rollback.service" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
echo "set up; restart with: systemctl --user restart idle-code"
