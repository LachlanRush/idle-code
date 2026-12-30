"""The walls (SPEC.md §11): what a project's container is given, and what idle-code's own runs may reach beyond it.

This file, idle_code/helper.py, scripts/, setup/ and projects/ are the walls. They're read-only in every container, and
scripts/deploy.sh won't put a commit live that changes them unless I pressed Apply on the page for exactly that
change. A run that needs one changed writes the new version under .walls-proposed/ (same paths) and says so.

Every command idle-code runs for a project is in the walls too: projects/<slug>/commands.toml (its deploy steps, check,
release and the helper's lists), with the tools they run beside it, so Claude can run them but not change them. Any
project's build may propose a change to its own commands: /idle-commands is that folder, read-only, and the new
versions go under .commands-proposed/ in /work.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import sqlite3
import subprocess
import tomllib
import uuid
from contextlib import closing
from pathlib import Path

from .config import DATA_DIR, REPO, Config, Project

WALL_PATHS = ("idle_code/walls.py", "idle_code/helper.py", "scripts", "setup", "projects")
PROPOSALS = ".walls-proposed"           # in idle-code's folder: a run's proposed new versions of wall files
COMMAND_PROPOSALS = ".commands-proposed"   # in any other project's folder: proposed new versions of its commands
HELPER_PORT = 8781                      # the helper, on idle-code's container network's gateway (setup/firewall.nft)
REFUSED = "walls: refused"              # scripts/deploy.sh's word for a commit it won't put live

# Projects that may read folders of mine on this PC, in their Plan answers and builds: at /folders/<name>, read-only,
# secrets hidden (shared_folders). portfolio: to find and describe what I've worked on, work included.
FOLDER_READERS = {"portfolio": ("~/Projects", "~/TomorrowLabs", "~/University")}
# What's hidden in them, by name (any case). A secret in any other file, or in a repo's history, isn't.
SECRET_DIRS = {"secrets", ".secrets", ".ssh", ".aws", ".azure", ".kube", ".gnupg"}
SECRET_FILES = re.compile(r"""(.*\.)?env(\..+)? | .*\.tfstate(\..+)? | .*\.tfvars(\.json)?
    | .*\.(pem|key|p12|pfx|jks|keystore|ppk|kdbx) | id_(rsa|dsa|ecdsa|ed25519) | (.*\.)?kubeconfig(\..+)?
    | \.(git-credentials|npmrc|netrc|pypirc|pgpass|htpasswd) | keystore\.properties | settings\.local\.json
    | (credentials|service[-_]?account.*|client_secret.*)\.json | secrets?\.(ya?ml|json|toml|ini|properties)
    | appsettings(\..+)?\.json""", re.X | re.I)
NOT_SECRET = re.compile(r"\.(example|sample|template|dist|defaults?)$|^env$|^env\.(py|js|ts|d\.ts|mjs|cjs|sh)$", re.I)
NO_SECRETS_IN = {"node_modules", ".venv", "venv", "site-packages", "__pycache__"}   # installed packages: not searched
GIT_LOGIN = re.compile(r"://[^/\s:@]*:[^/\s@]+@|://[^/\s@]{30,}@|extraheader", re.I)   # a login in a repo's settings
HIDDEN_MAX = 300                        # more secrets than this in one project there: all of it is hidden

# Projects whose app keeps its data on this PC, outside its folder: its own Plan answers and builds get a copy of that
# database, taken as each run starts, at /idle/saved.db (saved_data). goals: what's on today, progress, what was done.
SAVED_DATA = {"goals": "~/.local/share/goals/goals.db"}

# What a project's containers may use of this PC itself: idle-code passes on only these requests to a server here, one at
# a time, from the gateway of the project's own network (doors; helper.create_door_app), with its address in `env`.
# setup/firewall.nft and ufw let that project's bridge, and no other, reach the port. focus: the local model.
MODEL = {"port": 8782, "to": "http://127.0.0.1:8080",
         "allow": {("GET", "/health"), ("GET", "/v1/models"), ("POST", "/v1/chat/completions")}}
DOORS = {"focus": MODEL | {"env": "IDLE_MODEL_URL"}}

# Projects whose service has a container network of its own, not its builds': builds can't reach the running app, and
# what only the app may use (its own doors, as above) isn't open to them. focus: the model, and the day's plan from goals.
# goals: the model (stream: its lessons come word by word, several requests at once), and tickets here: which projects it may
# send them to (its feedback box and a goal's decisions), and whose it may see the replies to (helper.create_ticket_door).
APP_NETWORKS = {"focus": {"network": "idle-focus-app", "bridge": "idl-fo-app", "subnet": "10.201.50.0/24", "doors": [
    MODEL | {"env": "FOCUS_MODEL_URL"},
    {"port": 8783, "to": "http://127.0.0.1:8790", "env": "FOCUS_GOALS_URL", "allow": {("GET", "/plan.json")}, "query": {"date"}},
]}, "goals": {"network": "idle-goals-app", "bridge": "idl-go-app", "subnet": "10.201.51.0/24", "doors": [
    MODEL | {"env": "GOALS_LLM_URL", "stream": True},
    {"port": 8784, "to": "http://127.0.0.1:8780", "env": "GOALS_IDLE_URL",
     "tickets": {"send": {"goals", "bank-security"}, "read": {"bank-security"}}},
]}}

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
    if p.slug in DOORS and (host := gateway(p)):
        args += ["-e", f"{DOORS[p.slug]['env']}=http://{host}:{DOORS[p.slug]['port']}"]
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
    if (REPO / "projects" / p.slug).is_dir() and p.slug != cfg.reports:
        args += ["-v", f"{REPO / 'projects' / p.slug}:/idle-commands:ro"]   # its commands: to read and propose from
    if attachments and attachments.is_dir():
        args += ["-v", f"{attachments}:/idle-attachments:ro"]
    if f"-{p.short}-triage-" not in name:       # sorting a message doesn't need them
        args += shared_folders(cfg, p)
        saved_data(p, run_dir)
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


def saved_data(p: Project, run_dir: Path) -> None:
    """SAVED_DATA: a copy of the project's own database in the run's folder (/idle, read-only there). The app's own file
    is only read. Without one, or if it can't be copied, the run goes ahead without it (claude.SAVED_NOTE isn't given)."""
    src = Path(SAVED_DATA.get(p.slug, "")).expanduser()
    if not src.is_file():
        return
    dest = run_dir / "saved.db"
    try:
        with closing(sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)) as c, \
                closing(sqlite3.connect(dest, isolation_level=None)) as out:
            c.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")       # no -wal/-shm needed: it's read on a read-only mount
    except sqlite3.Error:
        for f in run_dir.glob("saved.db*"):
            f.unlink()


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


def mount(**fields: str) -> list[str]:
    """--mount, for paths with a colon (which -v can't take) or a comma in them."""
    out = io.StringIO()
    csv.writer(out, lineterminator="").writerow([k if v == "" else f"{k}={v}" for k, v in fields.items()])
    return ["--mount", out.getvalue()]


def shared_folders(cfg: Config, p: Project) -> list[str]:
    """FOLDER_READERS: each folder at /folders/<name>, read-only, with what secrets_in() finds hidden."""
    args = []
    for folder in FOLDER_READERS.get(p.slug, ()):
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            continue
        dest = f"/folders/{Path(folder).name}"
        files, dirs = secrets_in(root, cfg)
        if root in dirs:                        # it can't be searched, so it isn't shared
            continue
        args += mount(type="bind", source=str(root), target=dest, readonly="")
        for d in sorted(dirs):
            args += mount(type="tmpfs", target=f"{dest}/{d.relative_to(root)}")
        for f in sorted(files):
            args += mount(type="bind", source="/dev/null", target=f"{dest}/{f.relative_to(root)}", readonly="")
    return args


def secrets_in(root: Path, cfg: Config) -> tuple[set[Path], set[Path]]:
    """The files and folders below root to hide: secrets by their name, what each of my projects hides from its own
    runs, git settings with a login in them, and any folder that can't be searched."""
    files: set[Path] = set()
    dirs: set[Path] = set()

    def hide(x: Path) -> None:
        try:
            real = x.resolve(strict=True)       # a link: what it leads to, if that's shared too (else it's broken there)
        except (OSError, RuntimeError):
            return
        if real != root and root in real.parents:
            (dirs if real.is_dir() else files).add(real)

    for q in cfg.projects.values():
        for name in (*q.hide_files, *q.hide_dirs):
            hide(q.path / name)
    for here, subs, names in os.walk(root, onerror=lambda e: dirs.add(Path(e.filename))):
        d = Path(here)
        if "HEAD" in names and "config" in names and "objects" in subs:      # a repo's git folder
            try:
                login = GIT_LOGIN.search((d / "config").read_text(errors="replace"))
            except OSError:
                login = True
            if login:
                hide(d / "config")
            subs[:] = [s for s in subs if s == "modules"]                    # its submodules' git folders
            continue
        for s in subs:
            if s.lower() in SECRET_DIRS:
                hide(d / s)
        subs[:] = [s for s in subs if s.lower() not in SECRET_DIRS and s not in NO_SECRETS_IN]
        for f in names:
            if SECRET_FILES.fullmatch(f) and not NOT_SECRET.search(f):
                hide(d / f)

    count: dict[Path, int] = {}
    for x in files | dirs:
        if x != root:
            top = root / x.relative_to(root).parts[0]
            count[top] = count.get(top, 0) + 1
    dirs |= {top for top, n in count.items() if n > HIDDEN_MAX}
    dirs = {d for d in dirs if not any(up in dirs for up in d.parents)}
    return {f for f in files if not any(up in dirs for up in f.parents)}, dirs


# --- a project's commands (projects/<slug>/commands.toml) -----------------------------------------------------------

def commands(slug: str) -> dict:
    """The helper's lists. services: units it may restart (builds) and read the journal of; reads: commands any of
    idle-code's runs may have run; actions: commands only its builds may have run. They run in the project's folder on
    this PC ({idle}: idle-code's folder). Deploy steps, check and release: config.commands(), into the Project."""
    f = REPO / "projects" / slug / "commands.toml"
    raw = tomllib.loads(f.read_text()) if f.exists() else {}
    services = raw.get("services", {})
    return {"services": list(services), "reads": dict(raw.get("reads", {})), "actions": dict(raw.get("actions", {})),
            "run": dict(services) if isinstance(services, dict) else {}}


def service_args(cfg: Config, p: Project, name: str) -> list[str]:
    """`docker run` for a project's service in its container ([services.<name>] in commands.toml): run (its command,
    in /work), show (hidden files or folders it needs), gpu, volumes ({path in the project: name}: a volume of its own
    laid over that folder, e.g. another environment of the project's, so this PC's copy is never used or changed). It runs the project's code, which its builds change, so
    it gets what a build gets (its network, /work writable, git read-only), plus what it shows, and nothing of this PC.
    Its packages go in its own volume, so `uv sync` in its run installs them in there, not on this PC.
    Also: readonly (/work can't be written), publish (addresses of this PC it's reached at), data (a folder of this PC, at
    /data), env, env_file (its secrets: a file of this PC), local_time (this PC's time zone, not UTC), claude (idle-code's
    Claude login, which its builds have too: cli.py puts it in docker's environment). A project in APP_NETWORKS runs on that network, with its doors' addresses."""
    from . import claude                # claude imports this module
    svc = commands(p.slug)["run"][name]
    c = cfg.container
    image, _ = claude.project_image(cfg, p)
    shown = set(svc.get("show", []))
    own = APP_NETWORKS.get(p.slug)
    args = ["docker", "run", "--rm", "--init", "--name", service_container(p, name), "--network", own["network"] if own else p.network,
            "--memory", c["memory"], "--cpus", str(c["cpus"]), "--pids-limit", str(c["pids"]),
            "-e", "UV_PROJECT_ENVIRONMENT=/home/claude/venv", "-e", "PYTHONUNBUFFERED=1",
            "-e", "UV_PYTHON_INSTALL_DIR=/home/claude/.cache/uv-python",   # Pythons uv fetches: kept, in the volume
            "-v", f"{p.path}:/work" + (":ro" if svc.get("readonly") else ""),
            "-v", f"idle-{p.short}-svc-venv:/home/claude/venv", "-v", f"idle-{p.short}-svc-cache:/home/claude/.cache"]
    owned = ["/home/claude/venv", "/home/claude/.cache"]
    for rel, vol in svc.get("volumes", {}).items():
        args += ["-v", f"idle-{p.short}-svc-{vol}:/work/{rel}"]
        owned.append(f"/work/{rel}")
    if svc.get("gpu") and c.get("gpu"):
        args += ["--gpus", "all"]
    if own and (host := app_gateway(own)):
        for d in own["doors"]:
            args += ["-e", f"{d['env']}=http://{host}:{d['port']}"]
    for address in svc.get("publish", []):
        args += ["-p", address]
    if svc.get("data"):
        data = Path(svc["data"]).expanduser()
        data.mkdir(mode=0o700, parents=True, exist_ok=True)     # made here, or docker makes it as root
        args += ["-v", f"{data}:/data"]
    if svc.get("local_time") and (zone := time_zone()):
        args += ["-e", f"TZ={zone}"]
    for k, v in svc.get("env", {}).items():
        args += ["-e", f"{k}={v}"]
    if svc.get("claude"):
        args += ["-e", "CLAUDE_CODE_OAUTH_TOKEN"]
    if svc.get("env_file"):
        args += ["--env-file", str(Path(svc["env_file"]).expanduser())]
    args += hidden(Project(**{**p.__dict__, "hide_files": [f for f in p.hide_files if f not in shown],
                              "hide_dirs": [d for d in p.hide_dirs if d not in shown]}), "/work")
    if (p.path / ".git").is_dir():
        args += ["-v", f"{p.path}/.git:/work/.git:ro"]
    inner = f"sudo chown claude: {' '.join(owned)} 2>/dev/null; cd /work && " + svc["run"]
    return args + [image, "bash", "-c", inner]


def time_zone(link: Path = Path("/etc/localtime")) -> str | None:
    """This PC's time zone, like Europe/Berlin."""
    _, found, zone = str(link.resolve()).partition("/zoneinfo/")
    return zone if found else None


def service_container(p: Project, name: str) -> str:
    return f"idle-{p.short}-svc-{name}"


def container_step(p: Project, command: str, timeout: int = 1800) -> tuple[bool, str]:
    """A deploy step that runs the project's own code (container = true): in its image, on its network, with /work
    writable (git read-only) and its secrets hidden as in a build, except what [container] shows; no .env, no
    Claude. [container]: show (hidden files it needs), mounts (host files or folders, read-only at the same path),
    files ({path in the project: content}, laid over it read-only)."""
    from . import claude, config        # claude imports this module
    cfg = config.load()
    c, sc = cfg.container, p.step_container
    image, _ = claude.project_image(cfg, p)
    name = f"idle-{p.short}-deploy-{uuid.uuid4().hex[:6]}"
    args = ["docker", "run", "--rm", "--name", name, "--network", p.network,
            "--memory", c["memory"], "--cpus", str(c["cpus"]), "--pids-limit", str(c["pids"]),
            "-v", f"{p.path}:/work", "-v", f"idle-{p.short}-deploy:/home/claude/.cache",
            "-e", "GRADLE_USER_HOME=/home/claude/.cache/gradle"]
    shown = set(sc.get("show", []))
    args += hidden(Project(**{**p.__dict__, "hide_files": [f for f in p.hide_files if f not in shown],
                              "hide_dirs": [d for d in p.hide_dirs if d not in shown]}), "/work")
    if (p.path / ".git").is_dir():
        args += ["-v", f"{p.path}/.git:/work/.git:ro"]
    for m in sc.get("mounts", []):
        host = Path(m).expanduser()
        if host.exists():
            args += ["-v", f"{host}:{host}:ro"]
    if sc.get("files"):
        d = DATA_DIR / "deploy-files" / p.slug
        for rel, content in sc["files"].items():
            f = d / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content)
            args += ["-v", f"{f}:/work/{rel}:ro"]
    inner = "sudo chown claude: /home/claude/.cache 2>/dev/null; cd /work && " + command
    try:
        r = subprocess.run(args + [image, "bash", "-c", inner], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True)
        return False, f"timed out after {timeout} s"
    return r.returncode == 0, (r.stdout + r.stderr)[-3000:]


def helper_host(cfg: Config) -> str | None:
    """The gateway of idle-code's own container network: where its containers reach the helper (None: no network)."""
    p = cfg.projects.get(cfg.reports)
    return gateway(p) if p else None


def gateway(p: Project) -> str | None:
    """This PC's address on a project's container network (None: no network)."""
    return network_gateway(p.network)


def app_gateway(own: dict) -> str | None:
    """The same on one of APP_NETWORKS, which is made if it isn't there yet."""
    if not (host := network_gateway(own["network"])):
        try:
            subprocess.run(["docker", "network", "create", own["network"], "--subnet", own["subnet"],
                            "-o", f"com.docker.network.bridge.name={own['bridge']}"], capture_output=True)
        except OSError:                 # no docker here
            return None
        host = network_gateway(own["network"])
    return host


def network_gateway(network: str) -> str | None:
    try:
        r = subprocess.run(["docker", "network", "inspect", network, "--format", "{{(index .IPAM.Config 0).Gateway}}"],
                           capture_output=True, text=True)
    except OSError:                     # no docker here
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def doors(cfg: Config) -> list[tuple[str, dict]]:
    """Where to listen for each of DOORS and APP_NETWORKS', on its network: (address, door)."""
    out = [(host, d) for slug, d in DOORS.items() if slug in cfg.projects and (host := gateway(cfg.projects[slug]))]
    for slug, own in APP_NETWORKS.items():
        if slug in cfg.projects and (host := app_gateway(own)):
            out += [(host, d) for d in own["doors"]]
    return out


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
