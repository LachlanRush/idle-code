"""Settings: ~/.config/idle-code/config.toml (see config.example.toml)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
HOME_DIR = Path(os.environ.get("IDLE_CODE_HOME", "~/.config/idle-code")).expanduser()
DATA_DIR = Path(os.environ.get("IDLE_CODE_DATA", "~/.local/share/idle-code")).expanduser()
FOLDERS = ("~/Projects", "~/TomorrowLabs", "~/University")   # ＋ on the page: where projects go, and where repos are looked for


@dataclass
class Project:
    slug: str
    short: str
    path: Path
    network: str
    dev_branch: str = "dev"
    main_branch: str = "main"
    hide_files: list[str] = field(default_factory=list)
    hide_dirs: list[str] = field(default_factory=list)
    notes: str = ""
    deploy: list[dict] = field(default_factory=list)
    check: str = ""
    release: str = ""
    feedback: dict = field(default_factory=dict)   # the app's feedback box: {url, token = key in the project's .env}
    feedback_log: str = ""                         # commands.toml: run with each note; its output goes with the ticket
    push: bool = True                              # push dev (and main in a review session) to origin
    preview: str = ""                              # the dev app's address, reachable from my phone (Review's link)
    step_container: dict = field(default_factory=dict)   # commands.toml's [container]: for container = true steps

    @property
    def env_file(self) -> Path:
        return HOME_DIR / f"{self.slug}.env"


@dataclass
class Config:
    port: int
    hosts: list[str]
    night_start: str
    night_end: str
    daily_share: float
    buffer: float
    five_hour_max: float
    reading_max_age_s: int
    models: dict[str, str]
    effort: dict[str, str]                      # per run kind: low | medium | high | xhigh | max (--effort)
    container: dict
    projects: dict[str, Project]
    reports: str = "idle-code"                  # the project that gets reports on conversations (Report in the + menu)
    folders: list[str] = field(default_factory=lambda: list(FOLDERS))   # where ＋ puts and looks for repos

    @property
    def token_file(self) -> Path:
        return HOME_DIR / "claude-token"

    def preview_url(self, p: Project) -> str:
        """Where the project's dev app is, for the link in Review's title: its preview setting; else idle-code's own
        page on this PC's Tailscale address (for idle-code itself; I use Review on the PC, so not its public address),
        or the origin of its feedback box (the Pi's app)."""
        if p.preview:
            return p.preview.rstrip("/")
        if p.slug == self.reports:
            host = next((h for h in self.hosts if h not in ("127.0.0.1", "localhost", "0.0.0.0")), None)
            return f"http://{host}:{self.port}" if host else ""
        url = urlsplit(p.feedback.get("url") or "")
        return f"{url.scheme}://{url.netloc}" if url.scheme and url.netloc else ""


def commands(slug: str) -> dict:
    """The project's commands in idle-code's walls (projects/<slug>/commands.toml, SPEC.md §11): its deploy steps,
    check, release and feedback_log there replace any in config.toml. The helper's lists there are read by walls.commands()."""
    f = REPO / "projects" / slug / "commands.toml"
    if not f.exists():
        return {}
    raw = tomllib.loads(f.read_text())
    out = {k: raw[k] for k in ("deploy", "check", "release", "feedback_log") if k in raw}
    if "container" in raw:
        out["step_container"] = raw["container"]
    return out


def load(path: Path | None = None) -> Config:
    path = path or HOME_DIR / "config.toml"
    if not path.exists():
        path = REPO / "config.example.toml"
    raw = tomllib.loads(path.read_text())
    projects = {}
    for p in raw.get("projects", []):
        p = dict(p)
        p["path"] = Path(p["path"]).expanduser()
        p |= commands(p["slug"])
        projects[p["slug"]] = Project(**p)
    s, b = raw["schedule"], raw["budget"]
    return Config(
        port=raw["server"]["port"], hosts=raw["server"]["hosts"],
        night_start=s["night_start"], night_end=s["night_end"],
        daily_share=b["daily_share"], buffer=b["buffer"], five_hour_max=b["five_hour_max"],
        reading_max_age_s=b.get("reading_max_age_s", 300),
        models=raw["models"], effort=raw.get("effort", {}), container=raw["container"], projects=projects,
        reports=raw["server"].get("reports", "idle-code"),
        folders=list(raw["server"].get("folders", FOLDERS)),
    )
