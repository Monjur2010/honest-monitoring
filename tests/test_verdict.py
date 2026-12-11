# SPDX-License-Identifier: MIT
# Copyright (c) 2026 A M Monjur Hassan
import datetime as dt
import os
import time

from honest_monitoring import verdict as V

# Made-up calendar: a Monday at the start of an invented year.
MONDAY = dt.datetime(2030, 1, 7)


def at(day_offset, hour, minute=0, base=MONDAY):
    return base + dt.timedelta(days=day_offset, hours=hour, minutes=minute)


def history(now_dt, days, value_of, bucket=1800):
    """Every bucket of the `days` days before `now_dt`, keyed by wall-clock slot."""
    out = {}
    start = dt.datetime.combine(now_dt.date() - dt.timedelta(days=days), dt.time(0))
    slots = days * 86400 // bucket
    for i in range(slots):
        t = start + dt.timedelta(seconds=i * bucket)
        out[int(t.timestamp())] = value_of(t)
    return out


# ---------------------------------------------------------------- proof of a zero

def test_control_state_separates_a_real_zero_from_a_failed_read():
    assert V.control_state(1200, always_on=True) == V.PROVEN
    assert V.control_state(None, always_on=True) == V.TOOL_FAULT
    assert V.control_state(None, always_on=False) == V.TOOL_FAULT
    assert V.control_state(0, always_on=True) == V.SILENT
    assert V.control_state(0, always_on=False) == V.IDLE


def test_negative_control_is_a_fault_not_a_zero():
    assert V.control_state(-1, always_on=False) == V.TOOL_FAULT


# ---------------------------------------------------------------- reference slots

def test_reference_slot_keeps_clock_time_and_splits_by_class():
    now = at(5, 20, 10)  # a Saturday evening
    same, other = V.reference_buckets(now.timestamp())
    assert len(same) + len(other) == 14
    assert len(same) == 4 and len(other) == 10
    for t in same + other:
        d = dt.datetime.fromtimestamp(t)
        assert (d.hour, d.minute) == (20, 0)
    assert all(dt.datetime.fromtimestamp(t).weekday() >= 5 for t in same)
    assert all(dt.datetime.fromtimestamp(t).weekday() < 5 for t in other)


def test_reference_slot_survives_a_clock_change():
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    now = dt.datetime(2030, 3, 12, 20, 10)  # two days after clocks go forward
    same, other = V.reference_buckets(now.timestamp())
    assert len(same + other) == 14
    for t in same + other:
        assert dt.datetime.fromtimestamp(t).hour == 20


def test_a_holiday_is_compared_with_days_off():
    holiday = dt.date(2030, 1, 16)  # a Wednesday the caller names as a holiday
    now = dt.datetime.combine(holiday, dt.time(9, 5))
    same, other = V.reference_buckets(now.timestamp(), holidays={holiday})
    assert same and all(dt.datetime.fromtimestamp(t).weekday() >= 5 for t in same)
    assert all(dt.datetime.fromtimestamp(t).weekday() < 5 for t in other)


def test_a_holiday_in_the_past_counts_as_a_day_off_for_later_days():
    holiday = dt.date(2030, 1, 16)
    now = dt.datetime(2030, 1, 18, 9, 5)  # a normal Friday
    same, other = V.reference_buckets(now.timestamp(), holidays=[holiday.isoformat()])
    assert int(dt.datetime.combine(holiday, dt.time(9, 0)).timestamp()) in other


def test_bucket_size_is_a_parameter():
    now = dt.datetime(2030, 1, 16, 9, 20)
    same, other = V.reference_buckets(now.timestamp(), bucket=900)
    assert all(dt.datetime.fromtimestamp(t).minute == 15 for t in same + other)


# ---------------------------------------------------------------- learned band

def test_band_is_not_ready_with_too_little_history():
    now = at(12, 10, 5)
    series = history(now, 5, lambda t: 50.0)
    band = V.learned_band(series, now.timestamp())
    assert band["ready"] is False
    assert V.judge_high(9999, band) == ("", None)
    assert V.judge_low_share(0, band)[0] == ""


def test_band_is_ready_with_a_week_and_enough_samples():
    now = at(14, 10, 5)
    series = history(now, 14, lambda t: 50.0 + t.day % 3)
    band = V.learned_band(series, now.timestamp())
    assert band["ready"] is True
    assert band["n"] >= V.MIN_SAMPLES
    assert band["history_days"] >= V.MIN_HISTORY_DAYS


def test_few_samples_means_not_ready_even_with_long_history():
    now = at(14, 10, 5)
    sparse = {t: v for t, v in history(now, 14, lambda t: 5.0).items()
              if dt.datetime.fromtimestamp(t).hour != 10}
    band = V.learned_band(sparse, now.timestamp())
    assert band["ready"] is False


def test_a_day_off_borrows_working_days_when_it_has_few_samples():
    now = at(12, 20, 10)  # a Saturday: only four days off in the window
    series = history(now, 14, lambda t: 80.0 if t.weekday() >= 5 else 20.0)
    band = V.learned_band(series, now.timestamp())
    assert band["borrowed"] is True
    assert band["n"] == 14


def test_a_working_day_uses_only_its_own_class_when_there_are_enough():
    now = at(9, 11, 40)  # a Wednesday
    series = history(now, 14, lambda t: 80.0 if t.weekday() >= 5 else 20.0)
    band = V.learned_band(series, now.timestamp())
    assert band["borrowed"] is False
    assert band["median"] == 20.0


def test_spread_has_a_relative_and_an_absolute_floor():
    now = at(14, 10, 5)
    flat = history(now, 14, lambda t: 1000.0)
    band = V.learned_band(flat, now.timestamp())
    assert band["spread"] == 100.0  # 10 percent of the median
    zero = history(now, 14, lambda t: 0.0)
    assert V.learned_band(zero, now.timestamp())["spread"] == 1.0
    assert V.learned_band(zero, now.timestamp(), floor=3)["spread"] == 3


def test_one_old_incident_does_not_drag_the_median():
    now = at(14, 20, 10)
    odd_day = (now - dt.timedelta(days=6)).date()
    series = history(now, 14, lambda t: 4000.0 if t.date() == odd_day else 100.0)
    band = V.learned_band(series, now.timestamp(), floor=5)
    assert band["median"] == 100.0
    assert V.judge_high(2500, band)[0] == "red"


def test_a_busy_neighbour_slot_is_not_mixed_in():
    now = at(14, 3, 40)
    series = history(now, 14, lambda t: 9000.0 if t.hour in (4, 5) else 300.0)
    band = V.learned_band(series, now.timestamp())
    assert band["median"] == 300.0
    assert V.judge_low_share(290, band)[0] == ""


# ---------------------------------------------------------------- judging

def make_band(now_dt=None):
    now = now_dt or at(14, 10, 5)
    return V.learned_band(history(now, 14, lambda t: 200.0 + (t.day % 5)), now.timestamp(), floor=2)


def test_judge_high_uses_median_plus_multiples_of_spread():
    band = make_band()
    med, spread = band["median"], band["spread"]
    assert V.judge_high(med, band)[0] == ""
    flag, deg_at = V.judge_high(med + 5 * spread, band)
    assert flag == "deg" and deg_at == med + 4 * spread
    assert V.judge_high(med + 9 * spread, band)[0] == "red"
    assert V.judge_high(med + 4 * spread, band)[0] == ""  # not strictly above
    assert V.judge_high(med + 3 * spread, band, k_deg=2)[0] == "deg"
    assert V.judge_high(med - 50 * spread, band)[0] == ""  # a low value is not "high"


def test_judge_low_share_compares_with_the_low_reference():
    now = at(14, 10, 5)
    band = V.learned_band(history(now, 14, lambda t: 1000.0), now.timestamp())
    assert V.judge_low_share(1000, band) == ("", 1000.0)
    assert V.judge_low_share(600, band)[0] == ""
    assert V.judge_low_share(450, band)[0] == "deg"
    assert V.judge_low_share(150, band)[0] == "red"
    assert V.judge_low_share(300, band, deg_share=0.9, red_share=0.4)[0] == "red"


def test_low_reference_skips_one_odd_sample_from_eight_samples():
    now = at(9, 11, 40)  # a Wednesday with ten working-day samples
    dip = (now - dt.timedelta(days=2)).date()
    series = history(now, 14, lambda t: 5.0 if t.date() == dip else 400.0)
    band = V.learned_band(series, now.timestamp())
    assert band["low"] == 400.0


def test_low_reference_is_the_lowest_with_fewer_than_eight_samples():
    now = at(14, 10, 5)
    keep = {(now - dt.timedelta(days=d)).date() for d in range(1, 7)}
    series = {t: (3.0 if dt.datetime.fromtimestamp(t).date() == min(keep) else 50.0)
              for t in history(now, 14, lambda t: 0).keys()
              if dt.datetime.fromtimestamp(t).date() in keep}
    band = V.learned_band(series, now.timestamp())
    assert band["n"] < V.LOW_REF_MIN_SAMPLES
    assert band["low"] == 3.0


# ---------------------------------------------------------------- debounce

def test_a_red_needs_two_runs_in_a_row():
    assert V.debounce("red", "") == V.DEGRADED
    assert V.debounce("red", "deg") == V.DEGRADED
    assert V.debounce("red", "red") == V.RED
    assert V.debounce("deg", "red") == V.DEGRADED
    assert V.debounce("", "red") == V.OK
    assert V.debounce("", "") == V.OK


# ---------------------------------------------------------------- known items

KNOWN_ROWS = [
    {"id": "k1", "check": "disk", "matches": ["node-a"]},
    {"id": "k2", "check": "disk", "matches": ["node-b", "node-c"]},
    {"id": "k3", "check": "link", "matches": "node-z"},
]


def test_known_needs_every_failing_item_covered():
    res = {"check_id": "disk", "verdict": V.DEGRADED, "items": ["node-a"]}
    out = V.apply_known(res, KNOWN_ROWS)
    assert out["verdict"] == V.KNOWN
    assert out["raw_verdict"] == V.DEGRADED
    assert out["known_ids"] == ["k1"]
    assert res["verdict"] == V.DEGRADED  # the input is untouched


def test_known_collects_every_covering_entry():
    res = {"check_id": "disk", "verdict": V.RED, "items": ["node-a", "node-b"]}
    out = V.apply_known(res, KNOWN_ROWS)
    assert out["verdict"] == V.KNOWN and out["known_ids"] == ["k1", "k2"]


def test_a_new_failing_item_is_never_hidden():
    res = {"check_id": "disk", "verdict": V.RED, "items": ["node-a", "node-q"]}
    assert V.apply_known(res, KNOWN_ROWS)["verdict"] == V.RED


def test_known_ignores_other_checks_and_missing_item_lists():
    other = {"check_id": "cpu", "verdict": V.RED, "items": ["node-a"]}
    assert V.apply_known(other, KNOWN_ROWS)["verdict"] == V.RED
    no_items = {"check_id": "disk", "verdict": V.RED, "items": None}
    assert V.apply_known(no_items, KNOWN_ROWS)["verdict"] == V.RED
    empty = {"check_id": "disk", "verdict": V.RED, "items": []}
    assert V.apply_known(empty, KNOWN_ROWS)["verdict"] == V.RED


def test_known_leaves_an_ok_or_no_data_result_alone():
    for state in (V.OK, V.NODATA):
        res = {"check_id": "disk", "verdict": state, "items": ["node-a"]}
        assert V.apply_known(res, KNOWN_ROWS) == res


def test_known_accepts_a_single_string_for_matches():
    res = {"check_id": "link", "verdict": V.DEGRADED, "items": ["node-z"]}
    assert V.apply_known(res, KNOWN_ROWS)["verdict"] == V.KNOWN


# ---------------------------------------------------------------- roll-up

def verdicts(*names):
    return [{"verdict": n} for n in names]


def test_rank_order():
    assert V.RANK[V.RED] > V.RANK[V.DEGRADED] > V.RANK[V.NODATA] > V.RANK[V.KNOWN] > V.RANK[V.OK]


def test_line_is_ok_only_when_every_check_is_ok_or_known():
    assert V.line_verdict(verdicts("OK", "OK")) == V.OK
    assert V.line_verdict(verdicts("OK", "KNOWN")) == V.OK
    assert V.line_verdict(verdicts("KNOWN")) == V.OK


def test_line_takes_the_worst_verdict():
    assert V.line_verdict(verdicts("OK", "NO DATA")) == V.NODATA
    assert V.line_verdict(verdicts("OK", "NO DATA", "DEGRADED")) == V.DEGRADED
    assert V.line_verdict(verdicts("DEGRADED", "RED", "KNOWN")) == V.RED


def test_no_results_or_an_unknown_verdict_is_no_data():
    assert V.line_verdict([]) == V.NODATA
    assert V.line_verdict(verdicts("OK", "SURPRISE")) == V.NODATA


def test_overall_rolls_up_lines_the_same_way():
    assert V.overall(["OK", "OK"]) == V.OK
    assert V.overall(["OK", "DEGRADED"]) == V.DEGRADED
    assert V.overall(verdicts("OK", "RED")) == V.RED
    assert V.overall([]) == V.NODATA
