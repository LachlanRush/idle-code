#!/usr/bin/env bash
# Moves the goals app into its container on this PC, once; setup.sh --back moves it out again. Run as me, after Apply.
# Its data stays in ~/.local/share/goals, with a copy made first. If it doesn't answer in there, it's moved back.
# Safe to run again.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
app=$HOME/.local/share/idle-code/app
data=$HOME/.local/share/goals
unit=$HOME/.config/systemd/user/goals.service
old_unit=$unit.on-pc                      # the unit it had; systemd doesn't read it under this name
project=$HOME/Projects/goals
pages=http://127.0.0.1:8790
doors=10.201.51.1                         # walls.APP_NETWORKS
# Claude Code keeps the chats it resumes by the folder they ran in: $data/claude on this PC, /data/claude in there.
chats_pc=$HOME/.claude/projects/$(printf %s "$data/claude" | sed 's/[^A-Za-z0-9]/-/g')
chats_in=$data/claude-home/projects/-data-claude

contained() { grep -qs 'idle-code service goals' "$unit"; }
answers() { curl -s -f -m 10 -o /dev/null "$1"; }
wait_for() { for _ in $(seq "$1"); do answers "$pages/" && return 0; sleep 2; done; return 1; }
copy_chats() {                            # the newer of each
  if [ -d "$1" ]; then mkdir -p "$2"; cp -a -u "$1/." "$2/"; fi
}

back() {
  echo "Moving goals back out of its container..."
  systemctl --user stop goals || true
  copy_chats "$chats_in" "$chats_pc"
  if [ -f "$old_unit" ]; then cp "$old_unit" "$unit"; else cp "$project/setup/goals.service" "$unit"; fi
  (cd "$project" && env -u UV_PROJECT_ENVIRONMENT uv sync -q --frozen)
  systemctl --user daemon-reload
  systemctl --user restart goals
  if wait_for 15; then echo "goals runs directly on this PC again, with the same data."
  else echo "It isn't answering. Its log:"; journalctl --user -u goals -n 40 --no-pager; exit 1; fi
}

[ "$(id -u)" != 0 ] || { echo "Run it without sudo: it asks for your password when it needs it."; exit 1; }
if [ "${1:-}" = --back ]; then
  contained || { echo "goals isn't in its container."; exit 0; }
  back
  exit 0
fi

# Everything it needs, before the running app is touched.
grep -qs '^\[services.goals\]' "$app/projects/goals/commands.toml" ||
  { echo "idle-code doesn't have this yet: press Apply on its page, then run this again."; exit 1; }
if command -v ufw >/dev/null; then
  sudo ufw allow in on idl-go-app to "$doors" port 8782,8784 proto tcp comment 'goals: the model and tickets' >/dev/null
fi
curl -s -m 5 -o /dev/null "http://$doors:8784/" ||
  { echo "idle-code hasn't restarted onto this yet: it does as soon as no build is running. Then run this again."; exit 1; }

if ! contained; then
  [ -f "$unit" ] && cp "$unit" "$old_unit"
fi
systemctl --user stop goals || true
copy=$data-backups/$(date +%Y-%m-%d-%H%M%S)
mkdir -p -m 700 "$data-backups"
cp -a "$data" "$copy"
echo "Your data is copied to $copy"
copy_chats "$chats_pc" "$chats_in"

install -D -m 0644 "$here/goals.service" "$unit"
systemctl --user daemon-reload
systemctl --user enable -q goals
systemctl --user restart goals
echo "Starting goals in its container (the first time takes a minute)..."
if ! wait_for 90; then
  echo "It isn't answering. Its log:"
  journalctl --user -u goals -n 40 --no-pager
  back
  exit 1
fi

# What it needs works in there, and the rest of this PC doesn't answer.
box=$(docker ps -q --filter 'name=-svc-goals$')
bad=0
try() {
  local what=$1; shift
  if docker exec "$box" bash -c "$1" >/dev/null 2>&1; then echo "  ok      $what"; else echo "  FAILED  $what"; bad=1; fi
}
echo "It's running. Checking:"
if answers http://100.68.159.86:8790/; then echo "  ok      Tailscale address"; else echo "  FAILED  Tailscale address"; bad=1; fi
try "local model" 'curl -s -f -m 120 "$GOALS_LLM_URL/health"'
try "tickets"     '[ "$(curl -s -m 10 -o /dev/null -w "%{http_code}" "$GOALS_IDLE_URL/api/threads/1")" = 404 ]'
try "Claude"      'cd /tmp && timeout 120 claude -p "Reply with the word ok." --model haiku --no-session-persistence --strict-mcp-config --setting-sources "" </dev/null'
try "same clock as this PC"                       "[ \"\$(date +%z)\" = \"$(date +%z)\" ]"
try "the rest of this PC is out of reach"         '! curl -s -m 4 -o /dev/null http://100.68.159.86:8780/ && ! curl -s -m 4 -o /dev/null http://10.201.51.1:8780/'
if [ $bad = 0 ]; then echo "All good."; else echo "Paste this into the ticket. To go back meanwhile: bash $here/setup.sh --back"; exit 1; fi
