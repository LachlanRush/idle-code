"""The ticket store: one SQLite file (threads, messages, commits, runs, usage readings, project order)."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (slug TEXT PRIMARY KEY, priority INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS threads (
  id INTEGER PRIMARY KEY,
  project TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',   -- the main idea, at most 5 words
  ask TEXT,                         -- what I'm asking for now, one line (my latest request in the thread)
  mode TEXT NOT NULL DEFAULT 'build', -- ask: messages are answered straight away, read-only | build: changes, tonight or now
  state TEXT NOT NULL,              -- triage | discussing (ask mode, being answered) | queued | building | waiting (answered) | done | merged
  merged_into INTEGER,              -- merged (before related): sorted as part of this thread, its messages moved there
  related TEXT,                     -- JSON list of earlier thread ids sorting linked it to: context for its first run
  now INTEGER NOT NULL DEFAULT 0,   -- build straight away, not only at night
  session_id TEXT,                  -- the thread's Claude session, resumed by every run
  size TEXT,                        -- S / M / L from triage (metrics only)
  summary TEXT,                     -- Claude's last one-line summary
  review_point TEXT,
  review_state TEXT,                -- NULL | open | passed
  resume INTEGER NOT NULL DEFAULT 0,-- a build was cut off (time or 5-hour limit): finish it first
  stashed INTEGER NOT NULL DEFAULT 0,
  asked_by TEXT,                    -- unused (from before questions and builds were one kind of run)
  attempts INTEGER NOT NULL DEFAULT 0, -- failed deploys handed back to Claude, this night
  read_upto INTEGER NOT NULL DEFAULT 0, -- the last message id I've seen on the page: anything later not by me is unread
  position REAL,                    -- where I dragged it in its list (NULL: not dragged): see sort_key
  tool TEXT,                        -- a tool chat (tools/<tool>.md): worked through its stages
  stage INTEGER NOT NULL DEFAULT 0, -- the tool's stage it's at (0 = the first)
  done_at REAL,                     -- when it was finished or closed (NULL: it isn't done): Complete on the page
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  thread_id INTEGER NOT NULL REFERENCES threads(id),
  author TEXT NOT NULL,             -- me | claude | idle
  text TEXT NOT NULL,               -- for Claude's replies: the summary I see first
  details TEXT,                     -- Claude's condensed facts behind the summary, shown on request
  context TEXT,                     -- JSON (page, track… from a feedback box)
  attachments TEXT,                 -- JSON list of stored file names
  seen_by_claude INTEGER NOT NULL DEFAULT 0,
  given_session TEXT,               -- the session the Plan answer to it carried on ('' = none): editing goes back to it
  docs TEXT,                        -- JSON list of documents (paths in the project's repo) the run behind it wrote
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS commits (
  id INTEGER PRIMARY KEY,
  thread_id INTEGER NOT NULL REFERENCES threads(id),
  project TEXT NOT NULL,
  sha TEXT NOT NULL,
  on_main INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  thread_id INTEGER,
  project TEXT NOT NULL,
  kind TEXT NOT NULL,               -- triage | discussion | build | probe
  model TEXT,
  started_at REAL NOT NULL,
  ended_at REAL,
  seconds REAL,
  five_before REAL, seven_before REAL, five_after REAL, seven_after REAL,
  cost REAL, turns INTEGER, size TEXT,
  outcome TEXT,
  log TEXT
);
CREATE TABLE IF NOT EXISTS readings (
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  five_hour REAL, seven_day REAL, five_resets REAL, seven_resets REAL,
  status TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def path() -> Path:
    return config.DATA_DIR / "idle-code.db"


@contextmanager
def connect():
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


def init(projects: list[str]) -> None:
    with connect() as c:
        c.executescript(SCHEMA)
        mcols = {r["name"] for r in c.execute("PRAGMA table_info(messages)")}
        for col in ("details", "given_session", "docs"):
            if col not in mcols:
                c.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
        cols = {r["name"] for r in c.execute("PRAGMA table_info(threads)")}
        if "ask" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN ask TEXT")
        if "mode" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN mode TEXT NOT NULL DEFAULT 'build'")
        if "merged_into" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN merged_into INTEGER")
        if "related" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN related TEXT")
        if "position" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN position REAL")
        if "tool" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN tool TEXT")
        if "stage" not in cols:
            c.execute("ALTER TABLE threads ADD COLUMN stage INTEGER NOT NULL DEFAULT 0")
        if "done_at" not in cols:
            # Ones already done: a review tick or release since then moved updated_at, so those go by their last message.
            c.execute("ALTER TABLE threads ADD COLUMN done_at REAL")
            c.execute("UPDATE threads SET done_at = CASE WHEN COALESCE(review_state, 'open') = 'open' THEN updated_at ELSE"
                      " COALESCE((SELECT MAX(created_at) FROM messages WHERE thread_id = threads.id), updated_at) END"
                      " WHERE state = 'done'")
        if "read_upto" not in cols:
            # Everything there already counts as read, so the board doesn't light up all at once.
            c.execute("ALTER TABLE threads ADD COLUMN read_upto INTEGER NOT NULL DEFAULT 0")
            c.execute("UPDATE threads SET read_upto ="
                      " (SELECT COALESCE(MAX(id), 0) FROM messages WHERE thread_id = threads.id)")
        have = {r["slug"] for r in c.execute("SELECT slug FROM projects")}
        top = c.execute("SELECT COALESCE(MAX(priority), -1) FROM projects").fetchone()[0]
        for slug in projects:
            if slug not in have:
                top += 1
                c.execute("INSERT INTO projects (slug, priority) VALUES (?, ?)", (slug, top))


def now() -> float:
    return time.time()


# --- threads and messages -------------------------------------------------------------------------------------------

def new_thread(project: str, state: str = "triage", title: str = "") -> int:
    t = now()
    with connect() as c:
        return c.execute("INSERT INTO threads (project, title, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                         (project, title, state, t, t)).lastrowid


def add_message(thread_id: int, author: str, text: str, context: dict | None = None,
                attachments: list[str] | None = None, seen: bool = False, details: str | None = None,
                docs: list[str] | None = None) -> int:
    with connect() as c:
        mid = c.execute(
            "INSERT INTO messages (thread_id, author, text, details, context, attachments, docs, seen_by_claude,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (thread_id, author, text, details or None, json.dumps(context) if context else None,
             json.dumps(attachments) if attachments else None, json.dumps(docs) if docs else None,
             int(seen or author != "me"), now())).lastrowid
        c.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now(), thread_id))
        return mid


def split_merged_reports() -> list[tuple[int, int]]:
    """Repair: sorting used to merge a report (+ menu) into the very chat it reports on, and the replies to it went on
    there too. Move the report and everything after it back to its own ticket, which carries on where that left off
    (state, mode, ask); the reported chat goes back to Plan. Both start fresh from their own messages. Returns
    [(chat, report ticket)]. Runs once per case: the report ticket isn't merged afterwards."""
    done = []
    with connect() as c:
        for (mid,) in c.execute("SELECT DISTINCT merged_into FROM threads WHERE state = 'merged' "
                                "AND merged_into IS NOT NULL").fetchall():
            m = c.execute("SELECT * FROM threads WHERE id = ?", (mid,)).fetchone()
            if not m or m["state"] == "building" or m["stashed"] or m["resume"]:
                continue
            ref = f"{m['project']} #{m['id']}"
            first = next((x for x in c.execute("SELECT * FROM messages WHERE thread_id = ? AND context IS NOT NULL "
                                               "ORDER BY id", (mid,)).fetchall()
                          if (json.loads(x["context"]) or {}).get("report_of") == ref), None)
            if not first:
                continue
            # The report's own ticket: the one merged in that was created with it.
            r = c.execute("SELECT * FROM threads WHERE state = 'merged' AND merged_into = ? AND project = ? "
                          "ORDER BY ABS(created_at - ?) LIMIT 1", (mid, m["project"], first["created_at"])).fetchone()
            if not r or abs(r["created_at"] - first["created_at"]) > 10:
                continue
            c.execute("BEGIN")
            c.execute("DELETE FROM messages WHERE thread_id = ? AND id >= ? AND author = 'idle' "
                      "AND text LIKE 'New message added here%'", (m["id"], first["id"]))
            c.execute("UPDATE messages SET thread_id = ? WHERE thread_id = ? AND id >= ?",
                      (r["id"], m["id"], first["id"]))
            c.execute("UPDATE runs SET thread_id = ? WHERE thread_id = ? AND started_at >= ?",
                      (r["id"], m["id"], first["created_at"]))
            t = now()
            title = r["title"] or f"Report on #{m['id']}"
            c.execute("UPDATE threads SET merged_into = NULL, related = ?, title = ?, state = ?, mode = ?, now = ?, "
                      "ask = ?, asked_by = ?, size = COALESCE(size, ?), session_id = NULL, updated_at = ? WHERE id = ?",
                      (json.dumps([m["id"]]), title, m["state"], m["mode"], m["now"], m["ask"], m["asked_by"],
                       m["size"], t, r["id"]))
            c.execute("UPDATE threads SET state = 'waiting', mode = 'ask', now = 0, ask = NULL, asked_by = NULL, "
                      "session_id = NULL, updated_at = ? WHERE id = ?", (t, m["id"]))
            for tid, text in ((r["id"], f"Split back out of #{m['id']}: sorting had put this report into the chat it "
                                        "reports on."),
                              (m["id"], f"Moved the report on this chat, and the replies after it, to #{r['id']}.")):
                c.execute("INSERT INTO messages (thread_id, author, text, seen_by_claude, created_at) "
                          "VALUES (?, 'idle', ?, 1, ?)", (tid, text, t))
            c.execute("COMMIT")
            done.append((m["id"], r["id"]))
    return done


def update_thread(thread_id: int, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = now()
    with connect() as c:
        old = c.execute("SELECT state, title FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if old and "state" in fields and (fields["state"] == "done") != (old["state"] == "done"):
            fields["done_at"] = fields["updated_at"] if fields["state"] == "done" else None
        if old and "state" in fields and "position" not in fields:
            to = which_list(fields["state"], fields.get("title", old["title"]))
            if to and to != which_list(old["state"], old["title"]):
                # Into another list: the end of the queue, or the top of Open (where it'd be by updated_at).
                fields["position"] = fields["updated_at"] if to == "queued" else None
        cols = ", ".join(f"{k} = ?" for k in fields)
        c.execute(f"UPDATE threads SET {cols} WHERE id = ?", (*fields.values(), thread_id))


# --- the two lists, and their order ---------------------------------------------------------------------------------

def which_list(state: str, title: str | None) -> str | None:
    """open: waiting on me. queued: being checked for build, waiting to build, or running. None: off the board.
    A new ticket (no title yet) is read in Open, since most become chats."""
    if state in ("waiting", "discussing") or (state == "triage" and not title):
        return "open"
    if state in ("triage", "queued", "building"):
        return "queued"
    return None


def sort_key(t: dict) -> float:
    """Where a thread sits in its list, smallest first. Queued: oldest first, or where I dragged it (the order they're
    built in). Open: the latest activity first, or where I dragged it: a dragged one stays put, the rest still rise
    when something happens in them."""
    if which_list(t["state"], t["title"]) == "open":
        return -(t["position"] if t["position"] is not None else t["updated_at"])
    return t["position"] if t["position"] is not None else t["created_at"]


def place(thread_id: int, above: int | None, below: int | None) -> None:
    """Dragged in its list to between `above` and `below` (either None at an end). Keys are floats: halving the gap
    runs out after ~20 drops into the very same gap, and then it ties with its neighbour (and the id decides)."""
    t = thread(thread_id)
    keys = [sort_key(o) if n is not None and (o := thread(n)) else None for n in (above, below)]
    a, b = keys
    if a is not None and b is not None:
        key = (a + b) / 2 if a < b else a
    elif a is not None or b is not None:
        key = a + 1 if a is not None else b - 1
    else:
        return
    sign = -1 if which_list(t["state"], t["title"]) == "open" else 1
    with connect() as c:
        c.execute("UPDATE threads SET position = ? WHERE id = ?", (sign * key, thread_id))


def thread(thread_id: int) -> dict | None:
    with connect() as c:
        r = c.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return dict(r) if r else None


def threads(where: str = "1", args: tuple = ()) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM threads WHERE {where} ORDER BY created_at", args)]


def messages(thread_id: int) -> list[dict]:
    with connect() as c:
        out = []
        for r in c.execute("SELECT * FROM messages WHERE thread_id = ? ORDER BY id", (thread_id,)):
            d = dict(r)
            d["context"] = json.loads(d["context"]) if d["context"] else None
            d["attachments"] = json.loads(d["attachments"]) if d["attachments"] else []
            d["docs"] = json.loads(d["docs"]) if d.get("docs") else []
            out.append(d)
        return out


def unseen_messages(thread_id: int) -> list[dict]:
    return [m for m in messages(thread_id) if not m["seen_by_claude"]]


def mark_seen(thread_id: int, up_to: int | None = None) -> None:
    """Messages Claude has been given. up_to: the last message id that existed when its run started, so anything
    that arrived during the run stays unseen and gets a run of its own."""
    with connect() as c:
        c.execute("UPDATE messages SET seen_by_claude = 1 WHERE thread_id = ? AND id <= ?",
                  (thread_id, up_to if up_to is not None else 2**62))


def mark_read(thread_id: int, upto: int) -> None:
    """I've seen the thread on the page up to this message. updated_at is left alone: it orders Open."""
    with connect() as c:
        c.execute("UPDATE threads SET read_upto = MAX(read_upto, ?) WHERE id = ?", (upto, thread_id))


def given_to_plan(ids: list[int], session: str | None) -> None:
    """A Plan answer was given these messages, carrying on (a copy of) `session`, which is left as it was."""
    with connect() as c:
        c.executemany("UPDATE messages SET seen_by_claude = 1, given_session = ? WHERE id = ?",
                      [(session or "", i) for i in ids])


def delete_messages_after(thread_id: int, mid: int) -> list[dict]:
    """Editing a message: what came after it goes. Returns what was deleted."""
    with connect() as c:
        gone = [dict(r) for r in c.execute("SELECT * FROM messages WHERE thread_id = ? AND id > ?", (thread_id, mid))]
        c.execute("DELETE FROM messages WHERE thread_id = ? AND id > ?", (thread_id, mid))
        return gone


# --- commits, runs, readings, projects, kv --------------------------------------------------------------------------

def add_commit(thread_id: int, project: str, sha: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO commits (thread_id, project, sha, created_at) VALUES (?, ?, ?, ?)",
                  (thread_id, project, sha, now()))


def commits(where: str = "1", args: tuple = ()) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM commits WHERE {where} ORDER BY id", args)]


def start_run(project: str, kind: str, thread_id: int | None, model: str, reading: dict | None, size: str | None,
              log: str) -> int:
    with connect() as c:
        return c.execute(
            "INSERT INTO runs (thread_id, project, kind, model, started_at, five_before, seven_before, size, log)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (thread_id, project, kind, model, now(), (reading or {}).get("five_hour"),
             (reading or {}).get("seven_day"), size, log)).lastrowid


def end_run(run_id: int, outcome: str, cost: float | None, turns: int | None, reading: dict | None) -> None:
    t = now()
    with connect() as c:
        c.execute("UPDATE runs SET ended_at = ?, seconds = ? - started_at, outcome = ?, cost = ?, turns = ?,"
                  " five_after = ?, seven_after = ? WHERE id = ?",
                  (t, t, outcome, cost, turns, (reading or {}).get("five_hour"), (reading or {}).get("seven_day"),
                   run_id))


def runs(limit: int = 50) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]


def add_reading(r: dict) -> None:
    with connect() as c:
        c.execute("INSERT INTO readings (at, five_hour, seven_day, five_resets, seven_resets, status)"
                  " VALUES (?, ?, ?, ?, ?, ?)",
                  (r.get("at", now()), r.get("five_hour"), r.get("seven_day"), r.get("five_resets"),
                   r.get("seven_resets"), r.get("status")))


def last_reading() -> dict | None:
    with connect() as c:
        r = c.execute("SELECT * FROM readings ORDER BY at DESC LIMIT 1").fetchone()
        return dict(r) if r else None


def project_order(first: str | None = None) -> list[str]:
    """Highest priority first; `first` (idle-code itself) always comes before the rest, whatever order they're in."""
    with connect() as c:
        slugs = [r["slug"] for r in c.execute("SELECT slug FROM projects ORDER BY priority")]
    return sorted(slugs, key=lambda s: s != first)


def set_project_order(slugs: list[str]) -> None:
    with connect() as c:
        for i, s in enumerate(slugs):
            c.execute("UPDATE projects SET priority = ? WHERE slug = ?", (i, s))


def kv_get(key: str, default: str | None = None) -> str | None:
    with connect() as c:
        r = c.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default


def kv_set(key: str, value: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (key, value))


# --- the chats, for idle-code's own runs ----------------------------------------------------------------------------

CHAT_TABLES = ("threads", "messages", "commits", "runs")


def copy_chats(dest: Path) -> None:
    """A copy of every project's chats (threads, messages, commits, runs; nothing else) as a plain SQLite file, for a
    run on idle-code itself to look things up in when it needs to (SPEC.md §7)."""
    with connect() as c:
        out = sqlite3.connect(dest, isolation_level=None)
        try:
            c.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")         # no -wal/-shm needed: it's read on a read-only mount
            for (name,) in out.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                if name not in CHAT_TABLES and not name.startswith("sqlite_"):
                    out.execute(f'DROP TABLE "{name}"')
            out.execute("VACUUM")
        finally:
            out.close()
