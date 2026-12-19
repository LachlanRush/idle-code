import datetime as dt

from idle_code import budget, config

CFG = config.load(config.REPO / "config.example.toml")


def ts(y, m, d, h, mi=0):
    return dt.datetime(y, m, d, h, mi).astimezone().timestamp()


def test_night_window_wraps_midnight():
    assert budget.in_night(CFG, ts(2026, 12, 11, 23))
    assert budget.in_night(CFG, ts(2026, 12, 12, 7, 59))
    assert not budget.in_night(CFG, ts(2026, 12, 12, 8))
    assert not budget.in_night(CFG, ts(2026, 12, 12, 21, 59))


def test_day_starts_at_end_of_night():
    assert budget.day_start(CFG, ts(2026, 12, 12, 9)) == ts(2026, 12, 12, 8)
    assert budget.day_start(CFG, ts(2026, 12, 12, 3)) == ts(2026, 12, 11, 8)


def r(five, seven, seven_resets=100):
    return {"five_hour": five, "seven_day": seven, "seven_resets": seven_resets}


def test_rule():
    assert budget.may_start(CFG, None, None)[0] is False
    assert budget.may_start(CFG, r(0.1, 0.30), r(0.0, 0.25))[0] is True           # 5 % used today
    assert budget.may_start(CFG, r(0.1, 0.38), r(0.0, 0.25))[0] is False          # 13 % ≥ 14.3 % − 2 %
    assert budget.may_start(CFG, r(0.95, 0.26), r(0.0, 0.25))[0] is False         # 5-hour window nearly full
    assert budget.may_start(CFG, r(0.1, 0.05, 200), r(0.0, 0.90, 100))[0] is True # the week reset today: from zero


def test_used_today_without_base_is_zero():
    assert budget.used_today(r(0.1, 0.5), None) == 0


# Pacing (#48, #72): each day gets its 1/7 plus whatever earlier days didn't use: what's left of the week, less a
# normal 1/7 for each later day before the reset (and the reset day's daytime). Monday 14 Dec 2026; the week resets
# Wednesday 16 Dec at 21:00.
MON_DAY = ts(2026, 12, 14, 8)
WED_RESET = ts(2026, 12, 16, 21)
SEVENTH = CFG.daily_share


def wk(seven, resets=WED_RESET, five=0.0, five_resets=None):
    return {"five_hour": five, "seven_day": seven, "seven_resets": resets, "five_resets": five_resets}


def test_today_gets_what_the_later_days_dont_need():
    # 98 % − 27 %, less 1/7 for Tuesday and 1/7 for Wednesday's daytime
    a = budget.allowance(CFG, 0.27, WED_RESET, MON_DAY)
    assert abs(a - (0.98 - 0.27 - 2 * SEVENTH)) < 1e-9 and 0.42 < a < 0.43


def test_tuesday_gets_what_monday_left():
    assert abs(budget.allowance(CFG, 0.60, WED_RESET, ts(2026, 12, 15, 8)) - (0.38 - SEVENTH)) < 1e-9


def test_a_day_gets_at_least_a_seventh_while_any_is_left():
    assert abs(budget.allowance(CFG, 0.80, WED_RESET, ts(2026, 12, 15, 8)) - SEVENTH) < 1e-9
    assert abs(budget.allowance(CFG, 0.90, WED_RESET, ts(2026, 12, 15, 8)) - 0.08) < 1e-9    # only 8 % left
    assert budget.allowance(CFG, 1.0, WED_RESET, ts(2026, 12, 15, 8)) == 0.0


def test_reset_day_itself_gets_all_that_is_left():
    assert abs(budget.allowance(CFG, 0.70, WED_RESET, ts(2026, 12, 16, 8)) - 0.28) < 1e-9


def test_reset_in_the_night_keeps_no_daytime_share():
    resets = ts(2026, 12, 16, 23)                  # Wednesday's night starts at 22:00, before it: 3 nights
    assert abs(budget.allowance(CFG, 0.27, resets, MON_DAY) - (0.71 - 2 * SEVENTH)) < 1e-9


def test_without_a_reset_time_falls_back_to_the_daily_share():
    assert budget.allowance(CFG, 0.27, None, MON_DAY) == CFG.daily_share - CFG.buffer


def test_new_week_during_the_day_starts_with_a_seventh():
    t = ts(2026, 12, 16, 22, 30)
    nxt = ts(2026, 12, 23, 21)
    a = budget.today_allowance(CFG, wk(0.01, nxt), wk(0.70, WED_RESET), t)
    assert abs(a - SEVENTH) < 1e-9


def test_monday_night_may_use_far_more_than_a_seventh():
    t = ts(2026, 12, 14, 23)
    assert budget.may_start(CFG, wk(0.68), wk(0.27), night=True, t=t)[0] is True     # 41 % used today
    assert budget.may_start(CFG, wk(0.70), wk(0.27), night=True, t=t)[0] is False    # 43 % ≥ ~42.4 %


def test_build_cut_off_by_the_limit_carries_on_after_the_reset():
    # #72: music-hunter #38 hit the 5-hour limit Monday night at 59 %, the day having started at 28 %
    t = ts(2026, 12, 15, 1, 30)
    assert budget.may_start(CFG, wk(0.59), wk(0.28), night=True, t=t)[0] is True


def test_five_hour_window_past_night_end_is_capped():
    t = ts(2026, 12, 15, 4, 30)
    started_4 = ts(2026, 12, 15, 9)                # window 04:00–09:00: 4 of its 5 hours are night → 72 %
    assert budget.may_start(CFG, wk(0.30, five=0.70, five_resets=started_4), wk(0.27), night=True, t=t)[0] is True
    assert budget.may_start(CFG, wk(0.30, five=0.73, five_resets=started_4), wk(0.27), night=True, t=t)[0] is False
    # a Now build keeps the usual 90 %
    assert budget.may_start(CFG, wk(0.30, five=0.73, five_resets=started_4), wk(0.27), night=False, t=t)[0] is True


def test_window_inside_the_night_is_not_capped():
    t = ts(2026, 12, 14, 23)
    ends_3 = ts(2026, 12, 15, 3)
    assert budget.may_start(CFG, wk(0.30, five=0.85, five_resets=ends_3), wk(0.27), night=True, t=t)[0] is True


def test_window_not_started_yet_counts_from_now():
    t = ts(2026, 12, 15, 6)                        # a new window now would run to 11:00: 2/5 of 90 % = 36 %
    assert abs(budget.five_hour_cap(CFG, wk(0.3, five_resets=ts(2026, 12, 15, 5)), True, t) - 0.36) < 1e-9
    # and the old window's reading no longer counts once it has reset
    assert budget.five_hour(wk(0.3, five=0.95, five_resets=ts(2026, 12, 15, 5)), t) == 0


def test_no_night_build_starts_in_the_last_minutes():
    assert budget.may_start(CFG, wk(0.30), wk(0.27), night=True, t=ts(2026, 12, 15, 7, 55))[0] is False
    assert budget.may_start(CFG, wk(0.30), wk(0.27), night=False, t=ts(2026, 12, 15, 7, 55))[0] is True


def test_night_left():
    assert budget.night_left(CFG, ts(2026, 12, 15, 7)) == 3600
    assert budget.night_left(CFG, ts(2026, 12, 14, 23)) == 9 * 3600
    assert budget.night_left(CFG, ts(2026, 12, 14, 12)) == 0


def test_retry_when_only_the_five_hour_window_blocks():
    t = ts(2026, 12, 14, 23)
    r_ = wk(0.30, five=0.95, five_resets=t + 1200)
    assert budget.retry_in(CFG, r_, True, t) == 1260
    assert budget.retry_in(CFG, wk(0.30), True, t) == 600


def test_carries_on_after_the_reset_when_the_share_allows():
    t, reset = ts(2026, 12, 14, 22, 39), ts(2026, 12, 15, 1, 21)
    assert budget.carries_on_at(CFG, wk(0.59), wk(0.28), True, reset, t=t) == (reset, "")


def test_share_used_up_carries_on_the_next_night():
    t, reset = ts(2026, 12, 14, 22, 39), ts(2026, 12, 15, 1, 21)
    at, why = budget.carries_on_at(CFG, wk(0.72), wk(0.28), True, reset, t=t)       # 44 % used of ~42 %
    assert at == ts(2026, 12, 15, 22) and why == "today's share of the week is used up"
    # a Now build carries on when the new budget day starts
    assert budget.carries_on_at(CFG, wk(0.72), wk(0.28), False, reset, t=t) == (ts(2026, 12, 15, 8), why)


def test_night_build_whose_reset_falls_in_the_daytime_waits_for_the_night():
    t, reset = ts(2026, 12, 15, 7), ts(2026, 12, 15, 11)
    at, why = budget.carries_on_at(CFG, wk(0.40), wk(0.30), True, reset, t=t)
    assert at == ts(2026, 12, 15, 22) and why == "it's a night build"


def test_plain_reasons():
    assert budget.plain("today's share used (31.0% of the week, of 27.9%)") == "today's share of the week is used up"
    assert budget.plain("5-hour window at 85% (limit 72%)") == "the 5-hour window is at 85%"


def test_status_gives_the_top_bars_meters(monkeypatch):
    # #96: the 5-hour window now (0 once it has reset) and how much of today's share is left, the share taken as 100 %
    now = budget.time.time()
    monkeypatch.setattr(budget, "today_allowance", lambda cfg, reading, base: 0.10)
    monkeypatch.setattr(budget.db, "first_reading_since", lambda t: r(0.0, 0.20))
    monkeypatch.setattr(budget.db, "last_reading", lambda: dict(r(0.4, 0.23), five_resets=now + 600))
    s = budget.status(CFG)
    assert s["five_hour"] == 0.4 and abs(s["today_left"] - 0.7) < 1e-9
    monkeypatch.setattr(budget.db, "last_reading", lambda: dict(r(0.4, 0.35), five_resets=now - 600))
    s = budget.status(CFG)
    assert s["five_hour"] == 0 and s["today_left"] == 0
