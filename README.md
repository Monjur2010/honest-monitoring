# honest-monitoring

A small Python library for monitors that never show a failed read as healthy.

Most monitors fail the same way: the check cannot read its source, finds nothing, and reports green. This library closes that gap with two modules. Both use only the standard library.

- `honest_monitoring.verdict` turns counts into verdicts. Every count carries a control count, so a zero is proven rather than assumed. It also learns what is normal for a time of day, debounces a red, marks failures that someone already knows about, and rolls checks up into a line verdict.
- `honest_monitoring.feeds` writes and reads small JSON feed files. One atomic writer, one reader, and a freshness check whose answer is ok, unknown or broken, never ok by accident.

## Install

```
pip install .
```

It needs Python 3.9 or later and has no runtime dependencies. To run the tests from a clone, install pytest and run `python3 -m pytest -q` in the repository folder.

## Worked example

A check counts error lines in a log for the last half hour. It also counts every line it read in the same window. All names below are made up.

```python
import datetime as dt
from honest_monitoring import verdict, feeds

errors = 0            # error lines found
lines_read = 4210     # control: every line read in the same window

state = verdict.control_state(lines_read, always_on=True)
# PROVEN: the log was read, so zero errors means zero errors.
# None would be TOOL_FAULT (the read failed), and 0 on an always-on log would
# be SILENT (the log stopped), which is a fault of its own.

# Normal error counts for this slot, learned from the same slot on earlier days.
# `history` maps the start of each half hour (epoch seconds) to the count seen.
now = dt.datetime(2030, 1, 16, 9, 20).timestamp()
history = {}
for days_back in range(1, 15):
    slot = dt.datetime(2030, 1, 16, 9, 0) - dt.timedelta(days=days_back)
    history[int(slot.timestamp())] = 3 + days_back % 2

band = verdict.learned_band(history, now)
flag, degraded_above = verdict.judge_high(errors, band)
shown = verdict.debounce(flag, prev_flag="")        # OK

check = {"check_id": "web-errors", "verdict": shown, "items": []}
line = verdict.line_verdict([check])                  # OK

feeds.write_feed(
    "web_line.json",
    {"line": "web", "verdict": line, "control": lines_read},
    producer="web-check",
    ttl_seconds=900,
    required=("line", "verdict"),
)

# Later, a reader asks whether the feed can be trusted.
doc = feeds.read_feed("web_line.json")
print(feeds.feed_status(doc))                         # ok while fresh
```

If the log read had failed, `control_state` would give `TOOL_FAULT` and the check would report NO DATA instead of OK. If the feed file were older than its ttl, `feed_status` would say `unknown`, and if the writer had recorded a status other than ok it would say `broken`.

## Design notes

Verdicts rank RED, then DEGRADED, then NO DATA, then KNOWN, then OK. A line is OK only when every check is OK or KNOWN. A line with no checks is NO DATA, and so is a verdict the library does not recognise.

The learned band compares a value with the same time-of-day slot on each of the last 14 days. Days are split into days off (weekends and any holiday dates the caller passes in) and working days. If fewer than six same-class samples exist, the other class is borrowed. Reference slots are built from wall-clock dates and times, so a slot stays at the same clock time across a clock change. The band is not ready until the series holds data on at least 7 different calendar days inside the look-back window and the reference set has at least 4 values. A band that is not ready never flags anything; the caller decides what that means.

The spread is the larger of 1.4826 times the median absolute deviation, a share of the median, and an absolute floor. A high value is judged by multiples of the spread. A drop is judged by share of a low reference, because a band of median minus some spreads can reach zero and never fire on a count. The low reference is the second lowest sample when there are eight or more, so one odd day does not become the floor.

A red needs two runs in a row. The first run shows DEGRADED.

A known-item entry only hides a failure when entries for the same check cover every failing item. One new failing item keeps the verdict as it was. The raw verdict and the covering entry ids are kept on the result.

Feeds are written to a temp file with a random name in the same folder, created exclusively and never through a symlink, then moved into place with `os.replace`. A failed write leaves the old file and no temp file. `write_state` does the same without the `_meta` block and can set the file mode before any data is written.

`feed_status` returns ok only for a feed that is fresh and whose producer reported ok. A missing file, a missing `_meta`, a stale feed, or a feed with no readable time or ttl is unknown. A `_meta.status` other than ok is broken, and broken wins over stale.

## Licence

MIT. See LICENSE.
