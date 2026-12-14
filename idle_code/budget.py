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


def used_today(reading: dict, base: dict | None) -> float:
    """How much of the weekly allowance went since the day started."""
    if base is None or reading.get("seven_day") is None or base.get("seven_day") is None:
        return 0.0
    if week_reset(reading, base):
        return reading["seven_day"]                     # the week reset during the day: count from zero
    return max(0.0, reading["seven_day"] - base["seven_day"])


def week_reset(reading: dict, base: dict | None) -> bool:
    return bool(base and base.get("seven_resets") and reading.get("seven_resets")
                and reading["seven_resets"] != base["seven_resets"])


def allowance(cfg: Config, seven_day: float, resets: float | None, start: float) -> float:
    """How much of the week a budget day starting at `start` may use, so the week ends under 100 % (less the buffer):
    what's left, less the reset day's daytime share (when the week resets in the daytime, before that day's night),
    shared over the nights left before the reset. The reset day itself gets all that's left."""
    if not resets or resets <= start:
        return cfg.daily_share - cfg.buffer
    nights = 0
    for n in _times(cfg, cfg.night_start, start):
        if n >= resets:
            break
        nights += 1
    left = 1 - cfg.buffer - seven_day
    if nights == 0:
        return left
    reserve = 0.0 if in_night(cfg, resets) else cfg.daily_share
    return (left - reserve) / nights


def today_allowance(cfg: Config, reading: dict, base: dict | None, t: float | None = None) -> float:
    start = day_start(cfg, t)
    if base is None or base.get("seven_day") is None:
        base = reading
    if week_reset(reading, base):                       # a new week began today: share that one out from its start
        return allowance(cfg, 0.0, reading.get("seven_resets"), base["seven_resets"])
    return allowance(cfg, base["seven_day"], base.get("seven_resets"), start)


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


def may_start(cfg: Config, reading: dict | None, base: dict | None, night: bool = False,
              t: float | None = None) -> tuple[bool, str]:
    """`night`: a build started because it's night (not marked Now): it stays inside the night window."""
    t = t or time.time()
    if reading is None or reading.get("seven_day") is None:
        return False, "no usage reading"
    if night and night_left(cfg, t) < NIGHT_MIN_LEFT:
        return False, "the night is nearly over"
    five, cap = five_hour(reading, t), five_hour_cap(cfg, reading, night, t)
    if five >= cap:
        return False, f"5-hour window at {five:.0%} (limit {cap:.0%})"
    used, allowed = used_today(reading, base), today_allowance(cfg, reading, base, t)
    if used >= allowed:
        return False, f"today's share used ({used:.1%} of the week, of {allowed:.1%})"
    return True, f"ok: today {used:.1%} of {allowed:.1%} of the week, 5-hour {five:.0%} (limit {cap:.0%})"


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
    """For the page: today's use, the 5-hour window, resets."""
    r = db.last_reading()
    if not r:
        return {"reading": None}
    base = db.first_reading_since(day_start(cfg))
    return {"reading": r, "used_today": used_today(r, base), "allowance": today_allowance(cfg, r, base),
            "daily_share": cfg.daily_share,
            "night": in_night(cfg), "night_start": cfg.night_start}
