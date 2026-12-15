#!/bin/bash
# Prototype of idle-code's build run (SPEC.md §7, §11): one ticket, in the project's container.
# Usage: scripts/run-ticket.sh <project dir> <network> <short name> <ticket file> <output dir> [model]
set -euo pipefail
PROJECT=$1 NETWORK=$2 SHORT=$3 TICKET=$4 OUT=$5 MODEL=${6:-opus}
HERE=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$OUT"

# The project's image: its .idle/Dockerfile if it has one, else the base image.
IMAGE=idle-code/base:latest
if [ -f "$PROJECT/.idle/Dockerfile" ]; then
  IMAGE=idle-code/$SHORT:latest
  docker build -q -t "$IMAGE" -f "$PROJECT/.idle/Dockerfile" "$PROJECT/.idle" >/dev/null
fi

# Secret files are covered with empty ones; the PC's own .venv is hidden (the container keeps its own).
MASKS=(--mount type=tmpfs,destination=/work/.venv)
for f in .env data/addon-options.yaml android/keystore.properties; do
  [ -e "$PROJECT/$f" ] && MASKS+=(-v /dev/null:/work/$f:ro)
done
for d in secrets; do
  [ -d "$PROJECT/$d" ] && MASKS+=(--mount type=tmpfs,destination=/work/$d)
done
# git is read-only: Claude can't commit; idle-code does.
[ -d "$PROJECT/.git" ] && MASKS+=(-v "$PROJECT/.git":/work/.git:ro)

export CLAUDE_CODE_OAUTH_TOKEN="$(tr -d '\n' < ~/.config/idle-code/claude-token)"
probe() {  # the account's usage, from a one-word run
  docker run --rm --network "$NETWORK" -e CLAUDE_CODE_OAUTH_TOKEN idle-code/base:latest \
    claude -p ok --model haiku --no-session-persistence --strict-mcp-config --output-format stream-json --verbose </dev/null \
    | jq -c 'select(.type=="rate_limit_event") | .rate_limit_info.unifiedWindows | {five_hour: .five_hour.utilization, seven_day: .seven_day.utilization}'
}
probe > "$OUT/usage-before.json"
START=$(date +%s)

docker run --rm --name "idle-$SHORT-run" --network "$NETWORK" \
  --gpus all --device /dev/kvm --memory 16g --cpus 8 --pids-limit 4096 \
  -e CLAUDE_CODE_OAUTH_TOKEN -e UV_PROJECT_ENVIRONMENT=/home/claude/venv \
  -v "$PROJECT":/work "${MASKS[@]}" \
  -v "idle-$SHORT-claude":/home/claude/.claude -v "idle-$SHORT-cache":/home/claude/.cache -v "idle-$SHORT-venv":/home/claude/venv \
  -v "$HERE/prompts/build.md":/idle/build.md:ro -v "$TICKET":/idle/ticket.md:ro \
  "$IMAGE" bash -c 'sudo chown claude: /home/claude/.claude /home/claude/.cache /home/claude/venv; \
    claude -p "$(cat /idle/ticket.md)" --append-system-prompt "$(cat /idle/build.md)" \
      --model '"$MODEL"' --dangerously-skip-permissions --strict-mcp-config --output-format stream-json --verbose </dev/null' \
  > "$OUT/run.jsonl" 2> "$OUT/run.err" || echo "exit=$?" >> "$OUT/run.err"

echo $(( $(date +%s) - START )) > "$OUT/seconds"
probe > "$OUT/usage-after.json"
unset CLAUDE_CODE_OAUTH_TOKEN
echo "done: $OUT"
