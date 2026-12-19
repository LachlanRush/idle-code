"""A project's phone app (SPEC.md §10): made from a stand-in for ~/Projects/secure-webapp by scripts/phone-app.sh,
committed without its signing setup, rebuilt with a raised version, and its failures kept for the page."""
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from idle_code import config, db, engine, phone_app, web

SCRIPT = next((f for f in (config.REPO / "scripts" / "phone-app.sh",
                           config.REPO / ".walls-proposed" / "scripts" / "phone-app.sh") if f.is_file()), None)

# Stand-ins for the template's new-app.sh and the build.sh it writes, doing what the real ones are said to.
NEW_APP = r'''#!/usr/bin/env bash
set -euo pipefail
while [ $# -gt 0 ]; do case $1 in --name) name=$2;; --url) url=$2;; --icon) icon=$2;; --out) out=$2;; esac; shift 2; done
[ ! -e "$out" ] || [ -z "$(ls -A "$out")" ] || { echo "not empty: $out" >&2; exit 1; }
pkg=au.lachlan.$(echo "$name" | tr -cd '[:alnum:]' | tr '[:upper:]' '[:lower:]')
keys=$HOME/.config/secure-webapp/keys
mkdir -p "$keys" "$out"
[ -f "$keys/$pkg.jks" ] || { echo "key for $pkg" > "$keys/$pkg.jks"; chmod 600 "$keys/$pkg.jks"; }
printf 'storeFile=%s\nstorePassword=secret\n' "$keys/$pkg.jks" > "$out/keystore.properties"
printf '# The app\nappName=%s\nurl=%s\nversionCode=1\nversionName=1.0\npackage=%s\n' "$name" "$url" "$pkg" > "$out/app.properties"
printf 'keystore.properties\nlocal.properties\ndist/\nbuild/\n.gradle/\n' > "$out/.gitignore"
printf '# Publishing\n\n1. Add %s to Cloudflare.\n' "$url" > "$out/PUBLISHING.md"
[ -z "${icon:-}" ] || cp "$icon" "$out/icon"
cat > "$out/build.sh" <<'EOS'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${FAKE_NO_JDK:-}" ] || { echo "No JDK at ~/Android/jdk/current" >&2; exit 1; }
grep -q storePassword keystore.properties
v=$(grep '^versionName=' app.properties | cut -d= -f2); p=$(grep '^package=' app.properties | cut -d= -f2)
mkdir -p dist build; echo out > build/x; echo "apk $(grep '^versionCode=' app.properties)" > "dist/$p-$v.apk"
EOS
chmod +x "$out/build.sh"
'''


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def repo(tmp_path, name):
    origin = tmp_path / f"{name}.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    r = tmp_path / name
    sh(tmp_path, "git", "clone", "-q", str(origin), str(r))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        sh(r, "git", "config", k, v)
    (r / "static").mkdir()
    (r / "static" / "favicon.svg").write_text("<svg/>")
    (r / "readme.md").write_text("hi\n")
    sh(r, "git", "add", "-A"); sh(r, "git", "commit", "-qm", "init")
    sh(r, "git", "checkout", "-qb", "dev"); sh(r, "git", "push", "-q", "origin", "dev")
    return config.Project(slug=name, short=name[:2], path=r, network="none")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    if not SCRIPT:
        pytest.skip("scripts/phone-app.sh isn't here")
    tpl = tmp_path / "secure-webapp"
    tpl.mkdir()
    (tpl / "new-app.sh").write_text(NEW_APP)
    (tpl / "new-app.sh").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SECURE_WEBAPP", str(tpl))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(phone_app, "SCRIPT", SCRIPT)
    monkeypatch.setattr(phone_app, "DATA_DIR", tmp_path / "data")
    return home / ".config" / "secure-webapp" / "keys"


def tracked(p):
    return sh(p.path, "git", "ls-files").split()


def test_make_rebuild_and_a_second_project(tmp_path, fake):
    p = repo(tmp_path, "scratch-thing")
    s = phone_app.status(p)
    assert (s["state"], s["name"], s["url"], s["icon"]) == ("none", "Scratch Thing", "https://scratch-thing.lachlanrush.com/",
                                                           "static/favicon.svg")
    r = phone_app.go(p, None, None)
    assert r["ok"], r
    files = tracked(p)
    assert {"android/app.properties", "android/build.sh", "android/PUBLISHING.md", "android/icon"} <= set(files)
    assert not [f for f in files if "keystore" in f or "dist/" in f or "build/" in f]
    assert not (p.path / "android" / "keystore.properties").exists()       # not even in the folder a container sees
    assert not (p.path / "android" / "dist").exists()
    assert sh(p.path, "git", "status", "--porcelain") == ""
    assert "Phone app: Scratch Thing (au.lachlan.scratchthing)" in sh(p.path, "git", "log", "-1", "--format=%s")
    assert sh(p.path, "git", "rev-parse", "dev") == sh(p.path, "git", "rev-parse", "origin/dev")   # pushed
    assert (fake / "au.lachlan.scratchthing.jks").is_file()
    s = phone_app.status(p)
    assert (s["state"], s["apk"], s["package"], s["version_code"], s["version_name"]) == (
        "made", "au.lachlan.scratchthing-1.0.apk", "au.lachlan.scratchthing", "1", "1.0")
    assert "Add https://scratch-thing.lachlanrush.com/ to Cloudflare" in s["publishing"]

    r = phone_app.go(p, None, None)
    assert r["ok"], r
    assert r["apk"] == "au.lachlan.scratchthing-1.1.apk"
    assert (phone_app.apk_dir(p.slug) / r["apk"]).read_text().strip() == "apk versionCode=2"
    assert "versionCode=2\nversionName=1.1\n" in (p.path / "android" / "app.properties").read_text()
    assert sh(p.path, "git", "show", "--name-only", "--format=%s", "HEAD").split("\n") == [
        "Phone app: version 1.1 (2), built by idle-code", "", "android/app.properties"]
    assert phone_app.status(p)["apk"] == "au.lachlan.scratchthing-1.1.apk"

    q = repo(tmp_path, "other-one")
    r = phone_app.go(q, "Another App", "https://example.org/x")
    assert r["ok"], r
    assert r["apk"] == "au.lachlan.anotherapp-1.0.apk"
    assert "url=https://example.org/x" in (q.path / "android" / "app.properties").read_text()
    assert sorted(f.name for f in fake.iterdir()) == ["au.lachlan.anotherapp.jks", "au.lachlan.scratchthing.jks"]


def test_failures_are_kept_for_the_page(tmp_path, fake, monkeypatch):
    p = repo(tmp_path, "broken")
    monkeypatch.setenv("FAKE_NO_JDK", "1")
    r = phone_app.go(p, None, None)
    assert not r["ok"] and "No JDK" in r["output"]
    assert phone_app.status(p)["last"]["output"] == r["output"]
    assert not (p.path / "android").exists() and tracked(p) == ["readme.md", "static/favicon.svg"]
    monkeypatch.delenv("FAKE_NO_JDK")
    assert phone_app.go(p, None, None)["ok"]
    monkeypatch.setenv("FAKE_NO_JDK", "1")
    r = phone_app.go(p, None, None)                                          # a rebuild that fails changes nothing
    assert not r["ok"] and r["action"] == "rebuild"
    assert "versionCode=1\n" in (p.path / "android" / "app.properties").read_text()
    assert sh(p.path, "git", "status", "--porcelain") == ""


def test_not_without_the_script_nor_over_another_android_app(tmp_path, fake, monkeypatch):
    p = repo(tmp_path, "music")
    (p.path / "android").mkdir()
    (p.path / "android" / "build.gradle.kts").write_text("")
    assert phone_app.status(p)["state"] == "other"
    q = repo(tmp_path, "later")
    monkeypatch.setattr(phone_app, "SCRIPT", tmp_path / "missing.sh")
    assert not phone_app.status(q)["ready"]
    assert "aren't applied" in phone_app.go(q, None, None)["error"]


def test_versions_and_properties():
    assert phone_app.bump("1", "1.0") == ("2", "1.1")
    assert phone_app.bump("9", "1.9") == ("10", "1.10")
    assert phone_app.bump("3", "2") == ("4", "2.1")
    with pytest.raises(phone_app.Refused):
        phone_app.bump("", "1.0")
    text = "# x\napp.name = Thing\nstart_url: https://t.lachlanrush.com/\nversion_code = 7\r\nVERSIONNAME=1.6\n"
    assert phone_app.app_info(text) == {"name": "Thing", "url": "https://t.lachlanrush.com/", "version_code": "7",
                                        "version_name": "1.6"}
    assert phone_app.set_version(text, "8", "1.7") == text.replace("= 7", "= 8").replace("=1.6", "=1.7")
    assert phone_app.pretty("student-assist") == "Student Assist"
    for bad in ("http://x.com", "https://x.com/a b", "https://x.com/\"", "javascript:x"):
        with pytest.raises(phone_app.Refused):
            phone_app.check_url(bad)
    with pytest.raises(phone_app.Refused):
        phone_app.check_name("x; rm -rf ~")


def test_from_the_page(tmp_path, fake):
    p = repo(tmp_path, "paged")
    cfg = config.load(config.REPO / "config.example.toml")
    cfg.reports = "paged"
    cfg.projects = {"paged": p}
    db.path().unlink(missing_ok=True)
    db.init(list(cfg.projects))
    e = engine.Engine(cfg)
    c = TestClient(web.create_app(e))
    assert c.get("/api/projects/paged/phone-app").json()["state"] == "none"
    assert c.post("/api/projects/paged/phone-app", json={"url": "http://no"}).status_code == 400
    r = c.post("/api/projects/paged/phone-app", json={"name": "Paged Up"})
    assert r.status_code == 200 and r.json()["job"]
    for _ in range(100):
        if not e.phone_jobs:
            break
        time.sleep(0.1)
    s = c.get("/api/projects/paged/phone-app").json()
    assert s["state"] == "made" and s["last"]["ok"] and s["apk"] == "au.lachlan.pagedup-1.0.apk"
    apk = c.get(f"/phone-app/paged/{s['apk']}")
    assert apk.status_code == 200 and apk.headers["content-type"] == "application/vnd.android.package-archive"
    assert c.get("/phone-app/paged/..%2Fapk%2Fx.apk").status_code == 404
    assert c.get("/phone-app/paged/last.json").status_code == 404
