#!/bin/bash
# idle-code: one-time host setup (run with sudo). Safe to run again.
#  1. NVIDIA Container Toolkit, so project containers can use the GPU (docker run --gpus all).
#     Docker is reloaded, not restarted, so running containers keep running.
#     The toolkit's own nvidia-cdi-refresh units regenerate /etc/cdi/nvidia.yaml at boot and after driver updates.
#  2. The firewall for project containers (setup/firewall.nft), loaded at boot.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }

pacman -S --needed --noconfirm nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker
systemctl reload docker

install -D -m 0644 firewall.nft /etc/idle-code/firewall.nft
install -m 0644 idle-code-firewall.service /etc/systemd/system/idle-code-firewall.service
systemctl daemon-reload
systemctl enable idle-code-firewall.service
systemctl restart idle-code-firewall.service
nft list table inet idle_code >/dev/null && echo "Firewall loaded."
# ufw (its INPUT drops by default) must also let idle-code's own containers reach the helper (idle_code/helper.py), and
# focus's and goals' what's passed on to them (walls.DOORS, APP_NETWORKS).
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow in on idl-ic to 10.201.3.1 port 8781 proto tcp comment 'idle-code: the helper' >/dev/null
  ufw allow in on idl-fo to 10.201.7.1 port 8782 proto tcp comment 'focus: the local model' >/dev/null
  ufw allow in on idl-fo-app to 10.201.50.1 port 8782:8783 proto tcp comment 'focus: the model and the plan' >/dev/null
  ufw allow in on idl-go-app to 10.201.51.1 port 8782,8784 proto tcp comment 'goals: the model and tickets' >/dev/null
  echo "ufw lets idl-ic reach the helper, and focus and goals the local model."
fi
docker info --format '{{json .Runtimes}}' | grep -q nvidia && echo "Docker knows the nvidia runtime."
