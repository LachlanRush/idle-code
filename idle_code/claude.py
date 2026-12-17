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
from .walls import CONTAINER_PREP, docker_args  # noqa: F401 (docker_args: also used from here)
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


CHATS_NOTE = """

## idle-code's chats
You're working on idle-code itself, so you can look up any of its chats, in every project: /idle/chats.db is a
read-only SQLite copy of its threads, messages, commits and runs, taken as this run started (query it with python3's
sqlite3). Look only when you need to: a chat or report I mention, an earlier conversation, what a run was told. A
thread's related column lists the earlier threads sorting linked it to; an old merged thread's messages are in the
thread its merged_into points at; a report's message has report_of in its context.
"""


ADMIN_NOTE = """

## Beyond idle-code: my other projects and this PC
You're idle-code's own chat, so you can look into and fix my other projects and their setup, not just idle-code.{plan}
- Every other project is at /projects/<slug>, its secret files hidden. In a build it's writable, git included: commit
  what you change there yourself, on its dev branch, with a message starting "idle-code #<this thread>: ", and leave
  nothing uncommitted there. Fix a project's setup there yourself (its instructions, git state, config); a change
  to what the project does (a feature, a bug in its app) goes to that project as a ticket. For uv in one of them, set UV_PROJECT_ENVIRONMENT=/tmp/venv-<slug> (the default
  environment is idle-code's).
- idle-code's run logs are in /idle-logs (run-<id>.jsonl, the id from chats.db's runs table).
- The helper does what can't be done from in here: deploy a project, restart its services, read their logs, run a
  project's listed commands (e.g. which version the Pi runs), put a stuck thread back in the queue, lodge a ticket in
  a project. `curl -s -H "Authorization: Bearer $IDLE_HELPER_TOKEN" $IDLE_HELPER/` says what it offers and how.
  Deploy a project after committing a change to it there, or it isn't live.
- Every command idle-code runs for a project (its deploy steps, the check after, its release, the helper's reads
  and actions) is in projects/<slug>/commands.toml, with the tools they run beside it (e.g. projects/music-hunter/
  pi.py). You run them; you don't change or add them yourself. Changing a project's own code (e.g. music-hunter's
  `pi` CLI) doesn't change them either.
- The walls (idle_code/walls.py, idle_code/helper.py, scripts/, setup/, projects/) are read-only. If one needs
  changing, or a command needs changing or adding, write the whole new version of each file under
  /work/.walls-proposed/ (same paths) and tell me why: I apply or discard it on the page.
"""
COMMANDS_NOTE = """

## The commands idle-code runs for this project
Its deploy steps, the check after deploying, its release and the tools they run are in /idle-commands (commands.toml
and anything beside it), read-only: idle-code runs them, you can't change them, and changing this project's own code
doesn't change them. If one needs changing or a new one is needed, write the whole new version of each file under
/work/.commands-proposed/ (same names as in /idle-commands) in a build, and say why in your reply: I apply or discard
it on the page, and once applied idle-code deploys again with it.
"""
PLAN_LIMIT = (" This is Plan: the folders are read-only, and the helper only answers reads (logs, listed read "
              "commands, what it offers).")


def run(cfg: Config, p: Project, *, kind: str, prompt: str, system: str, model: str, session_id: str | None = None,
        readonly: bool = False, attachments: Path | None = None, timeout_s: int | None = None,
        log_path: Path | None = None, persist: bool = True, fork: bool = False, on_start=None,
        admin: dict | None = None) -> Result:
    """fork: carry on the session in a copy of it, with a new id, leaving the session itself as it was (Plan runs:
    a stopped answer leaves no trace, and editing a message goes back to the copy from before it).
    on_start(container name): called once the run has started, so it can be stopped.
    admin: idle-code's own Plan and build runs: {"env": {...}} for the helper (walls.docker_args, ADMIN_NOTE)."""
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
        if admin is not None:
            system += ADMIN_NOTE.format(plan=PLAN_LIMIT if readonly else "")
    elif (cfgmod.REPO / "projects" / p.slug).is_dir():   # walls.docker_args mounts it at /idle-commands
        system += COMMANDS_NOTE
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
    inner = CONTAINER_PREP + "cd /work && " + claude + " </dev/null"
    cmd = docker_args(cfg, p, name, image, run_dir, readonly=readonly, hardware=(kind == "build"),
                      attachments=attachments, admin=admin) + ["bash", "-c", inner]
    tok = token(cfg)
    env = {**os.environ, **((admin or {}).get("env") or {}), "CLAUDE_CODE_OAUTH_TOKEN": tok}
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
