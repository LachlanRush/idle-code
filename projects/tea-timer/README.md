# tea-timer: idle-code's test project

A small static tea timer at ~/Projects/tea-timer, for trying idle-code end to end with real runs.

- "GitHub": bare repo ~/.local/share/idle-code/mock/tea-timer.git (main and dev).
- Deploy: dev is copied to ~/.local/share/idle-code/mock/tea-timer-live, served at http://<PC Tailscale address>:8790
  by tea-timer-live.service (systemd user unit, copy in this folder).
- Container network: `docker network create idle-tea-timer --subnet 10.201.2.0/24 -o com.docker.network.bridge.name=idl-tt`
  (the firewall's idl-* rules cover it; no exceptions).
- Release: release.sh tags the next v0.1.x on main.
- Planted bug for a first ticket: formatTime() doesn't pad seconds (2:0).
