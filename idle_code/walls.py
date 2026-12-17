"""The walls (SPEC.md §11): what a project's container is given, and what idle-code's own runs may reach beyond it.

This file, idle_code/helper.py, scripts/, setup/ and projects/ are the walls. They're read-only in every container, and
scripts/deploy.sh won't put a commit live that changes them unless I pressed Apply on the page for exactly that
change. A run that needs one changed writes the new version under .walls-proposed/ (same paths) and says so.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tomllib
from pathlib import Path

from .config import DATA_DIR, REPO, Config, Project

WALL_PATHS = ("idle_code/walls.py", "idle_code/helper.py", "scripts", "setup", "projects")
PROPOSALS = ".walls-proposed"           # in idle-code's folder: a run's proposed new versions of wall files
HELPER_PORT = 8781                      # the helper, on idle-code's container network's gateway (setup/firewall.nft)
REFUSED = "walls: refused"              # scripts/deploy.sh's word for a commit it won't put live

# Run first in every container: its volumes are created as root.
CONTAINER_PREP = "sudo chown claude: /home/claude/.claude /home/claude/.cache /home/claude/venv 2>/dev/null; "


def docker_args(cfg: Config, p: Project, name: str, image: str, run_dir: Path, *, readonly: bool, hardware: bool,
                attachments: Path | None, admin: dict | None = None) -> list[str]:
    """admin (idle-code's own Plan and build runs only): {"env": {...}} for the helper; every other project is mounted
    at /projects/<slug> (read-only in Plan; in a build writable, git included), and idle-code's run logs at /idle-logs."""
    c = cfg.container
    args = ["docker", "run", "--rm", "--name", name, "--network", p.network,
            "--memory", c["memory"], "--cpus", str(c["cpus"]), "--pids-limit", str(c["pids"]),
            "-e", "CLAUDE_CODE_OAUTH_TOKEN", "-e", "UV_PROJECT_ENVIRONMENT=/home/claude/venv",
            "-e", "NODE_PATH=/usr/lib/node_modules",   # so require('playwright') finds the global install
            "-v", f"{p.path}:/work" + (":ro" if readonly else "")]
    if hardware and c.get("gpu"):
        args += ["--gpus", "all"]
    if hardware and c.get("kvm") and Path("/dev/kvm").exists():
        args += ["--device", "/dev/kvm"]
    if p.env_file.exists():
        args += ["--env-file", str(p.env_file)]
    args += hidden(p, "/work")
    if not readonly and (p.path / ".git").is_dir():
        # git is read-only in a build: Claude can't commit, check out or reset; idle-code commits and deploys (§7)
        args += ["-v", f"{p.path}/.git:/work/.git:ro"]
    if not readonly and p.slug == cfg.reports:
        for w in WALL_PATHS:                   # idle-code's walls: read-only even in its own builds
            if (p.path / w).exists():
                args += ["-v", f"{p.path / w}:/work/{w}:ro"]
    for vol, dest in (("claude", "/home/claude/.claude"), ("cache", "/home/claude/.cache"), ("venv", "/home/claude/venv")):
        args += ["-v", f"idle-{p.short}-{vol}:{dest}"]
    args += ["-v", f"{run_dir}:/idle:ro"]
    if attachments and attachments.is_dir():
        args += ["-v", f"{attachments}:/idle-attachments:ro"]
    if admin is not None and p.slug == cfg.reports:
        for q in cfg.projects.values():
            if q.slug == p.slug or not q.path.is_dir():
                continue
            dest = f"/projects/{q.slug}"
            args += ["-v", f"{q.path}:{dest}" + (":ro" if readonly else "")] + hidden(q, dest)
        logs = DATA_DIR / "logs"
        if logs.is_dir():
            args += ["-v", f"{logs}:/idle-logs:ro"]
        for k in admin.get("env", {}):
            args += ["-e", k]
    return args + [image]


def hidden(p: Project, dest: str) -> list[str]:
    """The project's secret files and folders, hidden where it's mounted."""
    args = []
    for f in p.hide_files:
        if (p.path / f).exists():
            args += ["-v", f"/dev/null:{dest}/{f}:ro"]
    for d in p.hide_dirs:
        if (p.path / d).is_dir():
            args += ["--mount", f"type=tmpfs,destination={dest}/{d}"]
    return args


# --- the helper's lists, per project (projects/<slug>/helper.toml) --------------------------------------------------

def helper_rules(slug: str) -> dict:
    """services: units it may restart (builds) and read the journal of; reads: commands any run may have run;
    actions: commands only builds may have run. Commands run in the project's folder on this PC."""
    f = REPO / "projects" / slug / "helper.toml"
    raw = tomllib.loads(f.read_text()) if f.exists() else {}
    return {"services": list(raw.get("services", [])), "reads": dict(raw.get("reads", {})),
            "actions": dict(raw.get("actions", {}))}


def helper_host(cfg: Config) -> str | None:
    """The gateway of idle-code's own container network: where its containers reach the helper (None: no network)."""
    p = cfg.projects.get(cfg.reports)
    if not p:
        return None
    r = subprocess.run(["docker", "network", "inspect", p.network, "--format", "{{(index .IPAM.Config 0).Gateway}}"],
                       capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None


# --- approving a change to the walls ---------------------------------------------------------------------------------

def walls_id(repo: Path, rev: str) -> str:
    """Names the walls as they are at a commit (scripts/deploy.sh works it out the same way)."""
    out = subprocess.run(["git", "ls-tree", "-r", rev, "--", *WALL_PATHS], cwd=repo, capture_output=True,
                         check=True).stdout
    return hashlib.sha256(out).hexdigest()


def approve(repo: Path, rev: str) -> None:
    """Apply on the page: scripts/deploy.sh puts this exact version of the walls live."""
    (DATA_DIR / "walls-approved").write_text(walls_id(repo, rev) + "\n")


def install_firewall(repo: Path) -> tuple[bool, str]:
    """An applied change to setup/firewall.nft: loaded now (it's loaded from /etc at boot)."""
    if not shutil.which("sudo"):
        return False, "no sudo"
    r = subprocess.run(["bash", "-c", f"sudo -n install -D -m 0644 {repo}/setup/firewall.nft /etc/idle-code/firewall.nft"
                                      " && sudo -n systemctl restart idle-code-firewall.service"],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)[-1500:]
