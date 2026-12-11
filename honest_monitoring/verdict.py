# SPDX-License-Identifier: MIT
# Copyright (c) 2026 A M Monjur Hassan
"""Verdict rules: proof of a zero, a learned band, debounce, known items and roll-up.

Everything here is a pure function. Nothing reads a file, a clock or the network;
the caller passes in the series, the time and the holiday set.
"""

import datetime as dt
import statistics
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# Verdict states, worst first by RANK.
OK = "OK"
DEGRADED = "DEGRADED"
RED = "RED"
NODATA = "NO DATA"
KNOWN = "KNOWN"

RANK = {RED: 4, DEGRADED: 3, NODATA: 2, KNOWN: 1, OK: 0}

# Control states: the proof that a count of zero means something.
PROVEN = "PROVEN"
SILENT = "SILENT"
IDLE = "IDLE"
TOOL_FAULT = "TOOL_FAULT"

# Learned band settings.
MIN_SAMPLES = 4          # fewest reference samples a band needs
MIN_HISTORY_DAYS = 7     # fewest calendar days of history a band needs
LOOKBACK_DAYS = 14       # how many past days supply reference samples
BUCKET_SECONDS = 1800    # default bucket size
REL_FLOOR = 0.1          # spread is never under this share of the median
ABS_FLOOR = 1.0          # spread is never under this many units
MAD_SCALE = 1.4826       # makes the MAD comparable to a standard deviation
LOW_REF_MIN_SAMPLES = 8  # from this many samples the low reference skips the lowest one


def control_state(control: Optional[int], always_on: bool) -> str:
    """Say what a zero count is worth, given the control count read in the same window.

    The control count is the total number of lines or events read. None means the
    read itself failed. Zero on an always-on source is a fault of its own; zero on a
    sparse source is normal.
    """
    if control is None or isinstance(control, bool) or control < 0:
        return TOOL_FAULT
    if control > 0:
        return PROVEN
    return SILENT if always_on else IDLE


# ---------------------------------------------------------------- learned band

def _as_date(value) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def _holiday_set(holidays: Optional[Iterable]) -> set:
    return {_as_date(h) for h in (holidays or ())}


def is_day_off(day: dt.date, holidays: Optional[Iterable] = None) -> bool:
    """A weekend day or a holiday from the caller's set."""
    return day.weekday() >= 5 or day in _holiday_set(holidays)


def reference_buckets(now: float, days: int = LOOKBACK_DAYS, bucket: int = BUCKET_SECONDS,
                      holidays: Optional[Iterable] = None) -> Tuple[List[int], List[int]]:
    """Bucket start times of the same time-of-day slot on each of the last `days` days.

    Returns (same_class, other_class). The class is "day off" (weekend or a holiday)
    against working day, taken from the day of `now`. Each earlier day is built from
    its own wall-clock date and time, so the slot stays at the same clock time across
    a clock change.
    """
    if bucket <= 0:
        raise ValueError("bucket must be positive")
    hol = _holiday_set(holidays)
    here = dt.datetime.fromtimestamp(now)
    secs = here.hour * 3600 + here.minute * 60 + here.second
    slot = secs - secs % bucket
    hh, rest = divmod(slot, 3600)
    mm, ss = divmod(rest, 60)
    slot_time = dt.time(hh % 24, mm, ss)
    now_off = is_day_off(here.date(), hol)
    same: List[int] = []
    other: List[int] = []
    for back in range(1, days + 1):
        day = here.date() - dt.timedelta(days=back)
        start = int(dt.datetime.combine(day, slot_time).timestamp())
        (same if is_day_off(day, hol) == now_off else other).append(start)
    return same, other


def _clean(values: Iterable) -> List[float]:
    return [float(v) for v in values
            if v is not None and not isinstance(v, bool) and isinstance(v, (int, float)) and v == v]


def learned_band(series: Dict[int, float], now: float, days: int = LOOKBACK_DAYS,
                 bucket: int = BUCKET_SECONDS, holidays: Optional[Iterable] = None,
                 rel_floor: float = REL_FLOOR, floor: float = ABS_FLOOR) -> dict:
    """Learn what is normal for this slot from the same slot on earlier days.

    `series` maps bucket start epoch to a value. The band is a dict with keys
    ready, n, median, spread, low, history_days and borrowed. It is not ready
    until the series spans at least MIN_HISTORY_DAYS calendar days inside the
    look-back window and the reference set holds at least MIN_SAMPLES values.
    """
    same_t, other_t = reference_buckets(now, days, bucket, holidays)
    same = _clean(series[t] for t in same_t if t in series)
    other = _clean(series[t] for t in other_t if t in series)
    borrowed = len(same) < MIN_SAMPLES + 2
    samples = same + other if borrowed else same

    horizon = dt.datetime.fromtimestamp(now) - dt.timedelta(days=days)
    seen_days = set()
    for t, v in series.items():
        if _clean([v]):
            d = dt.datetime.fromtimestamp(t)
            if horizon <= d <= dt.datetime.fromtimestamp(now):
                seen_days.add(d.date())
    history_days = len(seen_days)

    band = {"ready": False, "n": len(samples), "median": None, "spread": None,
            "low": None, "history_days": history_days, "borrowed": borrowed}
    if samples:
        med = statistics.median(samples)
        mad = statistics.median([abs(x - med) for x in samples])
        ordered = sorted(samples)
        low = ordered[1] if len(ordered) >= LOW_REF_MIN_SAMPLES else ordered[0]
        band.update(median=med, low=low,
                    spread=max(MAD_SCALE * mad, rel_floor * abs(med), floor))
    band["ready"] = history_days >= MIN_HISTORY_DAYS and len(samples) >= MIN_SAMPLES
    return band


def judge_high(value: Optional[float], band: dict, k_deg: float = 4, k_red: float = 8) -> Tuple[str, Optional[float]]:
    """Judge a count that is bad when high. Returns (flag, DEGRADED threshold).

    The flag is "red", "deg" or "". A band that is not ready, or a missing value,
    gives "" and the caller decides what that means.
    """
    if not band or not band.get("ready"):
        return "", None
    deg_at = band["median"] + k_deg * band["spread"]
    red_at = band["median"] + k_red * band["spread"]
    if value is None:
        return "", deg_at
    if value > red_at:
        return "red", deg_at
    if value > deg_at:
        return "deg", deg_at
    return "", deg_at


def judge_low_share(value: Optional[float], band: dict, deg_share: float = 0.5,
                    red_share: float = 0.2) -> Tuple[str, Optional[float]]:
    """Judge a count that is bad when low, as a share of the low reference.

    A band of median minus some spreads can reach zero and never fire on a count,
    so a drop is judged by share. Returns (flag, low reference).
    """
    if not band or not band.get("ready"):
        return "", None
    low = band["low"]
    if value is None or low is None or low <= 0:
        return "", low
    if value < red_share * low:
        return "red", low
    if value < deg_share * low:
        return "deg", low
    return "", low


# ---------------------------------------------------------------- debounce and known items

def debounce(flag: str, prev_flag: str) -> str:
    """A red needs two runs in a row; the first one shows DEGRADED."""
    if flag == "red":
        return RED if prev_flag in ("red", RED) else DEGRADED
    if flag == "deg":
        return DEGRADED
    return OK


def _listed(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def apply_known(result: dict, known_items: Sequence[dict]) -> dict:
    """Turn a DEGRADED or RED result into KNOWN when known entries cover every failing item.

    `result` has check_id, verdict and items (the failing items). Each known entry
    has id, check (the check id) and matches (a list of items, or one string). Only
    entries for the same check id count. A result with no item list is never
    suppressed. The returned dict is a copy that keeps the raw verdict in
    raw_verdict and the covering entry ids in known_ids.
    """
    out = dict(result)
    if result.get("verdict") not in (DEGRADED, RED):
        return out
    failing = _listed(result.get("items"))
    if not failing:
        return out
    covered = set()
    ids = []
    for entry in known_items or ():
        if entry.get("check") != result.get("check_id"):
            continue
        hit = set(_listed(entry.get("matches"))) & set(failing)
        if hit:
            covered |= hit
            ids.append(entry.get("id"))
    if covered >= set(failing):
        out.update(verdict=KNOWN, raw_verdict=result["verdict"], known_ids=ids)
    return out


# ---------------------------------------------------------------- roll-up

def _verdict_of(item) -> str:
    v = item.get("verdict") if isinstance(item, dict) else item
    return v if v in RANK else NODATA


def line_verdict(results: Sequence) -> str:
    """The worst verdict of a line's checks.

    OK only when every check is OK or KNOWN. No results, or a verdict nobody
    recognises, is NO DATA.
    """
    if not results:
        return NODATA
    worst = max((_verdict_of(r) for r in results), key=RANK.__getitem__)
    return OK if worst in (OK, KNOWN) else worst


def overall(lines: Sequence) -> str:
    """The worst verdict across lines, by the same rule as line_verdict."""
    return line_verdict(lines)
