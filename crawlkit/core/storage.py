"""Raw-first storage + change history.

data/raw/<adapter>/dt=YYYY-MM-DD/<sha1>.bin.gz   original bytes, gzip (re-parse any time)
data/raw/<adapter>/manifest.jsonl                 raw hash -> url, fetched_at, status
data/records/<adapter>/dt=YYYY-MM-DD/*.jsonl      only NEW / CHANGED / REMOVED records
data/state/<adapter>.json                         key -> {hash, first_seen, last_seen}
data/runs/<adapter>.jsonl                         one line per run (stats, duration, errors)
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from .adapter import RawResponse


def content_hash(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha1(data).hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


class Storage:
    def __init__(self, root: str | Path, adapter: str, keep_raw: bool = True,
                 records_dir: str = "records"):
        self.root = Path(root)
        self.adapter = adapter
        self.keep_raw = keep_raw
        self.now = datetime.now(timezone.utc)
        self.ts = self.now.isoformat(timespec="seconds")
        self.dt = self.now.strftime("%Y-%m-%d")
        self.records_dir = records_dir
        self.state_path = self.root / "state" / f"{adapter}.json"
        self.state: dict[str, dict] = (
            json.loads(self.state_path.read_text("utf-8")) if self.state_path.exists() else {}
        )
        self.http_path = self.root / "state" / f"{adapter}.http.json"
        # url -> {etag, last_modified, hash, dt, content_type}: validators for conditional GET
        self.http: dict[str, dict] = (
            json.loads(self.http_path.read_text("utf-8")) if self.http_path.exists() else {}
        )
        self.checkpoint_path = self.root / "state" / f"{adapter}.checkpoint.json"
        self._lock = threading.Lock()  # raw/http cache are written from fetch workers
        self.seen: set[str] = set()
        # Rows are buffered and written together with the state in commit(): a crash mid-run
        # persists nothing, so the next run cannot re-emit the same records as `new`.
        self._pending: list[dict] = []
        self._quarantine: list[dict] = []

    # ---------- raw ----------
    @property
    def raw_dir(self) -> Path:
        return self.root / "raw" / self.adapter

    def save_raw(self, url: str, content: bytes, status: int = 200) -> str:
        h = content_hash(content)
        if not self.keep_raw:
            return h
        with self._lock:  # called from concurrent fetch workers
            d = self.raw_dir / f"dt={self.dt}"
            d.mkdir(parents=True, exist_ok=True)
            p = d / f"{h}.bin.gz"
            if not p.exists():
                _atomic_write_bytes(p, gzip.compress(content))
            _append_jsonl(self.raw_dir / "manifest.jsonl",
                          {"hash": h, "url": url, "dt": self.dt, "fetched_at": self.ts,
                           "status": status})
        return h

    # ---------- conditional GET ----------
    def conditional_headers(self, url: str) -> dict[str, str]:
        """If-None-Match / If-Modified-Since for `url`, only when its cached body still exists."""
        c = self.http.get(url)
        if not c or not (self.raw_dir / f"dt={c['dt']}" / f"{c['hash']}.bin.gz").exists():
            return {}
        h = {}
        if c.get("etag"):
            h["If-None-Match"] = c["etag"]
        if c.get("last_modified"):
            h["If-Modified-Since"] = c["last_modified"]
        return h

    def remember_http(self, url: str, raw: RawResponse, raw_hash: str) -> None:
        etag, lm = raw.meta.get("etag"), raw.meta.get("last-modified")
        if self.keep_raw and (etag or lm):
            self.http[url] = {"etag": etag, "last_modified": lm, "hash": raw_hash,
                              "dt": self.dt, "content_type": raw.content_type}
        else:
            self.http.pop(url, None)

    def cached_raw(self, url: str) -> tuple[RawResponse, str] | None:
        """Body stored for the last 200 of `url` (used to answer a 304)."""
        c = self.http.get(url)
        p = c and self.raw_dir / f"dt={c['dt']}" / f"{c['hash']}.bin.gz"
        if not c or not p.exists():
            return None
        return (RawResponse(url, 200, gzip.decompress(p.read_bytes()),
                            c.get("content_type", ""), url), c["hash"])

    def iter_raw(self, dt: str | None = None) -> Iterator[tuple[dict, bytes]]:
        """Yield (manifest_row, content) for stored raw pages, optionally one day only."""
        mf = self.raw_dir / "manifest.jsonl"
        if not mf.exists():
            return
        done: set[tuple[str, str]] = set()
        for line in mf.read_text("utf-8").splitlines():
            row = json.loads(line)
            if dt and row["dt"] != dt:
                continue
            ident = (row["hash"], row["url"])
            if ident in done:
                continue
            done.add(ident)
            p = self.raw_dir / f"dt={row['dt']}" / f"{row['hash']}.bin.gz"
            if p.exists():
                yield row, gzip.decompress(p.read_bytes())

    # ---------- records ----------
    def _part_file(self, root_dir: str) -> Path:
        d = self.root / root_dir / self.adapter / f"dt={self.dt}"
        return d / f"part-{self.now.strftime('%H%M%S-%f')}.jsonl"

    def _emit(self, key: str, status: str, body: dict, h: str, raw_hash: str,
              extra: dict | None = None) -> None:
        self._pending.append({"_key": key, "_status": status, "_scraped_at": self.ts,
                              "_content_hash": h, "_raw_hash": raw_hash, **(extra or {}),
                              **body})

    def quarantine(self, url: str, record: object, error: str) -> None:
        """Keep a record that failed schema validation instead of silently dropping it."""
        self._quarantine.append({"_scraped_at": self.ts, "url": url, "error": error,
                                 "record": record})

    def write_if_changed(self, key: str, record: BaseModel, raw_hash: str,
                         volatile: tuple[str, ...] = (), track_diff: bool = True) -> str:
        """Returns 'new' | 'changed' | 'unchanged'. Only new/changed are written.

        With `track_diff`, the last stable body is kept in state so `changed` rows can say
        exactly which fields moved: `_changes = {field: {"old": .., "new": ..}}`.
        """
        self.seen.add(key)
        body = record.model_dump(mode="json")
        stable = {k: v for k, v in body.items() if k not in volatile}
        h = content_hash(json.dumps(stable, sort_keys=True, ensure_ascii=False))
        prev = self.state.get(key)
        if prev and prev["hash"] == h:
            prev["last_seen"] = self.ts
            return "unchanged"
        status = "new" if prev is None else "changed"
        entry = {"hash": h, "first_seen": prev["first_seen"] if prev else self.ts,
                 "last_seen": self.ts}
        extra: dict = {}
        if track_diff:
            entry["body"] = stable
            old = (prev or {}).get("body")
            if old is not None:  # states written before diff tracking have no body
                diff = {f: {"old": old.get(f), "new": stable.get(f)}
                        for f in sorted(old.keys() | stable.keys())
                        if old.get(f) != stable.get(f)}
                extra["_changes"] = diff
        self.state[key] = entry
        self._emit(key, status, body, h, raw_hash, extra)
        return status

    def mark_removed(self) -> int:
        """Keys known from earlier runs but absent in this run -> `removed` rows."""
        gone = [k for k in self.state if k not in self.seen]
        for k in gone:
            st = self.state.pop(k)
            self._emit(k, "removed", {"_first_seen": st["first_seen"],
                                      "_last_seen": st["last_seen"]}, st["hash"], "")
        return len(gone)

    def flush(self) -> None:
        """Write buffered records / quarantine rows, each file atomically (tmp + rename)."""
        for rows, root_dir in ((self._pending, self.records_dir),
                               (self._quarantine, "quarantine")):
            if rows:
                _atomic_write(self._part_file(root_dir), "".join(
                    json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows))
                rows.clear()

    def commit(self) -> None:
        """Records first, state last. A crash in between only duplicates the (rare) window
        between the two renames; a crash before commit() leaves the previous state intact."""
        self.flush()
        _atomic_write(self.state_path, json.dumps(self.state, ensure_ascii=False))
        if self.http or self.http_path.exists():
            _atomic_write(self.http_path, json.dumps(self.http, ensure_ascii=False))

    def last_run(self) -> dict | None:
        """Most recent row of the run log (None on first run / unreadable log)."""
        p = self.root / "runs" / f"{self.adapter}.jsonl"
        if not p.exists():
            return None
        lines = p.read_text("utf-8").splitlines()
        try:
            return json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError:
            return None

    # ---------- checkpoint / resume ----------
    def save_checkpoint(self, progress: dict) -> None:
        """Snapshot everything a crashed run needs to continue: state, buffered rows,
        and the crawl frontier. One atomic file, so it is always self-consistent."""
        _atomic_write(self.checkpoint_path, json.dumps(
            {"ts": self.ts, "state": self.state, "http": self.http, "seen": sorted(self.seen),
             "pending": self._pending, "quarantine": self._quarantine, "progress": progress},
            ensure_ascii=False, default=str))

    def load_checkpoint(self, max_age_s: float = 24 * 3600) -> dict | None:
        """Restore a previous interrupted run into this Storage; returns its `progress`.
        Unreadable or stale (> max_age_s) checkpoints are discarded."""
        if not self.checkpoint_path.exists():
            return None
        try:
            cp = json.loads(self.checkpoint_path.read_text("utf-8"))
            age = (self.now - datetime.fromisoformat(cp["ts"])).total_seconds()
            if age > max_age_s:
                raise ValueError("stale")
            self.state, self.http = cp["state"], cp["http"]
            self.seen = set(cp["seen"])
            self._pending, self._quarantine = cp["pending"], cp["quarantine"]
            return cp["progress"]
        except (ValueError, KeyError, json.JSONDecodeError):
            self.clear_checkpoint()
            return None

    def clear_checkpoint(self) -> None:
        self.checkpoint_path.unlink(missing_ok=True)

    def log_run(self, row: dict) -> None:
        _append_jsonl(self.root / "runs" / f"{self.adapter}.jsonl", row)
