#!/usr/bin/env bash
# Sets focus's server up on this PC, once: its token, the firewall's two openings, its service. Run as me, after Apply.
# Safe to run again: the token is kept.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
url=http://100.68.159.86:8795
[ "$(id -u)" != 0 ] || { echo "Run it without sudo: it asks for your password when it needs it."; exit 1; }
[ -f "$HOME/.local/share/idle-code/app/projects/focus/commands.toml" ] ||
  { echo "idle-code doesn't have this yet: press Apply on its page, then run this again."; exit 1; }

env=$HOME/.config/focus/env
if ! grep -qs '^FOCUS_TOKEN=.' "$env"; then
  mkdir -p "$(dirname "$env")"
  (umask 077; echo "FOCUS_TOKEN=$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')" > "$env")
fi

# focus's own network to the model and the day's plan, which idle-code passes on (walls.APP_NETWORKS).
if command -v ufw >/dev/null; then
  sudo ufw allow in on idl-fo-app to 10.201.50.1 port 8782:8783 proto tcp comment 'focus: the model and the plan' >/dev/null
fi

install -D -m 0644 "$here/focus.service" "$HOME/.config/systemd/user/focus.service"
systemctl --user daemon-reload
systemctl --user enable -q focus
systemctl --user restart focus

echo "Starting focus (the first time takes a minute)..."
for _ in $(seq 60); do
  if [ "$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$url/")" = 401 ]; then
    echo "It's running: $url"
    echo "Token: $(sed -n 's/^FOCUS_TOKEN=//p' "$env")"
    exit 0
  fi
  sleep 2
done
echo "It isn't answering. Its log:"
journalctl --user -u focus -n 40 --no-pager
exit 1
