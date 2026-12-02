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
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel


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
        self.seen: set[str] = set()
        self._out: Path | None = None

    # ---------- raw ----------
    @property
    def raw_dir(self) -> Path:
        return self.root / "raw" / self.adapter

    def save_raw(self, url: str, content: bytes, status: int = 200) -> str:
        h = content_hash(content)
        if self.keep_raw:
            d = self.raw_dir / f"dt={self.dt}"
            d.mkdir(parents=True, exist_ok=True)
            p = d / f"{h}.bin.gz"
            if not p.exists():
                p.write_bytes(gzip.compress(content))
            _append_jsonl(self.raw_dir / "manifest.jsonl",
                          {"hash": h, "url": url, "dt": self.dt, "fetched_at": self.ts,
                           "status": status})
        return h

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
    def _records_file(self) -> Path:
        if self._out is None:
            d = self.root / self.records_dir / self.adapter / f"dt={self.dt}"
            d.mkdir(parents=True, exist_ok=True)
            self._out = d / f"part-{self.now.strftime('%H%M%S')}.jsonl"
        return self._out

    def _emit(self, key: str, status: str, body: dict, h: str, raw_hash: str) -> None:
        row = {"_key": key, "_status": status, "_scraped_at": self.ts,
               "_content_hash": h, "_raw_hash": raw_hash, **body}
        _append_jsonl(self._records_file(), row)

    def write_if_changed(self, key: str, record: BaseModel, raw_hash: str,
                         volatile: tuple[str, ...] = ()) -> str:
        """Returns 'new' | 'changed' | 'unchanged'. Only new/changed are written."""
        self.seen.add(key)
        body = record.model_dump(mode="json")
        stable = {k: v for k, v in body.items() if k not in volatile}
        h = content_hash(json.dumps(stable, sort_keys=True, ensure_ascii=False))
        prev = self.state.get(key)
        if prev and prev["hash"] == h:
            prev["last_seen"] = self.ts
            return "unchanged"
        status = "new" if prev is None else "changed"
        self.state[key] = {"hash": h, "first_seen": prev["first_seen"] if prev else self.ts,
                           "last_seen": self.ts}
        self._emit(key, status, body, h, raw_hash)
        return status

    def mark_removed(self) -> int:
        """Keys known from earlier runs but absent in this run -> `removed` rows."""
        gone = [k for k in self.state if k not in self.seen]
        for k in gone:
            st = self.state.pop(k)
            self._emit(k, "removed", {"_first_seen": st["first_seen"],
                                      "_last_seen": st["last_seen"]}, st["hash"], "")
        return len(gone)

    def commit(self) -> None:
        _atomic_write(self.state_path, json.dumps(self.state, ensure_ascii=False))

    def log_run(self, row: dict) -> None:
        _append_jsonl(self.root / "runs" / f"{self.adapter}.jsonl", row)
