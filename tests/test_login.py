"""idle-code's Claude login: a refused login holds everything (no retries, the page says so, Stop still works), and it's
renewed on the page through `claude setup-token` (a fake one here). Also: other failures show on the chat."""
import json
import stat
import sys
import time

from fastapi.testclient import TestClient

from idle_code import claude, db, engine, login, web
from test_engine import setup  # noqa: F401  (the fixture)

REFUSED = [  # the real shape of a run refused for a revoked login (run-267)
    {"type": "system", "subtype": "init", "session_id": "x1"},
    {"type": "system", "subtype": "api_retry", "attempt": 1, "error_status": 401, "error": "authentication_failed"},
    {"type": "assistant", "error": "authentication_failed", "api_error_status": 401, "session_id": "x1",
     "message": {"content": [{"type": "text", "text": "Failed to authenticate: OAuth token revoked."}]}},
    {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "api_error_status": 401,
     "api_error_type": "authentication_error", "session_id": "x1",
     "result": "Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator."},
]


def lines(events):
    return [json.dumps(e) for e in events]


def board_items(c):
    b = c.get("/api/board").json()
    return b, {i["id"]: i for col in b["projects"] for i in col["pending"] + col["answered"]}


def test_a_refused_login_is_told_apart():
    r = claude.parse_stream(lines(REFUSED))
    assert not r.ok and r.auth_failed and not r.limit_hit
    ok = REFUSED[:2] + [{"type": "result", "subtype": "success", "is_error": False, "result": "fine", "num_turns": 2}]
    assert not claude.parse_stream(lines(ok)).auth_failed          # refused once, then got through: it ran


def refused(cfg, p, *, kind, **kw):
    if kw.get("on_start"):
        kw["on_start"](f"idle-dm-{kind}-x")
    r = claude.parse_stream(lines(REFUSED))
    r.used_token = claude.token_id(claude.token(cfg))
    return r


def test_refused_login_holds_everything_until_renewed(setup, monkeypatch):
    e, repo, origin, script = setup
    monkeypatch.setattr(engine.budget, "in_night", lambda *a: False)
    e.cfg.token_file.write_text("old-token\n")
    db.kv_set("login_needed", "")
    tid = e.new_ticket("demo", "how would we make it themeable?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes"}})
    e.chat_step()
    scripted = claude.run
    monkeypatch.setattr(claude, "run", refused)
    e.chat_step()
    t = db.thread(tid)
    assert t["state"] == "discussing" and tid not in e.backoff        # held, not retried every 10 minutes
    assert "OAuth token revoked" in e.login_needed() and not e.chat_step()
    assert db.unseen_messages(tid)                                   # what it was given goes again later

    bid = e.new_ticket("demo", "make it blue")
    db.update_thread(bid, title="Blue", state="queued", now=1)
    assert not e.build_step()                                        # builds wait too
    assert engine.Engine(e.cfg).login_needed()                       # across a restart

    c = TestClient(web.create_app(e))
    b, items = board_items(c)
    assert b["login"]["needed"] and items[tid]["login_hold"] and items[bid]["login_hold"]
    assert items[tid]["can_stop"] and not items[tid]["running"]       # Stop works while it waits

    e.cfg.token_file.write_text("new-token\n")
    e.login_renewed()
    monkeypatch.setattr(claude, "run", scripted)
    script.append({"kind": "ask", "data": {"reply": "Like this."}})
    assert e.chat_step()
    assert db.thread(tid)["state"] == "waiting" and db.messages(tid)[-1]["text"] == "Like this."
    b, items = board_items(c)
    assert not b["login"]["needed"] and not items.get(tid, {}).get("login_hold")


def test_a_refusal_of_the_old_login_after_a_renewal_is_ignored(setup, monkeypatch):
    e, repo, origin, script = setup
    db.kv_set("login_needed", "")
    e.cfg.token_file.write_text("new-token\n")
    r = claude.parse_stream(lines(REFUSED))
    r.used_token = claude.token_id("old-token")
    e._login_lost(r)
    assert not e.login_needed()


def test_build_refused_at_once_goes_back_to_queued_untouched(setup, monkeypatch):
    e, repo, origin, script = setup
    db.kv_set("login_needed", "")
    e.cfg.token_file.write_text("old-token\n")
    tid = e.new_ticket("demo", "make it blue")
    db.update_thread(tid, title="Blue", state="queued", now=1, session_id="s0")
    monkeypatch.setattr(claude, "run", refused)
    assert e.build_step()
    t = db.thread(tid)
    assert t["state"] == "queued" and t["attempts"] == 0 and t["resume"] == 0 and t["session_id"] == "s0"
    assert db.unseen_messages(tid) and db.messages(tid)[-1]["author"] == "me"   # no message, nothing marked seen
    assert e.login_needed() and not e.build_step()


def test_a_failed_answer_says_why_and_stop_works_while_it_waits(setup, monkeypatch):
    e, repo, origin, script = setup
    db.kv_set("login_needed", "")
    tid = e.new_ticket("demo", "how would we make it themeable?")
    script.append({"kind": "triage", "data": {"kind": "ask", "title": "Themes"}})
    e.chat_step()
    monkeypatch.setattr(claude, "run", lambda *a, **k: claude.Result(ok=False, error="API Error: 500 overloaded\nmore"))
    e.chat_step()
    c = TestClient(web.create_app(e))
    _, items = board_items(c)
    assert items[tid]["retry"]["error"] == "API Error: 500 overloaded" and items[tid]["retry"]["at"] > time.time()
    assert items[tid]["can_stop"]
    assert c.post(f"/api/threads/{tid}/stop").status_code == 200
    t = db.thread(tid)
    assert t["state"] == "waiting" and tid not in e.backoff and db.messages(tid)[-1]["text"] == "Stopped."
    assert c.post(f"/api/threads/{tid}/stop").status_code == 409     # nothing left to stop


FAKE_SETUP_TOKEN = r'''
import sys, time
sys.stdout.write("\x1b[2GBrowser\x1b[10Gdidn't\x1b[17Gopen?\r\n\x1b]8;id=ab;https://claude.ai/oauth/authorize?XyZ_1-2\x07"
                 "\x1b[38;5;246mhttps://claude.ai/oauth/authorize?XyZ_1-2\x1b[39m\x1b]8;;\x07\r\n\x1b[2GPaste\x1b[8Gcode\r\n")
sys.stdout.flush()
code = sys.stdin.readline().strip()
if code == "good#code":
    sys.stdout.write("\x1b[2G\x1b[32mLong-lived authentication token created successfully!\x1b[39m\r\n\r\n"
                     "Your OAuth token (valid for 1 year):\r\n\r\n\x1b[33msk-ant-oat01-" + "A" * 80 + "-BBBBAA\x1b[39m\r\n")
else:
    sys.stdout.write("\x1b[95m✘\x1b[4GOAuth error: That code wasn't accepted.\x1b[39m\r\n\x1b[2GPress Enter to retry\r\n")
sys.stdout.flush()
time.sleep(30)
'''


class FakeRenewal(login.Renewal):
    def command(self):
        return [sys.executable, "-c", FAKE_SETUP_TOKEN]


def test_renewing_the_login_on_the_page(setup, monkeypatch):
    e, repo, origin, script = setup
    tok = "sk-ant-oat01-" + "A" * 80 + "-BBBBAA"
    e.cfg.token_file.write_text("old-token\n")
    db.kv_set("login_needed", "Failed to authenticate: OAuth token revoked.")
    tried = []
    monkeypatch.setattr(claude, "try_token", lambda cfg, t, network=None: tried.append(t) or claude.Result(ok=True))
    e.renewal = FakeRenewal(e.cfg, on_saved=e.login_renewed)
    c = TestClient(web.create_app(e))

    s = c.post("/api/login/start").json()
    assert s == {"state": "code", "url": "https://claude.ai/oauth/authorize?XyZ_1-2", "error": ""}
    s = c.post("/api/login/code", json={"code": "bad"}).json()
    assert s["state"] == "failed" and "wasn't accepted" in s["error"] and e.login_needed()
    assert e.cfg.token_file.read_text() == "old-token\n"

    c.post("/api/login/start")
    s = c.post("/api/login/code", json={"code": " good#code \n"}).json()
    assert s["state"] == "done" and tried == [tok]
    assert e.cfg.token_file.read_text() == tok + "\n"
    assert stat.S_IMODE(e.cfg.token_file.stat().st_mode) == 0o600
    assert e.cfg.token_file.with_name("claude-token.prev").read_text() == "old-token\n"
    b = c.get("/api/board").json()["login"]
    assert not b["needed"] and not b["expiring"] and b["expires"] > time.time() + 360 * 86400
    assert tok not in json.dumps(b)


def test_a_new_login_that_is_refused_is_not_saved(setup, monkeypatch):
    e, repo, origin, script = setup
    e.cfg.token_file.write_text("old-token\n")
    monkeypatch.setattr(claude, "try_token", lambda *a, **k: claude.parse_stream(lines(REFUSED)))
    e.renewal = FakeRenewal(e.cfg)
    e.renewal.start()
    s = e.renewal.submit("good#code")
    assert s["state"] == "failed" and "refused" in s["error"] and e.cfg.token_file.read_text() == "old-token\n"


def test_the_page_asks_for_a_renewal_two_weeks_before_it_runs_out(setup):
    e, repo, origin, script = setup
    db.kv_set("login_needed", "")
    db.kv_set("token_renewed_at", str(time.time() - 360 * 86400))
    assert e.login_status()["expiring"] and not e.login_status()["needed"]
    db.kv_set("token_renewed_at", str(time.time() - 300 * 86400))
    assert not e.login_status()["expiring"]
