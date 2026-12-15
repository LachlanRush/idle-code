"""Running Claude Code inside a project's container (SPEC.md §7, §11) and reading what comes back."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import config as cfgmod
from . import db
from .config import Config, Project


@dataclass
class Result:
    ok: bool = False
    text: str = ""                      # Claude's final message
    data: dict | None = None            # the JSON block at the end of it
    session_id: str | None = None
    cost: float | None = None
    turns: int | None = None
    reading: dict | None = None         # the account's usage, from the run's rate_limit_event
    limit_hit: bool = False             # stopped by the 5-hour or weekly limit
    timed_out: bool = False
    night_cut: bool = False             # a night build stopped because the night ended (not a failure)
    stopped: bool = False               # I stopped it (the page's Stop button)
    auth_failed: bool = False           # idle-code's Claude login was refused (revoked or expired): renew it
    used_token: str = ""                # which login it ran with (token_id), so a refusal of an old one is ignored
    started_work: bool = True           # a build got going (not refused at its first request)
    error: str = ""
    log: str = ""


def reading_from_event(ev: dict) -> dict:
    info = ev.get("rate_limit_info", {})
    w = info.get("unifiedWindows", {})
    return {"at": time.time(),
            "five_hour": w.get("five_hour", {}).get("utilization"),
            "seven_day": w.get("seven_day", {}).get("utilization"),
            "five_resets": w.get("five_hour", {}).get("resetsAt"),
            "seven_resets": w.get("seven_day", {}).get("resetsAt"),
            "status": info.get("status")}


LIMIT_TEXT = re.compile(r"(hit your (\w+ )?limit|usage limit reached|rate limit)", re.I)
AUTH_TEXT = re.compile(r"(failed to authenticate|oauth token (has )?(been )?(revoked|expired)|invalid api key|"
                       r"please run /login|not logged in)", re.I)


def parse_stream(lines) -> Result:
    r = Result()
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = ev.get("type")
        if ev.get("session_id"):
            r.session_id = ev["session_id"]
        if ev.get("error") == "authentication_failed" or ev.get("api_error_status") == 401 \
                or ev.get("api_error_type") == "authentication_error":
            r.auth_failed = True
        if t == "rate_limit_event":
            r.reading = reading_from_event(ev)
            if r.reading.get("status") == "rejected":
                r.limit_hit = True
        elif t == "result":
            r.text = ev.get("result") or ""
            r.cost = ev.get("total_cost_usd")
            r.turns = ev.get("num_turns")
            r.ok = not ev.get("is_error") and ev.get("subtype") == "success"
            if not r.ok:
                r.error = r.text or ev.get("subtype", "error")
                if LIMIT_TEXT.search(r.error):
                    r.limit_hit = True
                if AUTH_TEXT.search(r.error):
                    r.auth_failed = True
    if r.ok:                                  # a refusal it got past (retried): it ran
        r.auth_failed = False
    r.data = final_json(r.text)
    return r


def final_json(text: str) -> dict | None:
    """The JSON object at the end of Claude's final message (in a ```json block, or bare)."""
    for block in reversed(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)):
        try:
            d = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict):
            return d
    end = text.rfind("}")
    i = text.rfind("{", 0, end) if end != -1 else -1
    while i != -1:
        try:
            d = json.loads(text[i:end + 1])
            return d if isinstance(d, dict) else None
        except json.JSONDecodeError:
            i = text.rfind("{", 0, i)
    return None


def without_json(text: str) -> str:
    """Claude's message with the JSON block at its end taken off."""
    t = re.sub(r"\s*```(?:json)?\s*\{.*?\}\s*```\s*$", "", text, flags=re.S)
    return t.strip()


def token(cfg: Config) -> str:
    try:
        return cfg.token_file.read_text().strip()
    except FileNotFoundError:
        return ""


def token_id(tok: str) -> str:
    """A short fingerprint of a login token: tells two apart without keeping or showing either."""
    return hashlib.sha256(tok.encode()).hexdigest()[:12] if tok else ""


def login_network(cfg: Config) -> str:
    """A network with the open internet, for runs that belong to no project (the login and its test)."""
    p = cfg.projects.get(cfg.reports) or next(iter(cfg.projects.values()), None)
    return p.network if p else "bridge"


def project_image(cfg: Config, p: Project) -> tuple[str, str]:
    """The project's image (its .idle/Dockerfile on the base image), and a note if that failed to build."""
    dockerfile = p.path / ".idle" / "Dockerfile"
    if not dockerfile.exists():
        return cfg.container["base_image"], ""
    tag = f"idle-code/{p.short}:latest"
    b = subprocess.run(["docker", "build", "-q", "-t", tag, "-f", str(dockerfile), str(dockerfile.parent)],
                       capture_output=True, text=True)
    if b.returncode == 0:
        return tag, ""
    return cfg.container["base_image"], ("The project's .idle/Dockerfile failed to build, so this run uses the base "
                                         "image. Fix the Dockerfile. Its error:\n" + b.stderr[-2000:])


def docker_args(cfg: Config, p: Project, name: str, image: str, run_dir: Path, *, readonly: bool, hardware: bool,
                attachments: Path | None) -> list[str]:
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
    for f in p.hide_files:
        if (p.path / f).exists():
            args += ["-v", f"/dev/null:/work/{f}:ro"]
    for d in p.hide_dirs:
        if (p.path / d).is_dir():
            args += ["--mount", f"type=tmpfs,destination=/work/{d}"]
    if not readonly and (p.path / ".git").is_dir():
        # git is read-only in a build: Claude can't commit, check out or reset; idle-code commits and deploys (§7)
        args += ["-v", f"{p.path}/.git:/work/.git:ro"]
    for vol, dest in (("claude", "/home/claude/.claude"), ("cache", "/home/claude/.cache"), ("venv", "/home/claude/venv")):
        args += ["-v", f"idle-{p.short}-{vol}:{dest}"]
    args += ["-v", f"{run_dir}:/idle:ro"]
    if attachments and attachments.is_dir():
        args += ["-v", f"{attachments}:/idle-attachments:ro"]
    return args + [image]


CHATS_NOTE = """

## idle-code's chats
You're working on idle-code itself, so you can look up any of its chats, in every project: /idle/chats.db is a
read-only SQLite copy of its threads, messages, commits and runs, taken as this run started (query it with python3's
sqlite3). Look only when you need to: a chat or report I mention, an earlier conversation, what a run was told. A
thread's related column lists the earlier threads sorting linked it to; an old merged thread's messages are in the
thread its merged_into points at; a report's message has report_of in its context.
"""


def run(cfg: Config, p: Project, *, kind: str, prompt: str, system: str, model: str, session_id: str | None = None,
        readonly: bool = False, attachments: Path | None = None, timeout_s: int | None = None,
        log_path: Path | None = None, persist: bool = True, fork: bool = False, on_start=None) -> Result:
    """fork: carry on the session in a copy of it, with a new id, leaving the session itself as it was (Plan runs:
    a stopped answer leaves no trace, and editing a message goes back to the copy from before it).
    on_start(container name): called once the run has started, so it can be stopped."""
    run_dir = cfgmod.DATA_DIR / "run-inputs" / uuid.uuid4().hex[:12]
    run_dir.mkdir(parents=True)
    image, note = project_image(cfg, p) if kind == "build" else (cfg.container["base_image"], "")
    if note:
        prompt = note + "\n\n" + prompt
    if p.slug == cfg.reports:                 # idle-code itself: its runs can look up any chat, when they need to
        try:
            db.copy_chats(run_dir / "chats.db")
            system += CHATS_NOTE
        except sqlite3.Error:
            pass
    (run_dir / "prompt.md").write_text(prompt)
    (run_dir / "system.md").write_text(system)
    name = f"idle-{p.short}-{kind}-{uuid.uuid4().hex[:6]}"
    # Ask runs use Claude's own plan mode, so it knows from the start it's there to answer and plan, not change
    # anything; the read-only mount keeps changes impossible either way.
    perms = "--permission-mode plan" if kind == "ask" else "--dangerously-skip-permissions"
    claude = ("claude -p \"$(cat /idle/prompt.md)\" --append-system-prompt \"$(cat /idle/system.md)\""
              f" --model {shlex.quote(model)} {perms} --strict-mcp-config"
              + (f" --effort {shlex.quote(cfg.effort[kind])}" if cfg.effort.get(kind) else "") +
              " --output-format stream-json --verbose")
    if session_id:
        claude += f" --resume {shlex.quote(session_id)}"
        if fork:
            claude += " --fork-session"
    if not persist:
        claude += " --no-session-persistence"
    inner = ("sudo chown claude: /home/claude/.claude /home/claude/.cache /home/claude/venv 2>/dev/null; "
             "cd /work && " + claude + " </dev/null")
    cmd = docker_args(cfg, p, name, image, run_dir, readonly=readonly, hardware=(kind == "build"),
                      attachments=attachments) + ["bash", "-c", inner]
    tok = token(cfg)
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": tok}
    log_path = log_path or (cfgmod.DATA_DIR / "logs" / f"{name}.jsonl")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timed_out = False
    with log_path.open("w") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
        if on_start:
            on_start(name)
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            subprocess.run(["docker", "kill", name], capture_output=True)
            proc.wait()
    for f in run_dir.iterdir():
        f.unlink()
    run_dir.rmdir()
    with log_path.open() as log:
        r = parse_stream(log)
    r.log = str(log_path)
    r.timed_out = timed_out
    r.used_token = token_id(tok)
    if timed_out:
        r.ok = False
        r.error = f"stopped after {timeout_s // 60} minutes"
    elif not r.text and not r.error:
        r.error = log_path.read_text()[-1500:] or f"exit code {proc.returncode}"
    return r


def probe(cfg: Config, p: Project) -> dict | None:
    """The account's usage now, from a one-word run (no project files mounted)."""
    return try_token(cfg, token(cfg), p.network).reading


def try_token(cfg: Config, tok: str, network: str | None = None) -> Result:
    """A one-word run with this login: does it work (and the account's usage, as it comes back)."""
    cmd = ["docker", "run", "--rm", "--network", network or login_network(cfg), "-e", "CLAUDE_CODE_OAUTH_TOKEN",
           cfg.container["base_image"], "claude", "-p", "Reply with the word ok.", "--model", cfg.models["probe"],
           "--no-session-persistence", "--strict-mcp-config", "--output-format", "stream-json", "--verbose"]
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": tok}
    out = subprocess.run(cmd, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=180)
    r = parse_stream(out.stdout.splitlines())
    r.used_token = token_id(tok)
    if not r.ok and not r.error:
        r.error = (out.stderr or out.stdout)[-500:] or f"exit code {out.returncode}"
    return r
