"""Orchestrates: seeds -> fetch -> save raw -> parse -> validate -> diff -> store -> log."""
from __future__ import annotations

import logging
import time
from collections import Counter, deque
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from .adapter import Adapter, RawResponse
from .fetcher import FetchError, make_fetcher
from .notify import notify
from .storage import Storage

log = logging.getLogger("crawlkit.runner")


# ---------------- discovery (see core/config.py) ----------------
def list_adapters() -> list[str]:
    from .config import discover

    return list(discover())


def load_adapter(name: str) -> Adapter:
    from .config import load

    return load(name)


# ---------------- run ----------------
@dataclass
class RunResult:
    adapter: str
    stats: Counter = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.stats["pages"] > 0 and not self.stats["parse_failed"]

    def as_row(self, ts: str) -> dict:
        return {"ts": ts, "adapter": self.adapter, "ok": self.ok,
                "duration_s": round(self.duration_s, 2), **dict(self.stats),
                "errors": self.errors[:20]}


def _validate(adapter: Adapter, records, url: str, res: RunResult) -> list[BaseModel]:
    out = []
    for rec in records:
        try:
            out.append(adapter.schema.model_validate(
                rec.model_dump() if isinstance(rec, BaseModel) else rec))
        except ValidationError as e:
            res.stats["invalid"] += 1
            if res.stats["invalid"] <= 5:
                res.errors.append(f"invalid record from {url}: {e.errors()[0]['msg']}")
    return out


def run(adapter: Adapter, data_dir: str = "data", max_pages: int | None = None,
        fetcher=None, keep_raw: bool = True, alert: bool = True) -> RunResult:
    t0 = time.monotonic()
    max_pages = max_pages or adapter.max_pages
    fetcher = fetcher or make_fetcher(adapter)
    storage = Storage(data_dir, adapter.name, keep_raw=keep_raw)
    res = RunResult(adapter.name)
    queue = deque(adapter.seeds())
    seen_urls: set[str] = set()
    try:
        while queue and res.stats["pages"] < max_pages:
            url = queue.popleft()
            if url in seen_urls:
                continue
            seen_urls.add(url)
            try:
                raw = fetcher.fetch(url)
            except FetchError as e:
                res.stats["fetch_failed"] += 1
                res.errors.append(str(e))
                continue
            res.stats["pages"] += 1
            raw_hash = storage.save_raw(url, raw.content, raw.status)
            try:
                records = adapter.parse(raw)
            except Exception as e:  # keep going; raw is saved for `reparse`
                log.exception("parse failed for %s", url)
                res.stats["parse_failed"] += 1
                res.errors.append(f"parse failed for {url}: {e!r}")
                continue
            if not records:
                res.stats["empty_pages"] += 1
            for rec in _validate(adapter, records, url, res):
                res.stats[storage.write_if_changed(adapter.key(rec), rec, raw_hash,
                                                   adapter.volatile_fields)] += 1
            queue.extend(u for u in adapter.next_links(raw) if u not in seen_urls)

        # Only trust "missing => removed" when the run was complete and clean.
        complete = not queue and not res.stats["fetch_failed"] and res.ok
        if adapter.track_removals and complete:
            res.stats["removed"] = storage.mark_removed()
        storage.commit()
    finally:
        fetcher.close()
        res.duration_s = time.monotonic() - t0
        storage.log_run(res.as_row(storage.ts))

    if alert and not res.ok:
        notify(f"⚠️ crawlkit `{adapter.name}` failed: {dict(res.stats)}\n"
               + "\n".join(res.errors[:5]))
    return res


def reparse(adapter: Adapter, data_dir: str = "data", dt: str | None = None) -> RunResult:
    """Re-run parse() over stored raw pages (e.g. after fixing a parser bug).
    Output goes to data/reparsed/<adapter>/ with its own fresh state; live state untouched."""
    t0 = time.monotonic()
    src = Storage(data_dir, adapter.name)
    out = Storage(data_dir, adapter.name, keep_raw=False, records_dir="reparsed")
    out.state = {}  # never committed -> live state untouched
    res = RunResult(adapter.name)
    for row, content in src.iter_raw(dt):
        res.stats["pages"] += 1
        raw = RawResponse(row["url"], row.get("status", 200), content)
        try:
            records = adapter.parse(raw)
        except Exception as e:
            res.stats["parse_failed"] += 1
            res.errors.append(f"{row['url']}: {e!r}")
            continue
        for rec in _validate(adapter, records, row["url"], res):
            res.stats[out.write_if_changed(adapter.key(rec), rec, row["hash"],
                                           adapter.volatile_fields)] += 1
    res.duration_s = time.monotonic() - t0
    return res
