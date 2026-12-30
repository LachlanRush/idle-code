"""The helper (SPEC.md §11): what idle-code's own runs may ask of this PC, from inside their container.

It listens only on idle-code's container network (walls.HELPER_PORT on its gateway; setup/firewall.nft lets idl-ic,
and no other project's network, reach it). Each idle-code Plan or build run gets its own token for as long as it runs:
Plan may only read, builds may also act. What a project offers beyond its deploy is listed in
projects/<slug>/commands.toml, with its deploy.

create_door_app is what another project's containers may use of this PC (walls.DOORS). Like walls.py, this file is a wall: read-only in containers, changed only with Apply.
"""
from __future__ import annotations

import json
import logging
import secrets
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from asyncio import get_running_loop
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import db, gitops, walls
from .config import REPO

log = logging.getLogger("idle-code")
OUT_MAX = 20000                       # characters of a command's output given back (its end)
DOOR_BODY_MAX = 1_000_000             # bytes in a request through a door
DOOR_TIMEOUT_S = 300                  # the model can take minutes to load after a long time unused
STREAM_TIMEOUT_S = 900                # through a door that streams: goals gives a long answer this long
STREAMS_MAX = 8                       # requests at once through one of those; more wait their turn


class Helper:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.tokens: dict[str, dict] = {}     # token → {"thread": id, "kind": "ask" | "build"}
        self.lock = threading.Lock()
        self.url = ""                         # set once it listens: http://<gateway>:<port>

    def issue(self, thread_id: int, kind: str) -> dict:
        """For one run: what it's given (walls.docker_args' admin), with a token that works until revoke()."""
        tok = secrets.token_urlsafe(24)
        with self.lock:
            self.tokens[tok] = {"thread": thread_id, "kind": kind}
        env = {"IDLE_HELPER": self.url, "IDLE_HELPER_TOKEN": tok, "IDLE_THREAD": str(thread_id)}
        env |= git_identity(self.engine.cfg.projects[self.engine.cfg.reports].path)
        return {"env": env, "token": tok}

    def revoke(self, admin: dict | None) -> None:
        if admin:
            with self.lock:
                self.tokens.pop(admin["token"], None)

    def caller(self, authorization: str | None) -> dict:
        tok = (authorization or "").removeprefix("Bearer ").strip()
        with self.lock:
            who = self.tokens.get(tok)
        if not who:
            raise HTTPException(401, "No valid token: use $IDLE_HELPER_TOKEN")
        return who


def git_identity(repo) -> dict:
    """Commits Claude makes in other projects carry my name, as idle-code's own do."""
    env = {}
    for key, names in (("user.name", ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")),
                       ("user.email", ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"))):
        v = gitops.git(repo, "config", key, check=False).stdout.strip()
        if v:
            env |= {n: v for n in names}
    return env


def sh(command: str, cwd, timeout: int = 600) -> dict:
    try:
        r = subprocess.run(["bash", "-c", command], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"timed out after {timeout} s"}
    return {"ok": r.returncode == 0, "exit": r.returncode, "output": (r.stdout + r.stderr)[-OUT_MAX:]}


class Named(BaseModel):
    project: str
    name: str


class OfProject(BaseModel):
    project: str


class Unit(BaseModel):
    unit: str


class ThreadRef(BaseModel):
    thread: int


class Ticket(BaseModel):
    project: str
    text: str
    now: bool = False


def create_helper_app(helper: Helper) -> FastAPI:
    app = FastAPI(title="idle-code helper", docs_url=None, redoc_url=None, openapi_url=None)
    engine = helper.engine
    cfg = engine.cfg

    def project(slug: str):
        if slug not in cfg.projects:
            raise HTTPException(404, f"No project {slug!r}; there are: {', '.join(cfg.projects)}")
        return cfg.projects[slug]

    def build_only(who: dict) -> None:
        if who["kind"] != "build":
            raise HTTPException(403, "Plan can only read: switch to Build for this")

    def units() -> dict[str, str]:
        """unit → project, for the journal and restarts. idle-code's own service: journal only."""
        out = {}
        for slug in cfg.projects:
            for u in walls.commands(slug)["services"]:
                out[u] = slug
        return out

    @app.get("/")
    def offers(authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        projects = {}
        for slug in cfg.projects:
            r = walls.commands(slug)
            projects[slug] = {"services": r["services"], "reads": list(r["reads"]),
                              "actions": list(r["actions"]) if who["kind"] == "build" else []}
        calls = {
            "GET /journal?unit=<unit>&lines=200": "the journal of idle-code or a project's service",
            "POST /run {project, name}": "run one of a project's reads (any run) or actions (builds)",
        }
        if who["kind"] == "build":
            calls |= {
                "POST /deploy {project}": "push its dev branch and run its deploy steps and check (not idle-code: "
                                          "its own changes deploy when this build finishes)",
                "POST /restart {unit}": "restart a project's service",
                "POST /requeue {thread}": "put a stuck or waiting thread back in the queue, to carry on now",
                "POST /ticket {project, text, now}": "lodge a ticket in a project (now: build it straight away)",
            }
        return {"you": who, "calls": calls, "journal": ["idle-code", *units()], "projects": projects,
                "usage": 'curl -s -H "Authorization: Bearer $IDLE_HELPER_TOKEN" -H "Content-Type: application/json" '
                         '$IDLE_HELPER/run -d \'{"project": "...", "name": "..."}\''}

    @app.get("/journal")
    def journal(unit: str, lines: int = 200, authorization: str | None = Header(None)):
        helper.caller(authorization)
        if unit != "idle-code" and unit not in units():
            raise HTTPException(403, f"Not a listed service: {unit}")
        lines = max(1, min(lines, 3000))
        return sh(f"journalctl --user -u {unit} -n {lines} --no-pager", cwd="/", timeout=60)

    @app.post("/run")
    def run(body: Named, authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        p = project(body.project)
        r = walls.commands(p.slug)
        if body.name in r["reads"]:
            cmd = r["reads"][body.name]
        elif body.name in r["actions"]:
            build_only(who)
            cmd = r["actions"][body.name]
        else:
            raise HTTPException(404, f"{p.slug} lists no {body.name!r}")
        log.info("helper: #%s ran %s %s", who["thread"], p.slug, body.name)
        return sh(cmd.replace("{idle}", str(REPO)), cwd=p.path)

    @app.post("/deploy")
    def deploy(body: OfProject, authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        build_only(who)
        p = project(body.project)
        if p.slug == cfg.reports:
            raise HTTPException(400, "idle-code's own changes deploy when this build finishes")
        if gitops.has_changes(p):
            raise HTTPException(409, f"{p.slug} has uncommitted changes: commit them first")
        branch = gitops.git(p, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != p.dev_branch:
            raise HTTPException(409, f"{p.slug} is on {branch}, not {p.dev_branch}")
        sha = gitops.head(p)
        pushed, err = gitops.push(p, p.dev_branch) if p.push else (True, "")
        ok, out = gitops.deploy(p, sha)
        log.info("helper: #%s deployed %s %s: %s", who["thread"], p.slug, sha, "ok" if ok else "failed")
        return {"ok": ok, "sha": sha, "pushed": pushed, "push_error": err[-1000:], "output": out[-OUT_MAX:]}

    @app.post("/restart")
    def restart(body: Unit, authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        build_only(who)
        if body.unit not in units():
            raise HTTPException(403, f"Not a listed service: {body.unit}")
        log.info("helper: #%s restarted %s", who["thread"], body.unit)
        return sh(f"systemctl --user restart {body.unit} && systemctl --user is-active {body.unit}", cwd="/",
                  timeout=120)

    @app.post("/requeue")
    def requeue(body: ThreadRef, authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        build_only(who)
        t = db.thread(body.thread)
        if not t:
            raise HTTPException(404, "No such thread")
        if t["id"] == who["thread"]:
            raise HTTPException(400, "That's this thread")
        with engine.run_lock:
            running = t["id"] in engine.running
        if running:
            raise HTTPException(409, f"#{t['id']} is running now")
        db.update_thread(t["id"], state="queued", now=1, resume=1)
        db.add_message(t["id"], "idle", f"Put back in the queue by idle-code #{who['thread']}.")
        engine.build_wake.set()
        return {"ok": True, "thread": t["id"]}

    @app.post("/ticket")
    def ticket(body: Ticket, authorization: str | None = Header(None)):
        who = helper.caller(authorization)
        build_only(who)
        p = project(body.project)
        tid = engine.new_ticket(p.slug, body.text + f"\n\n(Lodged by idle-code #{who['thread']}.)", now=body.now)
        return {"ok": True, "thread": tid}

    return app


_streams = 0                           # answers on their way through a door that streams (doors_busy)


def doors_busy() -> bool:
    """A lesson's reply is on its way: idle-code waits a little with restarting (engine._restart_watch)."""
    return _streams > 0


def door_ask(door: dict, method: str, path: str, body: bytes, kind: str = "application/json") -> tuple[int, bytes, str]:
    req = urllib.request.Request(door["to"] + path, body if method == "POST" else None, method=method,
                                 headers={"Content-Type": kind})
    try:
        with urllib.request.urlopen(req, timeout=DOOR_TIMEOUT_S) as r:
            return r.status, r.read(), r.headers.get("Content-Type", "application/json")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "application/json")
    except OSError as e:
        return 502, f"It isn't answering on the PC: {e}".encode(), "text/plain"


async def door_body(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > DOOR_BODY_MAX:
            raise HTTPException(413, "Too big")
    return body


class _PassedOn(StreamingResponse):
    """A stream that tidies up after itself however it ends, also when nobody's there to read it any more."""
    done = staticmethod(lambda: None)

    async def __call__(self, *a) -> None:
        try:
            await super().__call__(*a)
        finally:
            self.done()


async def door_stream(door: dict, pool: ThreadPoolExecutor, method: str, path: str, body: bytes) -> Response:
    """The server's answer, passed on as it comes. If the one who asked goes away, the server is hung up on."""
    global _streams
    loop = get_running_loop()
    req = urllib.request.Request(door["to"] + path, body if method == "POST" else None, method=method,
                                 headers={"Content-Type": "application/json"})

    def start():
        try:
            return urllib.request.urlopen(req, timeout=STREAM_TIMEOUT_S)
        except urllib.error.HTTPError as e:
            return e                        # an answer too: its code and text go back

    _streams += 1
    try:
        r = await loop.run_in_executor(pool, start)
    except BaseException as e:
        _streams -= 1
        if isinstance(e, OSError):
            return Response(f"It isn't answering on the PC: {e}", 502, media_type="text/plain")
        raise

    async def pieces():
        while piece := await loop.run_in_executor(pool, r.read1, 65536):
            yield piece

    def done():
        global _streams
        _streams -= 1
        pool.submit(r.close)                # not here: it waits for a read that's still going

    # Its length, if it said: an answer cut short is then seen as one.
    size = {"Content-Length": n} if (n := r.headers.get("Content-Length")) else None
    out = _PassedOn(pieces(), r.status, size, media_type=r.headers.get("Content-Type", "application/json"))
    out.done = done
    return out


def create_door_app(door: dict) -> FastAPI:
    """Passes the requests a door allows (walls.DOORS) on to its server, one at a time (stream: up to STREAMS_MAX, each
    answer as it comes), and refuses the rest. Only the path, the body and the query's names it lists go through: no headers."""
    if "tickets" in door:
        return create_ticket_door(door)
    app = FastAPI(title="idle-code door", docs_url=None, redoc_url=None, openapi_url=None)
    # Its own threads: a slow answer holds up neither the page nor the helper.
    pool = ThreadPoolExecutor(max_workers=STREAMS_MAX if door.get("stream") else 1)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def through(path: str, request: Request):
        if (request.method, "/" + path) not in door["allow"]:
            raise HTTPException(403, "Not let through: only " + ", ".join(f"{m} {p}" for m, p in sorted(door["allow"])))
        query = urllib.parse.urlencode([(k, v) for k, v in request.query_params.multi_items() if k in door.get("query", ())])
        body = await door_body(request)
        path = "/" + path + ("?" + query if query else "")
        if door.get("stream"):
            return await door_stream(door, pool, request.method, path, body)
        status, out, kind = await get_running_loop().run_in_executor(pool, door_ask, door, request.method, path, body)
        return Response(out, status, media_type=kind)

    return app


def create_ticket_door(door: dict) -> FastAPI:
    """Two of the page's own calls, for a project's running app (goals): lodge a ticket in the projects it may send to, and
    see how one of the projects it may read is going. Of a ticket only the project, the text and the page it's from go
    through (not `now`, files or a tool); of a thread only its state and what was said."""
    app = FastAPI(title="idle-code tickets", docs_url=None, redoc_url=None, openapi_url=None)
    pool = ThreadPoolExecutor(max_workers=2)
    send, read = door["tickets"]["send"], door["tickets"]["read"]

    async def ask(*a) -> tuple[int, bytes, str]:
        return await get_running_loop().run_in_executor(pool, door_ask, door, *a)

    @app.post("/api/tickets")
    async def new(request: Request):
        try:
            form = dict(urllib.parse.parse_qsl((await door_body(request)).decode(), errors="strict"))
            at = json.loads(form.get("context") or "null") or {}
            at = {k: str(at[k])[:300] for k in ("page", "title") if k in at}
        except (ValueError, TypeError):
            raise HTTPException(400, "Couldn't read that")
        if form.get("project") not in send:
            raise HTTPException(403, f"Tickets from here only go to {', '.join(sorted(send))}")
        ticket = {"project": form["project"], "text": form.get("text", "")} | ({"context": json.dumps(at)} if at else {})
        status, out, kind = await ask("POST", "/api/tickets", urllib.parse.urlencode(ticket).encode(),
                                      "application/x-www-form-urlencoded")
        return Response(out, status, media_type=kind)

    @app.get("/api/threads/{tid}")
    async def thread(tid: int):
        status, out, kind = await ask("GET", f"/api/threads/{tid}", b"")
        if status != 200:
            return Response(out, status, media_type=kind)
        d = json.loads(out)
        if d["thread"]["project"] not in read:
            raise HTTPException(404, "Not a ticket you can see from here")
        return {"thread": {k: d["thread"][k] for k in ("id", "project", "state")},
                "messages": [{"author": m["author"], "text": m["text"]} for m in d["messages"]]}

    return app
