#!/bin/bash
# music-hunter release, run by idle-code after a review session copied approved work onto main.
# cwd: a worktree of main. Bumps the add-on's patch version, tags, pushes, installs it on the Pi.
# (idle-code then deploys dev again, as installing an add-on version switches the Pi to the released code.)
set -euo pipefail
f=homeassistant/music_hunter/config.yaml
old=$(sed -n 's/^version: "\(.*\)"/\1/p' "$f")
new=$(echo "$old" | awk -F. '{printf "%d.%d.%d", $1, $2, $3+1}')
sed -i "s/^version: \"$old\"/version: \"$new\"/" "$f"
git add "$f"
git commit -q -m "Add-on $new"
git tag "v$new"
git push -q origin HEAD:main "v$new"
echo "released $new"
# Install it on the Pi (needs HA_TOKEN in the project's .env, read on this PC only).
(cd "$IDLE_PROJECT_PATH" && python3 "$IDLE_REPO/projects/music-hunter/pi.py" update) || echo "pi update failed: install it from Home Assistant"
