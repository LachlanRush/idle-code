"""The flow end to end, with Claude replaced by a script: ticket → triage → build → commit/deploy → review → main."""
import subprocess
from pathlib import Path

import pytest

from idle_code import budget, claude, config, db, engine

REAL_MAY_START = budget.may_start


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    repo = tmp_path / "proj"
    sh(tmp_path, "git", "clone", "-q", str(origin), str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        sh(repo, "git", "config", k, v)
    (repo / "app.txt").write_text("colour = red\n")
    sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "init"); sh(repo, "git", "push", "-q", "origin", "main")
    sh(repo, "git", "checkout", "-qb", "dev"); sh(repo, "git", "push", "-q", "origin", "dev")
    cfg = config.load(config.REPO / "config.example.toml")
    p = config.Project(slug="demo", short="dm", path=repo, network="none", deploy=[{"run": "true"}], check="true")
    cfg.projects = {"demo": p}
    db.path().unlink(missing_ok=True)
    db.init(["demo"])
    monkeypatch.setattr(budget, "current", lambda *a, **k: {"five_hour": 0, "seven_day": 0})
    monkeypatch.setattr(budget, "may_start", lambda *a, **k: (True, "ok"))
    script = []

    def fake_run(cfg, p, *, kind, prompt, **kw):
        step = script.pop(0)
        assert step["kind"] == kind, (step["kind"], kind)
        if kw.get("on_start"):
            kw["on_start"](f"idle-dm-{kind}-test")
        if "check" in step:
            step["check"](prompt)
        if "kw" in step:
            step["kw"](kw)
        if "edit" in step:
            step["edit"](repo)
        if step.get("killed"):                     # its container was killed (Stop)
            return claude.Result(ok=False, error="exit code 137", session_id=step.get("session"))
        return claude.Result(ok=True, text="done", data=step["data"], session_id=step.get("session", "s1"))

    monkeypatch.setattr(claude, "run", fake_run)
    e = engine.Engine(cfg)
    return e, repo, origin, script


def test_build_then_review_to_main(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue", "size": "S", "related": []},
                   "check": lambda prompt: assert_in("The new ticket:\n\n", prompt)})   # plain Enter: no Build now
    assert e.chat_step()
    assert db.thread(tid)["state"] == "queued"

    e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Now blue", "finished": True, "review_point": "It looks blue"}})
    assert e.build_step()
    t = db.thread(tid)
    assert t["state"] == "done" and t["review_state"] == "open" and t["session_id"] == "s1"
    assert sh(origin, "git", "log", "-1", "--format=%s", "dev") == f"#{tid} Blue"

    assert e.finish_review("demo")["moved"] == []          # not ticked yet
    e.tick(tid)
    res = e.finish_review("demo")
    assert res["moved"] == [tid]
    assert sh(origin, "git", "show", "main:app.txt") == "colour = blue"


def test_build_sure_i_want_to_try_it_goes_back_to_plan(setup):
    """then: "plan" → the change is live and on the review list, but the ticket is an Open Plan chat, not closed.
    Anything else closes it, as before."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue, I'll try it and we'll talk")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Now blue, try it", "finished": True, "then": "plan",
                            "review_point": "It looks blue"}})
    assert e.build_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["review_state"]) == ("waiting", "ask", "open")
    assert db.messages(tid)[-1]["text"] == "Now blue, try it"
    assert sh(origin, "git", "show", "dev:app.txt") == "colour = blue"

    script.append({"kind": "ask", "data": {"reply": "Glad it works."}})   # my next message is a Plan chat
    e.add_message(tid, "looks good")
    assert db.thread(tid)["state"] == "discussing"
    e.chat_step()
    assert db.thread(tid)["state"] == "waiting"

    tid2 = e.new_ticket("demo", "make it green")
    script.append({"kind": "triage", "data": {"title": "Green"}})
    e.chat_step(); e.run_now(tid2)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = green\n"),
                   "data": {"reply": "Green", "finished": True, "then": "close", "review_point": None}})
    e.build_step()
    assert db.thread(tid2)["state"] == "done"


def test_question_from_build_waits_then_answer_continues(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "change the colour")
    script.append({"kind": "triage", "data": {"title": "Colour"}})
    e.chat_step(); e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "half.txt").write_text("wip"),
                   "data": {"reply": "Blue or green?", "finished": False}})
    e.build_step()
    t = db.thread(tid)
    assert t["state"] == "waiting" and t["stashed"] == 1
    assert not (repo / "half.txt").exists()                # stashed out of the way of other builds

    e.add_message(tid, "green", now=True)
    assert db.thread(tid)["state"] == "triage"                # submitted for build: checked first
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    assert db.thread(tid)["state"] == "queued" and db.thread(tid)["now"] == 1
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = green\n"),
                   "data": {"reply": "Green", "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "done"
    assert sh(repo, "git", "show", "--name-only", "--format=", "HEAD").split() == ["app.txt", "half.txt"]


def test_related_ticket_stays_its_own_and_dependent_work_is_held(setup):
    e, repo, origin, script = setup
    a = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(a)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue, from the palette file", "review_point": "Looks blue"}})
    e.build_step()

    # B builds on A's line and needs no review; A isn't approved, so B can't go to main alone.
    b = e.new_ticket("demo", "label the colour")
    script.append({"kind": "triage", "data": {"title": "Label"}})
    e.chat_step(); e.run_now(b)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue  # label\n"),
                   "data": {"reply": "Labelled", "review_point": None}})
    e.build_step()
    res = e.finish_review("demo")
    assert res["moved"] == [] and b in res["held"]

    # A ticket about A is a thread of its own; A is untouched, and the new one's first run is given A's conversation.
    a_before = db.thread(a)
    c = e.new_ticket("demo", "the blue is too dark")
    script.append({"kind": "triage", "data": {"title": "Lighter blue", "kind": "build", "related": [a, 999, c]}})
    e.chat_step()
    t = db.thread(c)
    assert t["state"] == "queued" and t["merged_into"] is None and t["related"] == f"[{a}]"
    assert [m["text"] for m in db.messages(c)] == ["the blue is too dark"]
    assert {k: db.thread(a)[k] for k in ("state", "mode", "review_state", "updated_at")} == \
        {k: a_before[k] for k in ("state", "mode", "review_state", "updated_at")}
    seen = {}
    script.append({"kind": "build", "check": lambda prompt: seen.setdefault("prompt", prompt),
                   "edit": lambda r: (r / "app.txt").write_text("colour = lightblue  # label\n"),
                   "data": {"reply": "Lighter", "review_point": "Lighter blue"}})
    e.run_now(c); e.build_step()
    assert "Earlier threads that may be related" in seen["prompt"]
    assert f"#{a}: Blue" in seen["prompt"] and "Blue, from the palette file" in seen["prompt"]
    assert db.thread(c)["review_state"] == "open" and db.thread(a)["review_state"] == "open"


def test_question_next_to_a_queued_build_leaves_it_queued(setup):
    """A question sorted as related to a queued build once pulled that build back to Plan. Now it's a chat of its own."""
    e, repo, origin, script = setup
    a = e.new_ticket("demo", "clear the report box each time")
    script.append({"kind": "triage", "data": {"title": "Clear report box", "kind": "build"}})
    e.chat_step()
    assert db.thread(a)["state"] == "queued"
    q = e.new_ticket("demo", "can you see the report menu?")
    script.append({"kind": "triage", "data": {"title": "See report menu", "kind": "ask", "related": [a]}})
    seen = {}
    script.append({"kind": "ask", "check": lambda prompt: seen.setdefault("prompt", prompt), "data": {"reply": "Yes."}})
    e.chat_step(); e.chat_step()
    assert (db.thread(a)["state"], db.thread(a)["mode"]) == ("queued", "build")
    assert db.thread(q)["state"] == "waiting" and db.messages(q)[-1]["text"] == "Yes."
    assert "Clear report box" in seen["prompt"]


def test_feedback_notes_become_tickets(setup, monkeypatch):
    e, repo, origin, script = setup
    p = e.cfg.projects["demo"]
    p.feedback = {"url": "http://box"}
    notes = [{"id": 1, "at": "x", "page": "/old", "context": None, "text": "old note", "status": "new"}]
    monkeypatch.setattr(engine, "fetch_feedback", lambda p: notes)
    e.feedback_step()                                      # first look: old notes are not imported
    assert db.threads("project = ?", ("demo",)) == []
    notes.append({"id": 2, "at": "y", "page": "/player", "context": '{"track": "abc"}', "text": "skip is slow",
                  "status": "new"})
    e.feedback_step(); e.feedback_step()
    ts = db.threads("project = ?", ("demo",))
    assert len(ts) == 1 and ts[0]["state"] == "triage" and ts[0]["now"] == 0
    m = db.messages(ts[0]["id"])[0]
    assert m["text"] == "skip is slow" and m["context"]["track"] == "abc" and m["context"]["page"] == "/player"
    notes.append({"id": 3, "at": "z", "page": "/playlist/25", "text": "wrong song", "status": "new",
                  "context": {"playlist_id": 25, "track_id": 701, "position_s": 2297}})   # as the Pi sends it now
    e.feedback_step()
    m = db.messages(db.threads("project = ?", ("demo",))[-1]["id"])[0]
    assert m["context"]["position_s"] == 2297 and m["context"]["track_id"] == 701


def test_feedback_tickets_carry_the_log_around_the_note(setup, monkeypatch, tmp_path):
    e, repo, origin, script = setup
    p = e.cfg.projects["demo"]
    p.feedback = {"url": "http://box"}
    p.feedback_log = 'echo "the log at $IDLE_FEEDBACK_AT"; head -c 10000 /dev/zero | tr "\\0" x; echo'
    notes = []
    monkeypatch.setattr(engine, "fetch_feedback", lambda p: notes)
    e.feedback_step()
    notes.append({"id": 1, "at": "2026-12-17 11:33:06", "page": "/", "context": {}, "text": "wrong song"})
    notes.append({"id": 2, "at": "2026-12-17 11:40:00; touch " + str(tmp_path / "pwned"), "page": "/", "context": {},
                  "text": "odd time"})
    e.feedback_step()
    first, second = (db.messages(t["id"])[0] for t in db.threads("project = ?", ("demo",)))
    stored = engine.attachments_dir("demo") / first["attachments"][0]
    assert stored.read_text() == "the log at 2026-12-17 11:33:06\n" + "x" * 10000 + "\n"   # all of it
    assert second["attachments"] == [] and not (tmp_path / "pwned").exists()   # not a plain time: no command at all


def test_enter_waits_for_tonight_and_ctrl_enter_runs_now(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: False)
    tid = e.new_ticket("demo", "what colour is it?", now=True)
    script.append({"kind": "triage", "data": {"title": "Colour?"},           # sorting is told it's a Build now
                   "check": lambda prompt: assert_in("I sent it with Build now", prompt)})
    e.chat_step()
    script.append({"kind": "build", "data": {"ask": "Say what colour it is", "reply": "It's red.",
                                             "finished": True, "review_point": None}})
    assert e.build_step()
    t = db.thread(tid)
    last = db.messages(tid)[-1]
    assert t["state"] == "waiting" and t["now"] == 0 and last["text"] == "It's red."
    assert t["ask"] == "Say what colour it is"
    assert sh(repo, "git", "log", "--oneline").count("\n") == 0      # an answer: nothing committed

    e.add_message(tid, "make it blue")                                  # Enter: tonight
    assert db.thread(tid)["ask"] == "make it blue"                      # in my words until the run sums it up
    script.append({"kind": "triage", "data": {"kind": "build"}})        # checked: enough to build
    e.chat_step()
    assert db.thread(tid)["state"] == "queued" and not e.build_step()
    e.run_now(tid)                                                      # the ⚡ on the card
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue now.", "finished": True, "review_point": "It looks blue"}})
    assert e.build_step()
    assert db.thread(tid)["state"] == "done" and [i["id"] for i in e.review_items()] == [tid]   # closed itself


def test_new_ticket_sent_with_build_now(setup, monkeypatch):
    """Holding send on a new ticket: built straight after sorting, day or night. A question is still a Plan chat, and
    the 'now' doesn't stay on it."""
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: False)
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    assert (db.thread(tid)["state"], db.thread(tid)["now"]) == ("queued", 1)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue now.", "finished": True, "review_point": None}})
    assert e.build_step() and db.thread(tid)["state"] == "done"

    q = e.new_ticket("demo", "why is it blue?", now=True)
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Why blue"}})
    e.chat_step()
    assert (db.thread(q)["state"], db.thread(q)["mode"], db.thread(q)["now"]) == ("discussing", "ask", 0)


def test_ask_mode_answers_straight_away_then_build_sends_it(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: False)
    tid = e.new_ticket("demo", "how would we make it themeable?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes", "ask": "Plan themes"}})
    e.chat_step()
    assert db.thread(tid)["state"] == "discussing" and db.thread(tid)["mode"] == "ask"
    script.append({"kind": "ask", "data": {"ask": "Plan themes", "reply": "A colours table in app.txt."}})
    e.chat_step()                                                       # answered now, not tonight
    t = db.thread(tid)
    assert t["state"] == "waiting" and db.messages(tid)[-1]["text"] == "A colours table in app.txt."

    e.add_message(tid, "and dark?")                                     # still asking: answered straight away
    assert db.thread(tid)["state"] == "discussing"
    script.append({"kind": "ask", "data": {"ask": "Add dark too", "reply": "Yes, a second table."}})
    e.chat_step()
    assert db.thread(tid)["state"] == "waiting" and db.thread(tid)["ask"] == "Add dark too"

    e.build_it(tid)                                                     # the Build button: tonight, once checked
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    t = db.thread(tid)
    assert t["state"] == "queued" and t["mode"] == "build" and t["ask"] == "Add dark too" and not e.build_step()
    e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = red\ndark = black\n"),
                   "data": {"reply": "Added a dark table.", "review_point": "Dark looks right"}})
    assert e.build_step()
    assert db.thread(tid)["state"] == "done" and [i["id"] for i in e.review_items()] == [tid]


def test_page_code_is_one_version(setup, tmp_path, monkeypatch):
    """A deploy that changes the files under a running version doesn't change its page, and no cache can mix two (#136)."""
    import re
    import shutil
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    static = tmp_path / "static-copy"
    shutil.copytree(web.STATIC, static)
    monkeypatch.setattr(web, "STATIC", static)
    c = TestClient(web.create_app(e))
    old = (static / "app.js").read_text()
    urls = lambda c: re.findall(r'"(/static/(?:app\.js|style\.css)\?v=\w+)"', c.get("/").text)
    assert len(urls(c)) == 2 and c.get("/").headers["cache-control"] == "no-store"
    assert f'<html data-version="{web.VERSION}" ' in c.get("/").text     # the page knows which version it is
    assert c.get("/api/board").json()["version"] == web.VERSION
    css, js = urls(c)
    (static / "app.js").write_text("// new")
    assert urls(c) == [css, js] and c.get(js).text == old and "immutable" in c.get(js).headers["cache-control"]
    new = TestClient(web.create_app(e))                    # restarted: a new address, and the old one isn't kept
    assert urls(new)[0] == css and urls(new)[1] != js and new.get(urls(new)[1]).text == "// new"
    assert new.get(js).headers["cache-control"] == "no-store"
    fonts = re.findall(r"url\((/static/fonts/[\w.-]+\?v=\w+)\)", new.get(css).text)   # the fonts' addresses too (#187)
    assert len(fonts) == 3 and "url(fonts/" not in new.get(css).text
    for f in fonts:
        r = new.get(f)
        assert r.status_code == 200 and r.content[:4] == b"wOF2" and "immutable" in r.headers["cache-control"]
    assert new.get("/static/fonts/inter.woff2").headers["cache-control"] == "no-store"
    assert new.get("/static/fonts/nope.woff2").status_code == 404


def test_api_request_bodies(setup):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    tid = e.new_ticket("demo", "hi")
    assert c.post(f"/api/threads/{tid}/mode", json={"mode": "ask"}).status_code == 200
    assert db.thread(tid)["mode"] == "ask"
    assert c.post("/api/projects/order", json={"slugs": ["demo"]}).status_code == 200
    db.update_thread(tid, state="waiting", review_point="x", review_state="open")
    assert c.post(f"/api/review/{tid}/comment", json={"text": "not right"}).status_code == 200
    db.update_thread(tid, state="waiting", mode="build")
    assert c.post(f"/api/threads/{tid}/build", json={"now": True}).status_code == 200
    assert db.thread(tid)["state"] == "queued" and db.thread(tid)["now"] == 1


def test_waiting_ticket_back_to_plan(setup):
    """The Plan switch + send on a Waiting ticket: off the queue, back to Open. A cut-off build's work is parked."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step()
    assert c.post(f"/api/threads/{tid}/plan").status_code == 200   # never answered: Plan answers it now
    assert db.thread(tid)["state"] == "discussing"
    script.append({"kind": "ask", "data": {"reply": "Which blue?"}})
    e.chat_step()
    db.update_thread(tid, state="queued", mode="build")
    e.add_message(tid, "and bold", now=True)                  # Build + a message on a waiting ticket: still waiting
    assert db.thread(tid)["state"] == "queued" and db.thread(tid)["now"] == 1

    (repo / "half.txt").write_text("wip")                     # as if a build was cut off
    db.update_thread(tid, resume=1)
    assert c.post(f"/api/threads/{tid}/plan").status_code == 200
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["now"], t["resume"], t["stashed"]) == ("discussing", "ask", 0, 0, 1)  # "and bold" unanswered
    assert not (repo / "half.txt").exists()
    assert c.post(f"/api/threads/{tid}/plan").status_code == 409   # only from the queue


def test_sorting_decides_chat_or_build(setup):
    """A new ticket sits in Open while it's sorted. A question or idea becomes a chat, answered straight away; only a
    clear instruction moves to Queued."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    q = c.post("/api/tickets", data={"project": "demo", "text": "what about multi timers on the ui"}).json()["id"]
    b = c.post("/api/tickets", data={"project": "demo", "text": "make the start button twice as big"}).json()["id"]
    col = c.get("/api/board").json()["projects"][0]
    assert {t["id"] for t in col["answered"]} == {q, b} and not col["pending"]

    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Multiple timers"}})
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Bigger Start button"}})
    script.append({"kind": "ask", "data": {"reply": "Tabs or a list?"}})
    e.chat_step(); e.chat_step(); e.chat_step()
    assert (db.thread(q)["state"], db.messages(q)[-1]["text"]) == ("waiting", "Tabs or a list?")
    col = c.get("/api/board").json()["projects"][0]
    assert [t["id"] for t in col["answered"]] == [q] and [t["id"] for t in col["pending"]] == [b]


def test_review_comment_is_checked_once(setup):
    """A review comment arrives like a ticket: enough to go on, queued; not enough, back to Open with its question."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    db.update_thread(tid, state="done", review_point="It looks blue", review_state="open")
    e.review_comment(tid, "the wrong blue")
    assert db.thread(tid)["state"] == "triage"
    script.append({"kind": "triage", "data": {"kind": "ask", "question": "Which blue: navy or sky?"}})
    e.chat_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["title"]) == ("waiting", "ask", "Blue")
    assert db.messages(tid)[-1]["text"] == "Which blue: navy or sky?"

    e.review_comment(tid, "sky blue, #87ceeb")
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    assert db.thread(tid)["state"] == "queued"


def test_build_without_enough_is_knocked_back_to_open(setup):
    """Build in Open goes through the same check: not enough to go on, back to Open with what it needs."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "how could we theme it?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes"}})
    script.append({"kind": "ask", "data": {"reply": "A colours table. Which colours?"}})
    e.chat_step(); e.chat_step()
    e.build_it(tid, now=True)
    assert db.thread(tid)["state"] == "triage"
    from fastapi.testclient import TestClient
    from idle_code import web
    col = TestClient(web.create_app(e)).get("/api/board").json()["projects"][0]
    assert [t["id"] for t in col["pending"]] == [tid]                   # checked on the Queued side
    script.append({"kind": "triage", "data": {"kind": "ask", "question": "Which colours should the theme have?"}})
    e.chat_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["now"], t["title"]) == ("waiting", "ask", 0, "Themes")
    assert db.messages(tid)[-1]["text"] == "Which colours should the theme have?"


def takes_in(kw):
    """The run takes in everything it has been sent so far, as Claude Code does at its next step."""
    kw["inbox"].given = list(kw["inbox"].sent.values())


def test_messages_sent_while_it_answers_get_one_reply(setup):
    e, repo, origin, script = setup
    tid = plan_chat(e, script)
    e.add_message(tid, "or green?")
    seen = {}

    def more(kw):
        e.add_message(tid, "or red?")
        e.add_message(tid, "what about the text?", attachments=[("a.txt", b"x")])
        seen["passed on"] = [m for m in kw["inbox"].lines]
        takes_in(kw)
        e.add_message(tid, "too late")                                # it was just closing: not taken in
    script.append({"kind": "ask", "kw": more, "data": {"reply": "Red, white text."}, "session": "s2"})
    e.chat_step()
    assert len(seen["passed on"]) == 2 and "or red?" in seen["passed on"][0] and "a.txt" in seen["passed on"][1]
    assert [m["text"] for m in db.unseen_messages(tid)] == ["too late"] and db.thread(tid)["state"] == "discussing"
    assert tid not in e.inboxes
    script.append({"kind": "ask", "check": lambda pr: seen.update(prompt=pr), "data": {"reply": "ok"}, "session": "s3"})
    e.chat_step()
    assert "too late" in seen["prompt"] and "or red?" not in seen["prompt"]
    assert db.thread(tid)["state"] == "waiting"
    mine = {m["text"]: m for m in db.messages(tid)}
    assert mine["or red?"]["given_session"] == mine["or green?"]["given_session"] == "s1"    # an edit goes back to before both


def test_messages_sent_to_an_answer_i_stop_are_kept(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(e, "_kill", lambda name: None)
    tid = plan_chat(e, script)
    e.add_message(tid, "or green?")

    def more(kw):
        e.add_message(tid, "or red?")
        takes_in(kw)
        e.stop(tid)
    script.append({"kind": "ask", "kw": more, "killed": True})
    e.chat_step()
    assert [m["text"] for m in db.unseen_messages(tid)] == ["or green?", "or red?"]
    assert db.thread(tid)["state"] == "waiting"


def test_message_sent_while_building_is_part_of_that_build(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()

    def more(kw):
        e.add_message(tid, "and make it bold too")
        takes_in(kw)
    script.append({"kind": "build", "kw": more, "edit": lambda r: (r / "app.txt").write_text("colour = blue, bold\n"),
                   "data": {"reply": "Blue and bold.", "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "done" and not db.unseen_messages(tid) and not script


def test_message_sent_while_a_deploy_fails_goes_to_the_run_that_fixes_it(setup, monkeypatch):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    results = [(False, "no such colour"), (True, "")]

    def deploy(p, sha):
        ok = results.pop(0)
        if not ok[0]:
            e.add_message(tid, "and bold")
        return ok
    monkeypatch.setattr(engine.gitops, "deploy", deploy)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = bleu\n"), "data": {"reply": "Blue."}})
    seen = {}

    def fix(kw):
        seen["sent"] = "".join(kw["inbox"].lines)
        takes_in(kw)
    script.append({"kind": "build", "kw": fix, "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue and bold."}})
    e.build_step()
    assert "and bold" in seen["sent"] and db.thread(tid)["state"] == "done" and not db.unseen_messages(tid)


def test_message_sent_while_it_is_checked_is_checked_with_the_rest(setup):
    e, repo, origin, script = setup
    tid = plan_chat(e, script)
    e.build_it(tid)
    n = len(db.messages(tid))
    script.append({"kind": "triage", "check": lambda pr: e.add_message(tid, "navy, that is"),
                   "data": {"kind": "ask", "question": "Which blue?"}})
    script.append({"kind": "triage", "check": lambda pr: assert_in("navy, that is", pr), "data": {"kind": "build"}})
    e.chat_step()
    assert db.thread(tid)["state"] == "triage" and len(db.messages(tid)) == n + 1       # the question isn't asked
    e.chat_step()
    assert db.thread(tid)["state"] == "queued"


def test_message_a_build_no_longer_takes_in_gets_its_own_run(setup, monkeypatch):
    """One that arrives as a build is ending isn't lost."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()

    def edit(r):
        (r / "app.txt").write_text("colour = blue\n")
        e.add_message(tid, "and make it bold too")                     # arrives mid-run
    script.append({"kind": "build", "edit": edit, "data": {"reply": "Blue.", "review_point": None}})
    e.build_step()
    t = db.thread(tid)
    assert t["state"] == "queued", t["state"]                           # goes again for the addition
    assert [m["text"] for m in db.unseen_messages(tid)] == ["and make it bold too"]


def test_runs_say_which_mode_when_the_session_was_the_other_one(setup):
    """A build that continues a Plan chat's session is told it's a build (and which block to end with), and the other
    way round, so a review point isn't lost and a Plan answer doesn't try to build."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "how could we theme it?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes"}})
    script.append({"kind": "ask", "session": "s1", "data": {"reply": "A colours table."}})
    e.chat_step(); e.chat_step()
    e.build_it(tid, now=True)
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    assert (db.thread(tid)["state"], db.thread(tid)["now"]) == ("queued", 1)     # held send: still now after the check
    script.append({"kind": "build", "check": lambda pr: assert_in(engine.BUILD_NOW, pr),
                   "edit": lambda r: (r / "app.txt").write_text("colour = red\ntheme = 1\n"),
                   "data": {"reply": "Themed.", "finished": True, "review_point": "Themes look right"}})
    e.build_step()
    assert db.thread(tid)["review_point"] == "Themes look right"
    e.add_message(tid, "x")                                          # back to Plan: told it's a Plan run
    db.update_thread(tid, mode="ask", state="discussing")
    script.append({"kind": "ask", "check": lambda pr: assert_in(engine.PLAN_NOW, pr), "data": {"reply": "ok"}})
    e.chat_step()


def assert_in(part, whole):
    assert part in whole


def test_rolled_back_change_goes_back_to_its_thread(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue", "size": "S", "related": []}})
    e.chat_step()
    e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Now blue", "finished": True, "review_point": None}})
    e.build_step()
    bad = sh(repo, "git", "rev-parse", "HEAD")
    engine.ROLLED_BACK.write_text(f"{bad} {'a' * 40}\n")
    engine.ROLLED_BACK.with_suffix(".log").write_text("ImportError: boom\n")
    e.report_rollback()
    t = db.thread(tid)
    assert t["state"] == "queued" and t["now"] == 1
    assert "ImportError: boom" in db.messages(tid)[-1]["text"]
    assert not engine.ROLLED_BACK.exists()


def test_report_lodges_a_ticket_on_idle_code_with_the_conversation(setup):
    e, repo, origin, script = setup
    e.cfg.projects["idle-code"] = config.Project(slug="idle-code", short="ic", path=repo, network="none")
    e.cfg.reports = "idle-code"
    db.init(["demo", "idle-code"])
    tid = e.new_ticket("demo", "why is it red?")
    script.append({"kind": "triage", "data": {"title": "Why red", "kind": "ask"}})
    script.append({"kind": "ask", "data": {"reply": "Because app.txt says so."}})
    e.chat_step(); e.chat_step()
    runs = engine.thread_runs(db.thread(tid))
    assert [r["kind"] for r in runs] == ["triage", "ask"]
    for r in runs:                                         # the fake runs write no logs: make them
        Path(r["log"]).parent.mkdir(parents=True, exist_ok=True)
        Path(r["log"]).write_text('{"type": "system", "prompt": "x"}\n' * (3 if r["kind"] == "ask" else 1))

    rid = e.report(tid, "it should have looked at the git log first")
    t = db.thread(rid)
    assert t["project"] == "idle-code" and t["state"] == "triage"
    m = db.messages(rid)[0]
    assert m["text"].startswith(f'Report on demo #{tid} "Why red": it should have looked')
    assert m["context"] == {"report_of": f"demo #{tid}"}
    names = [a.split("/")[-1] for a in m["attachments"]]
    assert names == [f"thread-{tid}.md", f"run-{runs[1]['id']}.jsonl", f"run-{runs[0]['id']}.jsonl"]   # newest log first
    transcript = (engine.attachments_dir("idle-code") / m["attachments"][0]).read_text()
    assert "why is it red?" in transcript and "Because app.txt says so." in transcript and "| ask |" in transcript
    assert "a report on the conversation" in engine.fmt_messages([m])   # told apart from a feedback-box note


def test_report_logs_stay_within_budget(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(engine, "REPORT_LOG_MAX", 100)
    monkeypatch.setattr(engine, "REPORT_LOGS_MAX", 400)   # a cut log is ~170 bytes with its marker
    tid = e.new_ticket("demo", "hello")
    for i in range(4):
        run = db.start_run("demo", "ask", tid, "opus", None, None, "")
        f = config.DATA_DIR / "logs" / f"budget-{run}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"start{i}" + "x" * 500 + "end\n")
        with db.connect() as c:
            c.execute("UPDATE runs SET log = ? WHERE id = ?", (str(f), run))
    logs = engine.report_logs(db.thread(tid))
    assert len(logs) == 2                                  # the two newest; the rest don't fit
    assert logs[0][1].startswith(b"start3") and logs[0][1].endswith(b"end\n") and b"(cut:" in logs[0][1]


def test_report_api(setup):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    e.cfg.reports = "idle-code"
    c = TestClient(web.create_app(e))
    tid = e.new_ticket("demo", "hi")
    assert c.get("/api/board").json()["reports"] is None                     # no idle-code project: no Report
    assert c.post(f"/api/threads/{tid}/report", json={"text": "bad"}).status_code == 409
    e.cfg.projects["idle-code"] = config.Project(slug="idle-code", short="ic", path=repo, network="none")
    assert c.get("/api/board").json()["reports"] == "idle-code"
    assert c.post(f"/api/threads/{tid}/report", json={"text": "  "}).status_code == 400
    r = c.post(f"/api/threads/{tid}/report", json={"text": "bad"}).json()
    assert r["project"] == "idle-code" and db.thread(r["id"])["project"] == "idle-code"


def test_report_is_always_a_chat_of_its_own(setup):
    """A report names the chat it came from; sorting once joined it straight back into that chat. It never joins."""
    e, repo, origin, script = setup
    e.cfg.projects["idle-code"] = config.Project(slug="idle-code", short="ic", path=repo, network="none")
    e.cfg.reports = "idle-code"
    db.init(["demo", "idle-code"])
    feature = e.new_ticket("idle-code", "skill-like multi-stage tooling?")
    script.append({"kind": "triage", "data": {"title": "Skill-like multi-stage tooling", "kind": "ask"}})
    script.append({"kind": "ask", "data": {"reply": "Could do."}})
    e.chat_step(); e.chat_step()
    before = [m["id"] for m in db.messages(feature)]

    rid = e.report(feature, "the replies are far too long")
    seen = {}
    script.append({"kind": "triage", "check": lambda prompt: seen.setdefault("prompt", prompt),
                   "data": {"related": [feature], "kind": "ask", "title": "Replies too long"}})
    script.append({"kind": "ask", "data": {"reply": "Looking at it."}})
    e.chat_step()
    r = db.thread(rid)
    assert r["state"] != "merged" and r["title"] == "Replies too long" and r["project"] == "idle-code"
    assert r["related"] is None                                              # a report carries its chat already
    assert [m["id"] for m in db.messages(feature)] == before                 # the reported chat is untouched
    assert f"#{feature}" not in seen["prompt"].split("Recent threads")[1]     # sorting isn't offered it
    e.chat_step()
    assert db.messages(rid)[-1]["text"] == "Looking at it."


def test_idle_code_runs_can_look_up_chats(monkeypatch, tmp_path):
    """Runs on idle-code itself get /idle/chats.db (threads, messages, commits, runs; not kv) and are told about it;
    other projects' runs get nothing."""
    import json
    import sqlite3
    db.path().unlink(missing_ok=True)
    db.init(["demo", "idle-code"])
    tid = db.new_thread("demo", "waiting", "Tea")
    db.add_message(tid, "me", "replies are too long")
    db.kv_set("secret-ish", "x")
    cfg = config.load(config.REPO / "config.example.toml")
    monkeypatch.setattr(claude, "token", lambda cfg: "t")
    seen = {}

    class FakeDocker:
        def __init__(self, cmd, stdout, **kw):
            run_dir = Path(next(a for a in cmd if a.endswith(":/idle:ro"))[:-len(":/idle:ro")])
            seen["files"] = sorted(f.name for f in run_dir.iterdir())
            seen["system"] = (run_dir / "system.md").read_text()
            if (run_dir / "chats.db").exists():
                c = sqlite3.connect(f"file:{run_dir / 'chats.db'}?mode=ro", uri=True)
                seen["tables"] = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                seen["messages"] = [r[0] for r in c.execute("SELECT text FROM messages")]
                c.close()
            stdout.write(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok",
                                     "session_id": "s"}) + "\n")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(claude.subprocess, "Popen", FakeDocker)
    for slug in ("idle-code", "music-hunter"):
        p = config.Project(slug=slug, short="x", path=tmp_path, network="none")
        assert claude.run(cfg, p, kind="ask", prompt="hi", system="sys", model="opus",
                          log_path=tmp_path / f"{slug}.jsonl").ok
        seen[slug] = dict(seen)
    ic, mh = seen["idle-code"], seen["music-hunter"]
    assert ic["files"] == ["chats.db", "prompt.md", "system.md"]              # one plain file: no -wal / -shm
    assert ic["tables"] == {"threads", "messages", "commits", "runs"} and ic["messages"] == ["replies are too long"]
    assert "/idle/chats.db" in ic["system"]
    assert mh["files"] == ["prompt.md", "system.md"] and "chats.db" not in mh["system"]


def test_transcript_summary_one_line_and_related_capped(setup, monkeypatch):
    e, repo, origin, script = setup
    a = db.new_thread("demo", "waiting", "Long one")
    db.update_thread(a, summary="First line.\n\nSecond line\n- a list")
    db.add_message(a, "me", "start " + "x" * 5000 + " end")
    assert "- summary: First line. Second line - a list\n" in engine.report_transcript(db.thread(a))
    monkeypatch.setattr(engine, "RELATED_MAX", 1000)
    b = db.new_thread("demo", "triage")
    db.update_thread(b, related=f"[{a}, 12345]")                       # a thread that's gone is skipped
    ctx = engine.related_context(db.thread(b))
    assert "# demo #" in ctx and "(cut)" in ctx and ctx.rstrip().endswith("end") and len(ctx) < 1400


def test_report_merged_into_its_own_chat_is_split_back_out(setup):
    """Before sorting stopped merging, a report was merged into the chat it reports on and the replies went on there
    (#35 into #33). On start the report and everything after it go back to its own ticket; other merges stay."""
    e, repo, origin, script = setup
    db.init(["demo", "idle-code"])
    chat = db.new_thread("idle-code", "waiting", "Skill-like multi-stage tooling")
    db.add_message(chat, "me", "plan some tools")
    db.add_message(chat, "claude", "a long plan")
    db.update_thread(chat, mode="ask", session_id="s-chat")
    early = db.start_run("idle-code", "ask", chat, "opus", None, None, "")
    other = db.new_thread("idle-code")                                         # a plain follow-up merge: left alone
    db.add_message(chat, "me", "a follow-up, not a report")
    db.update_thread(other, state="merged", merged_into=chat)
    rep = db.new_thread("idle-code")
    first = db.add_message(chat, "me", "too long", {"report_of": f"idle-code #{chat}"})
    db.update_thread(rep, state="merged", merged_into=chat)
    db.add_message(chat, "idle", "New message added here (sorted as a follow-up of #%d)." % chat)
    late = db.start_run("idle-code", "ask", chat, "opus", None, None, "")
    db.add_message(chat, "claude", "agreed, shorter")
    db.add_message(chat, "me", "Go ahead and build it")
    db.update_thread(chat, state="queued", mode="build", ask="Shorter replies")

    e.recover()
    c, r = db.thread(chat), db.thread(rep)
    assert [m["text"] for m in db.messages(chat)] == [
        "plan some tools", "a long plan", "a follow-up, not a report", f"Moved the report on this chat, and the replies after it, to #{rep}."]
    assert (c["state"], c["mode"], c["ask"], c["session_id"]) == ("waiting", "ask", None, None)
    moved = db.messages(rep)
    assert moved[0]["id"] == first and [m["text"] for m in moved][1:-1] == [
        "agreed, shorter", "Go ahead and build it"]
    assert moved[-1]["author"] == "idle" and f"#{chat}" in moved[-1]["text"]
    assert (r["state"], r["mode"], r["ask"], r["merged_into"], r["related"], r["session_id"], r["title"]) == (
        "queued", "build", "Shorter replies", None, f"[{chat}]", None, f"Report on #{chat}")
    with db.connect() as conn:
        runs = dict(conn.execute("SELECT id, thread_id FROM runs").fetchall())
    assert runs[early] == chat and runs[late] == rep
    assert db.thread(other)["state"] == "merged"

    e.recover()                                                                # only once
    assert len(db.messages(chat)) == 4 and len(db.messages(rep)) == len(moved)


def test_night_build_ends_with_the_night_and_is_not_a_failure(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: True)
    monkeypatch.setattr(budget, "night_left", lambda *a: 1200.0)       # 07:40
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue", "size": "S", "related": []}})
    e.chat_step()
    seen = {}

    def cut_run(cfg, p, *, kind, timeout_s=None, **kw):
        seen["timeout"] = timeout_s
        return claude.Result(ok=False, timed_out=True, error=f"stopped after {timeout_s // 60} minutes")

    monkeypatch.setattr(claude, "run", cut_run)
    assert e.build_step()
    t = db.thread(tid)
    assert seen["timeout"] == 1200                                       # not the 90-minute run limit
    assert t["state"] == "queued" and t["resume"] == 1 and t["attempts"] == 0
    assert "night ended" in db.messages(tid)[-1]["text"]


def test_removed_project_is_left_alone(setup):
    """A project taken out of the config keeps its threads in the database; they're neither run nor up for review."""
    e, repo, origin, script = setup
    db.init(["demo", "gone"])
    waiting = db.new_thread("gone", "triage")
    db.add_message(waiting, "me", "anything")
    db.update_thread(db.new_thread("gone", "discussing", "Chat"), session_id="x")
    db.update_thread(db.new_thread("gone", "done", "Old"), review_state="open", review_point="Check it")
    assert not e.chat_step()                  # no Claude run (script is empty), no KeyError
    assert e.review_items() == []


# --- Stop and edit (#37) ---------------------------------------------------------------------------------------------

def plan_chat(e, script, text="what colour should it be?"):
    """A new ticket sorted as a Plan chat, and answered: its first answer starts the session s1."""
    tid = e.new_ticket("demo", text)
    script.append({"kind": "triage", "data": {"title": "Colour", "kind": "ask"}})
    script.append({"kind": "ask", "data": {"reply": "Blue?"}, "session": "s1"})
    e.chat_step(); e.chat_step()
    assert db.thread(tid)["state"] == "waiting"
    return tid


def test_stop_a_plan_answer_as_if_it_never_ran(setup, monkeypatch):
    e, repo, origin, script = setup
    killed = []
    monkeypatch.setattr(e, "_kill", killed.append)
    tid = plan_chat(e, script)
    e.add_message(tid, "or green?")
    script.append({"kind": "ask", "check": lambda prompt: e.stop(tid), "killed": True, "session": "s2"})
    e.chat_step()
    t = db.thread(tid)
    assert killed == ["idle-dm-ask-test"] and tid not in e.running
    assert t["state"] == "waiting" and t["session_id"] == "s1" and tid not in e.backoff   # the copy it ran in is dropped
    assert db.messages(tid)[-1]["text"] == "Stopped."
    assert [m["text"] for m in db.unseen_messages(tid)] == ["or green?"]                 # goes with my next message
    assert db.runs(1)[0]["outcome"] == "stopped"

    seen = {}
    e.add_message(tid, "actually, red")
    script.append({"kind": "ask", "check": lambda prompt: seen.setdefault("prompt", prompt),
                   "kw": lambda kw: seen.setdefault("kw", kw), "data": {"reply": "Red."}, "session": "s3"})
    e.chat_step()
    assert "or green?" in seen["prompt"] and "actually, red" in seen["prompt"]
    assert seen["kw"]["session_id"] == "s1" and seen["kw"]["fork"] is True              # each answer in a copy
    assert db.thread(tid)["session_id"] == "s3"


def test_stop_shows_straight_away_while_the_run_winds_up(setup, monkeypatch):
    """The page shows Stop's outcome at once: the thread changes when I press it, not when the container has gone."""
    e, repo, origin, script = setup
    killed = []
    monkeypatch.setattr(e, "_kill", killed.append)
    tid = plan_chat(e, script)
    e.add_message(tid, "or green?")
    seen = {}

    def press_stop(prompt):
        e.stop(tid)
        t = db.thread(tid)
        seen.update(state=t["state"], last=db.messages(tid)[-1]["text"], running=tid in e.running)

    script.append({"kind": "ask", "check": press_stop, "data": {"reply": "Green."}, "session": "s2"})  # finished anyway
    e.chat_step()
    assert seen == {"state": "waiting", "last": "Stopped.", "running": False}
    t = db.thread(tid)
    assert t["state"] == "waiting" and t["session_id"] == "s1" and db.messages(tid)[-1]["text"] == "Stopped."


def test_stop_needs_something_running(setup):
    e, repo, origin, script = setup
    tid = plan_chat(e, script)
    with pytest.raises(ValueError):
        e.stop(tid)


def test_edit_goes_back_to_the_session_from_before_the_message(setup):
    e, repo, origin, script = setup
    tid = plan_chat(e, script)
    e.add_message(tid, "green then")
    script.append({"kind": "ask", "data": {"reply": "Green it is."}, "session": "s2"})
    e.chat_step()
    e.add_message(tid, "darker")
    script.append({"kind": "ask", "data": {"reply": "Darker green."}, "session": "s3"})
    e.chat_step()
    mine = {m["text"]: m["id"] for m in db.messages(tid) if m["author"] == "me"}
    assert editable(tid) == set(mine.values())

    e.edit_message(tid, mine["green then"], "red then")
    t = db.thread(tid)
    assert [m["text"] for m in db.messages(tid)][-2:] == ["Blue?", "red then"]        # what came after it is gone
    assert t["state"] == "discussing" and t["session_id"] == "s1" and t["ask"] == "red then"
    seen = {}
    script.append({"kind": "ask", "check": lambda prompt: seen.setdefault("prompt", prompt),
                   "kw": lambda kw: seen.setdefault("kw", kw), "data": {"reply": "Red it is."}, "session": "s4"})
    e.chat_step()
    assert "red then" in seen["prompt"] and "darker" not in seen["prompt"] and "green" not in seen["prompt"]
    assert seen["kw"]["session_id"] == "s1"

    # The first message: back to no session at all, so the whole (edited) chat is given again.
    e.edit_message(tid, mine["what colour should it be?"], "what shade of blue?")
    assert db.thread(tid)["session_id"] is None and len(db.messages(tid)) == 1
    script.append({"kind": "ask", "check": lambda prompt: seen.update(prompt=prompt),
                   "kw": lambda kw: seen.update(kw=kw), "data": {"reply": "Navy."}, "session": "s5"})
    e.chat_step()
    assert seen["prompt"].startswith(f"Thread #{tid}: Colour") and "what shade of blue?" in seen["prompt"]
    assert seen["kw"]["session_id"] is None


def test_edit_while_it_answers_throws_the_answer_away(setup, monkeypatch):
    e, repo, origin, script = setup
    killed = []
    monkeypatch.setattr(e, "_kill", killed.append)
    tid = plan_chat(e, script)
    e.add_message(tid, "green then")
    mid = db.messages(tid)[-1]["id"]
    script.append({"kind": "ask", "check": lambda prompt: e.edit_message(tid, mid, "red then"),
                   "killed": True, "session": "s2"})
    e.chat_step()
    t = db.thread(tid)
    assert killed and t["state"] == "discussing" and t["session_id"] == "s1"
    assert [m["text"] for m in db.messages(tid)][-1] == "red then"                     # no "Stopped." note
    script.append({"kind": "ask", "data": {"reply": "Red it is."}, "session": "s3"})
    e.chat_step()
    assert db.messages(tid)[-1]["text"] == "Red it is." and db.thread(tid)["state"] == "waiting"


def test_only_plan_messages_since_the_last_build_can_be_edited(setup):
    e, repo, origin, script = setup
    tid = plan_chat(e, script)
    first = db.messages(tid)[0]["id"]
    db.update_thread(tid, mode="build")
    assert editable(tid) == set()                                                       # Build: no editing
    db.start_run("demo", "build", tid, "m", None, None, "")
    db.update_thread(tid, mode="ask", state="waiting")
    e.add_message(tid, "now make it bigger")
    later = db.messages(tid)[-1]["id"]
    assert editable(tid) == {later}
    with pytest.raises(ValueError):
        e.edit_message(tid, first, "something else")


def test_stop_a_build_puts_its_work_aside_and_it_carries_on_from_it(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(e, "_kill", lambda name: None)
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "half.txt").write_text("wip"),
                   "check": lambda prompt: e.stop(tid), "killed": True, "session": "b1"})
    e.build_step()
    t = db.thread(tid)
    assert t["state"] == "waiting" and t["stashed"] == 1 and t["attempts"] == 0 and t["now"] == 0
    assert not (repo / "half.txt").exists()
    assert [m["text"] for m in db.messages(tid)][-2:] == ["Stopped.", "The work so far is put aside, and comes back "
                                                                      "when it builds again."]

    e.add_message(tid, "use navy", now=True)
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    seen = {}
    script.append({"kind": "build", "check": lambda prompt: seen.update(prompt=prompt, half=(repo / "half.txt").exists()),
                   "edit": lambda r: (r / "app.txt").write_text("colour = navy\n"),
                   "data": {"reply": "Navy", "review_point": None}})
    e.build_step()
    assert seen["half"] and engine.STOPPED_NOTE in seen["prompt"] and "use navy" in seen["prompt"]
    assert db.thread(tid)["state"] == "done"


def test_stop_and_edit_api(setup):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    tid = plan_chat(e, script)
    mid = db.messages(tid)[0]["id"]
    assert c.post(f"/api/threads/{tid}/stop").status_code == 409                     # nothing running
    item = c.get("/api/board").json()["projects"][0]["answered"][0]
    assert item["running"] is False and item["messages"][0]["editable"] is True
    assert item["messages"][1]["editable"] is False                                    # Claude's
    assert c.post(f"/api/threads/{tid}/messages/{mid}/edit", json={"text": " "}).status_code == 400
    assert c.post(f"/api/threads/{tid}/messages/{mid}/edit", json={"text": "navy?"}).status_code == 200
    assert db.messages(tid)[0]["text"] == "navy?" and db.thread(tid)["state"] == "discussing"
    e.running[tid] = ("idle-dm-ask-x", "ask")
    assert c.get("/api/board").json()["projects"][0]["answered"][0]["running"] is True


def editable(tid):
    return engine.editable(db.thread(tid), db.messages(tid))


def test_unread_until_the_chat_is_seen(setup):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    item = lambda: next(t for p in c.get("/api/board").json()["projects"] for t in p["answered"] + p["pending"])
    tid = e.new_ticket("demo", "why is it red?")
    assert not item()["unread"]                            # only my words so far
    db.add_message(tid, "claude", "Because app.txt says so.")
    for state in ("triage", "discussing", "queued", "building"):
        db.update_thread(tid, state=state)
        assert not item()["unread"]                        # not until it's answered and waiting on me
    db.update_thread(tid, state="waiting")
    assert item()["unread"]
    upto = item()["messages"][-1]["id"]
    assert c.post(f"/api/threads/{tid}/read", json={"upto": upto}).json() == {"ok": True}
    assert not item()["unread"]
    c.post(f"/api/threads/{tid}/read", json={"upto": 0})   # an older page never takes it back
    assert not item()["unread"]
    db.add_message(tid, "me", "and blue?")
    assert not item()["unread"]
    db.add_message(tid, "idle", "Build stopped before finishing.")
    assert item()["unread"]


def test_existing_threads_start_read(setup):
    tid = db.new_thread("demo")
    db.add_message(tid, "claude", "old reply")
    with db.connect() as c:
        c.execute("ALTER TABLE threads DROP COLUMN read_upto")
    db.init(["demo"])
    assert db.thread(tid)["read_upto"] == db.messages(tid)[-1]["id"]


def test_build_while_a_plan_answer_is_coming_drops_it_and_builds(setup, monkeypatch):
    """#40: a Plan question, then Build (switch + send) before it's answered: the answer is killed and thrown away,
    and the ticket goes to be built with the question as well, instead of the build being answered as Plan."""
    e, repo, origin, script = setup
    killed = []
    monkeypatch.setattr(e, "_kill", killed.append)
    tid = plan_chat(e, script)
    e.add_message(tid, "and no numbers")

    def build_now(prompt):
        e.set_mode(tid, "build")
        e.build_it(tid, now=True)
    script.append({"kind": "ask", "check": build_now, "killed": True, "session": "s2"})
    e.chat_step()
    t = db.thread(tid)
    assert killed == ["idle-dm-ask-test"] and (t["state"], t["mode"], t["now"]) == ("triage", "build", 1)
    assert t["session_id"] == "s1" and db.runs(1)[0]["outcome"] == "stopped"
    assert [m["author"] for m in db.messages(tid)][-3:] == ["me", "me", "idle"]          # no Plan reply, no "Stopped."
    assert [m["text"] for m in db.unseen_messages(tid)] == ["and no numbers", "Go ahead and build it, as we discussed."]

    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()
    seen = {}
    script.append({"kind": "build", "check": lambda prompt: seen.setdefault("prompt", prompt),
                   "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue, no numbers.", "review_point": None}})
    assert e.build_step()
    assert "and no numbers" in seen["prompt"] and "build it" in seen["prompt"]


def test_build_sent_before_the_plan_answer_starts_needs_no_kill(setup, monkeypatch):
    e, repo, origin, script = setup
    killed = []
    monkeypatch.setattr(e, "_kill", killed.append)
    tid = plan_chat(e, script)
    e.add_message(tid, "and no numbers")                     # discussing, not picked up yet
    e.set_mode(tid, "build")
    e.add_message(tid, "build it with that")
    t = db.thread(tid)
    assert not killed and (t["state"], t["mode"]) == ("triage", "build")
    assert db.messages(tid)[-1]["text"] == "build it with that"                          # no note: nothing was cut


def test_complete_lists_the_last_24_hours(setup, monkeypatch):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    col = lambda: c.get("/api/board").json()["projects"][0]
    ids = lambda k: [t["id"] for t in col()[k]]
    a, b, w = [db.new_thread("demo", state="waiting", title=x) for x in "abw"]
    start = db.now()
    monkeypatch.setattr(db, "now", lambda: start)
    e.close(a)
    monkeypatch.setattr(db, "now", lambda: start + 3600)
    e.close(b)
    assert ids("complete") == [b, a] and ids("answered") == [w] and not ids("pending")

    # A review tick later on doesn't make it newly complete.
    monkeypatch.setattr(db, "now", lambda: start + 86400 + 60)
    db.update_thread(a, review_state="passed")
    assert ids("complete") == [b]

    # Writing in one opens it again.
    db.update_thread(b, mode="ask")
    e.add_message(b, "one more thing")
    assert not ids("complete") and b in ids("answered") and db.thread(b)["done_at"] is None


def test_done_at_is_filled_in_for_an_older_database(setup):
    tid = db.new_thread("demo", state="waiting", title="old")
    db.add_message(tid, "claude", "Done.")
    db.update_thread(tid, state="done")
    said = db.messages(tid)[-1]["created_at"]
    db.update_thread(tid, review_state="released")
    with db.connect() as c:
        c.execute("ALTER TABLE threads DROP COLUMN done_at")
    db.init(["demo"])
    assert db.thread(tid)["done_at"] == said


def test_dragging_orders_both_lists_and_the_builds(setup, monkeypatch):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    q = [db.new_thread("demo", state="queued", title=f"Q{i}") for i in range(3)]
    o = [db.new_thread("demo", state="waiting", title=f"O{i}") for i in range(3)]
    for i, t in enumerate(o):                                  # O2 is the latest activity
        db.update_thread(t, ask="x")
    col = lambda: c.get("/api/board").json()["projects"][0]
    ids = lambda k: [t["id"] for t in col()[k]]
    assert ids("pending") == q and ids("answered") == o[::-1]

    # Queued: Q2 dragged to the top, then Q0 between Q2 and Q1. That's the order they're built in.
    c.post(f"/api/threads/{q[2]}/place", json={"above": None, "below": q[0]})
    c.post(f"/api/threads/{q[0]}/place", json={"above": q[2], "below": q[1]})
    assert ids("pending") == [q[2], q[0], q[1]]
    monkeypatch.setattr(budget, "in_night", lambda cfg: True)
    assert e.next_build()["id"] == q[2]

    # Open: O0 dragged to the top stays there; one not dragged still rises when something happens in it.
    c.post(f"/api/threads/{o[0]}/place", json={"above": None, "below": o[2]})
    assert ids("answered") == [o[0], o[2], o[1]]
    later = db.now() + 60
    monkeypatch.setattr(db, "now", lambda: later)
    db.update_thread(o[1], ask="new")
    assert ids("answered") == [o[1], o[0], o[2]]
    db.update_thread(o[0], ask="new too")                    # dragged: stays where I put it
    assert ids("answered") == [o[1], o[0], o[2]]

    # Into the other list: a queued one goes to the end of the queue; one going back to Open is at the top.
    db.update_thread(o[0], state="queued")
    assert ids("pending") == [q[2], q[0], q[1], o[0]]
    db.update_thread(q[2], state="waiting")
    assert ids("answered")[0] == q[2]
    assert ids("pending") == [q[0], q[1], o[0]]
    db.update_thread(q[0], state="building")                 # still the queue: keeps its place (and runs on top)
    db.update_thread(q[0], state="queued", resume=1)
    assert db.thread(q[0])["position"] is not None and ids("pending")[0] == q[0]


def test_new_ticket_sorted_into_queue_joins_the_end(setup):
    e, repo, origin, script = setup
    first = db.new_thread("demo", state="queued", title="First")
    db.place(first, None, None)                              # no neighbours: nothing changes
    tid = e.new_ticket("demo", "make it blue")
    assert db.which_list(db.thread(tid)["state"], db.thread(tid)["title"]) == "open"   # being sorted, in Open
    script.append({"kind": "triage", "data": {"title": "Blue", "size": "S", "related": []}})
    assert e.chat_step()
    # Moved first to the top, then the new one: it still goes after it.
    db.place(first, None, tid)
    keys = sorted(db.threads("state = 'queued'"), key=db.sort_key)
    assert [t["id"] for t in keys] == [first, tid]


def test_review_is_per_project(setup, monkeypatch):
    """The review list, its count and Done are the open tab's project only (#49)."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    other = config.Project(slug="other", short="ot", path=repo, network="none", deploy=[{"run": "true"}], check="true")
    e.cfg.projects["other"] = other
    db.init(["demo", "other"])
    mine = db.new_thread("demo", "done", "Mine")
    db.update_thread(mine, review_state="open", review_point="Blue button")
    theirs = db.new_thread("other", "done", "Theirs")
    db.update_thread(theirs, review_state="open", review_point="Red button")
    c = TestClient(web.create_app(e))
    assert [p["point"] for p in c.get("/api/review/demo").json()["points"]] == ["Blue button"]
    assert [p["point"] for p in c.get("/api/review/other").json()["points"]] == ["Red button"]
    assert c.get("/api/review/nope").status_code == 404
    assert {p["slug"]: p["review"] for p in c.get("/api/board").json()["projects"]} == {"demo": 1, "other": 1}
    done = []
    monkeypatch.setattr(e, "finish_review", lambda slug: done.append(slug) or {"moved": [], "release": ""})
    assert c.post("/api/review/done/demo").status_code == 200
    import time
    for _ in range(50):
        if done:
            break
        time.sleep(0.02)
    assert done == ["demo"]


def test_idle_code_itself_is_always_first(setup, monkeypatch):
    """No tab of its own (the brand opens it): it heads the board and builds first, whatever order the tabs are in."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    e.cfg.reports = "idle-code"
    e.cfg.projects["idle-code"] = config.Project(slug="idle-code", short="ic", path=repo, network="none")
    db.init(["demo", "idle-code"])                           # added after demo: lowest priority in the table
    c = TestClient(web.create_app(e))
    slugs = lambda: [p["slug"] for p in c.get("/api/board").json()["projects"]]
    assert slugs() == ["idle-code", "demo"]
    c.post("/api/projects/order", json={"slugs": ["demo", "idle-code"]})
    assert slugs() == ["idle-code", "demo"]
    demo_t, ic_t = db.new_thread("demo", state="queued", title="D"), db.new_thread("idle-code", state="queued", title="I")
    monkeypatch.setattr(budget, "in_night", lambda cfg: True)
    assert e.next_build()["id"] == ic_t and demo_t < ic_t           # older, but idle-code goes first


def test_checks_and_plan_answers_run_alongside_each_other(setup, monkeypatch):
    """A Plan answer still going doesn't hold up sorting, a check or another Plan answer; each thread has only one
    run at a time."""
    import threading
    e, repo, origin, script = setup
    release, started, lock = threading.Event(), [], threading.Lock()

    def fake_run(cfg, p, *, kind, prompt, **kw):
        with lock:
            started.append(kind)
        if kind == "ask" and "slow" in prompt:
            release.wait(5)
        data = ({"reply": "answer"} if kind == "ask" else {"kind": "build"} if "under way" in prompt
                else {"kind": "ask", "title": "Q"})
        return claude.Result(ok=True, text="done", data=data, session_id="s1")

    monkeypatch.setattr(claude, "run", fake_run)
    slow = db.new_thread("demo", state="discussing", title="Slow")
    db.update_thread(slow, mode="ask")
    db.add_message(slow, "me", "a slow question")
    e.chat_dispatch()
    for _ in range(100):
        if started == ["ask"]:
            break
        e.chat_wake.wait(0.02)
    assert started == ["ask"] and slow in e.chatting

    checked = db.new_thread("demo", state="triage", title="Under way")      # Build pressed on a chat: checked
    db.add_message(checked, "me", "build it")
    new = e.new_ticket("demo", "another question")                          # sorted, then answered
    e.add_message(slow, "and another thing")                                # waits for its own answer to finish
    for _ in range(200):
        e.chat_dispatch()
        if db.thread(checked)["state"] == "queued" and db.thread(new)["state"] == "waiting":
            break
        e.chat_wake.wait(0.02); e.chat_wake.clear()
    assert db.thread(checked)["state"] == "queued" and db.thread(new)["state"] == "waiting"
    assert started.count("ask") == 2 and db.thread(slow)["state"] == "discussing"   # slow's own reply not yet

    release.set()
    for _ in range(200):
        e.chat_dispatch()
        if db.thread(slow)["state"] == "waiting" and not e.chatting:
            break
        e.chat_wake.wait(0.02); e.chat_wake.clear()
    assert db.thread(slow)["state"] == "waiting" and started.count("ask") == 3 and e.status["chat"] == "idle"


def test_review_links_the_dev_app(setup):
    """Review's title has a link to the project's dev app: its preview setting, or none without an address."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    assert c.get("/api/review/demo").json()["preview"] is None
    e.cfg.projects["demo"].preview = "http://100.1.2.3:8765/"
    assert c.get("/api/review/demo").json()["preview"] == "http://100.1.2.3:8765"


def test_preview_url_fallbacks():
    cfg = config.load(config.REPO / "config.example.toml")
    assert cfg.preview_url(cfg.projects["music-hunter"]) == "http://100.90.89.29:8765"
    cfg.projects["music-hunter"].preview = ""                 # left out: the feedback box's address
    assert cfg.preview_url(cfg.projects["music-hunter"]) == "http://100.90.89.29:8765"
    assert cfg.preview_url(cfg.projects["idle-code"]) == "http://100.68.159.86:8780"   # itself, on Tailscale


def test_usage_limit_holds_everything_and_the_page_says_so(setup, monkeypatch):
    """A run that hits the usage limit: nothing more runs until it resets (across a restart too), and the page shows
    the held threads as held by the limit, not as Thinking, Checking or Running."""
    from fastapi.testclient import TestClient
    from idle_code import web
    import time as _t
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: False)
    resets = _t.time() + 3600
    tid = e.new_ticket("demo", "how would we make it themeable?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes"}})
    e.chat_step()

    def limited(cfg, p, *, kind, **kw):
        return claude.Result(ok=False, limit_hit=True, error="You've hit your limit · resets 7pm",
                             reading={"five_hour": 1.0, "seven_day": 0.5, "five_resets": resets, "seven_resets": resets + 9e5})
    monkeypatch.setattr(claude, "run", limited)
    e.chat_step()
    assert db.thread(tid)["state"] == "discussing"           # carries on once the limit resets
    assert e.limit_until() == resets + 60 and not e.chat_step()

    bid = e.new_ticket("demo", "make it blue")
    db.update_thread(bid, title="Blue", state="queued", now=1)
    assert not e.build_step()                                # builds wait too
    c = TestClient(web.create_app(e))
    items = {i["id"]: i for col in c.get("/api/board").json()["projects"] for i in col["pending"] + col["answered"]}
    assert items[tid]["limit_until"] == resets + 60 and items[bid]["limit_until"] == resets + 60

    assert engine.Engine(e.cfg).limit_until() == resets + 60   # a restart doesn't forget it
    monkeypatch.setattr(engine.time, "time", lambda: resets + 61)
    assert not e.limit_until() and not e.held_until(db.thread(tid))


def test_build_stopped_by_the_usage_limit_says_when_it_carries_on(setup, monkeypatch):
    import time as _t
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    db.update_thread(tid, title="Blue", state="queued", now=1)
    resets = _t.time() + 3600
    monkeypatch.setattr(claude, "run", lambda *a, **k: claude.Result(
        ok=False, limit_hit=True, reading={"five_hour": 1.0, "seven_day": 0.5, "five_resets": resets}))
    assert e.build_step()
    t = db.thread(tid)
    assert t["state"] == "queued" and t["resume"] == 1 and t["attempts"] == 0
    assert "Usage limit reached" in db.messages(tid)[-1]["text"] and e.limit_until() == resets + 60



def test_limit_message_says_when_the_share_lets_it_carry_on(setup, monkeypatch):
    """#72: a night build cut off by the limit with today's line reached says it carries on the next night, not at
    the reset; below the line, at the reset."""
    import datetime as _dt
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "may_start", REAL_MAY_START)
    at = lambda *a: _dt.datetime(*a).astimezone().timestamp()
    now, reset, week = at(2026, 12, 14, 22, 39), at(2026, 12, 15, 1, 21), at(2026, 12, 16, 21)
    monkeypatch.setattr(budget.time, "time", lambda: now)
    db.add_reading({"at": now, "five_hour": 1.0, "seven_day": 0.78, "five_resets": reset - 60, "seven_resets": week})
    tid = e.new_ticket("demo", "make it blue")
    msg = e._limit_message(db.thread(tid), reset)
    assert "but the week has reached today's line of 77%, so it carries on at 2026-12-15 22:00" in msg
    db.add_reading({"at": now + 1, "five_hour": 1.0, "seven_day": 0.59, "five_resets": reset - 60, "seven_resets": week})
    assert "It carries on after the limit resets (2026-12-15 01:21)" in e._limit_message(db.thread(tid), reset)


def test_next_build_held_back_by_the_budget_says_why_on_the_page(setup, monkeypatch):
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "may_start", lambda *a, **k: (False, "today's line reached: 63% of the week (at 64%)"))
    monkeypatch.setattr(budget, "carries_on_at", lambda *a, **k: (1234.0, ""))
    monkeypatch.setattr(budget, "retry_in", lambda *a, **k: 0)
    tid = e.new_ticket("demo", "make it blue")
    db.update_thread(tid, title="Blue", state="queued", now=1)
    assert not e.build_step()
    c = TestClient(web.create_app(e))
    items = {i["id"]: i for col in c.get("/api/board").json()["projects"] for i in col["pending"] + col["answered"]}
    assert items[tid]["budget_wait"] == {"id": tid, "why": "the week has reached today's line of 63%", "at": 1234.0}
    db.update_thread(tid, state="waiting")                    # nothing to build: no longer held
    assert not e.build_step() and e.budget_wait == {}


def test_run_now_goes_ahead_of_a_night_build_held_by_the_line(setup, monkeypatch):
    """#135: Run now ignores the week's line and isn't stuck behind a night build it holds. That one was cut off with its
    work in the same project's folder: it's kept for it, not mixed into the Run now's commit."""
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a, **k: True)
    held = {"on": False}
    monkeypatch.setattr(budget, "may_start", lambda cfg, reading, night=False, t=None:
                        (False, "today's line reached: 63% of the week (at 64%)") if held["on"] and night else (True, "ok"))
    monkeypatch.setattr(budget, "carries_on_at", lambda *a, **k: (1234.0, ""))
    monkeypatch.setattr(budget, "retry_in", lambda *a, **k: 0)
    a, b = e.new_ticket("demo", "a long one"), e.new_ticket("demo", "make it blue")
    db.update_thread(a, title="Long", state="queued")
    script.append({"kind": "build", "edit": lambda r: (r / "half.txt").write_text("half\n"), "killed": True})
    assert e.build_step()
    assert db.thread(a)["resume"] == 1 and (repo / "half.txt").exists()

    held["on"] = True
    db.update_thread(b, title="Blue", state="queued")
    assert not e.build_step() and e.budget_wait["id"] == a     # both are night builds: nothing runs
    e.run_now(b)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue.", "finished": True, "review_point": None}})
    assert e.build_step() and db.thread(b)["state"] == "done"
    assert sh(repo, "git", "show", "--format=", "--name-only", "HEAD") == "app.txt" and not (repo / "half.txt").exists()
    t = db.thread(a)
    assert (t["state"], t["resume"], t["stashed"]) == ("queued", 1, 1) and e.budget_wait["id"] == a

    held["on"] = False
    script.append({"kind": "build", "check": lambda pr: assert_in("Carry on and finish", pr),
                   "edit": lambda r: assert_in("half", (r / "half.txt").read_text()),
                   "data": {"reply": "Done.", "finished": True, "review_point": None}})
    assert e.build_step() and db.thread(a)["state"] == "done" and not script
    assert sh(repo, "git", "show", "--format=", "--name-only", "HEAD") == "half.txt"


def test_build_that_commits_itself_is_still_committed_pushed_and_deployed(setup, monkeypatch):
    """music-hunter #28 (#71): the build ran git commit itself, so idle-code saw nothing to commit and never deployed.
    Its commits are folded back into idle-code's one commit, which is recorded, pushed and deployed."""
    e, repo, origin, script = setup
    deployed = []
    monkeypatch.setattr(engine.gitops, "deploy", lambda p, sha: (deployed.append(sha), (True, ""))[1])
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    before = sh(repo, "git", "rev-parse", "HEAD")

    def edit(r):
        (r / "app.txt").write_text("colour = blue\n")
        sh(r, "git", "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qam", "my own commit")
    script.append({"kind": "build", "edit": edit,
                   "data": {"reply": "Blue.", "finished": True, "review_point": "It looks blue"}})
    e.build_step()
    t = db.thread(tid)
    assert (t["state"], t["review_state"]) == ("done", "open")
    assert sh(repo, "git", "log", "--format=%s", f"{before}..HEAD").splitlines() == [f"#{tid} Blue"]
    assert sh(origin, "git", "show", "dev:app.txt") == "colour = blue"
    sha = sh(repo, "git", "rev-parse", "--short", "HEAD")
    assert [c["sha"] for c in db.commits("thread_id = ?", (tid,))] == [sha] and deployed == [sha]


def test_a_fix_after_a_failed_deploy_keeps_the_first_commit(setup, monkeypatch):
    """After idle-code's own commit, the fold-back starts from it: the deploy fix is a second commit, not merged in."""
    e, repo, origin, script = setup
    results = [(False, "pi push failed"), (True, "")]
    monkeypatch.setattr(engine.gitops, "deploy", lambda p, sha: results.pop(0))
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue.", "finished": True, "review_point": None}})
    script.append({"kind": "build", "edit": lambda r: (r / "fix.txt").write_text("fixed\n"),
                   "data": {"reply": "Fixed the deploy.", "finished": True, "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "done"
    assert len(db.commits("thread_id = ?", (tid,))) == 2
    assert sh(repo, "git", "log", "-2", "--format=%s").splitlines() == [f"#{tid} Blue"] * 2


def test_a_long_build_reply_is_shortened_once(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Blue"}})
    e.chat_step()
    long = "word " * 400

    def edit(r):
        (r / "app.txt").write_text("colour = blue\n")
        e.add_message(tid, "and make it bold too")                     # arrives mid-run
    script.append({"kind": "build", "edit": edit, "data": {"reply": long, "finished": True, "review_point": None}})
    script.append({"kind": "build", "check": lambda pr: assert_in("Your reply is 400 words", pr),
                   "data": {"reply": "Now blue.", "finished": True, "review_point": None}})
    e.build_step()
    assert not script
    assert [m["text"] for m in db.messages(tid) if m["author"] == "claude"] == ["Now blue."]
    assert sh(repo, "git", "log", "-1", "--format=%b").startswith("Now blue.")
    t = db.thread(tid)
    assert t["state"] == "queued"                                       # the shortening didn't swallow my addition
    assert [m["text"] for m in db.unseen_messages(tid)] == ["and make it bold too"]

    script.append({"kind": "build", "data": {"reply": "Bold.", "finished": True}})   # 250 words or fewer: kept
    e.run_now(tid)                          # sent without Run now: it would wait for the night (this runs any time)
    e.build_step()
    assert not script and db.messages(tid)[-1]["text"] == "Bold."


def test_a_long_reply_stays_if_shortening_fails(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "what's the colour?", now=True)
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Colour"}})
    e.chat_step()
    long = "word " * 300
    script.append({"kind": "build", "data": {"reply": long, "finished": True}})
    script.append({"kind": "build", "killed": True, "data": {}})
    e.build_step()
    assert db.messages(tid)[-1]["text"] == long.strip()


def test_missed_build_is_recorded_and_deployed_once(setup, monkeypatch):
    e, repo, origin, script = setup
    deployed = []
    monkeypatch.setattr(engine.gitops, "deploy", lambda p, sha: (deployed.append(sha), (True, ""))[1])
    tid = e.new_ticket("demo", "fix the songs")
    db.update_thread(tid, state="waiting", review_point="Songs start at the set tempo")
    (repo / "app.txt").write_text("colour = blue\n")
    sh(repo, "git", "commit", "-qam", "self-committed")
    sha = sh(repo, "git", "rev-parse", "--short", "HEAD")

    e.deploy_missed_build(thread_id=tid, project="demo", sha=sha, background=False)
    t = db.thread(tid)
    assert (t["state"], t["review_state"]) == ("done", "open")
    assert [c["sha"] for c in db.commits("thread_id = ?", (tid,))] == [sha] and deployed == [sha]
    assert sh(origin, "git", "show", "dev:app.txt") == "colour = blue"
    assert "now on the Pi" in db.messages(tid)[-1]["text"]
    e.deploy_missed_build(thread_id=tid, project="demo", sha=sha, background=False)
    assert deployed == [sha]                                            # once only

    e.deploy_missed_build(thread_id=tid, project="demo", sha="deadbee", background=False)   # unknown commit: skipped
    e.deploy_missed_build()                                             # no music-hunter here: nothing
    assert deployed == [sha]


def test_builds_get_git_read_only(tmp_path):
    from idle_code import config as cfgmod
    cfg = cfgmod.load(cfgmod.REPO / "config.example.toml")
    (tmp_path / ".git").mkdir()
    p = cfgmod.Project(slug="demo", short="dm", path=tmp_path, network="none")
    mount = f"{tmp_path}/.git:/work/.git:ro"
    assert mount in claude.docker_args(cfg, p, "n", "img", tmp_path, readonly=False, hardware=True, attachments=None)
    assert mount not in claude.docker_args(cfg, p, "n", "img", tmp_path, readonly=True, hardware=False,
                                           attachments=None)


# --- tools (SPEC.md §13) ---------------------------------------------------------------------------------------------

def test_tools_parse():
    from idle_code import tools
    ts = tools.load()
    assert {"deep-research", "business-plan"} <= set(ts)
    r = ts["deep-research"]
    assert [(s.name, s.kind) for s in r.stages] == [("Scope", "chat"), ("Research", "work"), ("Follow-up", "chat")]
    assert r.folder == "docs/research" and r.owns("docs/research/x.md") and not r.owns("docs/researchx.md")
    assert [s.kind for s in ts["business-plan"].stages] == ["chat", "work", "chat", "work", "chat"]
    with pytest.raises(ValueError):
        tools.parse("bad", "---\nname: Bad\n---\nno stages")


def test_tool_chat_through_its_stages(setup, monkeypatch):
    """A tool chat: sorted only for its title, its chat stage answered as Plan with the stage's instructions, Next
    queues the work stage (tonight, not now), which writes the document in the repo, isn't deployed, records the
    document under its reply, and moves on to the next stage, back in Plan. The page reads the document from dev."""
    e, repo, origin, script = setup
    e.cfg.projects["demo"].deploy = [{"run": "false"}]          # deploying would fail: it mustn't be tried
    tid = e.new_ticket("demo", "is rust worth learning for embedded?", tool="deep-research")
    assert db.thread(tid)["tool"] == "deep-research"
    script.append({"kind": "triage", "data": {"kind": "build", "title": "Rust for embedded"}})   # sorting's mode ignored
    e.chat_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["stage"]) == ("discussing", "ask", 0)
    script.append({"kind": "ask", "data": {"reply": "Who's it for?"},
                   "check": lambda prompt: (assert_in("stage 1 of 3: Scope (chat)", prompt),
                                            assert_in("Next: Research", prompt))})
    e.chat_step()
    assert db.thread(tid)["state"] == "waiting"
    assert engine.upcoming_stage(db.thread(tid)) == 1

    e.next_stage(tid)
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["stage"], t["now"]) == ("queued", "build", 1, 0)
    assert db.messages(tid)[-1]["text"] == "Next: Research."
    monkeypatch.setattr(budget, "in_night", lambda *a, **k: False)
    assert e.next_build() is None                                # queued for tonight, like any build
    e.run_now(tid)

    def write(r):
        (r / "docs" / "research").mkdir(parents=True)
        (r / "docs" / "research" / "rust.md").write_text("# Rust\n\nYes.\n")
    script.append({"kind": "build", "edit": write,
                   "check": lambda prompt: assert_in("stage 2 of 3: Research (work)", prompt),
                   "data": {"reply": "Report written", "finished": True, "then": "close", "review_point": "Read it"}})
    assert e.build_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["stage"], t["review_state"]) == ("waiting", "ask", 2, None)
    last = db.messages(tid)[-1]
    assert last["text"] == "Report written" and last["docs"] == ["docs/research/rust.md"]
    assert sh(origin, "git", "show", "dev:docs/research/rust.md").startswith("# Rust")
    assert e.document(tid, "docs/research/rust.md").startswith("# Rust")
    with pytest.raises(ValueError):
        e.document(tid, "app.txt")                               # only documents this chat wrote
    assert engine.upcoming_stage(t) is None                      # Follow-up is the last stage
    with pytest.raises(ValueError):
        e.next_stage(tid)

    # Follow-up: a change to the document is a build in a chat stage; it stays at Follow-up, back in Plan.
    script.append({"kind": "build", "edit": lambda r: (r / "docs" / "research" / "rust.md").write_text("# Rust\n\nNo.\n"),
                   "check": lambda prompt: assert_in("I've asked for a change to the document", prompt),
                   "data": {"reply": "Fixed", "finished": True, "then": "close", "review_point": None}})
    e.add_message(tid, "section 1 is wrong", now=True)          # in Plan: answered, not built
    script.insert(0, {"kind": "ask", "data": {"reply": "I'd change it"}})
    e.chat_step()
    e.build_it(tid, now=True)
    script.insert(0, {"kind": "triage", "data": {"kind": "build"}})   # the ready check
    e.chat_step()
    assert e.build_step()
    t = db.thread(tid)
    assert (t["state"], t["mode"], t["stage"]) == ("waiting", "ask", 2)
    assert e.document(tid, "docs/research/rust.md") == "# Rust\n\nNo.\n"


def test_tool_work_stage_taken_back_to_plan_runs_on_next(setup):
    """Back to Plan before its work stage ran: Next runs that stage, it doesn't skip it."""
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "a coffee cart", tool="business-plan")
    script.append({"kind": "triage", "data": {"title": "Coffee cart"}})
    script.append({"kind": "ask", "data": {"reply": "Where?"}})
    e.chat_step(); e.chat_step()
    e.next_stage(tid)
    e.back_to_plan(tid)
    t = db.thread(tid)
    assert (t["state"], t["stage"]) in (("waiting", 1), ("discussing", 1))
    db.update_thread(tid, state="waiting")
    assert engine.upcoming_stage(db.thread(tid)) == 1
    e.next_stage(tid)
    assert (db.thread(tid)["state"], db.thread(tid)["stage"]) == ("queued", 1)


def test_unknown_tool_refused(setup):
    e, *_ = setup
    with pytest.raises(ValueError):
        e.new_ticket("demo", "x", tool="nope")


def test_tool_chat_on_the_page(setup):
    """The page: tools in the board, a new ticket with a tool, Next, and a document read from dev (no other file)."""
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    b = c.get("/api/board").json()
    assert {"slug": "deep-research", "label": "Deep research"}.items() <= next(
        x for x in b["tools"] if x["slug"] == "deep-research").items()
    assert c.post("/api/tickets", data={"project": "demo", "text": "x", "tool": "nope"}).status_code == 400
    tid = c.post("/api/tickets", data={"project": "demo", "text": "rust?", "tool": "deep-research"}).json()["id"]
    script += [{"kind": "triage", "data": {"title": "Rust"}}, {"kind": "ask", "data": {"reply": "Scope?"}}]
    e.chat_step(); e.chat_step()
    item = next(t for t in c.get("/api/board").json()["projects"][0]["answered"] if t["id"] == tid)
    assert (item["tool"], item["stage"], item["next_stage"]) == ("deep-research", 0, 1)
    assert c.post(f"/api/threads/{tid}/next").status_code == 200
    assert c.post(f"/api/threads/{tid}/next").status_code == 409          # queued: nothing to go on to yet
    e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: ((r / "docs/research").mkdir(parents=True),
                                                       (r / "docs/research/rust.md").write_text("# Rust\n")),
                   "data": {"reply": "Done", "finished": True}})
    e.build_step()
    assert c.get(f"/api/threads/{tid}/doc", params={"path": "docs/research/rust.md"}).json()["text"] == "# Rust\n"
    assert c.get(f"/api/threads/{tid}/doc", params={"path": "app.txt"}).status_code == 404


def test_build_that_stops_to_have_me_deploy_is_sent_back_once(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Built. You need to commit on dev and run pi push.", "finished": False}})
    script.append({"kind": "build", "check": lambda prompt: assert_in("idle-code's job", prompt),
                   "data": {"reply": "Now blue", "finished": True, "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "done" and not script
    assert sh(origin, "git", "log", "-1", "--format=%s", "dev") == f"#{tid} Blue"


def test_work_put_aside_that_clashes_comes_back_with_markers(setup):
    """#79 in music-hunter: its stashed work clashed with a build committed meanwhile, the pop left an unmerged index,
    and the next stash crashed the build loop."""
    e, repo, origin, script = setup
    a = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(a)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue or navy?", "finished": False}})
    e.build_step()
    assert db.thread(a)["stashed"] == 1

    b = e.new_ticket("demo", "make it green")
    script.append({"kind": "triage", "data": {"title": "Green"}})
    e.chat_step(); e.run_now(b)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = green\n"),
                   "data": {"reply": "Green", "finished": True, "review_point": None}})
    e.build_step()

    e.add_message(a, "blue", now=True)
    script.append({"kind": "triage", "data": {"kind": "build"}})
    e.chat_step()

    def resolve(r):
        assert "<<<<<<<" in (r / "app.txt").read_text()
        (r / "app.txt").write_text("colour = blue\n")
    script.append({"kind": "build", "check": lambda prompt: assert_in("clashed with changes committed since in: app.txt",
                                                                    prompt),
                   "edit": resolve, "data": {"reply": "Still blue?", "finished": False}})
    e.build_step()
    t = db.thread(a)
    assert t["state"] == "waiting" and t["stashed"] == 1      # put aside again, despite the earlier clash
    assert sh(repo, "git", "stash", "list").count("idle-thread") == 1


def test_board_says_what_a_run_is_doing(setup):
    """While a run is going, the board has how long it's been and its current step; nothing once it's over. A Plan
    answer has no time limit, only a check that it isn't hung."""
    import json
    from fastapi.testclient import TestClient
    from idle_code import web
    e, repo, origin, script = setup
    c = TestClient(web.create_app(e))
    tid = db.new_thread("demo", "discussing", "Songs")
    db.add_message(tid, "me", "how many songs?")
    doing = lambda: next(t["doing"] for t in c.get("/api/board").json()["projects"][0]["answered"] if t["id"] == tid)
    assert doing() is None
    seen = {}
    for old in (config.DATA_DIR / "logs").glob("run-*.jsonl"):       # from other tests, whose run numbers were the same
        old.unlink()

    def during(kw):
        seen.update(kw)
        seen["before"] = doing()
        kw["log_path"].parent.mkdir(parents=True, exist_ok=True)
        kw["log_path"].write_text(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Bash", "input": {"description": "Count the songs"}}]}}) + "\n")
        seen["during"] = doing()

    script.append({"kind": "ask", "data": {"reply": "Twelve."}, "kw": during})
    e.chat_step()
    assert seen["before"] == {"for_s": 0, "step": ""} and seen["during"] == {"for_s": 0, "step": "Count the songs"}
    assert seen.get("timeout_s") is None and seen["stall_s"] == 900
    assert doing() is None and e.doing == {}
