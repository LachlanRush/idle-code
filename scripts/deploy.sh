#!/usr/bin/env bash
# Puts a commit of idle-code live (default: dev's head). The running service's own copy of the code
# (~/.local/share/idle-code/app, a detached worktree) moves to it, after a check that it installs and loads; the
# service then restarts onto it as soon as nothing is running. Run by idle-code after each of its own builds, or by hand.
set -euo pipefail
data=${IDLE_CODE_DATA:-$HOME/.local/share/idle-code}
app=$data/app
sha=$(git -C "$app" rev-parse "${1:-dev}^{commit}")
old=$(git -C "$app" rev-parse HEAD)
if [ "$sha" = "$old" ] && [ "${2:-}" != "--force" ]; then
  echo "already live: ${sha:0:7}"
  exit 0
fi

# The walls (SPEC.md §11, idle_code/walls.py): a change to them goes live only as I approved it with Apply on the page
# (or by hand: IDLE_APPROVE_WALLS=1). idle_code/walls.py's walls_id works the id out the same way.
walls="idle_code/walls.py idle_code/helper.py scripts setup projects"
walls_id() { git -C "$app" ls-tree -r "$1" -- $walls | sha256sum | cut -c1-64; }
if [ "$(walls_id "$old")" != "$(walls_id "$sha")" ] && [ "${IDLE_APPROVE_WALLS:-}" != 1 ] &&
   [ "$(cat "$data/walls-approved" 2>/dev/null || true)" != "$(walls_id "$sha")" ]; then
  echo "walls: refused: ${sha:0:7} changes the walls ($(git -C "$app" diff --name-only "$old" "$sha" -- $walls |
    tr '\n' ' ')) without my Apply" >&2
  exit 3
fi
# Nor may anything outside them give a container more, or reach for root.
risky="--privileged|--cap-add|docker[.]sock|--security-opt|--(pid|network|ipc|uts)[= ]host|--userns|--device|[\"' ]nft[\"' ]|\bsudo\b"
if hits=$(git -C "$app" grep -n -E -e "$risky" "$sha" -- 'idle_code/*.py' ':!idle_code/walls.py' ':!idle_code/helper.py'); then
  printf 'walls: refused: %s has this outside the walls:\n%s\n' "${sha:0:7}" "$hits" >&2
  exit 3
fi

loads() {   # it installs, its config loads, and its page and engine build, on scratch data
  local scratch rc
  scratch=$(mktemp -d)
  (cd "$app" && uv sync -q --frozen --no-dev && IDLE_CODE_DATA=$scratch .venv/bin/python -c '
from idle_code import config, db, engine, web
cfg = config.load()
db.init(list(cfg.projects))
web.create_app(engine.Engine(cfg))') && rc=0 || rc=$?
  rm -rf "$scratch"
  return $rc
}

git -C "$app" checkout -q --detach "$sha"
if ! loads; then
  git -C "$app" checkout -q --detach "$old"
  (cd "$app" && uv sync -q --frozen --no-dev) || true
  echo "${sha:0:7} doesn't load (above), so ${old:0:7} stays live" >&2
  exit 1
fi
touch "$data/restart"
echo "live: ${sha:0:7} (the service restarts onto it as soon as nothing is running)"
