#!/usr/bin/env python3
"""idle-code's commands for music-hunter's app on the Pi (projects/music-hunter/commands.toml runs them).

A wall, like everything under projects/: read-only in every container, changed only with Apply on idle-code's page.
It's deliberately not music-hunter's own `music-hunter pi …` CLI: that's music-hunter's code, which its builds change,
and it would run on this PC as me. This file only reads the project's files (the code it sends, the built app) and
its .env (WORKER_TOKEN, HA_TOKEN); the addresses are here, not in the project's config.toml.

  pi.py push | revert | restart | code | log [--lines N] | log --around "<UTC time>" [--minutes N] | app | update
        | snapshot [DIR]

Run in the project's folder (or with IDLE_PROJECT_PATH set). Standard library only.
"""
from __future__ import annotations

import io
import json
import os
import py_compile
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PI = "http://100.90.89.29:8765"              # the app on the Pi (Home Assistant's Tailscale address)
HOME_ASSISTANT = "http://100.90.89.29:8123"
PROJECT = Path(os.environ.get("IDLE_PROJECT_PATH") or os.getcwd()).resolve()


def env(key: str) -> str:
    f = PROJECT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip()
    return ""


def call(method: str, path: str, *, base: str = PI, token_key: str = "WORKER_TOKEN", params: dict | None = None,
         data: bytes | None = None, timeout: float = 60, stream_to: Path | None = None) -> tuple[int, bytes]:
    token = env(token_key)
    if not token:
        sys.exit(f"{token_key} isn't set in {PROJECT / '.env'}")
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if stream_to:
                with stream_to.open("wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                return r.status, b""
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ok(status: int, body: bytes, what: str) -> bytes:
    if status != 200:
        sys.exit(f"{what}: the Pi said {status} {body.decode(errors='replace')[:2000]}")
    return body


def code_status() -> dict:
    return json.loads(ok(*call("GET", "/api/admin/code"), "code status"))


def describe(s: dict) -> str:
    if s.get("failed") and not s.get("pushed"):
        return (f"Pushed code {s['failed']['git']} failed to start, so the Pi runs release {s['release']};"
                " see its log")
    if s.get("pushed"):
        return f"Pi runs pushed code {s['pushed']['git']} ({s['pushed']['at']}) on release {s['release']}"
    return f"Pi runs release {s['release']}"


def wait_for(want, timeout: float = 120) -> dict:
    """After a restart: the Pi's code status once want(status) holds."""
    t0 = time.monotonic()
    time.sleep(2)
    while time.monotonic() - t0 < timeout:
        try:
            status, body = call("GET", "/api/admin/code", timeout=5)
            if status == 200 and want(s := json.loads(body)):
                return s
        except (OSError, ValueError):
            pass
        time.sleep(1)
    sys.exit("The Pi didn't come back as expected; see its log (pi-log)")


def bundle() -> tuple[bytes, dict]:
    """The working tree's app code and config.toml as a tar.gz, with a label saying what it is (as music-hunter's
    own `pi push` makes it: the Pi unpacks it the same way)."""
    src = PROJECT / "src" / "music_hunter"
    files = sorted(p for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    with tempfile.TemporaryDirectory() as tmp:
        for p in files:
            if p.suffix == ".py":      # compiles only: nothing of the project runs here
                py_compile.compile(str(p), doraise=True, cfile=str(Path(tmp) / "check.pyc"))
    git = subprocess.run(["git", "describe", "--always", "--dirty", "--tags"], cwd=PROJECT,
                         capture_output=True, text=True).stdout.strip()
    label = {"git": git or "?", "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in files:
            tar.add(p, arcname=str(p.relative_to(PROJECT)))
        tar.add(PROJECT / "config.toml", arcname="config.toml")
        data = json.dumps(label).encode()
        info = tarfile.TarInfo("PUSHED.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue(), label


def push() -> None:
    data, label = bundle()
    ok(*call("POST", "/api/admin/code", data=data, timeout=120), "push")
    print(f"Sent {label['git']}; the app on the Pi is restarting…", flush=True)
    print(describe(wait_for(lambda s: s.get("pushed") == label or s.get("failed") == label)))


def revert() -> None:
    ok(*call("DELETE", "/api/admin/code"), "revert")
    print("Restarting on the release…", flush=True)
    print(describe(wait_for(lambda s: not s.get("pushed"))))


def app() -> None:
    """The latest signed build of the Android app, to the Pi, where the phone finds it."""
    out = PROJECT / "android" / "app" / "build" / "outputs" / "apk" / "release"
    meta = json.loads((out / "output-metadata.json").read_text())["elements"][0]
    apk = (out / meta["outputFile"]).read_bytes()
    ok(*call("POST", "/api/admin/app", params={"version_code": meta["versionCode"], "version_name": meta["versionName"]},
             data=apk, timeout=300), "app")
    print(f"Version {meta['versionName']} ({meta['versionCode']}) is on the Pi; the app offers it at its next launch.")


def update() -> None:
    """Install the add-on's pending update through Home Assistant."""
    states = json.loads(ok(*call("GET", "/api/states", base=HOME_ASSISTANT, token_key="HA_TOKEN", timeout=30), "HA"))
    hits = [s for s in states if s["entity_id"].startswith("update.") and "music_hunter" in s["entity_id"]]
    if not hits:
        print("No Music Hunter update entity found in Home Assistant")
        return
    u, a = hits[0], hits[0].get("attributes", {})
    if u["state"] != "on":
        print(f"Up to date ({a.get('installed_version')})")
        return
    ok(*call("POST", "/api/services/update/install", base=HOME_ASSISTANT, token_key="HA_TOKEN", timeout=900,
             data=json.dumps({"entity_id": u["entity_id"]}).encode()), "HA install")
    print(f"Updated {a.get('installed_version')} → {a.get('latest_version')}")


def snapshot(out: Path | None) -> None:
    """The Pi's databases and log into runs/pi/<time>/."""
    out = out or PROJECT / "runs" / "pi" / time.strftime("%Y-%m-%d_%H%M")
    out.mkdir(parents=True, exist_ok=True)
    tar_file = out / "snapshot.tar"
    ok(*call("GET", "/api/admin/snapshot", timeout=600, stream_to=tar_file), "snapshot")
    with tarfile.open(tar_file) as tar:
        tar.extractall(out, filter="data")
    tar_file.unlink()
    print(out)


def log_around(at: str, minutes: int) -> str:
    """The Pi log's lines from `minutes` before a UTC time (a feedback note's `at`) to 2 minutes after. The log's
    times are the Pi's local time, which is this PC's."""
    from datetime import datetime, timedelta, timezone

    t = datetime.strptime(at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    lo, hi = t - timedelta(minutes=minutes), t + timedelta(minutes=2)
    text = ok(*call("GET", "/api/admin/log", params={"lines": 50000}), "log").decode(errors="replace")
    out, keep = [], False
    for line in text.splitlines():
        try:
            when = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
            keep = lo <= when <= hi
        except ValueError:
            pass                                   # a continuation line (a traceback): goes with the line before
        if keep:
            out.append(line)
    return "\n".join(out)


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit(__doc__)
    action, rest = argv[0], argv[1:]
    if action == "push":
        push()
    elif action == "revert":
        revert()
    elif action == "restart":
        ok(*call("POST", "/api/admin/restart"), "restart")
        print("Restarting.")
    elif action == "code":
        print(describe(code_status()))
    elif action == "log":
        opts = dict(zip(rest[::2], rest[1::2]))
        if "--around" in opts:
            print(log_around(opts["--around"], int(opts.get("--minutes", 20))))
        else:
            lines = int(opts.get("--lines", 200))
            print(ok(*call("GET", "/api/admin/log", params={"lines": lines}), "log").decode(errors="replace"))
    elif action == "app":
        app()
    elif action == "update":
        update()
    elif action == "snapshot":
        snapshot(Path(rest[0]) if rest else None)
    else:
        sys.exit(f"No such command: {action}\n\n{__doc__}")


if __name__ == "__main__":
    main(sys.argv[1:])
