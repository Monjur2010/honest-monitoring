# SPDX-License-Identifier: MIT
# Copyright (c) 2026 A M Monjur Hassan
import datetime as dt
import json
import os

import pytest

from honest_monitoring import feeds


def stamp(seconds_ago):
    return (dt.datetime.now().astimezone() - dt.timedelta(seconds=seconds_ago)).isoformat()


def good_doc(seconds_ago=5, ttl=600, status="ok"):
    return {"_meta": {"generated_at": stamp(seconds_ago), "ttl_seconds": ttl, "status": status}}


def leftovers(folder):
    return [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]


# ---------------------------------------------------------------- write_feed

def test_write_feed_adds_meta_and_returns_the_same_dict(tmp_path):
    path = tmp_path / "queue_depth.json"
    doc = {"depth": 3}
    out = feeds.write_feed(str(path), doc, producer="probe", ttl_seconds=300, required=("depth",))
    assert out is doc
    meta = doc["_meta"]
    assert meta["schema"] == "queue_depth/1"
    assert meta["producer"] == "probe"
    assert meta["ttl_seconds"] == 300
    assert meta["status"] == "ok"
    assert dt.datetime.fromisoformat(meta["generated_at"]).tzinfo is not None
    assert json.loads(path.read_text()) == doc
    assert leftovers(tmp_path) == []


def test_write_feed_records_a_status_other_than_ok(tmp_path):
    path = tmp_path / "f.json"
    feeds.write_feed(str(path), {"a": 1}, "probe", 60, status="error")
    assert json.loads(path.read_text())["_meta"]["status"] == "error"


def test_write_feed_rejects_a_non_dict(tmp_path):
    with pytest.raises(TypeError):
        feeds.write_feed(str(tmp_path / "f.json"), [1, 2], "probe", 60)
    assert list(tmp_path.iterdir()) == []


def test_missing_required_key_names_the_feed_and_keys_and_keeps_the_old_file(tmp_path):
    path = tmp_path / "inventory.json"
    feeds.write_feed(str(path), {"rows": 1, "host": "h"}, "probe", 60, required=("rows", "host"))
    before = path.read_text()
    with pytest.raises(KeyError) as err:
        feeds.write_feed(str(path), {"rows": 2}, "probe", 60, required=("rows", "host", "zone"))
    assert "inventory" in str(err.value) and "host" in str(err.value) and "zone" in str(err.value)
    assert path.read_text() == before
    assert leftovers(tmp_path) == []


def test_failed_serialisation_keeps_the_old_file_and_the_doc_clean(tmp_path):
    path = tmp_path / "f.json"
    feeds.write_feed(str(path), {"a": 1}, "probe", 60)
    before = path.read_text()
    bad = {"when": object()}
    with pytest.raises(TypeError):
        feeds.write_feed(str(path), bad, "probe", 60)
    assert path.read_text() == before
    assert "_meta" not in bad
    assert leftovers(tmp_path) == []


def test_a_failed_replace_leaves_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "f.json"
    feeds.write_feed(str(path), {"a": 1}, "probe", 60)
    before = path.read_text()

    def boom(src, dst):
        raise OSError("disk says no")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        feeds.write_feed(str(path), {"a": 2}, "probe", 60)
    monkeypatch.undo()
    assert path.read_text() == before
    assert leftovers(tmp_path) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f.json"]


# ---------------------------------------------------------------- write_state

def test_write_state_has_no_meta_and_replaces_atomically(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"old": true}')
    feeds.write_state(str(path), {"count": 7})
    assert json.loads(path.read_text()) == {"count": 7}
    assert leftovers(tmp_path) == []


def test_write_state_failure_keeps_the_old_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"old": true}')
    with pytest.raises(TypeError):
        feeds.write_state(str(path), {"bad": object()})
    assert json.loads(path.read_text()) == {"old": True}
    assert leftovers(tmp_path) == []


def test_write_state_passes_json_options_through(tmp_path):
    path = tmp_path / "opts.json"
    obj = {"b": 1, "a": [1, 2]}
    feeds.write_state(str(path), obj, indent=2, sort_keys=True)
    assert path.read_text() == json.dumps(obj, indent=2, sort_keys=True)
    with pytest.raises(ValueError):
        feeds.write_state(str(path), {"x": float("nan")}, allow_nan=False)
    assert path.read_text() == json.dumps(obj, indent=2, sort_keys=True)


def test_write_state_mode_is_applied_and_default_follows_the_umask(tmp_path):
    old = os.umask(0o027)
    try:
        state_path = tmp_path / "state.json"
        feeds.write_state(str(state_path), {})
        assert state_path.stat().st_mode & 0o777 == 0o640
        private = tmp_path / "private.json"
        feeds.write_state(str(private), {}, mode=0o600)
        assert private.stat().st_mode & 0o777 == 0o600
        shared = tmp_path / "shared.json"
        feeds.write_state(str(shared), {}, mode=0o664)
        assert shared.stat().st_mode & 0o777 == 0o664
    finally:
        os.umask(old)


def test_write_state_never_writes_through_a_planted_link(tmp_path):
    target_file = tmp_path / "target_file.txt"
    target_file.write_text("untouched\n")
    for name in ("state.json.tmp", ".state.json.tmp"):
        os.symlink(str(target_file), str(tmp_path / name))
    feeds.write_state(str(tmp_path / "state.json"), {"ok": 1})
    assert target_file.read_text() == "untouched\n"
    assert json.loads((tmp_path / "state.json").read_text()) == {"ok": 1}


def test_write_state_replaces_a_symlinked_target_instead_of_following_it(tmp_path):
    target_file = tmp_path / "target_file.txt"
    target_file.write_text("untouched\n")
    link = tmp_path / "state.json"
    os.symlink(str(target_file), str(link))
    feeds.write_state(str(link), {"ok": 1})
    assert target_file.read_text() == "untouched\n"
    assert not link.is_symlink()


def test_write_state_in_the_current_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    feeds.write_state("here.json", {"a": 1})
    assert [p.name for p in tmp_path.iterdir()] == ["here.json"]


# ---------------------------------------------------------------- read_feed

def test_read_feed_gives_the_default_for_missing_or_broken_files(tmp_path):
    assert feeds.read_feed(str(tmp_path / "nope.json")) is None
    assert feeds.read_feed(str(tmp_path / "nope.json"), default={}) == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert feeds.read_feed(str(broken), default="fallback") == "fallback"
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\x00")
    assert feeds.read_feed(str(binary), default="fallback") == "fallback"


def test_read_feed_round_trips_a_written_feed(tmp_path):
    path = str(tmp_path / "f.json")
    feeds.write_feed(path, {"n": 1}, "probe", 60)
    assert feeds.read_feed(path)["n"] == 1


# ---------------------------------------------------------------- age and staleness

def test_age_and_staleness():
    old = good_doc(seconds_ago=7200, ttl=60)
    assert feeds.age_seconds(old) > 7000
    assert feeds.is_stale(old) is True
    fresh = good_doc(seconds_ago=1, ttl=600)
    assert feeds.is_stale(fresh) is False


def test_age_accepts_a_z_suffix_and_a_naive_stamp():
    now = dt.datetime(2030, 1, 7, 12, 0, tzinfo=dt.timezone.utc)
    z = {"_meta": {"generated_at": "2030-01-07T11:59:00Z", "ttl_seconds": 30}}
    assert feeds.age_seconds(z, now=now) == 60
    assert feeds.is_stale(z, now=now) is True


def test_missing_pieces_give_no_age_and_not_stale():
    for doc in (None, [], {}, {"x": 1}, {"_meta": "text"}, {"_meta": {}},
                {"_meta": {"ttl_seconds": 10}},
                {"_meta": {"generated_at": "not a time", "ttl_seconds": 10}},
                {"_meta": {"generated_at": 12345, "ttl_seconds": 10}}):
        assert feeds.age_seconds(doc) is None
        assert feeds.is_stale(doc) is False


def test_a_missing_or_odd_ttl_is_never_stale():
    meta = {"generated_at": stamp(9999)}
    assert feeds.is_stale({"_meta": meta}) is False
    assert feeds.is_stale({"_meta": dict(meta, ttl_seconds="60")}) is False
    assert feeds.is_stale({"_meta": dict(meta, ttl_seconds=True)}) is False


# ---------------------------------------------------------------- feed_status

def test_status_ok_only_for_a_fresh_ok_feed():
    assert feeds.feed_status(good_doc()) == "ok"


def test_status_unknown_when_missing_stale_or_without_meta():
    assert feeds.feed_status(None) == "unknown"
    assert feeds.feed_status({"a": 1}) == "unknown"
    assert feeds.feed_status(good_doc(seconds_ago=5000, ttl=60)) == "unknown"


def test_status_is_never_ok_when_freshness_cannot_be_proven():
    no_time = {"_meta": {"ttl_seconds": 600, "status": "ok"}}
    assert feeds.feed_status(no_time) == "unknown"
    no_ttl = {"_meta": {"generated_at": stamp(1), "status": "ok"}}
    assert feeds.feed_status(no_ttl) == "unknown"
    garbled = {"_meta": {"generated_at": "yesterday", "ttl_seconds": 600, "status": "ok"}}
    assert feeds.feed_status(garbled) == "unknown"


def test_status_broken_when_the_producer_reports_a_problem():
    assert feeds.feed_status(good_doc(status="error")) == "broken"
    assert feeds.feed_status({"_meta": {"generated_at": stamp(1), "ttl_seconds": 60}}) == "broken"


def test_a_stale_and_broken_feed_is_reported_broken():
    assert feeds.feed_status(good_doc(seconds_ago=5000, ttl=60, status="error")) == "broken"


def test_status_of_a_feed_that_was_just_written(tmp_path):
    path = str(tmp_path / "f.json")
    feeds.write_feed(path, {"n": 1}, "probe", 60)
    assert feeds.feed_status(feeds.read_feed(path)) == "ok"
    assert feeds.feed_status(feeds.read_feed(str(tmp_path / "gone.json"))) == "unknown"
