"""The flow end to end, with Claude replaced by a script: ticket → triage → build → commit/deploy → review → main."""
import subprocess
from pathlib import Path

import pytest

from idle_code import budget, claude, config, db, engine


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
        if "edit" in step:
            step["edit"](repo)
        return claude.Result(ok=True, text="done", data=step["data"], session_id=step.get("session", "s1"))

    monkeypatch.setattr(claude, "run", fake_run)
    e = engine.Engine(cfg)
    return e, repo, origin, script


def test_build_then_review_to_main(setup):
    e, repo, origin, script = setup
    tid = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue", "size": "S", "follow_up_of": None}})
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
    assert db.thread(tid)["state"] == "queued" and db.thread(tid)["now"] == 1
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = green\n"),
                   "data": {"reply": "Green", "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "done"
    assert sh(repo, "git", "show", "--name-only", "--format=", "HEAD").split() == ["app.txt", "half.txt"]


def test_follow_up_joins_thread_and_dependent_work_is_held(setup):
    e, repo, origin, script = setup
    a = e.new_ticket("demo", "make it blue")
    script.append({"kind": "triage", "data": {"title": "Blue"}})
    e.chat_step(); e.run_now(a)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue", "review_point": "Looks blue"}})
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

    # A follow-up about A goes into A's thread and takes A off the review list until it's rebuilt.
    c = e.new_ticket("demo", "the blue is too dark")
    script.append({"kind": "triage", "data": {"title": "x", "follow_up_of": a}})
    e.chat_step()
    assert db.thread(c) is None
    assert db.thread(a)["state"] == "queued" and db.thread(a)["review_state"] is None
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = lightblue  # label\n"),
                   "data": {"reply": "Lighter", "review_point": None}})
    e.run_now(a); e.build_step()
    t = db.thread(a)
    assert t["review_state"] == "open" and t["review_point"].endswith("(another attempt)")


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


def test_enter_waits_for_tonight_and_ctrl_enter_runs_now(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(budget, "in_night", lambda *a: False)
    tid = e.new_ticket("demo", "what colour is it?", now=True)
    script.append({"kind": "triage", "data": {"title": "Colour?"}})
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
    assert db.thread(tid)["state"] == "queued" and not e.build_step()
    e.run_now(tid)                                                      # the ⚡ on the card
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = blue\n"),
                   "data": {"reply": "Blue now.", "finished": True, "review_point": "It looks blue"}})
    assert e.build_step()
    assert db.thread(tid)["state"] == "done" and [i["id"] for i in e.review_items()] == [tid]   # closed itself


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

    e.build_it(tid)                                                     # the Build button: tonight
    t = db.thread(tid)
    assert t["state"] == "queued" and t["mode"] == "build" and t["ask"] == "Add dark too" and not e.build_step()
    e.run_now(tid)
    script.append({"kind": "build", "edit": lambda r: (r / "app.txt").write_text("colour = red\ndark = black\n"),
                   "data": {"reply": "Added a dark table.", "review_point": "Dark looks right"}})
    assert e.build_step()
    assert db.thread(tid)["state"] == "done" and [i["id"] for i in e.review_items()] == [tid]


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
