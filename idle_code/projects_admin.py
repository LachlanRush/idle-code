"""Adding a project from the page (＋ next to the tabs, SPEC.md §10, §12): a new one, or an existing GitHub repo.

Runs on this PC, in the service (never in a container). A new project gets a folder in one of the configured folders,
a git repo with main and the branch to work on, a GitHub repo (gh), its own container network, and an entry in
config.toml. An existing one is found on this PC by its link (or cloned), and worked on in place.
Nothing is changed until the form is sent with confirm; checking first returns what would change in git or on GitHub.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .config import Config, Project

SKIP = {"node_modules", "venv", "__pycache__", "target", "build", "dist", "vendor", "site-packages"}
SEARCH_DEPTH = 4                    # folder levels below each root searched for repos
SECRET_FILE = re.compile(r"^\.env(\..+)?$")
NOT_SECRET = re.compile(r"\.(example|sample|template|dist|defaults?)$")


class Refused(ValueError):
    """Something in the form that can't be done, said plainly for the page."""


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        env = {"GIT_SSH_COMMAND": "ssh -o BatchMode=yes", **os.environ, "GIT_TERMINAL_PROMPT": "0"}
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)   # no prompts
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} isn't installed on this PC")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]} took longer than {timeout} s")


def git(cwd: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return run(["git", *args], cwd=cwd, timeout=timeout)


def docker(*args: str) -> subprocess.CompletedProcess:
    return run(["docker", *args], timeout=60)


def gh(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return run(["gh", *args], cwd=cwd, timeout=120)


def must(r: subprocess.CompletedProcess, what: str) -> str:
    if r.returncode != 0:
        raise Refused(f"{what} failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout


# --- names, links, folders -------------------------------------------------------------------------------------------

def is_link(text: str) -> bool:
    t = text.strip()
    return bool(re.match(r"^(https?://|ssh://|git@)", t) or re.match(r"^(www\.)?github\.com/", t, re.I))


def norm_link(url: str) -> str:
    """One form for every way of writing the same repo: host/owner/repo, lower case, no .git or scheme."""
    u = url.strip()
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", u)                    # git@github.com:owner/repo.git
    if m:
        u = f"{m[1]}/{m[2]}"
    u = re.sub(r"^[a-z+]+://", "", u, flags=re.I)                  # https://, ssh://, git+ssh://
    u = re.sub(r"^[^/@]+@", "", u)                                  # user@ (ssh://git@host/…)
    u = re.sub(r"^www\.", "", u, flags=re.I)
    u = re.sub(r"(/tree/.*|/blob/.*|[?#].*)$", "", u)               # a link to a page inside the repo
    u = re.sub(r"(\.git)?/*$", "", u)
    host, _, rest = u.partition("/")
    return f"{host.split(':')[0]}/{rest}".lower()


def repo_name(url: str) -> str:
    return norm_link(url).rstrip("/").rsplit("/", 1)[-1] if norm_link(url).count("/") >= 2 else ""


def clone_url(url: str) -> str:
    """What to clone: the link as given, or https for a bare github.com/owner/repo."""
    u = url.strip()
    return u if re.match(r"^(https?://|ssh://|git@)", u) else "https://" + re.sub(r"^www\.", "", u)


def tidy_name(text: str) -> str:
    """A project name as typed, made into a folder and repo name: lower case, dashes for spaces and odd characters."""
    s = re.sub(r"[^a-z0-9._-]+", "-", text.strip().lower().replace("_", "-"))
    return re.sub(r"-{2,}", "-", s).strip("-.")[:60]


def roots(cfg: Config) -> dict[str, Path]:
    """The folders ＋ offers (by their name, e.g. Projects), those that exist."""
    out = {}
    for f in cfg.folders:
        p = Path(f).expanduser()
        if p.is_dir():
            out[p.name] = p
    return out


def show(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home):] if s == home or s.startswith(home + "/") else s


def is_repo(d: Path) -> bool:
    return (d / ".git").exists()


def in_repo(d: Path, root: Path) -> Path | None:
    """The repo that a folder (existing or not) would sit inside, below root."""
    d = d if d.is_absolute() else root / d
    while True:
        if d.exists() and is_repo(d):
            return d
        if d == root or root not in d.parents:
            return None
        d = d.parent


def resolve(cfg: Config, root: str, path: str) -> tuple[Path, Path]:
    """root name + relative path → (root folder, the folder), refusing anything outside the root."""
    r = roots(cfg).get(root)
    if not r:
        raise Refused(f"No folder {root!r} (it has to be one of {', '.join(roots(cfg)) or 'the configured folders'})")
    rel = path.strip().strip("/")
    parts = [x for x in rel.split("/") if x]
    if any(x in (".", "..") for x in parts) or path.strip().startswith("~"):
        raise Refused("Pick a folder inside " + root)
    return r, r.joinpath(*parts) if parts else r


def split_where(cfg: Config, where: str) -> tuple[str, str]:
    """The path box, e.g. "Projects/COMP3000" → ("Projects", "COMP3000"). It starts at one of the folders (any case;
    a leading ~/ is allowed), and nothing outside them can be picked."""
    w = where.strip()
    w = w[2:] if w.startswith("~/") else w.lstrip("/")
    first, _, rest = w.partition("/")
    names = {n.lower(): n for n in roots(cfg)}
    if first.lower() not in names:
        raise Refused(f"Start with one of {', '.join(f'{n}/' for n in roots(cfg)) or 'the configured folders'}")
    return names[first.lower()], rest


def complete(cfg: Config, where: str) -> dict:
    """The path box, like a terminal: what could follow what's typed (the folders first, then the folders inside
    them, repos included but marked), whether it exists yet, and whether it's inside a repo."""
    typed = where.lstrip()
    typed = typed[2:] if typed.startswith("~/") else typed.lstrip("/")
    if "/" not in typed:                    # still on the folder itself
        options = [{"name": n, "repo": False} for n in roots(cfg) if n.lower().startswith(typed.lower())]
        return {"base": "", "options": options, "exists": False, "in_repo": None, "root": None}
    root, path = split_where(cfg, typed)
    r, _ = resolve(cfg, root, path)
    head, _, prefix = path.rpartition("/")
    _, parent = resolve(cfg, root, head)
    options = []
    if parent.is_dir():
        try:
            for d in sorted(parent.iterdir(), key=lambda x: x.name.lower()):
                if d.is_dir() and not d.name.startswith(".") and d.name.lower().startswith(prefix.lower()):
                    options.append({"name": d.name, "repo": is_repo(d)})
        except OSError:
            pass
    _, full = resolve(cfg, root, path)
    repo = in_repo(full, r)
    return {"base": root + "/" + (head + "/" if head else ""), "options": options[:80], "exists": full.is_dir(),
            "in_repo": show(repo) if repo else None, "root": root}


def find_repo(cfg: Config, url: str) -> Path | None:
    """The copy of a repo on this PC, by its link. git keeps a repo's links in .git/config, and nothing indexes them,
    so each repo below the configured folders is opened and compared (one small file each)."""
    want = norm_link(url)

    def links(d: Path) -> list[str]:
        g = d / ".git"
        if g.is_dir():
            try:
                text = (g / "config").read_text(errors="replace")
            except OSError:
                return []
            return re.findall(r"^\s*url\s*=\s*(\S+)", text, re.M)
        out = git(d, "config", "--get-regexp", r"^remote\..*\.url$", timeout=10).stdout
        return [line.split(None, 1)[1] for line in out.splitlines() if " " in line]

    def walk(d: Path, depth: int) -> Path | None:
        try:
            subs = sorted(x for x in d.iterdir() if x.is_dir() and not x.is_symlink())
        except OSError:
            return None
        for s in subs:
            if s.name.startswith(".") or s.name in SKIP:
                continue
            if is_repo(s):
                if any(norm_link(u) == want for u in links(s)):
                    return s
                continue                                     # no repos inside repos
            if depth > 1:
                hit = walk(s, depth - 1)
                if hit:
                    return hit
        return None

    for r in roots(cfg).values():
        hit = walk(r, SEARCH_DEPTH)
        if hit:
            return hit
    return None


# --- what's on GitHub and in a repo ----------------------------------------------------------------------------------

_gh_cache: tuple[float, bool, str] = (0.0, False, "")


def gh_ready() -> tuple[bool, str]:
    """Whether gh is installed and signed in (cached for a minute)."""
    global _gh_cache
    if time.time() - _gh_cache[0] < 60:
        return _gh_cache[1], _gh_cache[2]
    r = gh("auth", "status")
    ok = r.returncode == 0
    why = "" if ok else ("GitHub's gh isn't installed on this PC" if r.returncode == 127
                         else "GitHub isn't signed in on this PC (run gh auth login)")
    _gh_cache = (time.time(), ok, why)
    return ok, why


def local_branches(d: Path) -> list[str]:
    """Branches of a repo on this PC: its own, and origin's (without the origin/ prefix)."""
    out = git(d, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin").stdout.split()
    names = []
    for ref in out:
        n = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/")
        if n != "HEAD" and n not in names:
            names.append(n)
    return names


def remote_branches(url: str) -> tuple[list[str], str]:
    """A repo that isn't on this PC: its branches and its default branch, without cloning it."""
    r = git(Path.home() if Path.home().is_dir() else Path("/"), "ls-remote", "--symref", clone_url(url), "HEAD",
            "refs/heads/*", timeout=30)
    if r.returncode != 0:
        raise Refused("Can't reach that repo: " + (r.stderr.strip().splitlines() or ["no answer"])[-1])
    default, names = "", []
    for line in r.stdout.splitlines():
        if line.startswith("ref: "):
            default = line.split()[1].removeprefix("refs/heads/")
        elif "\trefs/heads/" in line:
            names.append(line.split("\trefs/heads/", 1)[1])
    return names, default


def pick_main(branches: list[str], default: str = "") -> str:
    for b in ("main", "master", default):
        if b and b in branches:
            return b
    return branches[0] if branches else "main"


def default_branch(d: Path) -> str:
    out = git(d, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD").stdout.strip()
    return out.removeprefix("origin/")


def current_branch(d: Path) -> str:
    return git(d, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def project_at(cfg: Config, path: Path | None = None, link: str = "") -> str | None:
    """The project already using this folder or repo, if any."""
    return using(cfg.projects.values(), path, link)


def using(projects, path: Path | None = None, link: str = "") -> str | None:
    for p in projects:
        if path and p.path.resolve() == path.resolve():
            return p.slug
        if link and p.path.is_dir() and is_repo(p.path):
            urls = git(p.path, "config", "--get-regexp", r"^remote\..*\.url$", timeout=10).stdout.split()[1::2]
            if any(norm_link(u) == norm_link(link) for u in urls):
                return p.slug
    return None


def add_back_offer(cfg: Config, path: Path | None = None, link: str = "", slug: str = "") -> dict | None:
    """What's typed in ＋ is a project removed earlier: the form offers to add it back as it was."""
    gone = removed(cfg)
    hit = next((r for r in gone if r["slug"] == slug), None) if slug else None
    if not hit:
        ps = [Project(slug=r["slug"], short="", path=Path(r["path"]).expanduser(), network="") for r in gone]
        s = using(ps, path, link) if (path or link) else None
        hit = next((r for r in gone if r["slug"] == s), None)
    return {"kind": "removed", "name": hit["slug"], "found": hit["path"]} if hit else None


def lookup(cfg: Config, text: str) -> dict:
    """What the ＋ form shows for what's typed: a new project's name, or an existing repo (found here or not)."""
    text = text.strip()
    if not text:
        return {"kind": None, "removed": removed(cfg)}
    if not is_link(text):
        name = tidy_name(text)
        if not name:
            return {"kind": "new", "name": "", "error": "Use letters or numbers in the name"}
        back = add_back_offer(cfg, slug=name) if name not in cfg.projects else None
        if back:
            return back
        out = {"kind": "new", "name": name, "branches": ["main"], "main": "main"}
        if name in cfg.projects:
            out["error"] = f"There's already a project called {name}"
        ok, why = gh_ready()
        if not ok:
            out["error"] = out.get("error") or why
        return out
    name = repo_name(text)
    if not name:
        return {"kind": "existing", "name": "", "error": "That doesn't look like a link to a repo"}
    out: dict = {"kind": "existing", "name": name, "link": norm_link(text)}
    taken = project_at(cfg, link=text)
    if taken:
        return out | {"error": f"That repo is already the project {taken}"}
    back = add_back_offer(cfg, link=text)
    if back:
        return back
    found = find_repo(cfg, text)
    if found:
        taken = project_at(cfg, path=found)
        if taken:
            return out | {"found": show(found), "error": f"{show(found)} is already the project {taken}"}
        git(found, "fetch", "-q", "origin", timeout=30)                # so origin's branches are up to date
        branches = local_branches(found)
        out |= {"found": show(found), "path": str(found), "branches": branches, "current": current_branch(found),
                "main": pick_main(branches, default_branch(found))}
        if git(found, "status", "--porcelain").stdout.strip():
            out["error"] = (f"{show(found)} has changes that aren't committed. Commit or stash them first, so they "
                            "don't end up in idle-code's first commit.")
        if name in cfg.projects:
            out["error"] = out.get("error") or f"There's already a project called {name}"
        return out
    try:
        branches, default = remote_branches(text)
    except Refused as e:
        return out | {"error": str(e)}
    out |= {"found": None, "branches": branches, "main": pick_main(branches, default)}
    if name in cfg.projects:
        out["error"] = f"There's already a project called {name}"
    return out


# --- the request -----------------------------------------------------------------------------------------------------

@dataclass
class Request:
    text: str                       # a name, or a GitHub link
    root: str = "Projects"          # one of the configured folders, by name
    path: str = ""                  # a folder inside it ("" = the folder itself)
    where: str = ""                 # or both as the path box has them, e.g. "Projects/COMP3000" (used when given)
    branch: str = "dev"             # the branch idle-code works on
    main: str = ""                  # existing repo: its main branch ("" = detected)
    private: bool = True            # new project: its GitHub repo
    push: bool = True               # existing repo: push to GitHub
    hide_secrets: bool = True       # existing repo: .env files and secrets/ folders hidden from Claude
    look_over: bool = True          # existing repo: a first Plan chat looking the project over
    extra: dict = field(default_factory=dict)


@dataclass
class Plan:
    kind: str                       # new | existing
    slug: str
    dest: Path
    clone: bool = False             # existing, not on this PC: cloned to dest
    main: str = "main"
    branch: str = "dev"
    new_branch: bool = False
    switch_from: str = ""           # existing: the branch checked out now, when it isn't the one to work on
    warnings: list[str] = field(default_factory=list)


def where_of(cfg: Config, req: Request) -> tuple[str, str]:
    return split_where(cfg, req.where) if req.where.strip() else (req.root, req.path)


def valid_branch(name: str) -> bool:
    return bool(name) and git(Path("/"), "check-ref-format", "--branch", name, timeout=10).returncode == 0


def plan(cfg: Config, req: Request) -> Plan:
    """Check the form, and list what it would change in git or on GitHub (new folders aren't mentioned)."""
    info = lookup(cfg, req.text)
    if not info.get("kind"):
        raise Refused("Type a name or paste a GitHub link")
    if info.get("error"):
        raise Refused(info["error"])
    if info["kind"] == "removed":
        raise Refused(f"That's {info['name']}, removed earlier: add it back instead")
    name, branch = info["name"], req.branch.strip()
    if not valid_branch(branch):
        raise Refused(f"{branch!r} can't be a branch name")
    if info["kind"] == "new":
        r, folder = resolve(cfg, *where_of(cfg, req))
        dest = folder / name
        if dest.exists():
            raise Refused(f"{show(dest)} already exists")
        inside = in_repo(dest, r)
        if inside:
            raise Refused(f"{show(folder)} is inside the repo {show(inside)}; pick a folder outside it")
        pl = Plan("new", name, dest, main="main", branch=branch, new_branch=branch != "main")
        pushed = "main" + (f" and {branch}" if pl.new_branch else "")
        pl.warnings.append(f"Create a {'private' if req.private else 'public'} GitHub repo {name} on your account, "
                           f"and push {pushed} to it")
        return pl
    branches = info["branches"]
    main = req.main.strip() or info["main"]
    if branches and main not in branches:
        raise Refused(f"{name} has no branch {main}")
    if info["found"]:
        dest, clone = Path(info["path"]), False
    else:
        r, folder = resolve(cfg, *where_of(cfg, req))
        dest, clone = folder / name, True
        if dest.exists():
            raise Refused(f"{show(dest)} already exists")
        inside = in_repo(dest, r)
        if inside:
            raise Refused(f"{show(folder)} is inside the repo {show(inside)}; pick a folder outside it")
    pl = Plan("existing", name, dest, clone=clone, main=main, branch=branch, new_branch=branch not in branches)
    if pl.new_branch:
        pl.warnings.append(f"Create branch {branch} from {main} in {name}"
                           + (" and push it to GitHub" if req.push else ""))
    current = info.get("current") or ""
    if not clone and current and current != branch:
        pl.switch_from = current
        pl.warnings.append(f"Switch {show(dest)} from {current} to {branch} (idle-code keeps it on {branch})")
    if branch == main:
        pl.warnings.append(f"Commit straight to {main}: there's no separate branch, so the review list is only a "
                           "checklist")
    return pl


# --- doing it --------------------------------------------------------------------------------------------------------

def secrets(d: Path) -> tuple[list[str], list[str]]:
    """.env files and secrets/ folders in a repo (paths inside it), to hide from Claude's container."""
    files, dirs = [".env"], ["secrets", ".venv"]

    def walk(x: Path, depth: int) -> None:
        try:
            items = list(x.iterdir())
        except OSError:
            return
        for i in items:
            rel = str(i.relative_to(d))
            if i.is_dir() and not i.is_symlink():
                if i.name in (".git", *SKIP):
                    continue
                if i.name == "secrets" and rel not in dirs:
                    dirs.append(rel)
                elif depth > 1:
                    walk(i, depth - 1)
            elif SECRET_FILE.match(i.name) and not NOT_SECRET.search(i.name) and rel not in files:
                files.append(rel)

    walk(d, 4)
    return files, dirs


def taken_shorts(cfg: Config) -> set[str]:
    """Short names already used: by projects, by bridges on this PC, by containers' volumes (idle-<short>-…)."""
    used = {p.short for p in cfg.projects.values()}
    net = Path("/sys/class/net")
    if net.is_dir():
        used |= {n.name.removeprefix("idl-") for n in net.iterdir() if n.name.startswith("idl-")}
    for v in docker("volume", "ls", "-q").stdout.split():
        m = re.match(r"^idle-(.+)-(claude|cache|venv)$", v)
        if m:
            used.add(m[1])
    return used


def pick_short(cfg: Config, slug: str) -> str:
    """A short name for the bridge (idl-<short>, at most 15 characters) and the volumes: the name's initials."""
    parts = [x for x in re.split(r"[^a-z0-9]+", slug) if x]
    base = "".join(x[0] for x in parts) if len(parts) > 1 else slug[:2]
    base = re.sub(r"[^a-z0-9]", "", base)[:8] or "p"
    used = taken_shorts(cfg)
    candidates = [base, slug.replace("-", "")[:3], *(f"{base}{i}" for i in range(2, 100))]
    return next(c for c in candidates if c and c not in used)


def existing_network(name: str) -> str | None:
    """The bridge of a network that's already there (a project added again), or None."""
    r = docker("network", "inspect", name, "--format", '{{index .Options "com.docker.network.bridge.name"}}')
    return r.stdout.strip() if r.returncode == 0 else None


def free_subnet() -> str:
    ids = docker("network", "ls", "-q").stdout.split()
    used: list[ipaddress.IPv4Network] = []
    if ids:
        out = docker("network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", *ids).stdout
        for s in out.split():
            try:
                used.append(ipaddress.ip_network(s, strict=False))
            except ValueError:
                pass
    for n in range(1, 255):
        net = ipaddress.ip_network(f"10.201.{n}.0/24")
        if not any(net.overlaps(u) for u in used):
            return str(net)
    raise Refused("No free 10.201.x.0/24 network left")


def toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def config_block(p: Project, how: str) -> str:
    lines = ["", f"# Added from the page (＋) on {time.strftime('%Y-%m-%d')}: {how}", "[[projects]]",
             f"slug = {toml_str(p.slug)}", f"short = {toml_str(p.short)}{' ' * max(1, 29 - len(p.short))}# bridge idl-{p.short}",
             f"path = {toml_str(show(p.path))}", f"network = {toml_str(p.network)}",
             f"dev_branch = {toml_str(p.dev_branch)}", f"main_branch = {toml_str(p.main_branch)}"]
    if p.hide_files:
        lines.append("hide_files = [" + ", ".join(map(toml_str, p.hide_files)) + "]")
    if p.hide_dirs:
        lines.append("hide_dirs = [" + ", ".join(map(toml_str, p.hide_dirs)) + "]")
    if not p.push:
        lines.append("push = false")
    return "\n".join(lines) + "\n"


def add_to_config(p: Project, how: str) -> Path:
    """Append the project to config.toml (as text, so the file's comments stay), after checking it still loads."""
    path = config.HOME_DIR / "config.toml"
    if not path.exists():
        raise Refused(f"No settings file at {path}")
    old = path.read_text()
    new = old + ("" if old.endswith("\n") else "\n") + config_block(p, how)
    raw = tomllib.loads(new)
    if [x["slug"] for x in raw.get("projects", [])].count(p.slug) != 1:
        raise Refused(f"config.toml doesn't take {p.slug} cleanly")
    tmp = path.with_suffix(".toml.new")
    tmp.write_text(new)
    tmp.replace(path)
    return path


def removed_dir() -> Path:
    """Projects taken off the page: each one's config.toml table, kept as it was (removed/<slug>.toml), for adding back."""
    return config.HOME_DIR / "removed"


def removed(cfg: Config) -> list[dict]:
    """Projects removed from the page that can be added back: their folder is still on this PC, and nothing has taken
    their name or folder since. Newest first."""
    out = []
    files = sorted(removed_dir().glob("*.toml"), key=lambda f: f.stat().st_mtime, reverse=True) \
        if removed_dir().is_dir() else []
    for f in files:
        try:
            p = load_block(f.read_text())
        except Exception:
            continue
        if p.slug in cfg.projects or not is_repo(p.path) or project_at(cfg, path=p.path):
            continue
        out.append({"slug": p.slug, "path": show(p.path)})
    return out


def load_block(text: str) -> Project:
    raw = tomllib.loads(text)["projects"][0]
    return Project(**{**raw, "path": Path(raw["path"]).expanduser()})


def removed_at(cfg: Config, path: Path) -> str | None:
    """The removed project (that can be added back) whose folder this is."""
    return next((r["slug"] for r in removed(cfg) if Path(r["path"]).expanduser().resolve() == path.resolve()), None)


def add_back(cfg: Config, slug: str) -> Project:
    """A removed project, back in config.toml exactly as it was (its deploy, check and the rest, comments and all)."""
    f = removed_dir() / f"{slug}.toml"
    if slug in cfg.projects:
        raise Refused(f"{slug} is already a project")
    if not f.exists():
        raise Refused(f"{slug} wasn't removed from the page, so there's nothing to add back")
    block = f.read_text()
    p = load_block(block)
    if not is_repo(p.path):
        raise Refused(f"{show(p.path)} isn't on this PC any more")
    taken = project_at(cfg, path=p.path)
    if taken:
        raise Refused(f"{show(p.path)} is already the project {taken}")
    path = config.HOME_DIR / "config.toml"
    if not path.exists():
        raise Refused(f"No settings file at {path}")
    old = path.read_text()
    new = old + ("" if old.endswith("\n") else "\n") + ("" if old.endswith("\n\n") else "\n") + block
    raw = tomllib.loads(new)
    if [x["slug"] for x in raw.get("projects", [])].count(slug) != 1:
        raise Refused(f"config.toml doesn't take {slug} cleanly")
    tmp = path.with_suffix(".toml.new")
    tmp.write_text(new)
    tmp.replace(path)
    f.unlink()
    return p


def remove_from_config(slug: str) -> Path | None:
    """Take the project's [[projects]] table out of config.toml (as text: the rest of the file, comments and all, stays;
    so do the comment lines just above the table, which describe it). The old file is kept beside it, and the table
    (with the comments just above it) in removed/<slug>.toml, for adding it back. None when there's no config.toml or
    the project isn't in it."""
    path = config.HOME_DIR / "config.toml"
    if not path.exists():
        return None
    old = path.read_text()
    raw = tomllib.loads(old)
    if slug not in [x.get("slug") for x in raw.get("projects", [])]:
        return None
    lines = old.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if re.match(r"\s*\[", line)]
    for h in headers:
        if not re.match(r"\s*\[\[\s*projects\s*\]\]", lines[h]):
            continue
        end = next((j for j in headers if j > h), len(lines))
        if end < len(lines):
            while end > h + 1 and lines[end - 1].lstrip().startswith("#"):   # the next table's comments stay
                end -= 1
        start = h
        while start > 0 and lines[start - 1].lstrip().startswith("#"):
            start -= 1
        rest = lines[:start] + lines[end:]
        if 0 < start < len(rest) and not rest[start - 1].strip() and not rest[start].strip():
            del rest[start]                                                   # no double blank line where it was
        new = "".join(rest)
        try:
            got = tomllib.loads(new)
        except tomllib.TOMLDecodeError:
            continue
        want = {**raw, "projects": [x for x in raw["projects"] if x.get("slug") != slug]}
        if got == want:
            path.with_name(f"config.toml.before-removing-{slug}").write_text(old)
            removed_dir().mkdir(exist_ok=True)
            (removed_dir() / f"{slug}.toml").write_text("".join(lines[start:end]).rstrip("\n") + "\n")
            tmp = path.with_suffix(".toml.new")
            tmp.write_text(new)
            tmp.replace(path)
            return path
    raise Refused(f"Couldn't take {slug} out of config.toml cleanly")


def create(cfg: Config, req: Request) -> Project:
    """Do what plan() listed. On a failure, whatever was done on this PC is undone and the reason given."""
    pl = plan(cfg, req)
    undo: list = []
    remote_made = False
    try:
        if pl.kind == "new":
            top = pl.dest                                             # the first folder made: undone with it
            while not top.parent.exists():
                top = top.parent
            pl.dest.mkdir(parents=True)
            undo.append(lambda: shutil.rmtree(top, ignore_errors=True))
            must(git(pl.dest, "init", "-q", "-b", "main"), "git init")
            (pl.dest / "README.md").write_text(f"# {pl.slug}\n")
            must(git(pl.dest, "add", "-A"), "git add")
            must(git(pl.dest, "commit", "-q", "-m", f"Start {pl.slug}"), "The first commit")
            if pl.new_branch:
                must(git(pl.dest, "checkout", "-q", "-b", pl.branch), f"Making branch {pl.branch}")
        else:
            if pl.clone:
                top = pl.dest
                while not top.parent.exists():
                    top = top.parent
                undo.append(lambda: shutil.rmtree(top, ignore_errors=True))
                pl.dest.parent.mkdir(parents=True, exist_ok=True)
                must(git(pl.dest.parent, "clone", "-q", clone_url(req.text), str(pl.dest), timeout=600), "Cloning")
            before = current_branch(pl.dest)
            if pl.new_branch:
                start = pl.main if git(pl.dest, "rev-parse", "-q", "--verify", f"refs/heads/{pl.main}").returncode == 0 \
                    else f"origin/{pl.main}"
                must(git(pl.dest, "checkout", "-q", "-b", pl.branch, "--no-track", start), f"Making branch {pl.branch}")
                if not pl.clone:
                    undo.append(lambda: (git(pl.dest, "checkout", "-q", before),
                                         git(pl.dest, "branch", "-q", "-D", pl.branch)))
            elif before != pl.branch:
                must(git(pl.dest, "checkout", "-q", pl.branch), f"Switching to {pl.branch}")   # makes it from origin's
                if not pl.clone:
                    undo.append(lambda: git(pl.dest, "checkout", "-q", before))

        network = f"idle-{pl.slug}"
        bridge = existing_network(network)
        if bridge and bridge.startswith("idl-"):
            short = bridge.removeprefix("idl-")                       # the same project, added again
        elif bridge is not None:
            raise Refused(f"There's already a Docker network {network} that isn't one of idle-code's")
        else:
            short = pick_short(cfg, pl.slug)
            must(docker("network", "create", network, "--subnet", free_subnet(),
                        "-o", f"com.docker.network.bridge.name=idl-{short}"), "Making its container network")
            undo.append(lambda: docker("network", "rm", network))

        if pl.kind == "new":
            ok, why = gh_ready()
            if not ok:
                raise Refused(why)
            must(gh("repo", "create", pl.slug, "--private" if req.private else "--public", "--source", str(pl.dest),
                    "--remote", "origin", cwd=pl.dest), "Making the GitHub repo")
            remote_made = True
            must(git(pl.dest, "push", "-q", "-u", "origin", "main", timeout=300), "Pushing main")
            if pl.new_branch:
                must(git(pl.dest, "push", "-q", "-u", "origin", pl.branch, timeout=300), f"Pushing {pl.branch}")
        elif pl.new_branch and req.push:
            must(git(pl.dest, "push", "-q", "-u", "origin", pl.branch, timeout=300), f"Pushing {pl.branch}")
            remote_made = True

        hide = secrets(pl.dest) if (pl.kind == "new" or req.hide_secrets) else ([], [".venv"])
        p = Project(slug=pl.slug, short=short, path=pl.dest, network=network, dev_branch=pl.branch,
                    main_branch=pl.main, hide_files=hide[0], hide_dirs=hide[1],
                    push=True if pl.kind == "new" else req.push)
        how = f"new, on GitHub as {'private' if req.private else 'public'}" if pl.kind == "new" else \
            f"{'cloned from' if pl.clone else 'found on this PC, from'} {norm_link(req.text)}"
        add_to_config(p, how)
        return p
    except Exception as e:
        for u in reversed(undo):
            try:
                u()
            except Exception:
                pass
        msg = str(e) if isinstance(e, Refused) else f"{type(e).__name__}: {e}"
        if remote_made:
            msg += (" (what was made on GitHub is still there: the repo " + pl.slug if pl.kind == "new"
                    else f" (branch {pl.branch} was pushed to GitHub") + ")"
        raise Refused(msg) from e
