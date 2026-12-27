"""When builds may run (SPEC.md §7, §9): the night window, and idle-code's account's usage."""
from __future__ import annotations

import datetime as dt
import time

from . import claude, db
from .config import Config, Project


def _at(day: dt.date, hhmm: str) -> dt.datetime:
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m)).astimezone()


def in_night(cfg: Config, t: float | None = None) -> bool:
    now = dt.datetime.fromtimestamp(t or time.time()).astimezone()
    start, end = _at(now.date(), cfg.night_start), _at(now.date(), cfg.night_end)
    if start <= end:
        return start <= now < end
    return now >= start or now < end


def day_start(cfg: Config, t: float | None = None) -> float:
    """Start of the current budget day: the most recent end of a night window."""
    now = dt.datetime.fromtimestamp(t or time.time()).astimezone()
    s = _at(now.date(), cfg.night_end)
    if s > now:
        s -= dt.timedelta(days=1)
    return s.timestamp()


FIVE_HOURS = 5 * 3600


def _times(cfg: Config, hhmm: str, after: float):
    """Each time of day `hhmm` at or after `after`, in order."""
    d = dt.datetime.fromtimestamp(after).astimezone().date()
    while True:
        x = _at(d, hhmm).timestamp()
        if x >= after:
            yield x
        d += dt.timedelta(days=1)


def night_left(cfg: Config, t: float | None = None) -> float:
    """Seconds until the night window ends (0 outside it)."""
    t = t or time.time()
    return next(_times(cfg, cfg.night_end, t)) - t if in_night(cfg, t) else 0.0


WEEK = 7 * 86400


def _week_end(resets: float, t: float) -> float:
    """The end of the week `t` is in, from a reading's reset time (which may have passed since)."""
    while resets <= t:
        resets += WEEK
    return resets


def week_used(reading: dict, t: float | None = None) -> float:
    """How much of the week is used now: 0 if the week the reading saw has already reset."""
    resets = reading.get("seven_resets")
    if resets and resets <= (t or time.time()):
        return 0.0
    return reading.get("seven_day") or 0.0


def week_line(cfg: Config, resets: float | None, t: float | None = None) -> float:
    """How far the week's use may go by the end of the budget day `t` is in: a line that rises by the same share
    (what's left of the week after the buffer, / 7 = 14 %) each day. The day the week resets in belongs to two weeks, so
    each gets half its share: with a reset on Wednesday 21:00, 7 % that night, 21 % Thursday … 91 % Tuesday, and 98 %
    on Wednesday until the reset. What a day doesn't use is there for the later ones; what it overshoots comes off them."""
    full = 1 - cfg.buffer
    if not resets:
        return full
    t = t or time.time()
    end = _week_end(resets, t)
    later = 0                                           # budget days of this week still to start
    for x in _times(cfg, cfg.night_end, t):
        if x >= end:
            break
        later += x > t
    if not later:
        return full
    share = full / 7
    last = share if day_start(cfg, end) == end else share / 2      # a reset right between two days splits neither
    return full - (later - 1) * share - last


def day_used(cfg: Config, reading: dict, t: float | None = None) -> float:
    """How much of today's own share is used (0–1): from yesterday's line up to today's. 0 while the week is still
    below yesterday's."""
    t = t or time.time()
    resets, start = reading.get("seven_resets"), day_start(cfg, t)
    line = week_line(cfg, resets, t)
    first = not resets or start <= _week_end(resets, t) - WEEK      # the week began today
    before = 0.0 if first else week_line(cfg, resets, start - 1)
    return min(1.0, max(0.0, (week_used(reading, t) - before) / (line - before)))


def five_hour(reading: dict, t: float | None = None) -> float:
    """The 5-hour window's use now: 0 if the window the reading saw has already reset."""
    t = t or time.time()
    resets = reading.get("five_resets")
    if resets and resets <= t:
        return 0.0
    return reading.get("five_hour") or 0.0


def five_hour_cap(cfg: Config, reading: dict, night: bool, t: float | None = None) -> float:
    """How full the 5-hour window may be for a build to start. A night build leaves the part of a window that runs past
    the night's end for me: a window from 04:00 to 09:00 is used only to 4/5 of five_hour_max."""
    if not night:
        return cfg.five_hour_max
    t = t or time.time()
    resets = reading.get("five_resets")
    win_start = resets - FIVE_HOURS if resets and resets > t else t     # not started yet: the next build starts it
    end = t + night_left(cfg, t)
    share = min(1.0, max(0.0, (end - win_start) / FIVE_HOURS))
    return cfg.five_hour_max * share


NIGHT_MIN_LEFT = 600        # a night build doesn't start this close to the night's end


def may_start(cfg: Config, reading: dict | None, night: bool = False, t: float | None = None) -> tuple[bool, str]:
    """`night`: a build started because it's night (not marked Now): it stays inside the night window and under the
    week's line. Run now overrides both; only a nearly full 5-hour window holds it."""
    t = t or time.time()
    if reading is None or reading.get("seven_day") is None:
        return False, "no usage reading"
    if night and night_left(cfg, t) < NIGHT_MIN_LEFT:
        return False, "the night is nearly over"
    five, cap = five_hour(reading, t), five_hour_cap(cfg, reading, night, t)
    if five >= cap:
        return False, f"5-hour window at {five:.0%} (limit {cap:.0%})"
    used, line = week_used(reading, t), week_line(cfg, reading.get("seven_resets"), t)
    if night and used >= line - 1e-9:
        return False, f"today's line reached: {line:.0%} of the week (at {used:.0%})"
    return True, f"ok: week at {used:.0%} (today's line {line:.0%}), 5-hour {five:.0%} (limit {cap:.0%})"


def carries_on_at(cfg: Config, reading: dict | None, night: bool, after: float) -> tuple[float, str]:
    """When a build held up until `after` (the usage limit's reset) will start again, and why it waits past `after`
    ("" when it doesn't). The 5-hour window is taken as reset by then, and the week's use as it is in `reading`.
    `night`: a night build, which only starts in the night window, under the week's line (which may take a few days to
    rise above an overshoot)."""
    if reading is None or reading.get("seven_day") is None:
        return after, ""
    fresh = dict(reading, five_hour=0.0, five_resets=None)
    cands = {after}
    if night:
        last = after
        if reading.get("seven_resets"):
            last = _week_end(reading["seven_resets"], after)
            cands.add(last)
        for x in _times(cfg, cfg.night_start, after):   # each night to the reset, and the two after
            cands.add(x)
            if x > last + 86400:
                break
    why = ""
    for c in sorted(cands):
        if night and not in_night(cfg, c):
            why = why or "it's a night build"
            continue
        ok, refused = may_start(cfg, fresh, night=night, t=c)
        if ok:
            return c, ("" if c == after else why)
        why = why or plain(refused)
    return after, ""


def plain(refused: str) -> str:
    """Why `may_start` refused, in words for a message or the page."""
    if refused.startswith("today's line reached: "):
        return f"the week has reached today's line of {refused.split()[3]}"
    if refused.startswith("5-hour window at "):
        return "the 5-hour window is at " + refused.split()[3]
    return refused


def retry_in(cfg: Config, reading: dict | None, night: bool, t: float | None = None) -> float:
    """After a refusal: how long until it's worth checking again. Blocked by the 5-hour window, just after it resets
    (the next window is taken as soon as it opens); otherwise 10 minutes. At most an hour."""
    t = t or time.time()
    if reading and reading.get("seven_day") is not None and five_hour(reading, t) >= five_hour_cap(cfg, reading, night, t):
        resets = reading.get("five_resets")
        if resets and resets > t:
            return max(60.0, min(3600.0, resets + 60 - t))
    return 600.0


def current(cfg: Config, p: Project, max_age: int | None = None) -> dict | None:
    """The latest reading, refreshed with a probe if it's too old."""
    r = db.last_reading()
    if r and time.time() - r["at"] < (max_age if max_age is not None else cfg.reading_max_age_s):
        return r
    fresh = claude.probe(cfg, p)
    if fresh:
        db.add_reading(fresh)
        return db.last_reading()
    return r


def status(cfg: Config) -> dict:
    """For the page: the week's use and today's line, the 5-hour window, resets."""
    r = db.last_reading()
    if not r:
        return {"reading": None}
    return {"reading": r, "week_used": week_used(r), "week_line": week_line(cfg, r.get("seven_resets")),
            # the top bar's two meters: the 5-hour window now, and how much of today's own share of the week is used
            "five_hour": five_hour(r), "today_used": day_used(cfg, r),
            "night": in_night(cfg), "night_start": cfg.night_start}
