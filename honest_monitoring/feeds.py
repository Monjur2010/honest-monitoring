# SPDX-License-Identifier: MIT
# Copyright (c) 2026 A M Monjur Hassan
"""One atomic writer, one reader and a freshness check for JSON feed files.

A feed is a JSON object with a "_meta" block that says who wrote it, when and
how long it stays fresh. A reader that cannot prove a feed is fresh and healthy
never reports it as ok.
"""

import datetime as dt
import json
import os
import secrets
from typing import Any, Iterable, Optional

__all__ = ["write_feed", "write_state", "read_feed", "age_seconds", "is_stale", "feed_status"]

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _atomic_write(path: str, text: str, mode: Optional[int] = None) -> None:
    """Write `text` to `path` through a temp file in the same folder, then os.replace.

    The temp file has a random name, is created exclusively and never follows a
    symlink. When `mode` is given it is set before any data is written; otherwise
    the file follows the umask. A failure leaves the old file and no temp file.
    """
    path = os.fspath(path)
    folder = os.path.dirname(path) or "."
    tmp = os.path.join(folder, ".%s.%s.tmp" % (os.path.basename(path), secrets.token_hex(8)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o666)
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_state(path: str, obj: Any, mode: Optional[int] = None, **json_kwargs: Any) -> None:
    """Write any JSON-serialisable object atomically, with no "_meta" block.

    The file holds exactly json.dumps(obj, **json_kwargs). The object is
    serialised before anything touches the disk, so a bad object leaves the old
    file alone and creates no temp file.
    """
    _atomic_write(path, json.dumps(obj, **json_kwargs), mode)


def write_feed(path: str, doc: dict, producer: str, ttl_seconds: int,
               required: Iterable[str] = (), status: str = "ok") -> dict:
    """Stamp `doc` with a "_meta" block and write it atomically. Returns the same dict.

    Raises TypeError when `doc` is not a dict and KeyError, naming the feed and
    the missing keys, when a required key is absent. Both checks run before any
    file is created.
    """
    if not isinstance(doc, dict):
        raise TypeError("a feed must be a dict, got %s" % type(doc).__name__)
    name = os.path.splitext(os.path.basename(os.fspath(path)))[0]
    missing = [k for k in required if k not in doc]
    if missing:
        raise KeyError("feed %r is missing required keys: %s" % (name, ", ".join(missing)))
    had_meta = "_meta" in doc
    old_meta = doc.get("_meta")
    doc["_meta"] = {
        "schema": "%s/1" % name,
        "producer": producer,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "ttl_seconds": ttl_seconds,
        "status": status,
    }
    try:
        _atomic_write(path, json.dumps(doc, indent=2) + "\n")
    except BaseException:
        if had_meta:
            doc["_meta"] = old_meta
        else:
            doc.pop("_meta", None)
        raise
    return doc


def read_feed(path: str, default: Any = None) -> Any:
    """Parsed JSON from `path`, or `default` when the file is missing or not valid JSON."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _meta(doc: Any) -> Optional[dict]:
    meta = doc.get("_meta") if isinstance(doc, dict) else None
    return meta if isinstance(meta, dict) else None


def _ttl(meta: dict) -> Optional[float]:
    ttl = meta.get("ttl_seconds")
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
        return None
    return float(ttl)


def age_seconds(doc: Any, now: Optional[dt.datetime] = None) -> Optional[float]:
    """Seconds since `_meta.generated_at`, or None when it is missing or unreadable."""
    meta = _meta(doc)
    if meta is None:
        return None
    raw = meta.get("generated_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        stamp = dt.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    current = now if now is not None else dt.datetime.now().astimezone()
    return (current - stamp).total_seconds()


def is_stale(doc: Any, now: Optional[dt.datetime] = None) -> bool:
    """True when the feed is older than its ttl. Anything missing gives False."""
    meta = _meta(doc)
    age = age_seconds(doc, now)
    if meta is None or age is None:
        return False
    ttl = _ttl(meta)
    return ttl is not None and age > ttl


def feed_status(doc: Any, now: Optional[dt.datetime] = None) -> str:
    """"ok", "unknown" or "broken".

    "broken" when `_meta.status` is not "ok", even if the feed is also stale.
    "unknown" when the doc is missing, has no `_meta`, is stale, or carries no
    readable time or ttl to prove it fresh. "ok" only for a feed proven fresh
    whose producer reported ok.
    """
    meta = _meta(doc)
    if meta is None:
        return "unknown"
    if meta.get("status") != "ok":
        return "broken"
    age = age_seconds(doc, now)
    ttl = _ttl(meta)
    if age is None or ttl is None or age > ttl:
        return "unknown"
    return "ok"
