"""A project's phone app ("Phone app" in its settings, SPEC.md §10): a standalone Android app, a full-screen window
onto https://<slug>.lachlanrush.com/, made with ~/Projects/secure-webapp and signed on this PC.

The commands are a wall (scripts/phone-app.sh): it makes the app afresh from the template in a scratch folder each
time, builds and signs it there, and never runs the project's own code. idle-code puts the app's source in the project
as android/ the first time (without keystore.properties or anything else its .gitignore keeps out) and commits it; a
rebuild raises the version in android/app.properties and commits that. The signed APKs stay in idle-code's data
(phone-apps/<slug>/), served by the page."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import gitops
from .config import DATA_DIR, REPO, Project

SCRIPT = REPO / "scripts" / "phone-app.sh"
DOMAIN = "lachlanrush.com"            # every project's site: https://<slug>.lachlanrush.com/ (set up in Cloudflare)
KEYS = "~/.config/secure-webapp/keys/"
KEEP_APKS = 3
# Never committed, whatever the template's .gitignore says: signing setup and build output.
FORBIDDEN = re.compile(r"(^|/)(keystore\.properties|local\.properties|[^/]*\.(jks|keystore|p12|apk|aab))$"
                       r"|(^|/)(dist|build|\.gradle)/")


class Refused(Exception):
    """Something the page says instead of doing it."""


def folder(slug: str) -> Path:
    return DATA_DIR / "phone-apps" / slug


def apk_dir(slug: str) -> Path:
    return folder(slug) / "apk"


def pretty(slug: str) -> str:
    """The app's name from the project's: "student-assist" → "Student Assist"."""
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[-_\s]+", slug) if w) or slug


def default_url(slug: str) -> str:
    return f"https://{slug}.{DOMAIN}/"


def favicon(p: Project) -> str | None:
    """The project's favicon (svg before png, the shallowest), among its committed files; None: the script uses the
    name's first letter."""
    r = gitops.git(p, "ls-files", "-z", check=False)
    if r.returncode != 0:
        return None
    found = []
    for f in r.stdout.split("\0"):
        name = f.rsplit("/", 1)[-1].lower()
        if name in ("favicon.svg", "favicon.png") and not f.startswith(("android/", "node_modules/")):
            path = p.path / f
            if path.is_file() and not path.is_symlink() and path.stat().st_size < 2_000_000:
                found.append((name.endswith(".png"), f.count("/"), f))
    return min(found)[2] if found else None


def norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def read_props(text: str) -> dict[str, str]:
    """A .properties file's simple key=value (or key: value) lines, by normalised key (versionCode → versioncode)."""
    out = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#!":
            continue
        m = re.match(r"([^=:\s]+)\s*[=:]\s*(.*)$", s)
        if m:
            out.setdefault(norm(m.group(1)), m.group(2).strip())
    return out


def app_info(text: str) -> dict:
    """The name, address and version in android/app.properties."""
    props = read_props(text)
    name = next((props[k] for k in ("name", "appname", "applabel", "label", "title") if props.get(k)), "")
    if not name:
        name = next((v for k, v in props.items() if "name" in k and "version" not in k and "package" not in k and v), "")
    url = next((props[k] for k in ("url", "address", "starturl", "appurl", "homeurl", "site") if props.get(k)), "")
    if not url:
        url = next((v for v in props.values() if v.startswith("https://")), "")
    return {"name": name, "url": url, "version_code": props.get("versioncode", ""),
            "version_name": props.get("versionname", "")}


def bump(code: str, name: str) -> tuple[str, str]:
    """versionCode + 1, and versionName's last number + 1 (1.0 → 1.1, 1.9 → 1.10, 2 → 2.1)."""
    if not re.fullmatch(r"\d+", code or "") or not re.fullmatch(r"\d+(\.\d+)*", name or ""):
        raise Refused(f"android/app.properties has no versionCode and versionName to raise ({code!r}, {name!r})")
    parts = name.split(".")
    parts = parts + ["1"] if len(parts) == 1 else parts[:-1] + [str(int(parts[-1]) + 1)]
    return str(int(code) + 1), ".".join(parts)


def set_version(text: str, code: str, name: str) -> str:
    """app.properties with its versionCode and versionName replaced, everything else as it was."""
    out = []
    for line in text.splitlines(True):
        m = re.match(r"(\s*)([^=:\s#!]+)(\s*[=:]\s*)(.*?)(\r?\n?)$", line)
        if m and norm(m.group(2)) in ("versioncode", "versionname"):
            line = m.group(1) + m.group(2) + m.group(3) + (code if norm(m.group(2)) == "versioncode" else name) + m.group(5)
        out.append(line)
    return "".join(out)


def apks(slug: str) -> list[Path]:
    d = apk_dir(slug)
    return sorted(d.glob("*.apk"), key=lambda f: f.stat().st_mtime, reverse=True) if d.is_dir() else []


def package_of(apk: str) -> str:
    """<package id>-<version>.apk → the package id."""
    return apk.rsplit("-", 1)[0] if "-" in apk else ""


def last(slug: str) -> dict:
    f = folder(slug) / "last.json"
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return {}


def save_last(slug: str, d: dict) -> None:
    folder(slug).mkdir(parents=True, exist_ok=True)
    (folder(slug) / "last.json").write_text(json.dumps(d))


def status(p: Project, job: dict | None = None) -> dict:
    """For the settings sheet: what the button does, what was made, the newest APK and PUBLISHING.md."""
    android = p.path / "android"
    props = android / "app.properties"
    if props.is_file():
        state = "made"
    elif android.exists():
        state = "other"                 # another Android app (music-hunter's): not one of these
    else:
        state = "none"
    newest = apks(p.slug)
    out = {"state": state, "ready": SCRIPT.is_file(), "job": job, "last": last(p.slug), "keys": KEYS,
           "name": pretty(p.slug), "url": default_url(p.slug), "icon": favicon(p) if state == "none" else None,
           "apk": newest[0].name if newest else None, "publishing": None, "version_code": "", "version_name": ""}
    if state == "made":
        out |= app_info(props.read_text(errors="replace"))
        pub = android / "PUBLISHING.md"
        if pub.is_file() and not pub.is_symlink():
            out["publishing"] = pub.read_text(errors="replace")[:20000]
    out["package"] = package_of(out["apk"]) if out["apk"] else None
    return out


def run_script(p: Project, name: str, url: str, icon: str | None, version: tuple[str, str] | None,
               source: Path | None, timeout: int = 1800) -> tuple[bool, str]:
    args = ["bash", str(SCRIPT), "--name", name, "--url", url, "--apk-dir", str(apk_dir(p.slug))]
    if icon:
        args += ["--icon", str(p.path / icon)]
    if version:
        args += ["--version", *version]
    if source:
        args += ["--source-dir", str(source)]
    try:
        r = subprocess.run(args, cwd=folder(p.slug), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout // 60} minutes"
    return r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def check_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name or len(name) > 50 or not re.fullmatch(r"[\w .'&+-]+", name):
        raise Refused("The name can have letters, numbers, spaces and . ' & + - (up to 50)")
    return name


def check_url(url: str) -> str:
    url = (url or "").strip()
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[^\s\"'`<>\\]*)?", url):
        raise Refused("The address must be https://… with no spaces")
    return url


def commit(p: Project, message: str, paths: list[str]) -> str:
    """Commits these paths (only), after checking nothing that must stay out is in them. Returns the short sha."""
    gitops.ensure_dev(p)
    gitops.git(p, "add", "--", *paths)
    staged = gitops.git(p, "diff", "--cached", "--name-only", "--", *paths).stdout.split()
    bad = [f for f in staged if FORBIDDEN.search(f)]
    if bad:
        gitops.git(p, "reset", "-q", "--", *paths, check=False)
        raise Refused("Not committed: these must stay out of the repo: " + ", ".join(bad))
    if not staged:
        return ""
    gitops.git(p, "commit", "-q", "-m", message, "--", *paths)
    sha = gitops.git(p, "rev-parse", "--short", "HEAD").stdout.strip()
    gitops.push(p, p.dev_branch)
    return sha


def remove_ignored(p: Project, rel: str) -> None:
    """Files under rel that git ignores (the template's .gitignore: keystore.properties and the like): gone from the
    project, where its containers would see them."""
    r = gitops.git(p, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", "--", rel,
                   check=False)
    for f in r.stdout.split("\0"):
        if f:
            t = p.path / f
            shutil.rmtree(t, ignore_errors=True) if t.is_dir() and not t.is_symlink() else t.unlink(missing_ok=True)


def prune(slug: str) -> None:
    for f in apks(slug)[KEEP_APKS:]:
        f.unlink(missing_ok=True)


def make(p: Project, name: str, url: str, step=lambda s: None) -> dict:
    """The first time: made from the template, built, and its source committed as android/."""
    name, url = check_name(name), check_url(url)
    android = p.path / "android"
    if android.exists():
        raise Refused("android/ is already there")
    icon = favicon(p)
    folder(p.slug).mkdir(parents=True, exist_ok=True)
    source = folder(p.slug) / "source"
    shutil.rmtree(source, ignore_errors=True)
    step("Making and building it (a few minutes)")
    ok, out = run_script(p, name, url, icon, None, source)
    if not ok:
        shutil.rmtree(source, ignore_errors=True)
        raise Failed(out)
    if not (source / "app.properties").is_file():
        raise Failed(out + "\nThe script left no app source.")
    if android.exists():
        raise Refused("android/ appeared while it was building: nothing committed")
    step("Committing android/")
    shutil.copytree(source, android, symlinks=True)
    shutil.rmtree(source, ignore_errors=True)
    remove_ignored(p, "android")
    for f in ("keystore.properties", "local.properties"):
        (android / f).unlink(missing_ok=True)
    apk = apks(p.slug)[0].name if apks(p.slug) else ""
    try:
        sha = commit(p, f"Phone app: {name} ({package_of(apk) or url}), made by idle-code", ["android"])
    except Refused:
        shutil.rmtree(android, ignore_errors=True)
        raise
    prune(p.slug)
    return {"apk": apk, "sha": sha, "output": out}


def rebuild(p: Project, step=lambda s: None) -> dict:
    """android/ is there: version raised in android/app.properties, built again, the version change committed."""
    props = p.path / "android" / "app.properties"
    if not props.is_file() or props.is_symlink():
        raise Refused("android/app.properties isn't there")
    text = props.read_text()
    info = app_info(text)
    if not info["name"] or not info["url"]:
        raise Refused("Couldn't find the app's name and address in android/app.properties")
    name, url = check_name(info["name"]), check_url(info["url"])
    code, vname = bump(info["version_code"], info["version_name"])
    before = apks(p.slug)
    step(f"Building version {vname} (a few minutes)")
    ok, out = run_script(p, name, url, favicon(p), (code, vname), None)
    if not ok:
        raise Failed(out)
    now = apks(p.slug)
    apk = now[0].name if now else ""
    if before and apk and package_of(apk) != package_of(before[0].name):
        (apk_dir(p.slug) / apk).unlink(missing_ok=True)
        raise Refused(f"That would be another app ({package_of(apk)}, not {package_of(before[0].name)}): "
                      "the name in android/app.properties changed. Nothing committed.")
    step("Committing the new version")
    props.write_text(set_version(text, code, vname))
    sha = commit(p, f"Phone app: version {vname} ({code}), built by idle-code", ["android/app.properties"])
    prune(p.slug)
    return {"apk": apk, "sha": sha, "output": out}


class Failed(Exception):
    """new-app.sh or build.sh failed: its output."""


def go(p: Project, name: str | None, url: str | None, step=lambda s: None) -> dict:
    """Make or rebuild, whichever the folder calls for. Saves and returns the outcome for the page."""
    action = "rebuild" if (p.path / "android" / "app.properties").is_file() else "make"
    at = time.time()
    try:
        if not SCRIPT.is_file():
            raise Refused("Its commands (scripts/phone-app.sh) aren't applied yet")
        gitops.ensure_dev(p)                    # android/ goes on the branch idle-code works on
        if action == "make":
            r = make(p, name or pretty(p.slug), url or default_url(p.slug), step)
        else:
            r = rebuild(p, step)
        res = {"ok": True, "action": action, "at": at, "apk": r["apk"], "sha": r["sha"]}
    except Failed as e:
        res = {"ok": False, "action": action, "at": at, "error": "", "output": str(e)}
    except (Refused, subprocess.CalledProcessError, OSError) as e:
        msg = e.stderr.strip()[-1500:] if isinstance(e, subprocess.CalledProcessError) else str(e)
        res = {"ok": False, "action": action, "at": at, "error": msg}
    save_last(p.slug, res)
    return res
