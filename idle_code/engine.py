"""The orchestrator (SPEC.md §4–§9): sorting straight away, runs one at a time (tonight or now), the review session."""
from __future__ import annotations

import datetime as dt
import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import budget, claude, db, gitops, helper, login, phone_app, projects_admin, tools, walls
from . import config as configmod
from .config import DATA_DIR, REPO, Config, Project

log = logging.getLogger("idle-code")
PROMPTS = REPO / "prompts"
# Self-hosting (scripts/deploy.sh, setup/self-host.sh): a deploy asks for a restart, done as soon as nothing is running;
# 30 s after starting, this version is marked as one that starts; a version that won't start is rolled back to it.
RESTART_FLAG = DATA_DIR / "restart"
LESSON_WAIT_S = 300                    # it waits this long at most for an answer on its way to a project's app (helper.doors_busy)
GOOD_FILE = DATA_DIR / "app-good"
ROLLED_BACK = DATA_DIR / "rolled-back"
FEEDBACK_AT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")   # a feedback note's time, before it goes to a command
STALL_S = 900      # a Plan answer has no time limit: it's only stopped once it's been silent this long, so hung
WALLS_DIR = DATA_DIR / "walls-proposed"     # proposed changes to the walls, per thread, until Apply or Discard
APPLYING_DIR = DATA_DIR / "walls-applying"  # ones I've pressed Apply on, until they're in: a restart carries on with them


def _version() -> str:
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


VERSION = _version()


def prompt_file(name: str) -> str:
    return (PROMPTS / name).read_text()


def attachments_dir(project: str) -> Path:
    return DATA_DIR / "attachments" / project


BUILD_NOW = ("This is a build run now (not Plan): make the change, verify it, and end with the build JSON block from "
             "your instructions, with all five keys: ask, reply, finished, then, review_point.\n\n")
PLAN_NOW = ("This is a Plan run now (not a build): answer or plan, read-only, and end with the Plan JSON block from "
            "your instructions (ask, reply). Don't apologise for not building: I switch to Build when I'm ready.\n\n")
REPLY_WORDS_MAX = 250        # a build's reply over this is sent back once to be shortened (build.md asks for ~150)
SHORTEN = ("Your reply is {n} words: too long for me to read on my phone. Rewrite it in about 150 words: what's "
           "different for me, anything I need to do, one line per side fix, nothing else. Change no files. End with "
           "the same JSON block, with the new reply and the other keys as before.\n\n")
# A build that stops "unfinished" over committing or deploying (often because the project's own notes tell it to) is
# sent back once: idle-code does those when it finishes.
DEPLOY_ASK = re.compile(r"\b(commit|deploy|pi push|pi app|push|restart (the )?(pc )?worker|\.git)\b", re.I)
FINISH_ANYWAY = ("You stopped as unfinished, but committing, pushing, deploying and restarting are idle-code's job: it "
                 "does them as soon as you finish, whatever the project's own notes say, and .git is read-only on "
                 "purpose. If that was your only reason to stop, finish now (finished: true) and don't mention it. If "
                 "there's a real decision you need from me, ask only that. End with the same JSON block.\n\n")
STOPPED_NOTE = ("I stopped your last build part-way. The work it had done is back in /work: carry on from it, taking "
                "my new messages into account.\n\n")
# Projects I've asked to remove: taken out of config.toml once, the next time the service starts (a project added again
# later from the page stays). Their chats stay in the database, off the board and out of Review.
REMOVED_PROJECTS = ("tea-timer",)
LOOK_OVER = ("This project has just been added to idle-code. Look it over and tell me: how to run it and test it, what "
             "it needs installed in its container (anything system-level goes in .idle/Dockerfile when we build), "
             "anything that needs tidying before you can work on it, and how it could be deployed. Don't change "
             "anything yet.")
STATE_WORDS = {"waiting": "open, waiting on me", "discussing": "open, being answered", "queued": "queued to build",
               "building": "building now", "triage": "just arrived", "done": "done"}


def fmt_time(t: float) -> str:
    return dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")


def fmt_messages(msgs: list[dict]) -> str:
    out = []
    for m in msgs:
        who = {"me": "Me", "claude": "You (earlier)", "idle": "idle-code"}[m["author"]]
        head = f"{who}, {fmt_time(m['created_at'])}"
        if m["context"] and m["context"].get("report_of"):
            head += (f" — a report on the conversation {m['context']['report_of']}, sent from its + menu (the "
                     "conversation and its run logs are attached)")
        elif m["context"]:
            head += " — sent from the app's feedback box: " + ", ".join(f"{k}={v}" for k, v in m["context"].items())
        body = m["text"] + (f"\n\n{m['details']}" if m.get("details") else "")
        if m["attachments"]:
            body += "\nAttachments: " + ", ".join(f"/idle-attachments/{a}" for a in m["attachments"])
        out.append(f"### {head}\n{body}")
    return "\n\n".join(out)


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.chat_wake = threading.Event()
        self.build_wake = threading.Event()
        # Hitting the usage limit (account-wide) pauses everything until it resets; kept across a restart.
        self.chat_paused_until = self.builds_paused_until = float(db.kv_get("limit_until") or 0)
        self.backoff: dict[int, float] = {}
        self.failures: dict[int, str] = {}     # thread id → why its last sorting, check or Plan answer failed (retried)
        # idle-code's Claude login refused (revoked or expired): nothing runs until it's renewed on the page.
        self.renewal = login.Renewal(cfg, on_saved=self.login_renewed)
        self.budget_wait: dict = {}            # the next build, held back by the budget: {id, why, at}
        self.status = {"chat": "idle", "build": "idle", "gate": ""}
        self.lock = threading.Lock()          # one review session at a time, and not during a build's git work
        self.feedback_wake = threading.Event()
        self.busy: set[str] = set()           # loops in the middle of a step
        self.stopping = False                 # restarting onto a new version: no new steps
        self.state_lock = threading.Lock()
        self.project_lock = threading.Lock()  # one project added at a time
        self.running: dict[int, tuple[str, str]] = {}   # thread id → (container, kind) of its run, while stoppable
        self.doing: dict[int, tuple[float, claude.RunLog]] = {}   # thread id → its run going on: since when, and its log
        self.stopped: set[str] = set()        # containers of runs I've stopped (Stop, an edit), until they've ended
        self.run_lock = threading.Lock()      # for running and stopped
        self.inboxes: dict[int, claude.Inbox] = {}   # thread id → where what I send goes while its run is going
        self.inbox_lock = threading.Lock()    # a message is in what a run starts with, or in its inbox: never both
        self.edits: dict[int, int] = {}       # thread id → how many times a message in it was edited (this process)
        self.phone_jobs: dict[str, dict] = {}  # project → its phone app being made or rebuilt: {step, at}
        self.edit_lock = threading.Lock()     # an edit and the end of a Plan answer don't overlap
        self.chatting: dict[int, str] = {}    # thread id → what's being done for it: sorting, a check, a Plan answer
        self.chat_lock = threading.Lock()     # for chatting
        self.applying: list[Path] = []        # changes to the walls I've applied that aren't in yet: no build starts first
        self.apply_lock = threading.Lock()    # for applying and the proposals' folders
        self.helper = helper.Helper(self)     # what idle-code's own runs may ask of this PC (helper.py)

    # --- lifecycle --------------------------------------------------------------------------------------------------

    def recover(self) -> None:
        """After a restart: a build that was running is resumed first. Reports merged into the chat they report on
        (before sorting stopped merging) are split back out."""
        for chat, rep in db.split_merged_reports():
            log.info("split report #%s back out of #%s", rep, chat)
        for t in db.threads("state = 'building'"):
            db.update_thread(t["id"], state="queued", resume=1)
            db.add_message(t["id"], "idle", "idle-code restarted during this run; it carries on next time.")

    def report_rollback(self) -> None:
        """A change of idle-code's own that stopped it starting was rolled back: its thread gets it back to fix."""
        if not ROLLED_BACK.exists():
            return
        bad, good = (ROLLED_BACK.read_text().split() + ["", ""])[:2]
        err = ROLLED_BACK.with_suffix(".log")
        err_text = err.read_text()[-2500:] if err.exists() else ""
        hit = next((c for c in reversed(db.commits()) if bad and bad.startswith(c["sha"])), None)
        if hit:
            db.add_message(hit["thread_id"], "idle", f"This change stopped idle-code from starting, so it went back "
                           f"to {good[:7]}. Fix it; what it said when it failed:\n\n{err_text}")
            db.update_thread(hit["thread_id"], state="queued", mode="build", now=1, resume=0, review_state=None)
        else:
            log.warning("rolled back from %s to %s (no thread for that commit)", bad[:7], good[:7])
        ROLLED_BACK.unlink(missing_ok=True)
        err.unlink(missing_ok=True)

    def drop_removed_projects(self) -> None:
        for slug in REMOVED_PROJECTS:
            if db.kv_get(f"removed:{slug}"):
                continue
            if slug in self.cfg.projects:
                try:
                    where = projects_admin.remove_from_config(slug)
                except Exception:
                    log.exception("couldn't take %s out of config.toml", slug)
                    continue
                self.cfg.projects = {k: v for k, v in self.cfg.projects.items() if k != slug}
                log.info("removed project %s%s", slug, f" from {where}" if where else "")
            db.kv_set(f"removed:{slug}", "1")

    def deploy_missed_build(self, thread_id: int = 28, project: str = "music-hunter", sha: str = "1834590",
                            background: bool = True) -> None:
        """Once: music-hunter #28's build committed itself, so it was never recorded, deployed or put on Review (#71).
        Record it, put its review point on the list, and deploy dev to the Pi."""
        key = f"missed-build:{project}#{thread_id}"
        if db.kv_get(key) or project not in self.cfg.projects:
            return
        t, p = db.thread(thread_id), self.project(project)
        if not p.path.is_dir():
            return
        full = gitops.git(p, "rev-parse", "-q", "--verify", f"{sha}^{{commit}}", check=False).stdout.strip()
        if (not t or t["project"] != project or not full or gitops.git(
                p, "merge-base", "--is-ancestor", full, p.dev_branch, check=False).returncode != 0):
            db.kv_set(key, "skipped")
            return
        if not db.commits("thread_id = ?", (thread_id,)):
            db.add_commit(thread_id, project, full[:7])
            fields = {"review_state": "open"} if t["review_point"] and not t["review_state"] else {}
            if t["state"] == "waiting":
                fields["state"] = "done"
            if fields:
                db.update_thread(thread_id, **fields)

        def go():
            try:
                deploy()
            except Exception:
                log.exception("deploying %s #%s failed", project, thread_id)

        def deploy():
            with self.lock:                   # not during a build's git work
                gitops.ensure_dev(p)
                head = gitops.git(p, "rev-parse", "--short", "HEAD").stdout.strip()
                pushed, err = gitops.push(p, p.dev_branch)
                if not pushed:
                    log.warning("push of %s failed: %s", p.dev_branch, err[:300])
                ok, out = gitops.deploy(p, head)
                db.add_message(thread_id, "idle", f"This change is now on the Pi ({head})." if ok else
                               f"Deploying this change failed; it goes out with the next build.\n\n{out[-1500:]}")
                db.kv_set(key, "deployed" if ok else "failed")
        if background:
            threading.Thread(target=go, daemon=True, name="deploy-missed").start()
        else:
            go()

    def start(self) -> None:
        self.drop_removed_projects()
        try:
            self.deploy_missed_build()
        except Exception:
            log.exception("deploying music-hunter #28 failed")
        self.recover()
        self.report_rollback()
        self.resume_applying()
        for name, step, wake, idle_s in (("chat", self.chat_dispatch, self.chat_wake, 30),
                                         ("build", self.build_step, self.build_wake, 60),
                                         ("feedback", self.feedback_step, self.feedback_wake, 120)):
            threading.Thread(target=self._loop, args=(name, step, wake, idle_s), daemon=True, name=name).start()
        threading.Thread(target=self._restart_watch, daemon=True, name="restart").start()

    def _may_start(self, name: str) -> bool:
        """Restarting onto a new version (or about to: the flag is there before the watcher sees it): nothing new
        starts, so a build can't slip in after idle-code's own deploy and hold the restart up. Sorting, checks and
        Plan answers don't wait for builds: they carry on while a build is still finishing, and stop once none is."""
        if not (self.stopping or RESTART_FLAG.exists()):
            return True
        return name == "chat" and "build" in self.busy

    def _loop(self, name: str, step, wake: threading.Event, idle_s: int) -> None:
        while True:
            with self.state_lock:
                if self._may_start(name):
                    self.busy.add(name)
            if name not in self.busy:         # restarting: this loop stops here (chat: until no build is running)
                if name != "chat":
                    threading.Event().wait()
                wake.wait(2)
                wake.clear()
                continue
            try:
                did = step()
            except Exception:
                log.exception("step failed")
                did = False
            finally:
                self.busy.discard(name)
            if not did and not self.stopping:
                wake.wait(idle_s)
                wake.clear()

    def _restart_watch(self) -> None:
        """Restart onto a newly deployed version once nothing is running (systemd starts it again)."""
        started, marked = time.time(), False
        while True:
            time.sleep(3)
            if not marked and VERSION and time.time() - started > 30:
                GOOD_FILE.write_text(VERSION + "\n")
                marked = True
            if not RESTART_FLAG.exists():
                continue
            with self.state_lock:
                self.stopping = True
            for w in (self.chat_wake, self.build_wake, self.feedback_wake):
                w.set()
            self.status["build"] = "restarting onto a new version when the current run finishes"
            while (self.busy or self.chatting or self.lock.locked() or self.renewal.active() or self.phone_jobs
                   or self.applying):
                time.sleep(1)
            for _ in range(LESSON_WAIT_S):       # a reply of goals' lessons is on its way through here
                if not getattr(helper, "doors_busy", bool)():
                    break
                time.sleep(1)
            RESTART_FLAG.unlink(missing_ok=True)
            log.info("restarting onto the new version")
            logging.shutdown()
            os._exit(0)

    def project(self, slug: str) -> Project:
        return self.cfg.projects[slug]

    def _record(self, kind: str, t: dict | None, p: Project, model: str, fn) -> claude.Result:
        before = db.last_reading()
        run_id = db.start_run(p.slug, kind, t["id"] if t else None, model, before, (t or {}).get("size"), "")
        logfile = DATA_DIR / "logs" / f"run-{run_id}.jsonl"
        tid = t["id"] if t and (kind != "triage" or t["title"]) else None   # sorting a new ticket can't be stopped

        mine = None
        doing = (time.monotonic(), claude.RunLog(logfile))

        def on_start(name: str) -> None:
            nonlocal mine
            if t:
                self.doing[t["id"]] = doing
            if tid is not None:
                mine = name
                with self.run_lock:
                    self.running[tid] = (name, kind)
        try:
            r: claude.Result = fn(logfile, on_start)
        finally:
            if t and self.doing.get(t["id"]) is doing:
                self.doing.pop(t["id"])
            with self.run_lock:
                if mine and self.running.get(tid, ("",))[0] == mine:
                    self.running.pop(tid)
                r_stopped = mine in self.stopped
                self.stopped.discard(mine)
        # Stopped: what I was shown when I pressed Stop holds, even if it had just finished as the kill came.
        r.stopped = r_stopped
        if r.auth_failed and not r.stopped:
            self._login_lost(r)
        if r.reading:
            db.add_reading(r.reading)
        outcome = "ok" if r.ok else ("stopped" if r.stopped else "limit" if r.limit_hit else
                                     "timeout" if r.timed_out else "error")
        db.end_run(run_id, outcome, r.cost, r.turns, r.reading)
        with db.connect() as c:
            c.execute("UPDATE runs SET log = ? WHERE id = ?", (str(logfile), run_id))
        return r

    def doing_now(self, t: dict) -> dict | None:
        """For the page: how long the run on a thread has been going (seconds), and what Claude is doing right now
        ("" while it's just thinking). None when nothing is running on it."""
        since, runlog = self.doing.get(t["id"]) or (0, None)
        return {"for_s": int(time.monotonic() - since), "step": runlog.step()} if runlog else None

    def _limit_pause(self, r: claude.Result) -> float:
        resets = [x for x in ((r.reading or {}).get("five_resets"), (r.reading or {}).get("seven_resets")) if x]
        reading = r.reading or {}
        if (reading.get("seven_day") or 0) >= 1 and reading.get("seven_resets"):
            return reading["seven_resets"] + 60
        if (reading.get("five_hour") or 0) >= 1 and reading.get("five_resets"):
            return reading["five_resets"] + 60
        resets = [x for x in resets if x > time.time()]
        return (min(resets) + 60) if resets else time.time() + 3600

    def _hit_limit(self, r: claude.Result) -> float:
        """A run hit the usage limit: sorting, checks, Plan answers and builds all wait for it to reset (it's the
        account's, so whatever ran next would hit it too). The page shows it on what's held, instead of Thinking."""
        until = max(self._limit_pause(r), self.limit_until())
        self.chat_paused_until = self.builds_paused_until = until
        db.kv_set("limit_until", str(until))
        self._chat_status()
        return until

    def limit_until(self) -> float:
        """When the usage limit that was hit resets (0: not held by it)."""
        until = max(self.chat_paused_until, self.builds_paused_until)
        return until if until > time.time() else 0.0

    def held_until(self, t: dict) -> float:
        """For the page: when a thread held up by the usage limit carries on (0: it isn't). A held thread isn't
        being worked on, so it isn't shown as Thinking, Checking or Running."""
        until = self.limit_until()
        return until if until and self._would_run(t) else 0.0

    def _would_run(self, t: dict) -> bool:
        """It would be sorted, checked, answered or built now if nothing held it up (and it isn't running)."""
        if t["id"] in self.running:
            return False
        if t["state"] in ("triage", "discussing"):
            return True
        return t["state"] == "queued" and bool(t["now"] or budget.in_night(self.cfg))

    # --- idle-code's Claude login --------------------------------------------------------------------------------------

    def login_needed(self) -> str:
        """Why the login was refused, while it waits to be renewed ("" when it works)."""
        return db.kv_get("login_needed") or ""

    def held_by_login(self, t: dict) -> bool:
        return bool(self.login_needed()) and self._would_run(t)

    def _login_lost(self, r: claude.Result) -> None:
        """A run was refused for its login: everything waits for a renewal on the page. Not if the login has been
        renewed since that run started (it ran with the old one): then it just runs again."""
        if r.used_token and r.used_token != claude.token_id(claude.token(self.cfg)):
            return
        if not self.login_needed():
            log.warning("Claude login refused: %s", r.error[:300])
        db.kv_set("login_needed", (r.error or "the login was refused").strip()[:300])
        self.status["gate"] = "waiting for Claude login to be renewed"

    def login_renewed(self) -> None:
        """A new login is saved: everything held for it carries on straight away."""
        db.kv_set("login_needed", "")
        self.backoff.clear()
        self.failures.clear()
        self.status["gate"] = ""
        log.info("Claude login renewed: carrying on")
        for slug in self.cfg.projects:           # a running app that uses it has the old one until it starts again
            for unit, svc in walls.commands(slug)["run"].items():
                if svc.get("claude"):
                    try:
                        subprocess.Popen(["systemctl", "--user", "try-restart", unit])
                    except OSError as e:
                        log.warning("restarting %s with the new login: %s", unit, e)
        self.chat_wake.set()
        self.build_wake.set()

    def login_status(self) -> dict:
        """For the page: whether the login needs renewing (refused, or running out soon), and any sign-in under way."""
        expires = login.expires_at(self.cfg)
        return {"needed": self.login_needed(), "expires": expires,
                "expiring": bool(expires) and expires - time.time() < login.WARN_BEFORE_S,
                "renewal": self.renewal.snapshot()}

    def retry_info(self, t: dict) -> dict | None:
        """For the page: a sorting, check or Plan answer that failed and is tried again later: why, and when."""
        at = self.backoff.get(t["id"], 0)
        if at <= time.time() or t["id"] in self.running or t["state"] not in ("triage", "discussing"):
            return None
        return {"at": at, "error": self.failures.get(t["id"], "")}

    def can_stop(self, t: dict) -> bool:
        """Stop works on it: it's running, or it's a chat waiting to be tried again (a failure, or the login)."""
        if t["id"] in self.running:
            return True
        waiting = self.retry_info(t) or self.held_by_login(t) or self.held_until(t)
        return bool(waiting) and (t["state"] == "discussing" or (t["state"] == "triage" and bool(t["title"])))

    # --- sorting new tickets ------------------------------------------------------------------------------------------

    def _next_chat(self, skip=()) -> tuple | None:
        """The next sorting, check or Plan answer that's due: (what does it, its thread)."""
        if time.time() < self.chat_paused_until or self.login_needed():
            return None
        for state, fn in (("triage", self.triage), ("discussing", self.discuss)):
            for t in db.threads(f"state = '{state}'"):
                if (t["id"] not in skip and t["project"] in self.cfg.projects
                        and self.backoff.get(t["id"], 0) <= time.time()):
                    return fn, t
        return None

    def chat_step(self) -> bool:
        """One sorting, check or Plan answer, run here and now (the loop starts each on a thread of its own)."""
        nxt = self._next_chat()
        if not nxt:
            self._chat_status()
            return False
        self._chat(*nxt, catch=False)
        return True

    def chat_dispatch(self) -> bool:
        """Every sorting, check and Plan answer that's due starts straight away on a thread of its own: they run
        alongside each other and alongside builds. One at a time per thread; the next waits for it to finish."""
        while self._may_start("chat"):
            with self.chat_lock:
                nxt = self._next_chat(skip=set(self.chatting))
                if not nxt:
                    break
                self.chatting[nxt[1]["id"]] = "starting"
            threading.Thread(target=self._chat, args=nxt, daemon=True, name=f"chat-{nxt[1]['id']}").start()
        self._chat_status()
        return False                              # wait for a wake: a new message, or a run that's finished

    def _chat(self, fn, t: dict, catch: bool = True) -> None:
        try:
            fn(t)
        except Exception:
            if not catch:
                raise
            log.exception("chat run failed for #%s", t["id"])
            self.backoff[t["id"]] = time.time() + 600
            self.failures[t["id"]] = "idle-code hit an error running it"
        finally:
            with self.chat_lock:
                self.chatting.pop(t["id"], None)
            self._chat_status()
            self.chat_wake.set()

    def _chat_doing(self, tid: int, what: str) -> None:
        with self.chat_lock:
            self.chatting[tid] = what
        self._chat_status()

    def _chat_status(self) -> None:
        with self.chat_lock:
            doing = [w for w in self.chatting.values() if w != "starting"]
        paused = (f"paused by the usage limit until {fmt_time(self.chat_paused_until)}"
                  if time.time() < self.chat_paused_until else
                  "waiting for Claude login to be renewed" if self.login_needed() else "")
        self.status["chat"] = ", ".join(doing + ([paused] if paused else [])) or "idle"

    def discuss(self, t: dict) -> None:
        """Ask mode: answer straight away, read-only, any time of day (SPEC.md §6)."""
        p = self.project(t["project"])
        self._chat_doing(t["id"], f"answering #{t['id']}")
        inbox = claude.Inbox()
        with self.inbox_lock:
            msgs = db.unseen_messages(t["id"]) if t["session_id"] else db.messages(t["id"])
            inbox.start = [m["id"] for m in msgs]
            self.inboxes[t["id"]] = inbox         # from here on, what I send is passed on to this run
        # The session may be a build's: say plainly that this is Plan, so it answers instead of trying to build.
        prompt = (f"Thread #{t['id']}: {t['title']}\n\n" if not t["session_id"] else PLAN_NOW) + fmt_messages(msgs)
        if not t["session_id"]:
            prompt += related_context(t)
        prompt += tool_context(t, building=False)
        if p.notes:
            prompt += "\n\nAbout this project:\n" + p.notes
        model = self.cfg.models.get("ask", self.cfg.models["build"])
        edits = self.edits.get(t["id"], 0)
        # In a copy of the session (fork): the session stays as it was before this answer, for a Stop or an edit.
        admin = self._admin(t, "ask", p)
        try:
            r = self._record("ask", t, p, model, lambda logfile, on_start: claude.run(
                self.cfg, p, kind="ask", prompt=prompt, system=prompt_file("ask.md"), model=model,
                session_id=t["session_id"], fork=True, readonly=True, attachments=attachments_dir(p.slug),
                stall_s=STALL_S, log_path=logfile, on_start=on_start, admin=admin, inbox=inbox))
        finally:
            self._close_inbox(t["id"], inbox)
            self.helper.revoke(admin)
        with self.edit_lock:
            if self.edits.get(t["id"], 0) != edits:   # I edited a message meanwhile: the edited version is answered
                return
            if r.stopped:                             # Stop (already shown): as if it never ran; what it was given
                return                                # goes with my next message
            if not r.ok:
                self._chat_failed(t, r)
                return
            # What it was given, at its start or while it ran. Anything it no longer took in is answered next.
            db.given_to_plan([m["id"] for m in msgs] + inbox.given, t["session_id"])
            self.failures.pop(t["id"], None)
            d = r.data or {}
            db.add_message(t["id"], "claude",
                           (d.get("reply") or claude.without_json(r.text)).strip()[:4000] or "(no reply)")
            upd = {"session_id": r.session_id or t["session_id"]}
            if (d.get("ask") or "").strip():
                upd["ask"] = d["ask"].strip()[:200]
            if not db.unseen_messages(t["id"]):
                upd["state"] = "waiting"
            db.update_thread(t["id"], **upd)

    def triage(self, t: dict) -> None:
        """Title it, and note any earlier threads it's about (context for its first run). It's always a thread of its
        own: sorting never moves it into another one or changes another thread. Then it's answered, or queued."""
        p = self.project(t["project"])
        self._chat_doing(t["id"], f"sorting #{t['id']}")
        if t["title"]:                            # not a new ticket: one under way, submitted for build
            return self.ready_check(t)
        msgs = db.unseen_messages(t["id"])
        # A report (+ menu) is always a new chat of its own: it names the chat it came from, which isn't a link to it.
        is_report = any((m["context"] or {}).get("report_of") for m in msgs)
        recent = [] if is_report else db.threads("project = ? AND id != ? AND state != 'merged' AND updated_at > ?",
                                                 (p.slug, t["id"], time.time() - 30 * 86400))
        lines = [f"- #{r['id']} [{STATE_WORDS.get(r['state'], r['state'])}] {r['title']}"
                 + (f" — asked: {r['ask']}" if r["ask"] else "") + (f" — {r['summary']}" if r["summary"] else "")
                 + (f" (review point: {r['review_point']})" if r["review_point"] else "") for r in recent[-20:]]
        none = "(none: it's a report, which always starts a thread of its own)" if is_report else "(none)"
        sent = (" I sent it with Build now: I want it built." if t["now"] else "")
        prompt = ("The new ticket:" + sent + "\n\n" + fmt_messages(msgs) + "\n\nRecent threads in this project:\n"
                  + ("\n".join(lines) or none))
        model = self.cfg.models["triage"]
        r = self._record("triage", t, p, model, lambda logfile, on_start: claude.run(
            self.cfg, p, kind="triage", prompt=prompt, system=prompt_file("triage.md"), model=model, readonly=True,
            attachments=attachments_dir(p.slug), timeout_s=900, log_path=logfile, persist=False,
            on_start=on_start))
        if not r.ok or not r.data:
            self._chat_failed(t, r)
            return
        d = r.data
        mode = "ask" if d.get("kind") == "ask" else "build"
        tool = tools.get(t["tool"])
        if tool:                                  # a tool chat starts at its first stage, whatever sorting thinks
            mode = "ask" if tool.stages[0].kind == "chat" else "build"
        ids = [] if is_report else d.get("related") or []
        if isinstance(d.get("follow_up_of"), int):            # the old key, should a run still give it
            ids = [d["follow_up_of"], *ids]
        related = []
        for i in ids if isinstance(ids, list) else []:
            o = db.thread(i) if isinstance(i, int) and i != t["id"] else None
            if o and o["project"] == p.slug and i not in related:
                related.append(i)
        db.update_thread(t["id"], title=(d.get("title") or "")[:60] or "Untitled", size=d.get("size"),
                         ask=(d.get("ask") or "").strip()[:200] or None, mode=mode,
                         related=json.dumps(related[:RELATED_THREADS]) if related else None,
                         **({"state": "discussing", "now": 0} if mode == "ask" else {"state": "queued"}))
        self.chat_wake.set()
        self.build_wake.set()

    def ready_check(self, t: dict) -> None:
        """The same decider, each time a ticket under way is submitted for build (Build in Open, a review comment):
        is there enough to build it without asking me anything? Yes: queued, and not checked again before it runs.
        No: back to Open in Plan, with what it needs from me."""
        p = self.project(t["project"])
        self._chat_doing(t["id"], f"checking #{t['id']}")
        msgs = db.messages(t["id"])
        prompt = (f"A ticket that's under way, which has just been submitted for build: #{t['id']} {t['title']}\n\n"
                  "The conversation so far:\n\n" + fmt_messages(msgs))
        model = self.cfg.models["triage"]
        r = self._record("triage", t, p, model, lambda logfile, on_start: claude.run(
            self.cfg, p, kind="triage", prompt=prompt, system=prompt_file("triage.md"), model=model, readonly=True,
            attachments=attachments_dir(p.slug), timeout_s=900, log_path=logfile, persist=False,
            on_start=on_start))
        if r.stopped:                                 # Stop while it's checked: already back in Open, in Plan
            return
        if not r.ok or not r.data:
            self._chat_failed(t, r)
            return
        d = r.data
        question = (d.get("question") or "").strip()
        if d.get("kind") == "ask" and question:
            if any(m["id"] > msgs[-1]["id"] for m in db.unseen_messages(t["id"])):
                return                                # I've sent more meanwhile: checked again with it, before it asks
            db.add_message(t["id"], "claude", question[:2000])
            db.update_thread(t["id"], state="waiting", mode="ask", now=0)
        else:
            db.update_thread(t["id"], state="queued")
        self.build_wake.set()

    def _chat_failed(self, t: dict, r: claude.Result) -> None:
        if r.limit_hit:
            self._hit_limit(r)
        elif r.auth_failed:
            pass                                      # held for the login (_record): no retries until it's renewed
        else:
            self.backoff[t["id"]] = time.time() + 600
            self.failures[t["id"]] = (r.error or "it failed").strip().splitlines()[0][:200]
            log.warning("chat run failed for #%s: %s", t["id"], r.error[:300])

    # --- runs: one at a time, at night or now; each answers or builds ------------------------------------------------

    def _reset_attempts_daily(self) -> None:
        day = str(int(budget.day_start(self.cfg)))
        if db.kv_get("attempts_day") != day:
            with db.connect() as c:
                c.execute("UPDATE threads SET attempts = 0")
            db.kv_set("attempts_day", day)

    def next_build(self, only_now: bool = False) -> dict | None:
        """only_now: the next one marked Now, past the night's own."""
        night = budget.in_night(self.cfg) and not only_now
        order = {s: i for i, s in enumerate(db.project_order(self.cfg.reports))}   # idle-code itself first
        cands = [t for t in db.threads("state = 'queued'")
                 if (night or t["now"]) and t["project"] in self.cfg.projects
                 and t["attempts"] < self.cfg.container["deploy_attempts"]]
        cands.sort(key=lambda t: (-t["resume"], order.get(t["project"], 99), db.sort_key(t), t["id"]))
        return cands[0] if cands else None

    def build_step(self) -> bool:
        self._reset_attempts_daily()
        if time.time() < self.builds_paused_until:
            self.status["gate"] = f"paused by the usage limit until {fmt_time(self.builds_paused_until)}"
            return False
        if self.login_needed():
            self.status["gate"] = "waiting for Claude login to be renewed"
            self.budget_wait = {}
            return False
        if self.applying:                       # what I pressed Apply on goes in before the next build
            self.status["build"] = "applying a change to the commands or the walls"
            return False
        t = self.next_build()
        if not t:
            self.status["build"] = "idle"
            self.budget_wait = {}
            return False
        p = self.project(t["project"])
        reading = budget.current(self.cfg, p)
        night = not t["now"]                    # started by the night window: it stays inside it, and under the line
        ok, why = budget.may_start(self.cfg, reading, night=night)
        self.budget_wait = {} if ok else self._budget_wait(t, reading, why)
        if not ok and night and (now := self.next_build(only_now=True)):     # Run now isn't held up behind it
            t, night = now, False
            ok, why = budget.may_start(self.cfg, reading, night=False)
            if not ok:
                self.budget_wait = self._budget_wait(t, reading, why)
        self.status["gate"] = why
        if not ok:
            self.build_wake.wait(budget.retry_in(self.cfg, reading, night))
            return False
        with self.lock:
            self.build(t)
        return True

    def _limit_message(self, t: dict, until: float) -> str:
        """A build cut off by the usage limit: when it really carries on. The reset may not be enough (today's line
        reached, or a night build whose reset falls in the daytime or the night's last minutes)."""
        at, why = budget.carries_on_at(self.cfg, db.last_reading(), night=not t["now"], after=until)
        msg = "Usage limit reached: the build stopped before finishing. "
        if at > until and why:
            return msg + f"The limit resets at {fmt_time(until)}, but {why}, so it carries on at {fmt_time(at)}."
        return msg + f"It carries on after the limit resets ({fmt_time(at)})."

    def _budget_wait(self, t: dict, reading: dict | None, why: str) -> dict:
        """For the page: the next build, held back by the budget, says why and when it carries on."""
        after = time.time()
        if why.startswith("5-hour") and (reading or {}).get("five_resets"):
            after = max(after, reading["five_resets"])
        at, _ = budget.carries_on_at(self.cfg, reading, night=not t["now"], after=after)
        return {"id": t["id"], "why": budget.plain(why), "at": at if reading else 0}     # 0: not known

    def build(self, t: dict) -> None:
        p = self.project(t["project"])
        self.status["build"] = f"building #{t['id']} ({p.slug})"
        gitops.ensure_dev(p)
        if gitops.has_changes(p) and self._park_cut_off(p, t["id"]):
            pass
        elif gitops.has_changes(p) and not t["resume"]:
            if gitops.put_aside(p, f"idle-orphan-{int(time.time())}"):
                log.warning("%s had uncommitted changes before #%s; stashed them", p.slug, t["id"])
        clash = ""
        if t["stashed"]:
            clash = gitops.unstash(p, t["id"])
            db.update_thread(t["id"], stashed=0)
        db.update_thread(t["id"], state="building")
        self._take_kept(t["id"])             # an earlier build's, waiting for Apply: this one takes over
        db.kv_set(f"work_of:{p.slug}", str(t["id"]))     # whose work is in the folder, if this is cut off
        start = gitops.head(p)               # what idle-code's commit of this build goes on top of
        elsewhere = len(db.commits("thread_id = ? AND project != ?", (t["id"], p.slug)))   # idle-code's: in others

        msgs = db.unseen_messages(t["id"]) if t["resume"] or t["session_id"] else db.messages(t["id"])
        if t["resume"]:
            prompt = ("You were cut off before finishing (stopped by the time or usage limit, or a restart). The work "
                      "so far is in /work. Carry on and finish the ticket.")
            if msgs:
                prompt += "\n\nNew since then:\n\n" + fmt_messages(msgs)
        else:
            if t["session_id"]:
                # The session may be a Plan chat's: say plainly that this is a build, and which block ends it.
                prompt = (BUILD_NOW + (STOPPED_NOTE if last_build_stopped(t["id"]) else "")
                          + "New in this thread since your last reply:\n\n" + fmt_messages(msgs))
            else:
                prompt = f"Thread #{t['id']}: {t['title']}\n\n" + fmt_messages(msgs) + related_context(t)
        prompt = clash + prompt + tool_context(t, building=True)
        tool = tools.get(t["tool"])
        sent_back = proposed = False
        stage = tool.stage(t["stage"]) if tool else None
        r = self._build_run(t, p, prompt, [m["id"] for m in msgs])

        while True:
            if gitops.undo_commits(p, start):   # it committed itself: idle-code commits, pushes and deploys it instead
                log.warning("#%s committed in its run; its commits are folded into idle-code's", t["id"])
            if r.auth_failed and not r.stopped:   # the login was refused: back in Queued until it's renewed
                worked = r.started_work or gitops.has_changes(p)
                db.update_thread(t["id"], state="queued", **({"resume": 1} if worked else {}))
                if r.started_work:
                    db.add_message(t["id"], "idle", "Claude's login stopped working part-way through this build; it "
                                                    "carries on once the login is renewed.")
                return
            if r.stopped:          # Stop (already back in Open): the work so far is parked for when it carries on
                stashed = gitops.stash(p, t["id"])
                if stashed:
                    db.add_message(t["id"], "idle", "The work so far is put aside, and comes back when it builds again.")
                db.update_thread(t["id"], stashed=int(stashed), resume=0)   # state: I may have sent something since
                return
            if not r.ok:
                until = self._hit_limit(r) if r.limit_hit else 0
                failed = not (r.limit_hit or r.night_cut)      # only real failures count towards deploy_attempts
                db.update_thread(t["id"], state="queued", resume=1, attempts=t["attempts"] + failed,
                                 session_id=r.session_id or t["session_id"])
                db.add_message(t["id"], "idle", self._limit_message(t, until) if r.limit_hit else
                               f"Build stopped before finishing ({r.error[:300]}); it carries on next time.")
                return
            d = r.data or {}
            proposed = self._take_proposal(t, p) or proposed  # a proposed change to the walls: for Apply or Discard
            if (d.get("ask") or "").strip():
                db.update_thread(t["id"], ask=d["ask"].strip()[:200])
            t = db.thread(t["id"])
            reply = (d.get("reply") or d.get("summary") or claude.without_json(r.text)).strip()[:4000] or "(no reply)"
            details = ""
            if len(reply.split()) > REPLY_WORDS_MAX:
                reply = self._shorten(t, p, reply)
                gitops.undo_commits(p, start)
            if d.get("finished") is False and not sent_back and DEPLOY_ASK.search(reply):
                sent_back = True                              # stopped to have me commit or deploy: that's idle-code's
                self.status["build"] = f"building #{t['id']} ({p.slug}), sent back to finish"
                r = self._build_run(t, p, FINISH_ANYWAY)
                continue
            if d.get("finished") is False:                    # it needs my decision: park the work so far
                stashed = gitops.stash(p, t["id"])
                db.add_message(t["id"], "claude", reply, details=details)
                db.update_thread(t["id"], stashed=int(stashed), resume=0, summary=reply[:300],
                                 **self._after_run(t))
                return
            plan = d.get("then") == "plan" or bool(tool)      # try it, then we keep talking: back to Plan
            if not gitops.has_changes(p):                     # an answer, nothing needed changing, or (idle-code)
                fixed = len(db.commits("thread_id = ? AND project != ?", (t["id"], p.slug))) > elsewhere  # elsewhere
                self._finish(t, reply, d.get("review_point"), changed=fixed, details=details, plan=plan)
                return
            sha = gitops.commit(p, t["id"], t["title"], reply)
            start = gitops.head(p)
            db.add_commit(t["id"], p.slug, sha)
            pushed, err = gitops.push(p, p.dev_branch)
            if not pushed:
                log.warning("push of %s failed: %s", p.dev_branch, err[:300])
            changed = gitops.changed_paths(p, sha)
            docs = [c for c in changed if tool and tool.owns(c) and c.endswith(".md")]
            point = d.get("review_point")
            if tool and changed and all(tool.owns(c) for c in changed):   # only its documents: nothing to deploy
                ok, out, point = True, "", None
            else:
                self.status["build"] = f"deploying #{t['id']} ({p.slug})"
                ok, out = gitops.deploy(p, sha)
            if ok:
                if stage and stage.kind == "work" and tool.stage(t["stage"] + 1):   # done: on to the next stage
                    db.update_thread(t["id"], stage=t["stage"] + 1)
                self._finish(t, reply, point, details=details, plan=plan, docs=docs)
                return
            if proposed:                                      # it may need its proposed commands: wait for Apply
                log.info("#%s: deploying %s failed; it waits for Apply:\n%s", t["id"], sha, out[-1500:])
                db.add_message(t["id"], "claude", reply, details=details, docs=docs)
                db.add_message(t["id"], "idle", f"Committed as {sha}, but not live yet: deploying it failed, probably "
                                                "because it needs the proposed commands. Press Apply at the top of the "
                                                "page and it deploys again with them.")
                db.kv_set(f"after_apply:{t['id']}", json.dumps(
                    {"summary": reply, "point": point, "plan": plan, "log": out[-1500:]}))
                db.update_thread(t["id"], state="waiting", now=0)
                return
            if walls.REFUSED in out:                          # it changes the walls: nothing a build can fix
                db.add_message(t["id"], "idle", "This is committed but not live: it changes what containers can do, "
                                                "which needs my Apply.\n\n" + out[-1500:])
                db.update_thread(t["id"], state="waiting", now=0, resume=0)
                return
            attempts = t["attempts"] + 1
            db.update_thread(t["id"], attempts=attempts)
            if attempts >= self.cfg.container["deploy_attempts"]:
                db.update_thread(t["id"], state="queued", resume=1)
                db.add_message(t["id"], "idle", f"Deploying failed {attempts} times tonight; trying again tomorrow.\n\n{out[-1500:]}")
                return
            self.status["build"] = f"building #{t['id']} ({p.slug}), fixing the deploy"
            r = self._build_run(t, p, "Your change is committed, but deploying it failed. Fix the cause in /work "
                                      "(idle-code commits and deploys again when you finish). If the cause is one of idle-code's commands "
                                      "for this project rather than your change, propose the fix to it as its notes say.\n\n" + out)

    def _park_cut_off(self, p: Project, thread_id: int) -> bool:
        """Another ticket's build was cut off and left its work in the folder (Run now went ahead of it): put it aside
        under that ticket, so it comes back when that one carries on."""
        owner = db.thread(int(db.kv_get(f"work_of:{p.slug}") or 0))
        if not owner or owner["id"] == thread_id or not owner["resume"] or owner["stashed"]:
            return False
        if not gitops.stash(p, owner["id"]):
            return False
        db.update_thread(owner["id"], stashed=1)
        return True

    def _shorten(self, t: dict, p: Project, reply: str) -> str:
        """A build's reply over the limit: the same session rewrites it once. The original stays if that fails."""
        n = len(reply.split())
        self.status["build"] = f"shortening #{t['id']}'s reply ({p.slug})"
        r = self._build_run(t, p, SHORTEN.format(n=n), take_more=False)   # what I send now gets its own run
        if r.ok and not r.stopped:
            short = ((r.data or {}).get("reply") or "").strip()[:4000]
            if short and len(short.split()) < n:
                return short
        log.warning("#%s: couldn't shorten its %s-word reply", t["id"], n)
        return reply

    def _build_run(self, t: dict, p: Project, prompt: str, given: list[int] = (), take_more: bool = True) -> claude.Result:
        """given: the messages in its prompt. With take_more, any others I've sent, or send while it runs, are passed on
        to it (claude.Inbox). What it took in is marked seen; the rest get a next run."""
        system = prompt_file("build.md")
        if p.notes:
            system += "\n\n## About this project\n" + p.notes
        model = self.cfg.models["build"]
        full = int(self.cfg.container["run_timeout_min"]) * 60
        timeout = full
        if not t["now"]:                          # a night build ends with the night: the day's windows are mine
            timeout = max(60, min(full, int(budget.night_left(self.cfg))))
        admin = self._admin(t, "build", p)
        heads = self._other_heads(p) if admin else {}
        inbox = claude.Inbox() if take_more else None
        if inbox:
            inbox.start = given
            with self.inbox_lock:
                for m in db.unseen_messages(t["id"]):
                    if m["id"] not in given:
                        inbox.send(m["id"], fmt_messages([m]))
                self.inboxes[t["id"]] = inbox
        try:
            r = self._record("build", t, p, model, lambda logfile, on_start: claude.run(
                self.cfg, p, kind="build", prompt=prompt, system=system, model=model, session_id=t["session_id"],
                attachments=attachments_dir(p.slug), timeout_s=timeout, log_path=logfile, on_start=on_start,
                admin=admin, inbox=inbox))
        finally:
            if inbox:
                self._close_inbox(t["id"], inbox)
            self.helper.revoke(admin)
            if admin:
                self._record_other_commits(t, heads)
        r.started_work = not r.auth_failed or (r.turns or 0) > 1
        if not r.started_work:                    # refused before it did anything: as if it never ran
            return r
        if r.timed_out and timeout < full:
            r.night_cut = True
            r.error = f"the night ended at {self.cfg.night_end}"
        db.mark_seen([*given, *(inbox.given if inbox else [])])
        if r.session_id:
            db.update_thread(t["id"], session_id=r.session_id)
            t["session_id"] = r.session_id
        return r

    # --- idle-code's own runs: other projects and the helper (SPEC.md §11) -------------------------------------------

    def _admin(self, t: dict, kind: str, p: Project) -> dict | None:
        """idle-code's own Plan and build runs reach the other projects and the helper; nothing else does."""
        if p.slug != self.cfg.reports or not self.helper.url:
            return None
        return self.helper.issue(t["id"], kind)

    def _other_heads(self, p: Project) -> dict[str, str]:
        heads = {}
        for q in self.cfg.projects.values():
            if q.slug != p.slug and (q.path / ".git").is_dir():
                heads[q.slug] = gitops.git(q, "rev-parse", "HEAD", check=False).stdout.strip()
        return heads

    def _record_other_commits(self, t: dict, heads: dict[str, str]) -> None:
        """Commits an idle-code build made in another project: listed on its thread, and pushed."""
        for slug, before in heads.items():
            q = self.cfg.projects.get(slug)
            if not q or not before:
                continue
            new = gitops.git(q, "rev-list", "--reverse", f"{before}..HEAD", check=False).stdout.split()
            for sha in new:
                db.add_commit(t["id"], slug, sha[:7])
            if new:
                log.info("#%s committed %s in %s", t["id"], len(new), slug)
                if q.push:
                    gitops.push(q, q.dev_branch)

    def _take_proposal(self, t: dict, p: Project) -> bool:
        """A build's proposed change to the walls (idle-code's .walls-proposed/) or to its own project's commands
        (another project's .commands-proposed/, which become projects/<slug>/…): kept aside for Apply or Discard on
        the page. True if there is one."""
        own = p.slug == self.cfg.reports
        src = p.path / (walls.PROPOSALS if own else walls.COMMAND_PROPOSALS)
        if not src.is_dir():
            return False
        files = sorted(str(f.relative_to(src)) for f in src.rglob("*") if f.is_file())
        dest = WALLS_DIR / str(t["id"])
        with self.apply_lock:
            shutil.rmtree(dest, ignore_errors=True)
        if any(f.is_symlink() for f in src.rglob("*")):     # a link could carry in a file from this PC
            shutil.rmtree(src, ignore_errors=True)
            db.add_message(t["id"], "idle", "Its proposed change had links in it, so it's dropped: propose files.")
            return False
        if not files:
            shutil.rmtree(src, ignore_errors=True)
            return False
        target = dest if own else dest / "projects" / p.slug
        with self.apply_lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(target))
        what = "the walls" if own else f"{p.slug}'s commands"
        db.add_message(t["id"], "idle", f"This proposes a change to {what} (" + ", ".join(files) + "). It isn't "
                                        "applied: Apply or Discard it in the bar at the top of the page.")
        return True

    def walls_pending(self) -> list[dict]:
        """Proposed changes to the walls, for the page: thread, files and the change. Not ones I've pressed Apply on."""
        with self.apply_lock:
            return self._walls_pending()

    def _walls_pending(self) -> list[dict]:
        out = []
        p = self.cfg.projects.get(self.cfg.reports)
        if not p or not WALLS_DIR.is_dir():
            return out
        for d in sorted(WALLS_DIR.iterdir(), key=lambda d: d.name):
            t = db.thread(int(d.name)) if d.name.isdigit() else None
            if not t:
                continue
            files = sorted(str(f.relative_to(d)) for f in d.rglob("*") if f.is_file())
            diff = []
            for f in files:
                old = (p.path / f).read_text().splitlines(True) if (p.path / f).is_file() else []
                diff += difflib.unified_diff(old, (d / f).read_text().splitlines(True), f"a/{f}", f"b/{f}")
            what = ("what containers can do" if t["project"] == self.cfg.reports and not all(
                f.startswith("projects/") for f in files) else "the commands idle-code runs")
            out.append({"thread": t["id"], "title": t["title"], "project": t["project"], "what": what,
                        "files": files, "diff": "".join(diff)[-20000:]})
        return out

    def apply_walls(self, thread_id: int, background: bool = False) -> None:
        """Apply: the proposed files go in, as one commit, approved and deployed (and the firewall loaded). They're set
        aside first, so the bar goes at once, a later proposal can't change what I applied, and a restart carries on
        with it. In the background it may wait for a build to finish; the next build waits for it."""
        with self.apply_lock:
            src = WALLS_DIR / str(thread_id)
            if not src.is_dir():
                return                            # pressed twice
            APPLYING_DIR.mkdir(parents=True, exist_ok=True)
            job = src.rename(APPLYING_DIR / f"{thread_id}-{time.time_ns()}")
            self.applying.append(job)
        if not background:
            self._apply(job)
            return
        if self.lock.locked():
            db.add_message(thread_id, "idle", "Applying this once the current build or deploy has finished.")
        threading.Thread(target=self._apply, args=(job,), daemon=True, name="walls").start()

    def resume_applying(self) -> None:
        """After a restart: what I'd pressed Apply on that wasn't in yet, oldest first."""
        jobs = sorted(APPLYING_DIR.iterdir(), key=lambda d: int(d.name.split("-")[1])) if APPLYING_DIR.is_dir() else []
        if jobs:
            self.applying += jobs
            threading.Thread(target=lambda: [self._apply(j) for j in jobs], daemon=True, name="walls").start()

    def _apply(self, job: Path) -> None:
        thread_id = int(job.name.split("-")[0])
        try:
            with self.lock:
                self._apply_files(thread_id, job)
        except Exception as err:
            log.exception("applying #%s's change failed", thread_id)
            with self.apply_lock:                 # back in the bar, unless there's a newer one
                back = WALLS_DIR / str(thread_id)
                if not back.exists():
                    WALLS_DIR.mkdir(parents=True, exist_ok=True)
                    job.rename(back)
            why = (getattr(err, "stderr", "") or str(err))[-1500:]
            db.add_message(thread_id, "idle", f"Applying the proposed change failed, so it's back at the top of the page:\n{why}")
        finally:
            shutil.rmtree(job, ignore_errors=True)
            with self.apply_lock:
                self.applying.remove(job)
            self.build_wake.set()

    def _apply_files(self, thread_id: int, src: Path) -> None:
        p = self.project(self.cfg.reports)
        files = sorted(str(f.relative_to(src)) for f in src.rglob("*") if f.is_file())
        t = db.thread(thread_id)
        slug = t["project"] if t else self.cfg.reports
        allowed = walls.WALL_PATHS if slug == self.cfg.reports else (f"projects/{slug}",)   # its own commands only
        bad = [f for f in files if not any(f == w or f.startswith(w + "/") for w in allowed)]
        if bad:
            db.add_message(thread_id, "idle", "Not applied: these aren't files it may propose: " + ", ".join(bad))
            return
        first = [s for s in self.cfg.projects if s != self.cfg.reports and f"projects/{s}/commands.toml" in files
                 and not (p.path / "projects" / s / "commands.toml").exists()]      # their first commands
        for f in files:
            (p.path / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / f, p.path / f)
        gitops.git(p, "add", "--", *files)
        fresh = gitops.git(p, "diff", "--cached", "--quiet", "--", *files, check=False).returncode != 0
        if fresh:                                 # not if a restart cut this off after its commit
            what = "Walls" if slug == self.cfg.reports else f"{slug} commands"
            gitops.git(p, "commit", "-q", "-m", f"#{thread_id} {what}: applied from the page" + gitops.TRAILER,
                       "--", *files)
        sha = gitops.head(p)
        if fresh:
            db.add_commit(thread_id, p.slug, sha)
        if p.push:
            gitops.push(p, p.dev_branch)
        walls.approve(p.path, sha)
        notes = []
        if "setup/firewall.nft" in files:
            ok, out = walls.install_firewall(p.path)
            notes.append("The firewall is loaded." if ok else "Loading the firewall failed: " + out)
        ok, out = gitops.deploy(p, sha)
        notes.append(f"Applied as {sha}; it goes live when idle-code is idle." if ok
                     else f"Applied as {sha}, but deploying it failed:\n{out[-1500:]}")
        again = [slug] if slug != self.cfg.reports and slug in self.cfg.projects and db.commits(
            "thread_id = ? AND project = ?", (thread_id, slug)) else []
        live = ok
        # Its first commands: what it had committed before was never deployed, so that goes out now.
        for s in (again or first) if ok else []:
            q = configmod.load().projects.get(s) or self.cfg.projects[s]   # with the commands just applied
            if s not in again and gitops.has_changes(q):
                notes.append(f"{s} has uncommitted changes, so it's deployed with its next build.")
                continue
            head = gitops.head(q)
            dok, dout = gitops.deploy(q, head)
            live = live and dok
            notes.append(f"{s} is deployed {'again ' if s in again else ''}with them ({head})." if dok
                         else f"Deploying {s} with them failed:\n{dout[-1500:]}")
        db.add_message(thread_id, "idle", " ".join(notes))
        if live:
            self._finish_applied(thread_id)

    def _finish_applied(self, thread_id: int) -> None:
        """A build that was waiting for Apply is live now: it finishes as it would have. Its reply is there already."""
        kept = self._take_kept(thread_id)
        t = db.thread(thread_id)
        if not kept or not t or t["state"] not in ("waiting", "done"):    # I've written since: its next build finishes it
            return
        self._settle(t, kept["summary"], kept["point"], plan=kept["plan"] and t["state"] != "done")

    def _take_kept(self, thread_id: int) -> dict | None:
        """What a build waiting for Apply left to finish with, once."""
        kept = db.kv_get(f"after_apply:{thread_id}")
        if kept:
            db.kv_set(f"after_apply:{thread_id}", "")
        return json.loads(kept) if kept else None

    def discard_walls(self, thread_id: int) -> None:
        with self.apply_lock:
            if not (WALLS_DIR / str(thread_id)).is_dir():
                return
            shutil.rmtree(WALLS_DIR / str(thread_id), ignore_errors=True)
        kept = self._take_kept(thread_id)
        db.add_message(thread_id, "idle", "Discarded the proposed change." + (
            f" The ticket's own change is committed, but without this, deploying it failed:\n{kept['log']}" if kept else ""))

    def _after_run(self, t: dict, done: bool = False) -> dict:
        """Messages I sent while it ran go in a next run (with the 'now' they were sent with). Otherwise a finished change
        closes itself (any review point is on the review list), and an answer or a question waits for me."""
        if db.unseen_messages(t["id"]):
            return {"state": "queued"}
        return {"state": "done" if done else "waiting", "now": 0}

    def _finish(self, t: dict, summary: str, review_point: str | None, changed: bool = True, details: str = "",
                plan: bool = False, docs: list[str] | None = None) -> None:
        """A change is done and closes itself; an answer waits for me. Anything with a review point (new, or from an
        earlier attempt) goes (back) on the review list. With plan (Claude is sure I want to try it and keep talking),
        it goes back to Open as a Plan chat instead of closing. docs: the documents it wrote (a tool chat's), shown
        under the reply."""
        db.add_message(t["id"], "claude", summary, details=details, docs=docs)
        self._settle(t, summary, review_point, changed, plan)

    def _settle(self, t: dict, summary: str, review_point: str | None, changed: bool = True, plan: bool = False) -> None:
        """_finish without the reply: the ticket's state and its review point."""
        point = (review_point or "").strip() or None
        if not point and t["review_point"] and changed:
            point = t["review_point"]
            if not point.endswith("(another attempt)"):
                point += " (another attempt)"
        review_state = "open" if point and changed else t["review_state"]
        after = self._after_run(t, done=changed)
        if plan and after["state"] != "queued":
            after.update(state="waiting", mode="ask")
        db.update_thread(t["id"], summary=summary[:300], review_point=point or t["review_point"],
                         review_state=review_state, resume=0, attempts=0, **after)

    # --- feedback boxes ----------------------------------------------------------------------------------------------

    def feedback_step(self) -> bool:
        """New notes from each project's in-app feedback box become tickets."""
        for p in self.cfg.projects.values():
            if not p.feedback.get("url"):
                continue
            try:
                notes = fetch_feedback(p)
            except Exception as e:
                log.info("feedback for %s not reachable: %s", p.slug, e)
                continue
            key = f"feedback:{p.slug}"
            last = db.kv_get(key)
            top = max((n["id"] for n in notes), default=0)
            if last is None:                     # first time: start from now, not from old notes
                db.kv_set(key, str(top))
                continue
            for n in sorted((n for n in notes if n["id"] > int(last)), key=lambda n: n["id"]):
                ctx = {"note": n["id"], "at": n.get("at"), "page": n.get("page")}
                extra = n.get("context") or {}       # the Pi sends it as an object (older boxes: a JSON string)
                if isinstance(extra, str):
                    try:
                        extra = json.loads(extra)
                    except json.JSONDecodeError:
                        extra = {}
                if isinstance(extra, dict):
                    ctx.update(extra)
                self.new_ticket(p.slug, n["text"], {k: v for k, v in ctx.items() if v not in (None, "")},
                                self.feedback_log(p, n.get("at")))
                db.kv_set(key, str(n["id"]))
        return False

    def feedback_log(self, p: Project, at) -> list[tuple[str, bytes]]:
        """The project's log around a feedback note (commands.toml's feedback_log), to go with its ticket."""
        if not p.feedback_log or not isinstance(at, str) or not FEEDBACK_AT.fullmatch(at):
            return []                                 # the time is passed to a command: a plain date and time only
        ok, out = gitops.sh(p, p.feedback_log, timeout=120, env={"IDLE_FEEDBACK_AT": at}, tail=500_000)
        if not ok:
            log.info("feedback log for %s at %s failed: %s", p.slug, at, out[-300:])
        return [("log.txt" if ok else "log-failed.txt", out.encode())] if out.strip() else []

    # --- my actions -------------------------------------------------------------------------------------------------

    def new_ticket(self, project: str, text: str, context: dict | None = None,
                   attachments: list[tuple[str, bytes]] | None = None, now: bool = False, tool: str = "") -> int:
        """Sorting decides what it is: a Plan chat (answered straight away) or a clear instruction (queued to build).
        A tool chat (+ menu) is sorted only for its title: it starts at the tool's first stage."""
        if tool and not tools.get(tool):
            raise ValueError(f"No tool {tool!r}")
        tid = db.new_thread(project)
        if tool:
            db.update_thread(tid, tool=tool, stage=0)
        if now:                                   # before its message, so sorting can't see it without: a build signal
            db.update_thread(tid, now=1)
        self.add_message(tid, text, context, attachments, now)
        return tid

    def add_message(self, thread_id: int, text: str, context: dict | None = None,
                    attachments: list[tuple[str, bytes]] | None = None, now: bool = False,
                    keep_ask: bool = False) -> None:
        """Ask mode: answered straight away. Build mode: for tonight, or now if asked (Run now)."""
        t = db.thread(thread_id)
        mid = db.add_message(thread_id, "me", text, context)
        if attachments:
            folder = attachments_dir(t["project"]) / str(mid)
            folder.mkdir(parents=True, exist_ok=True)
            names = []
            for name, data in attachments:
                safe = Path(name).name or "file"
                (folder / safe).write_bytes(data)
                names.append(f"{mid}/{safe}")
            with db.connect() as c:
                c.execute("UPDATE messages SET attachments = ? WHERE id = ?", (json.dumps(names), mid))
        upd: dict = {}
        if t["state"] != "triage" and not keep_ask:   # what I'm asking now, in my words until the next run sums it up
            upd["ask"] = ask_line(text)
        state = t["state"]
        if state == "discussing" and t["mode"] == "build":   # Build while a Plan answer is coming: build instead
            state = "dropped" if self._drop_plan_answer(thread_id, upd, now) else db.thread(thread_id)["state"]
        if state == "dropped":
            pass
        elif state in ("waiting", "done") and t["mode"] == "ask":
            upd["state"] = "discussing"
        elif state in ("waiting", "done"):          # submitted for build: checked once, now, that there's enough
            upd |= {"state": "triage" if t["title"] else "queued", "now": int(now)}
        elif state == "discussing":
            pass                                      # passed on to the answer under way (_pass_on)
        elif state == "building":
            upd["now"] = int(now)                     # should it need a run after this one
        elif now:
            upd["now"] = 1
        if upd:
            db.update_thread(thread_id, **upd)
        if state in ("discussing", "building"):
            self._pass_on(thread_id, mid)
        self.backoff.pop(thread_id, None)
        self.chat_wake.set()
        self.build_wake.set()

    def _pass_on(self, thread_id: int, mid: int) -> None:
        """A message sent while a run is going on its ticket goes to that run, so its one reply covers it too. Not if the
        run has just finished: then it gets the next one."""
        with self.inbox_lock:
            inbox = self.inboxes.get(thread_id)
            m = next((m for m in db.unseen_messages(thread_id) if m["id"] == mid), None)
            if inbox and m and mid not in inbox.start and mid not in inbox.sent.values():
                inbox.send(mid, fmt_messages([m]))

    def _close_inbox(self, thread_id: int, inbox: claude.Inbox) -> None:
        with self.inbox_lock:
            if self.inboxes.get(thread_id) is inbox:
                self.inboxes.pop(thread_id)

    def _drop_plan_answer(self, thread_id: int, upd: dict, now: bool) -> bool:
        """Sent in Build while a Plan answer is coming: that answer is thrown away (killed if it's running) and the
        ticket goes to be built, given everything the answer was given too. False if the answer finished first."""
        with self.edit_lock:
            t = db.thread(thread_id)
            if t["state"] != "discussing":           # it finished just before: sent as if after it
                return False
            self.edits[thread_id] = self.edits.get(thread_id, 0) + 1   # discuss() discards its result
            upd |= {"state": "triage" if t["title"] else "queued", "now": int(now)}
            db.update_thread(thread_id, **upd)
            upd.clear()
        if self._take_run(thread_id):
            db.add_message(thread_id, "idle", "Stopped the Plan answer to build instead. The build has your last "
                                              "question too.")
        return True

    def stop(self, thread_id: int) -> None:
        """Stop on the page: the run on this ticket is killed. Plan: as if it never answered. Build: its work so far
        is put aside for when it carries on. Either way it's back in Open, waiting on me, straight away: the run
        winds up in the background (a build stashes its work when its container has gone)."""
        with self.edit_lock:                      # not halfway through a Plan answer being written
            t = db.thread(thread_id)
            with self.run_lock:
                run = self.running.pop(thread_id, None)
                self.doing.pop(thread_id, None)
                self.inboxes.pop(thread_id, None)
                if run:
                    self.stopped.add(run[0])
                elif not self.can_stop(t):
                    raise ValueError("Nothing is running on this ticket that can be stopped")
            kind = run[1] if run else t["state"]
            self.backoff.pop(thread_id, None)     # waiting to be tried again (a failure, or the login): not any more
            self.failures.pop(thread_id, None)
            db.add_message(thread_id, "idle", "Stopped.")
            db.update_thread(thread_id, state="waiting", now=0, **({"mode": "ask"} if kind == "triage" else {}))
        if run:
            self._kill(run[0])

    def _take_run(self, thread_id: int) -> bool:
        """An edit, or Build sent while a Plan answer is coming: the run on this ticket is killed, its result unused."""
        with self.run_lock:
            run = self.running.pop(thread_id, None)
            self.doing.pop(thread_id, None)
            self.inboxes.pop(thread_id, None)
            if run:
                self.stopped.add(run[0])
        if run:
            self._kill(run[0])
        return bool(run)

    def _kill(self, name: str) -> None:
        """In the background: docker takes a moment, and nothing waits for it."""
        threading.Thread(target=subprocess.run, args=(["docker", "kill", name],), kwargs={"capture_output": True},
                         daemon=True, name=f"kill-{name}").start()

    def edit_message(self, thread_id: int, mid: int, text: str) -> None:
        """Edit one of my messages in Plan, like Claude's chat: what came after it is deleted, Claude's session goes
        back to the copy from before it was given this message, and the edited version is answered."""
        with self.edit_lock:
            t = db.thread(thread_id)
            msgs = db.messages(thread_id)
            if mid not in editable(t, msgs):
                raise ValueError("Only my messages since the last build can be edited, in Plan")
            m = next(x for x in msgs if x["id"] == mid)
            self.edits[thread_id] = self.edits.get(thread_id, 0) + 1   # an answer still running is thrown away
            for g in db.delete_messages_after(thread_id, mid):
                if g["attachments"]:
                    shutil.rmtree(attachments_dir(t["project"]) / str(g["id"]), ignore_errors=True)
            upd: dict = {"state": "discussing", "ask": ask_line(text)}
            with db.connect() as c:
                if m["seen_by_claude"]:
                    # Back to the session the answer to it carried on (each answer is a copy: that one is as it
                    # was). Whatever else that answer was given goes again with the edited message.
                    upd["session_id"] = m["given_session"] or None
                    c.execute("UPDATE messages SET seen_by_claude = 0, given_session = NULL "
                              "WHERE thread_id = ? AND id < ? AND given_session = ?",
                              (thread_id, mid, m["given_session"]))
                c.execute("UPDATE messages SET text = ?, seen_by_claude = 0, given_session = NULL WHERE id = ?",
                          (text, mid))
            db.update_thread(thread_id, **upd)
        self._take_run(thread_id)
        self.backoff.pop(thread_id, None)
        self.chat_wake.set()

    def report(self, thread_id: int, text: str) -> int:
        """Report in a chat's + menu: a conversation that didn't go how I wanted becomes a ticket on idle-code itself
        (cfg.reports), with the conversation and its runs' logs attached, so Claude there can see what went wrong."""
        t = db.thread(thread_id)
        if self.cfg.reports not in self.cfg.projects:
            raise ValueError(f"No project {self.cfg.reports!r} to report to")
        ref = f"{t['project']} #{t['id']}"
        files = [(f"thread-{t['id']}.md", report_transcript(t).encode())] + report_logs(t)
        return self.new_ticket(self.cfg.reports, f"Report on {ref} \"{t['title'] or 'untitled'}\": {text}",
                               {"report_of": ref}, files)

    def add_project(self, req: projects_admin.Request, confirm: bool) -> dict:
        """＋ next to the tabs: check the form (what would change in git or on GitHub), or do it. The project's tab
        appears straight away: it's added to the running settings as well as to config.toml."""
        with self.project_lock:
            if not confirm:
                return {"warnings": projects_admin.plan(self.cfg, req).warnings}
            p = projects_admin.create(self.cfg, req)
            self.cfg.projects = {**self.cfg.projects, p.slug: p}     # a new dict: loops reading the old one carry on
            db.init([p.slug])
        tid = None
        if projects_admin.is_link(req.text) and req.look_over:    # an existing repo: a first Plan chat about it
            tid = db.new_thread(p.slug, state="discussing", title="Look over the project")
            db.update_thread(tid, mode="ask", ask="How to run, test and deploy it, and what it needs")
            db.add_message(tid, "me", LOOK_OVER)
            self.chat_wake.set()
        return {"slug": p.slug, "thread": tid, "path": projects_admin.show(p.path)}

    def remove_project(self, slug: str) -> dict:
        """Remove on a tab: the project goes from the page and from config.toml, and nothing else. Its folder, GitHub
        repo, container network and chats stay; its settings are kept aside, so ＋ can add it back as it was."""
        with self.project_lock:
            if slug not in self.cfg.projects:
                raise projects_admin.Refused(f"No project {slug}")
            if slug == self.cfg.reports:
                raise projects_admin.Refused("idle-code itself can't be removed")
            with self.run_lock:
                busy = any((db.thread(tid) or {}).get("project") == slug for tid in self.running)
            if busy or db.threads("project = ? AND state = 'building'", (slug,)):
                raise projects_admin.Refused(f"Something is running on {slug}: try again when it's finished")
            if not projects_admin.remove_from_config(slug):
                raise projects_admin.Refused(f"{slug} isn't in config.toml, so it can't be removed from the page")
            self.cfg.projects = {k: v for k, v in self.cfg.projects.items() if k != slug}   # a new dict, as in add
        log.info("removed project %s from the page", slug)
        return {"ok": True}

    def phone_app_status(self, slug: str) -> dict:
        return phone_app.status(self.project(slug), self.phone_jobs.get(slug))

    def phone_app(self, slug: str, name: str | None = None, url: str | None = None) -> dict:
        """Make phone app / Rebuild phone app in the project's settings: in the background, on this PC (scripts/
        phone-app.sh). Not during a build's git work (it commits to the project), and a restart waits for it."""
        p = self.project(slug)
        if name is not None:
            phone_app.check_name(name)
        if url is not None:
            phone_app.check_url(url)
        with self.state_lock:
            if self.stopping or RESTART_FLAG.exists():
                raise phone_app.Refused("idle-code is restarting onto a new version: try again in a minute")
            if slug in self.phone_jobs:
                raise phone_app.Refused("It's already being built")
            self.phone_jobs[slug] = {"step": "Waiting for the build that's running to finish", "at": time.time()}

        def step(text: str) -> None:
            self.phone_jobs[slug] = {**self.phone_jobs.get(slug, {}), "step": text}

        def go() -> None:
            try:
                with self.lock:
                    step("Starting")
                    res = phone_app.go(p, name, url, step)
                log.info("%s phone app: %s", slug, "built " + res.get("apk", "") if res["ok"] else res["error"])
            except Exception as e:
                log.exception("%s phone app failed", slug)
                phone_app.save_last(slug, {"ok": False, "at": time.time(), "error": f"idle-code hit an error: {e}"})
            finally:
                self.phone_jobs.pop(slug, None)

        if not self.lock.locked():
            step("Starting")
        threading.Thread(target=go, daemon=True, name=f"phone-app-{slug}").start()
        return self.phone_app_status(slug)

    def add_back_project(self, slug: str) -> dict:
        """＋ on a project removed earlier: back as it was, with its settings, tab position and chats."""
        with self.project_lock:
            p = projects_admin.add_back(self.cfg, slug)
            self.cfg.projects = {**self.cfg.projects, p.slug: p}
            db.init([p.slug])
        self.chat_wake.set()
        self.build_wake.set()
        return {"slug": p.slug, "path": projects_admin.show(p.path)}

    def close(self, thread_id: int) -> None:
        """Resolve (ask mode) or ✕: off the board, nothing to build."""
        db.update_thread(thread_id, state="done", now=0)

    def set_mode(self, thread_id: int, mode: str) -> None:
        db.update_thread(thread_id, mode="ask" if mode == "ask" else "build")

    def build_it(self, thread_id: int, now: bool = False) -> None:
        """The Build button: build what we've discussed (tonight, or now)."""
        db.update_thread(thread_id, mode="build")
        self.add_message(thread_id, "Go ahead and build it, as we discussed.", now=now, keep_ask=True)

    def back_to_plan(self, thread_id: int) -> None:
        """A waiting ticket, taken off the build queue and back to Open in Plan mode (the page's Plan switch + send).
        A build that was cut off left its work in the project: park it, as a question does, for when it's built."""
        t = db.thread(thread_id)
        if t["state"] != "queued":
            raise ValueError("Only a ticket waiting to be built can go back to Plan")
        upd: dict = {"mode": "ask", "state": "waiting", "now": 0}
        said = [m for m in db.messages(thread_id) if m["author"] != "idle"]
        if said and said[-1]["author"] == "me" and (not t["session_id"] or db.unseen_messages(thread_id)):
            upd["state"] = "discussing"              # Claude hasn't answered me yet: answer it now, as a chat
            self.chat_wake.set()
        if t["resume"]:
            if not self.lock.acquire(blocking=False):
                raise ValueError("A build is running: try again when it's finished")
            try:
                if not t["stashed"] and gitops.stash(self.project(t["project"]), thread_id):   # (or parked already)
                    upd["stashed"] = 1
                upd["resume"] = 0
            finally:
                self.lock.release()
        db.update_thread(thread_id, **upd)

    def next_stage(self, thread_id: int) -> None:
        """Next on a tool chat: on to its next stage. A chat stage is answered straight away (it opens with its
        questions); a work stage is queued like a build (tonight, or ⚡ now)."""
        t = db.thread(thread_id)
        tool, i = tools.get(t["tool"]), upcoming_stage(t)
        if i is None:
            raise ValueError("There's no next stage")
        if t["state"] != "waiting":
            raise ValueError("Wait until it has answered")
        nxt = tool.stage(i)
        db.add_message(thread_id, "me", f"Next: {nxt.name}.")
        work = nxt.kind == "work"
        db.update_thread(thread_id, stage=i, mode="build" if work else "ask",
                         state="queued" if work else "discussing", now=0, ask=f"{tool.label}: {nxt.name}")
        self.chat_wake.set()
        self.build_wake.set()

    def document(self, thread_id: int, path: str) -> str:
        """A document a tool chat wrote, as it is now on the project's dev branch (only one this thread wrote)."""
        t = db.thread(thread_id)
        if not any(path in m["docs"] for m in db.messages(thread_id)):
            raise ValueError("Not a document from this chat")
        p = self.project(t["project"])
        r = gitops.git(p, "show", f"{p.dev_branch}:{path}", check=False)
        if r.returncode != 0:
            raise ValueError(f"{path} isn't on {p.dev_branch} any more")
        return r.stdout

    def run_now(self, thread_id: int) -> None:
        db.update_thread(thread_id, now=1)
        self.build_wake.set()

    # --- review -----------------------------------------------------------------------------------------------------

    def review_items(self) -> list[dict]:
        return [t for t in db.threads("state IN ('waiting', 'done') AND review_state = 'open'")
                if t["project"] in self.cfg.projects]       # a removed project's threads stay in the database, unseen

    def tick(self, thread_id: int) -> None:
        db.update_thread(thread_id, review_state="passed")

    def review_comment(self, thread_id: int, text: str) -> None:
        db.add_message(thread_id, "me", "From my review — this isn't right yet: " + text)
        db.update_thread(thread_id, review_state=None, state="triage", mode="build")   # checked once, like any ticket
        self.chat_wake.set()

    def finish_review_bg(self, project: str) -> None:
        """Done on a project's review list: its approved work goes to main in the background."""
        def go():
            try:
                res = self.finish_review(project)
                if res["moved"]:
                    log.info("%s: moved %s to main. %s", project, res["moved"], res["release"][-500:])
            except Exception:
                log.exception("moving %s to main failed", project)
        threading.Thread(target=go, daemon=True, name="to-main").start()

    def finish_review(self, project: str) -> dict:
        """Copy approved work onto main, release, and put dev back on the Pi (SPEC.md §8)."""
        p = self.project(project)
        with self.lock:
            ready = {t["id"] for t in db.threads(
                "project = ? AND state IN ('waiting', 'done') AND (review_state = 'passed' OR review_point IS NULL)",
                (project,))}
            pending = [(c["thread_id"], c["sha"]) for c in db.commits("project = ? AND on_main = 0", (project,))
                       if c["thread_id"] in ready]
            if not pending:
                return {"moved": [], "held": {}, "release": "", "redeploy": ""}
            moved, held, release_out = gitops.to_main(p, pending)
            with db.connect() as c:
                for tid in moved:
                    c.execute("UPDATE commits SET on_main = 1 WHERE thread_id = ? AND project = ?", (tid, project))
                    c.execute("UPDATE threads SET review_state = 'released' WHERE id = ? AND review_state = 'passed'",
                              (tid,))
            for tid, why in held.items():
                db.add_message(tid, "idle", "Not copied to main in the review session: " + why)
            redeploy = ""
            if moved:
                head = gitops.git(p, "rev-parse", "--short", "HEAD").stdout.strip()
                steps = [s for s in p.deploy if not s.get("when")]
                for s in steps:
                    ok, out = gitops.run_step(p, s)
                    redeploy += out
                if p.check:
                    ok, out = gitops.sh(p, p.check.replace("{sha}", head))
                    redeploy += ("\ncheck ok" if ok else "\ncheck failed: " + out)
            return {"moved": moved, "held": held, "release": release_out, "redeploy": redeploy[-2000:]}


def ask_line(text: str) -> str:
    """What I'm asking now, in my words until the next run sums it up: my message's first line."""
    first = text.strip().splitlines()[0] if text.strip() else ""
    return first[:140] + ("…" if len(first) > 140 or "\n" in text.strip() else "")


def editable(t: dict, msgs: list[dict]) -> set[int]:
    """My messages I can edit: in Plan, since the thread's last build started (nothing built can be edited away),
    and either not answered yet or answered in a copy of the session that editing can go back to."""
    if not t or t["mode"] != "ask" or t["state"] not in ("waiting", "discussing"):
        return set()
    with db.connect() as c:
        since = c.execute("SELECT MAX(started_at) FROM runs WHERE thread_id = ? AND kind = 'build'",
                          (t["id"],)).fetchone()[0] or 0
    return {m["id"] for m in msgs if m["author"] == "me" and m["created_at"] > since
            and (not m["seen_by_claude"] or m.get("given_session") is not None)}


def last_build_stopped(thread_id: int) -> bool:
    with db.connect() as c:
        r = c.execute("SELECT outcome FROM runs WHERE thread_id = ? AND kind = 'build' ORDER BY id DESC LIMIT 1",
                      (thread_id,)).fetchone()
    return bool(r) and r["outcome"] == "stopped"


REPORT_LOG_MAX = 2_000_000       # per run log attached to a report: its start (the prompt) and its end are kept
REPORT_LOGS_MAX = 6_000_000      # all of a report's run logs together, newest first


def thread_runs(t: dict) -> list[dict]:
    """The runs for a thread, and for tickets that were sorted into it."""
    with db.connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM runs WHERE thread_id = ? OR thread_id IN (SELECT id FROM threads WHERE merged_into = ?)"
            " ORDER BY id", (t["id"], t["id"]))]


def report_transcript(t: dict, runs: bool = True) -> str:
    """A conversation as one Markdown file: the thread, its runs (for a report), then every message."""
    lines = [f"# {t['project']} #{t['id']}: {t['title'] or 'untitled'}", ""]
    for k in ("mode", "state", "ask", "summary", "review_point", "review_state", "size"):
        if t.get(k):
            lines.append(f"- {k}: {' '.join(str(t[k]).split())}")     # one line each, so the list holds together
    lines.append(f"- created: {fmt_time(t['created_at'])}, last change: {fmt_time(t['updated_at'])}")
    shas = [c["sha"][:7] for c in db.commits("thread_id = ?", (t["id"],))]
    if shas:
        lines.append(f"- commits on {t['project']}: {', '.join(shas)}")
    runs = thread_runs(t) if runs else []
    if runs:
        lines += ["", "## Runs", "", "| run | thread | kind | model | started | seconds | turns | cost | outcome | log |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for r in runs:
            log_name = f"run-{r['id']}.jsonl" if r["log"] and Path(r["log"]).is_file() else ""
            secs = round(r["seconds"]) if r["seconds"] else ""
            cost = f"${r['cost']:.2f}" if r["cost"] else ""
            lines.append(f"| {r['id']} | #{r['thread_id']} | {r['kind']} | {r['model'] or ''} | "
                         f"{fmt_time(r['started_at'])} | {secs} | {r['turns'] or ''} | {cost} | "
                         f"{r['outcome'] or 'running'} | {log_name} |")
    lines += ["", "## Conversation", ""]
    for m in db.messages(t["id"]):
        who = {"me": "Me", "claude": "Claude", "idle": "idle-code"}.get(m["author"], m["author"])
        body = m["text"] + (f"\n\n{m['details']}" if m.get("details") else "")
        if m["attachments"]:
            body += "\n\nAttachments: " + ", ".join(m["attachments"])
        lines += [f"### {who}, {fmt_time(m['created_at'])}", body, ""]
    return "\n".join(lines)


RELATED_THREADS = 2              # earlier threads sorting may link a new ticket to
RELATED_MAX = 8000               # characters of each one's conversation given to the new ticket's first run


def upcoming_stage(t: dict) -> int | None:
    """The stage Next goes to: the following one, or this one if it's a work stage that hasn't been done (taken back
    to Plan before it ran, or it stopped to ask me something). A work stage that's done moves on by itself."""
    tool = tools.get(t.get("tool"))
    if not tool:
        return None
    cur = tool.stage(t["stage"])
    if cur and cur.kind == "work":
        return t["stage"]
    return t["stage"] + 1 if tool.stage(t["stage"] + 1) else None


def tool_context(t: dict, building: bool) -> str:
    """A tool chat's runs are told the tool, its stage and what that stage is for (SPEC.md §13)."""
    tool = tools.get(t.get("tool"))
    return "\n\n" + tools.note(tool, t["stage"], building) if tool else ""


def related_context(t: dict) -> str:
    """The earlier threads sorting linked this ticket to, for its first run: what was asked, answered and changed."""
    parts = []
    for i in json.loads(t.get("related") or "[]"):
        o = db.thread(i)
        if not o:
            continue
        text = report_transcript(o, runs=False)
        if len(text) > RELATED_MAX:               # the start (what it's about) and the end (where it got to)
            text = text[:RELATED_MAX // 4] + "\n\n… (cut) …\n\n" + text[-RELATED_MAX * 3 // 4:]
        parts.append(text)
    if not parts:
        return ""
    return ("\n\n## Earlier threads that may be related\nContext only: don't redo them or carry them on here. Their "
            "commits are in git's history.\n\n" + "\n\n---\n\n".join(parts))


def report_logs(t: dict) -> list[tuple[str, bytes]]:
    """The thread's run logs (stream-json: each run's prompt and what Claude did), newest first, within a size budget.
    A long one keeps its start and end."""
    out, total = [], 0
    for r in reversed(thread_runs(t)):
        f = Path(r["log"]) if r["log"] else None
        if not f or not f.is_file():
            continue
        data = f.read_bytes()
        if len(data) > REPORT_LOG_MAX:
            head, tail = REPORT_LOG_MAX // 4, REPORT_LOG_MAX * 3 // 4
            data = data[:head] + b"\n... (cut: the middle of this log was too long to attach) ...\n" + data[-tail:]
        if total + len(data) > REPORT_LOGS_MAX:
            break
        total += len(data)
        out.append((f"run-{r['id']}.jsonl", data))
    return out


def env_value(p: Project, key: str) -> str | None:
    f = p.path / ".env"
    if not f.exists():
        return None
    for line in f.read_text().splitlines():
        k, _, v = line.partition("=")
        if k.strip() == key:
            return v.strip().strip('"').strip("'")
    return None


def fetch_feedback(p: Project) -> list[dict]:
    import urllib.request
    req = urllib.request.Request(p.feedback["url"])
    tok = env_value(p, p.feedback.get("token", "")) if p.feedback.get("token") else None
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def disk_note() -> str:
    free = shutil.disk_usage(DATA_DIR).free / 1e9
    return f"{free:.0f} GB free"
