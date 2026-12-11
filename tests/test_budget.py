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
