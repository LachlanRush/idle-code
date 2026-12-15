"""Renewing idle-code's Claude login from the page. `claude setup-token` runs in a throwaway container, driven through
a terminal: its sign-in link goes to the page, the code I get after signing in comes back from it and is typed in, and
the token it prints (a 1-year login) is tried and then saved. Neither the token nor the code is ever shown or logged."""
from __future__ import annotations

import fcntl
import logging
import os
import pty
import re
import select
import struct
import subprocess
import termios
import threading
import time
import uuid

from . import claude, db
from .config import DATA_DIR, Config

log = logging.getLogger("idle-code")

LIFETIME_S = 365 * 86400               # what setup-token gives: a 1-year login
WARN_BEFORE_S = 14 * 86400             # the page asks for a renewal from this long before it runs out
SESSION_S = 900                        # one sign-in attempt, start to finish, at most

URL = re.compile(r"https://claude\.(?:ai|com)/[^\s\x07\x1b\"'<>]*oauth/authorize[^\s\x07\x1b\"'<>]*")
TOKEN = re.compile(r"sk-ant-oat\d*-[A-Za-z0-9_\-]{20,}")
SECRET = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")
ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b[@-Z\\-_]")


def plain(raw: str) -> str:
    """The terminal's output as text: a cursor move to a column is a space, other control sequences go."""
    return ANSI.sub("", re.sub(r"\x1b\[\d*[GC]", " ", raw)).replace("\r", "")


def renewed_at(cfg: Config) -> float:
    """When the login was last renewed: kept from the page's renewals, else the token file's date."""
    at = db.kv_get("token_renewed_at")
    if at:
        return float(at)
    try:
        return cfg.token_file.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def expires_at(cfg: Config) -> float:
    at = renewed_at(cfg)
    return at + LIFETIME_S if at else 0.0


def save_token(cfg: Config, tok: str) -> None:
    """The new login, in place of the old (kept beside it as claude-token.prev), readable only by me."""
    f = cfg.token_file
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(tok + "\n")
    if f.exists():
        os.replace(f, f.with_name(f.name + ".prev"))
    os.replace(tmp, f)
    db.kv_set("token_renewed_at", str(time.time()))


class Renewal:
    """One sign-in at a time. state: idle | starting | code (waiting for the code from the sign-in page) | finishing
    (typed in, waiting for the token, then trying it) | done | failed."""

    def __init__(self, cfg: Config, on_saved=None):
        self.cfg = cfg
        self.on_saved = on_saved
        self.lock = threading.Lock()          # one start / code / cancel at a time
        self.state = "idle"
        self.url = ""
        self.error = ""
        self.done_at = 0.0
        self.out = ""                          # the terminal's output so far (has the token in it at the end)
        self.proc: subprocess.Popen | None = None
        self.master: int | None = None
        self.name = ""
        self.changed = threading.Condition()

    # --- for the page ---------------------------------------------------------------------------------------------

    def snapshot(self) -> dict:
        state = self.state
        if state == "done" and time.time() - self.done_at > 600:
            state = "idle"
        return {"state": state, "url": self.url if state == "code" else "", "error": self.error if state == "failed" else ""}

    def active(self) -> bool:
        return self.state in ("starting", "code", "finishing")

    def start(self) -> dict:
        """A fresh sign-in: any earlier one is dropped. Returns once the sign-in link is there (or it failed)."""
        with self.lock:
            self._end()
            self.state, self.url, self.error, self.out = "starting", "", "", ""
            self.name = f"idle-login-{uuid.uuid4().hex[:6]}"
            master, slave = pty.openpty()
            # Wide, so nothing it prints (the link, the token) is wrapped onto a second line.
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))
            try:
                self.proc = subprocess.Popen(self.command(), stdin=slave, stdout=slave, stderr=slave, close_fds=True,
                                             start_new_session=True)
            except OSError as e:
                os.close(master)
                return self._fail(f"couldn't start the sign-in: {e}")
            finally:
                os.close(slave)
            self.master = master
            threading.Thread(target=self._read, args=(self.proc, master), daemon=True, name="login-read").start()
            threading.Thread(target=self._expire, args=(self.proc,), daemon=True, name="login-expire").start()
            self._wait(lambda: URL.search(plain(self.out)) or self.proc.poll() is not None, 60)
            m = URL.search(plain(self.out))
            if not m:
                return self._fail("the sign-in didn't give a link" + self._said())
            self.url = m.group(0)
            self.state = "code"
            log.info("login renewal: sign-in link ready")
            return self.snapshot()

    def submit(self, code: str) -> dict:
        """The code from the sign-in page: typed in, then the token it gives is tried and saved."""
        code = re.sub(r"\s+", "", code or "")
        with self.lock:
            if self.state != "code" or not self.proc or self.proc.poll() is not None:
                return self._fail("that sign-in has ended: start again")
            if not code:
                return self.snapshot()
            self.state = "finishing"
            seen = len(self.out)
            try:
                os.write(self.master, code.encode())
                time.sleep(0.4)
                os.write(self.master, b"\r")
            except OSError as e:
                return self._fail(f"couldn't type the code in: {e}")
            self._wait(lambda: TOKEN.search(plain(self.out[seen:])) or "OAuth error" in plain(self.out[seen:])
                       or self.proc.poll() is not None, 120)
            text = plain(self.out[seen:])
            m = TOKEN.search(text)
            if not m:
                err = re.search(r"OAuth error:\s*([^\n]+)", text)
                return self._fail((err.group(1).strip() if err else "no login came back" + self._said()))
            tok = m.group(0)
            self._end()
            r = claude.try_token(self.cfg, tok)
            if r.auth_failed:
                return self._fail("the new login was refused when tried: " + r.error[:200])
            save_token(self.cfg, tok)
            if r.reading:
                db.add_reading(r.reading)
            self.state, self.done_at = "done", time.time()
            log.info("login renewal: new login saved (tried: %s)", "ok" if r.ok else r.error[:120])
        if self.on_saved:
            self.on_saved()
        return self.snapshot()

    def cancel(self) -> dict:
        with self.lock:
            self._end()
            self.state, self.url, self.error = "idle", "", ""
        return self.snapshot()

    # --- the terminal -----------------------------------------------------------------------------------------------

    def command(self) -> list[str]:
        """setup-token, in a container of its own: nothing it does touches this PC or the projects."""
        return ["docker", "run", "--rm", "-it", "--name", self.name, "--network", claude.login_network(self.cfg),
                "-e", "TERM=xterm-256color", self.cfg.container["base_image"],
                "timeout", str(SESSION_S), "claude", "setup-token"]

    def _read(self, proc: subprocess.Popen, master: int) -> None:
        while True:
            try:
                ready, _, _ = select.select([master], [], [], 1)
                if ready:
                    data = os.read(master, 65536)
                    if not data:
                        break
                    with self.changed:
                        if proc is self.proc:
                            self.out += data.decode(errors="replace")
                        self.changed.notify_all()
                elif proc.poll() is not None:
                    break
            except OSError:
                break
        with self.changed:
            self.changed.notify_all()

    def _expire(self, proc: subprocess.Popen) -> None:
        try:
            proc.wait(timeout=SESSION_S + 30)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", self.name], capture_output=True)
        with self.changed:
            if proc is self.proc and self.state in ("starting", "code"):
                self.state, self.error = "failed", "the sign-in ran out of time: start again"
            self.changed.notify_all()

    def _wait(self, done, timeout: float) -> None:
        end = time.time() + timeout
        with self.changed:
            while not done() and time.time() < end:
                self.changed.wait(min(1.0, end - time.time()))

    def _said(self) -> str:
        """The end of what it printed, for an error: with anything secret taken out."""
        last = [ln.strip() for ln in plain(self.out).splitlines() if ln.strip()][-3:]
        return (": " + SECRET.sub("[hidden]", " / ".join(last))[:300]) if last else ""

    def _fail(self, why: str) -> dict:
        self._end()
        self.state, self.error = "failed", why
        log.warning("login renewal failed: %s", why)
        return self.snapshot()

    def _end(self) -> None:
        """The sign-in's container and terminal go (and what it printed, which may hold the token)."""
        proc, master, name = self.proc, self.master, self.name
        self.proc, self.master, self.out = None, None, ""
        if proc and proc.poll() is None:
            subprocess.run(["docker", "kill", name], capture_output=True)   # the container (it outlives its client)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if master is not None:
            try:
                os.close(master)
            except OSError:
                pass
