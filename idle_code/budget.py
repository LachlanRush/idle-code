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


def used_today(reading: dict, base: dict | None) -> float:
    """How much of the weekly allowance went since the day started."""
    if base is None or reading.get("seven_day") is None or base.get("seven_day") is None:
        return 0.0
    if base.get("seven_resets") and reading.get("seven_resets") and reading["seven_resets"] != base["seven_resets"]:
        return reading["seven_day"]                     # the week reset during the day: count from zero
    return max(0.0, reading["seven_day"] - base["seven_day"])


def may_start(cfg: Config, reading: dict | None, base: dict | None) -> tuple[bool, str]:
    if reading is None or reading.get("seven_day") is None:
        return False, "no usage reading"
    five = reading.get("five_hour") or 0.0
    if five >= cfg.five_hour_max:
        return False, f"5-hour window at {five:.0%}"
    used = used_today(reading, base)
    if used >= cfg.daily_share - cfg.buffer:
        return False, f"today's share used ({used:.1%} of the week)"
    return True, f"ok: today {used:.1%} of the week, 5-hour {five:.0%}"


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
    """For the page: today's use, the 5-hour window, resets."""
    r = db.last_reading()
    if not r:
        return {"reading": None}
    base = db.first_reading_since(day_start(cfg))
    return {"reading": r, "used_today": used_today(r, base), "daily_share": cfg.daily_share,
            "night": in_night(cfg), "night_start": cfg.night_start}
