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


def test_rule():
    t = ts(2026, 12, 14, 23)                       # Monday night: the line is at 77 %
    assert budget.may_start(CFG, None)[0] is False
    assert budget.may_start(CFG, wk(0.76), night=True, t=t)[0] is True
    assert budget.may_start(CFG, wk(0.77), night=True, t=t)[0] is False
    assert budget.may_start(CFG, wk(0.30, five=0.95), night=True, t=t)[0] is False     # 5-hour window nearly full


def test_run_now_ignores_the_line_but_not_a_full_five_hour_window():
    for t in (ts(2026, 12, 14, 23), ts(2026, 12, 15, 12), ts(2026, 12, 16, 12)):
        assert budget.may_start(CFG, wk(0.99), night=False, t=t)[0] is True
        assert budget.may_start(CFG, wk(0.10, five=0.90), night=False, t=t)[0] is False


# The week's line (#135): it rises 14 % a day (98 % / 7), and the reset day's 14 % is split between its two weeks. The
# week resets Wednesday 16 Dec 2026 at 21:00.
WED_RESET = ts(2026, 12, 16, 21)


def line(*at, resets=WED_RESET):
    return round(budget.week_line(CFG, resets, ts(*at)), 6)


def wk(seven, resets=WED_RESET, five=0.0, five_resets=None):
    return {"five_hour": five, "seven_day": seven, "seven_resets": resets, "five_resets": five_resets}


def test_line_through_the_week():
    assert line(2026, 12, 9, 21) == line(2026, 12, 9, 23) == line(2026, 12, 10, 7, 59) == 0.07       # Wednesday night
    days = [line(2026, 12, d, 8) for d in range(10, 17)]                                 # Thursday to Wednesday
    assert days == [0.21, 0.35, 0.49, 0.63, 0.77, 0.91, 0.98]
    assert [line(2026, 12, d + 1, 7, 59) for d in range(10, 16)] == days[:6]             # each until 08:00
    assert line(2026, 12, 16, 20, 59) == 0.98 and line(2026, 12, 16, 21) == 0.07         # the next week's


def test_line_with_a_reset_between_two_days_splits_nothing():
    days = [line(2026, 12, d, 8, resets=ts(2026, 12, 16, 8)) for d in range(9, 16)]
    assert days == [0.14, 0.28, 0.42, 0.56, 0.70, 0.84, 0.98]


def test_line_with_a_reset_in_the_night():
    resets = ts(2026, 12, 17, 3)                   # Wednesday's budget day has it, before and after
    assert line(2026, 12, 16, 23, resets=resets) == 0.98 and line(2026, 12, 17, 4, resets=resets) == 0.07
    assert line(2026, 12, 15, 12, resets=resets) == 0.91


def test_without_a_reset_time_only_the_buffer_is_kept():
    assert budget.week_line(CFG, None, ts(2026, 12, 14, 12)) == 1 - CFG.buffer


def test_a_reading_from_before_the_reset_counts_from_zero():
    t = ts(2026, 12, 16, 22, 30)
    assert budget.week_used(wk(0.97), t) == 0 and budget.may_start(CFG, wk(0.97), night=True, t=t)[0] is True


def test_todays_own_share_used():
    sun = ts(2026, 12, 13, 12)                     # from 49 % to 63 %
    used = lambda seven, t=sun: round(budget.day_used(CFG, wk(seven), t), 6)
    assert [used(x) for x in (0.25, 0.49, 0.56, 0.63, 0.80)] == [0, 0, 0.5, 1, 1]
    assert used(0.035, ts(2026, 12, 9, 23)) == 0.5                      # Wednesday night: from 0 to 7 %
    assert used(0.035, ts(2026, 12, 10, 7)) == 0.5
    assert used(0.14, ts(2026, 12, 10, 9)) == 0.5                       # Thursday: from 7 % to 21 %
    assert used(0.945, ts(2026, 12, 16, 12)) == 0.5                     # Wednesday daytime: from 91 % to 98 %


def test_build_cut_off_by_the_limit_carries_on_after_the_reset():
    # #72: music-hunter #38 hit the 5-hour limit Monday night at 59 %
    assert budget.may_start(CFG, wk(0.59), night=True, t=ts(2026, 12, 15, 1, 30))[0] is True


def test_five_hour_window_past_night_end_is_capped():
    t = ts(2026, 12, 15, 4, 30)
    started_4 = ts(2026, 12, 15, 9)                # window 04:00–09:00: 4 of its 5 hours are night → 72 %
    assert budget.may_start(CFG, wk(0.30, five=0.70, five_resets=started_4), night=True, t=t)[0] is True
    assert budget.may_start(CFG, wk(0.30, five=0.73, five_resets=started_4), night=True, t=t)[0] is False
    # a Now build keeps the usual 90 %
    assert budget.may_start(CFG, wk(0.30, five=0.73, five_resets=started_4), night=False, t=t)[0] is True


def test_window_inside_the_night_is_not_capped():
    t = ts(2026, 12, 14, 23)
    ends_3 = ts(2026, 12, 15, 3)
    assert budget.may_start(CFG, wk(0.30, five=0.85, five_resets=ends_3), night=True, t=t)[0] is True


def test_window_not_started_yet_counts_from_now():
    t = ts(2026, 12, 15, 6)                        # a new window now would run to 11:00: 2/5 of 90 % = 36 %
    assert abs(budget.five_hour_cap(CFG, wk(0.3, five_resets=ts(2026, 12, 15, 5)), True, t) - 0.36) < 1e-9
    # and the old window's reading no longer counts once it has reset
    assert budget.five_hour(wk(0.3, five=0.95, five_resets=ts(2026, 12, 15, 5)), t) == 0


def test_no_night_build_starts_in_the_last_minutes():
    assert budget.may_start(CFG, wk(0.30), night=True, t=ts(2026, 12, 15, 7, 55))[0] is False
    assert budget.may_start(CFG, wk(0.30), night=False, t=ts(2026, 12, 15, 7, 55))[0] is True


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
    reset = ts(2026, 12, 15, 1, 21)
    assert budget.carries_on_at(CFG, wk(0.59), True, reset) == (reset, "")


def test_line_reached_carries_on_the_next_night():
    reset = ts(2026, 12, 15, 1, 21)
    at, why = budget.carries_on_at(CFG, wk(0.78), True, reset)
    assert at == ts(2026, 12, 15, 22) and why == "the week has reached today's line of 77%"
    assert budget.carries_on_at(CFG, wk(0.78), False, reset) == (reset, "")          # Run now isn't held by it


def test_an_overshoot_waits_until_the_line_is_above_it():
    t = ts(2026, 12, 10, 23)                       # Thursday night (21 %), at 40 %: Friday's 35 % isn't enough
    assert budget.carries_on_at(CFG, wk(0.40), True, t)[0] == ts(2026, 12, 12, 22)
    t = ts(2026, 12, 14, 23)                       # past Tuesday's 91 %: the new week, Wednesday night
    assert budget.carries_on_at(CFG, wk(0.95), True, t)[0] == ts(2026, 12, 16, 22)


def test_night_build_whose_reset_falls_in_the_daytime_waits_for_the_night():
    reset = ts(2026, 12, 15, 11)
    at, why = budget.carries_on_at(CFG, wk(0.40), True, reset)
    assert at == ts(2026, 12, 15, 22) and why == "it's a night build"


def test_plain_reasons():
    assert budget.plain("today's line reached: 63% of the week (at 64%)") == "the week has reached today's line of 63%"
    assert budget.plain("5-hour window at 85% (limit 72%)") == "the 5-hour window is at 85%"


def test_status_gives_the_top_bars_meters(monkeypatch):
    # #96, #135: the 5-hour window now (0 once it has reset) and how much of today's own share is used
    now = ts(2026, 12, 13, 12)
    monkeypatch.setattr(budget.time, "time", lambda: now)
    monkeypatch.setattr(budget.db, "last_reading", lambda: wk(0.25, five=0.4, five_resets=now + 600))
    s = budget.status(CFG)
    assert s["five_hour"] == 0.4 and s["today_used"] == 0 and s["week_used"] == 0.25 and round(s["week_line"], 6) == 0.63
    monkeypatch.setattr(budget.db, "last_reading", lambda: wk(0.65, five=0.4, five_resets=now - 600))
    s = budget.status(CFG)
    assert s["five_hour"] == 0 and s["today_used"] == 1
