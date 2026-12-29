"""The page (SPEC.md §12) and its API. Listens on localhost and this PC's Tailscale address; my phone reaches it at
https://idle.lachlanrush.com, a Cloudflare Tunnel to the Tailscale address that needs my certificate (SPEC.md §11)."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import budget, db, phone_app, projects_admin, tools
from .engine import VERSION, Engine, attachments_dir, editable, upcoming_stage

STATIC = Path(__file__).parent / "static"


# Request bodies. Module level: with postponed annotations, FastAPI can't resolve classes defined inside create_app.
class Order(BaseModel):
    slugs: list[str]


class Mode(BaseModel):
    mode: str


class BuildIt(BaseModel):
    now: bool = False


class Comment(BaseModel):
    text: str


class Read(BaseModel):
    upto: int


class Place(BaseModel):
    """Dragged in its list: the chats now above and below it (None at an end)."""
    above: int | None = None
    below: int | None = None


class Code(BaseModel):
    code: str


class PhoneApp(BaseModel):
    """Make phone app: the name and address, if Edit changed them (else the project's)."""
    name: str | None = None
    url: str | None = None


class NewProject(BaseModel):
    """＋ next to the tabs. confirm=false: check it and say what it would change; true: do it."""
    text: str
    root: str = "Projects"
    path: str = ""
    where: str = ""
    branch: str = "dev"
    main: str = ""
    private: bool = True
    push: bool = True
    hide_secrets: bool = True
    look_over: bool = True
    confirm: bool = False


def create_app(engine: Engine) -> FastAPI:
    app = FastAPI(title="idle-code")
    cfg = engine.cfg

    def check_project(slug: str) -> None:
        if slug not in cfg.projects:
            raise HTTPException(404, f"No project {slug!r}")

    def check_thread(tid: int) -> dict:
        t = db.thread(tid)
        if not t:
            raise HTTPException(404, "No such thread")
        return t

    async def read_files(files: list[UploadFile] | None) -> list[tuple[str, bytes]]:
        return [(f.filename or "file", await f.read()) for f in (files or []) if f.filename]

    # The page's own code, as it was when this version started: a deploy changes the files some time before the restart,
    # and a new page can't read the old version's figures (or the other way round: NaN in the meters, #136). Each file's
    # address carries its content's hash, so no cache (the browser's, Cloudflare's) can pair an old one with a new page.
    html = (STATIC / "index.html").read_text()
    code = {name: (STATIC / name).read_bytes() for name in ("app.js", "style.css")}
    hashes = {}

    def hashed(name: str) -> str:
        hashes[name] = hashlib.sha256(code[name]).hexdigest()[:12]
        return f"/static/{name}?v={hashes[name]}"

    # The fonts too, and before the stylesheet that names them: a browser that has them never asks again, so the page
    # loading itself again on a new version can't lose them (#187).
    for f in sorted((STATIC / "fonts").glob("*.woff2")):
        name = f"fonts/{f.name}"
        code[name] = f.read_bytes()
        code["style.css"] = code["style.css"].replace(f"url({name})".encode(), f"url({hashed(name)})".encode())
    for name in ("app.js", "style.css"):
        html = html.replace(f'"/static/{name}"', f'"{hashed(name)}"')
    html = html.replace("<html ", f'<html data-version="{VERSION}" ', 1)     # an open page loads a newer version by itself

    @app.get("/")
    def index():
        # no-store: the phone's app reopens its last page from its cache, however old, if it's allowed to keep it
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    def page_code(name: str, kind: str, v: str) -> Response:
        keep = "public, max-age=31536000, immutable" if v == hashes[name] else "no-store"
        return Response(code[name], media_type=kind, headers={"Cache-Control": keep})

    @app.get("/static/app.js")
    def app_js(v: str = ""):
        return page_code("app.js", "text/javascript", v)

    @app.get("/static/style.css")
    def style_css(v: str = ""):
        return page_code("style.css", "text/css", v)

    @app.get("/static/fonts/{name}")
    def font(name: str, v: str = ""):
        if f"fonts/{name}" not in code:
            raise HTTPException(404, "No such font")
        return page_code(f"fonts/{name}", "font/woff2", v)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/board")
    def board():
        order = [s for s in db.project_order(cfg.reports) if s in cfg.projects]
        # What's on the board, and what was finished or closed in the last 24 hours (Complete).
        shown = db.threads("state NOT IN ('done', 'merged') OR (state = 'done' AND done_at > ?)", (db.now() - 86400,))
        review = engine.review_items()
        cols = []
        for slug in order:
            pending, answered, complete = [], [], []
            for t in [t for t in shown if t["project"] == slug]:
                msgs = db.messages(t["id"])
                can_edit = editable(t, msgs)
                item = {**{k: t[k] for k in ("id", "title", "ask", "mode", "state", "now", "resume", "created_at", "updated_at",
                                             "tool", "stage")},
                        "next_stage": upcoming_stage(t),           # a tool chat: the stage Next goes to (None: none)
                        "running": t["id"] in engine.running,      # a run is going on it
                        "doing": engine.doing_now(t),              # that run: {for_s, step}, the step being what it's at now
                        "can_stop": engine.can_stop(t),            # Stop works on it (running, or waiting to retry)
                        "limit_until": engine.held_until(t),       # held up by the usage limit until then (0: no)
                        "login_hold": engine.held_by_login(t),     # held up until the Claude login is renewed
                        "retry": engine.retry_info(t),             # failed, tried again at {at}: {error}
                        # the next build, held back by the budget: why, and when it carries on
                        "budget_wait": (engine.budget_wait if engine.budget_wait.get("id") == t["id"]
                                        and t["state"] == "queued" else None),
                        # Answered and waiting on me, with something from Claude (or idle-code) I haven't seen yet: a blue
                        # dot. Never while it's queued, being checked or still thinking.
                        "unread": t["state"] == "waiting"
                                  and any(m["author"] != "me" and m["id"] > t["read_upto"] for m in msgs),
                        "messages": [{**{k: m[k] for k in ("id", "author", "text", "details", "attachments", "docs",
                                                           "created_at")},
                                      "editable": m["id"] in can_edit} for m in msgs]}
                # A new ticket is read in Open (most become chats); one submitted for build is checked in Queued,
                # and bounces back to Open if there isn't enough to go on.
                if t["state"] == "done":
                    item["key"] = -t["done_at"]
                    complete.append(item)
                    continue
                item["key"] = (db.sort_key(t), t["id"])
                (answered if db.which_list(t["state"], t["title"]) == "open" else pending).append(item)
            # Queued: in the order they're built (a running one, then one that was cut off, first).
            pending.sort(key=lambda i: (i["state"] != "building", not i["resume"], i.pop("key")))
            answered.sort(key=lambda i: i.pop("key"))
            complete.sort(key=lambda i: i.pop("key"))          # the latest first
            cols.append({"slug": slug, "pending": pending, "answered": answered, "complete": complete,
                         "review": sum(1 for t in review if t["project"] == slug)})
        return {"projects": cols, "usage": budget.status(cfg), "status": engine.status, "version": VERSION,
                "reports": cfg.reports if cfg.reports in cfg.projects else None, "login": engine.login_status(),
                "tools": tools.for_page(), "walls": engine.walls_pending()}

    # --- idle-code's Claude login: renewed on the page (a sign-in for idle-code's own account) ---
    @app.get("/api/login")
    def login_status():
        return engine.login_status()

    @app.post("/api/login/start")
    def login_start():
        """A fresh sign-in: answers with its link once it's there."""
        return engine.renewal.start()

    @app.post("/api/login/code")
    def login_code(body: Code):
        """The code from the sign-in page: answers once the new login is saved (or it failed)."""
        return engine.renewal.submit(body.code)

    @app.post("/api/login/cancel")
    def login_cancel():
        return engine.renewal.cancel()

    # --- a proposed change to the walls (what containers can do): applied or discarded by me (SPEC.md §11) ---
    @app.post("/api/walls/{tid}/apply")
    def walls_apply(tid: int):
        check_thread(tid)
        threading.Thread(target=engine.apply_walls, args=(tid,), daemon=True, name="walls").start()
        return {"ok": True}

    @app.post("/api/walls/{tid}/discard")
    def walls_discard(tid: int):
        check_thread(tid)
        engine.discard_walls(tid)
        return {"ok": True}

    @app.post("/api/projects/order")
    def set_order(body: Order):
        db.set_project_order([s for s in body.slugs if s in cfg.projects])
        return {"ok": True}

    # --- ＋: adding a project (SPEC.md §12) ---
    @app.get("/api/projects/lookup")
    def lookup(q: str = ""):
        return projects_admin.lookup(cfg, q)

    @app.get("/api/projects/complete")
    def complete(path: str = ""):
        try:
            return projects_admin.complete(cfg, path)
        except projects_admin.Refused as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects")
    def add_project(body: NewProject):
        req = projects_admin.Request(**body.model_dump(exclude={"confirm"}))
        try:
            return engine.add_project(req, body.confirm)
        except projects_admin.Refused as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects/{slug}/remove")
    def remove_project(slug: str):
        try:
            return engine.remove_project(slug)
        except projects_admin.Refused as e:
            raise HTTPException(400, str(e))

    # --- a project's settings: its phone app (scripts/phone-app.sh, run on this PC) ---
    @app.get("/api/projects/{slug}/phone-app")
    def phone_app_status(slug: str):
        check_project(slug)
        return engine.phone_app_status(slug)

    @app.post("/api/projects/{slug}/phone-app")
    def phone_app_go(slug: str, body: PhoneApp | None = None):
        check_project(slug)
        try:
            return engine.phone_app(slug, *((body.name, body.url) if body else (None, None)))
        except phone_app.Refused as e:
            raise HTTPException(400, str(e))

    @app.get("/phone-app/{slug}/{name}")
    def phone_app_apk(slug: str, name: str):
        check_project(slug)
        f = phone_app.apk_dir(slug) / Path(name).name
        if not name.endswith(".apk") or not f.is_file():
            raise HTTPException(404)
        return FileResponse(f, media_type="application/vnd.android.package-archive", filename=f.name)

    @app.post("/api/projects/{slug}/add-back")
    def add_back_project(slug: str):
        try:
            return engine.add_back_project(slug)
        except projects_admin.Refused as e:
            raise HTTPException(400, str(e))

    @app.post("/api/tickets")
    async def new_ticket(project: str = Form(...), text: str = Form(...), context: str = Form(""), now: bool = Form(False),
                         tool: str = Form(""), files: list[UploadFile] | None = File(None)):
        """A new ticket: from the page, or from a project's in-app feedback box (context = JSON). tool: a tool chat
        (picked in the + menu), worked through that tool's stages."""
        check_project(project)
        if not text.strip():
            raise HTTPException(400, "Empty ticket")
        ctx = json.loads(context) if context else None
        try:
            tid = engine.new_ticket(project, text.strip(), ctx, await read_files(files), now, tool=tool.strip())
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": tid}

    @app.get("/api/threads/{tid}")
    def get_thread(tid: int):
        t = check_thread(tid)
        return {"thread": t, "messages": db.messages(tid),
                "commits": db.commits("thread_id = ?", (tid,))}

    @app.post("/api/threads/{tid}/messages")
    async def reply(tid: int, text: str = Form(...), now: bool = Form(False), files: list[UploadFile] | None = File(None)):
        check_thread(tid)
        if not text.strip():
            raise HTTPException(400, "Empty message")
        engine.add_message(tid, text.strip(), None, await read_files(files), now)
        return {"ok": True}

    @app.post("/api/threads/{tid}/read")
    def read(tid: int, body: Read):
        """The chat was on screen up to this message: its blue dot goes."""
        check_thread(tid)
        db.mark_read(tid, body.upto)
        return {"ok": True}

    @app.post("/api/threads/{tid}/place")
    def place(tid: int, body: Place):
        """Dragged to another place in Open or Queued. Queued: that's the order they're built in."""
        check_thread(tid)
        db.place(tid, body.above, body.below)
        return {"ok": True}

    @app.post("/api/threads/{tid}/now")
    def now(tid: int):
        check_thread(tid)
        engine.run_now(tid)
        return {"ok": True}

    @app.post("/api/threads/{tid}/mode")
    def mode(tid: int, body: Mode):
        check_thread(tid)
        engine.set_mode(tid, body.mode)
        return {"ok": True}

    @app.post("/api/threads/{tid}/build")
    def build_it(tid: int, body: BuildIt | None = None):
        check_thread(tid)
        engine.build_it(tid, now=bool(body and body.now))
        return {"ok": True}

    @app.post("/api/threads/{tid}/plan")
    def back_to_plan(tid: int):
        check_thread(tid)
        try:
            engine.back_to_plan(tid)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.post("/api/threads/{tid}/next")
    def next_stage(tid: int):
        """Next on a tool chat: on to its next stage (a work stage is queued like a build)."""
        check_thread(tid)
        try:
            engine.next_stage(tid)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.get("/api/threads/{tid}/doc")
    def document(tid: int, path: str):
        """A document this tool chat wrote, as it is now on the project's dev branch."""
        check_thread(tid)
        try:
            return {"path": path, "text": engine.document(tid, path)}
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/threads/{tid}/report")
    def report(tid: int, body: Comment):
        """Report in a chat's + menu: a ticket on idle-code itself about this conversation."""
        check_thread(tid)
        if not body.text.strip():
            raise HTTPException(400, "Say what didn't go how you wanted")
        try:
            return {"id": engine.report(tid, body.text.strip()), "project": cfg.reports}
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/threads/{tid}/stop")
    def stop(tid: int):
        """Stop, while it's Thinking, Checking or Running."""
        check_thread(tid)
        try:
            engine.stop(tid)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.post("/api/threads/{tid}/messages/{mid}/edit")
    def edit(tid: int, mid: int, body: Comment):
        """Edit one of my messages in Plan: what came after it goes, and the edited version is answered."""
        check_thread(tid)
        if not body.text.strip():
            raise HTTPException(400, "Empty message")
        try:
            engine.edit_message(tid, mid, body.text.strip())
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.post("/api/threads/{tid}/close")
    def close(tid: int):
        check_thread(tid)
        engine.close(tid)
        return {"ok": True}

    @app.get("/api/review/{project}")
    def review(project: str):
        """The review list is per project: the tab I'm on (SPEC.md §8)."""
        check_project(project)
        items = [{"id": t["id"], "title": t["title"], "point": t["review_point"], "summary": t["summary"]}
                 for t in sorted(engine.review_items(), key=lambda t: t["id"]) if t["project"] == project]
        done = {t["id"] for t in db.threads("project = ? AND state IN ('waiting', 'done') AND "
                                            "(review_state = 'passed' OR review_point IS NULL)", (project,))}
        ready = len({c["thread_id"] for c in db.commits("project = ? AND on_main = 0", (project,))
                     if c["thread_id"] in done})
        return {"project": project, "points": items, "ready_for_main": ready,
                "preview": cfg.preview_url(cfg.projects[project]) or None}   # the dev app: the link after its name

    @app.post("/api/review/{tid}/tick")
    def tick(tid: int):
        check_thread(tid)
        engine.tick(tid)
        return {"ok": True}

    @app.post("/api/review/{tid}/comment")
    def comment(tid: int, body: Comment):
        check_thread(tid)
        if not body.text.strip():
            raise HTTPException(400, "Empty comment")
        engine.review_comment(tid, body.text.strip())
        return {"ok": True}

    @app.post("/api/review/done/{project}")
    def review_done(project: str):
        """Closing a project's review list: move its ready work to main and release, in the background."""
        check_project(project)
        engine.finish_review_bg(project)
        return {"ok": True}

    @app.post("/api/review/finish/{project}")
    def finish(project: str):
        check_project(project)
        return engine.finish_review(project)

    @app.get("/attachments/{project}/{mid}/{name}")
    def attachment(project: str, mid: int, name: str):
        check_project(project)
        f = attachments_dir(project) / str(mid) / Path(name).name
        if not f.is_file():
            raise HTTPException(404)
        return FileResponse(f)

    @app.get("/api/runs")
    def runs():
        return db.runs(100)

    return app
