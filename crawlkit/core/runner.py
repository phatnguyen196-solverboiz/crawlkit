"""Orchestrates: seeds -> fetch -> save raw -> parse -> validate -> diff -> store -> log."""
from __future__ import annotations

import logging
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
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
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (self.stats["pages"] > 0 and not self.stats["parse_failed"]
                and not self.warnings)

    def as_row(self, ts: str) -> dict:
        return {"ts": ts, "adapter": self.adapter, "ok": self.ok,
                "duration_s": round(self.duration_s, 2), **dict(self.stats),
                "warnings": self.warnings, "errors": self.errors[:20]}


def _validate(adapter: Adapter, records, url: str, res: RunResult,
              storage: Storage | None = None) -> list[BaseModel]:
    out = []
    res.stats["parsed"] += len(records)
    for rec in records:
        raw_rec = rec.model_dump() if isinstance(rec, BaseModel) else rec
        try:
            out.append(adapter.schema.model_validate(raw_rec))
        except ValidationError as e:
            res.stats["invalid"] += 1
            if res.stats["invalid"] <= 5:
                res.errors.append(f"invalid record from {url}: {e.errors()[0]['msg']}")
            if storage is not None:
                storage.quarantine(url, raw_rec, e.errors()[0]["msg"])
    return out


def _health_check(adapter: Adapter, res: RunResult, prev: dict | None) -> None:
    """Flag runs that 'succeeded' but are clearly degraded (partial failures, volume drop)."""
    s = res.stats
    attempted = s["pages"] + s["fetch_failed"]
    if attempted and s["fetch_failed"] / attempted > adapter.max_error_ratio:
        res.warnings.append(
            f"fetch error rate {s['fetch_failed']}/{attempted} > {adapter.max_error_ratio:.0%}")
    if s["parsed"] and s["invalid"] / s["parsed"] > adapter.max_error_ratio:
        res.warnings.append(
            f"invalid record rate {s['invalid']}/{s['parsed']} > {adapter.max_error_ratio:.0%}")
    last = (prev or {}).get("parsed", 0)
    if (s["pages"] and last >= adapter.min_volume_check
            and s["parsed"] < last * adapter.min_volume_ratio):
        res.warnings.append(
            f"volume dropped: {s['parsed']} records vs {last} in previous run")


def _fetch(adapter: Adapter, fetcher, storage: Storage,
           url: str) -> tuple[RawResponse, str, bool]:
    """Fetch `url` (conditionally when we hold a validator) and store/refresh the raw copy.
    Returns (raw, raw_hash, not_modified). Runs in worker threads: touches no shared counters."""
    hdrs = storage.conditional_headers(url) if adapter.conditional_get else {}
    raw = fetcher.fetch(url, extra_headers=hdrs) if hdrs else fetcher.fetch(url)
    if raw.status == 304:
        cached = storage.cached_raw(url)
        if cached is not None:
            return cached[0], cached[1], True
        raw = fetcher.fetch(url)  # cache vanished: fetch unconditionally
    raw_hash = storage.save_raw(url, raw.content, raw.status)
    storage.remember_http(url, raw, raw_hash)
    return raw, raw_hash, False


def _try_fetch(adapter: Adapter, fetcher, storage: Storage, url: str):
    try:
        return _fetch(adapter, fetcher, storage, url)
    except FetchError as e:
        return e


def run(adapter: Adapter, data_dir: str = "data", max_pages: int | None = None,
        fetcher=None, keep_raw: bool = True, alert: bool = True,
        resume: bool = False, checkpoint_every: int = 0) -> RunResult:
    """`checkpoint_every=N` snapshots progress every N pages; with `resume=True` a later run
    continues from the last snapshot (same state, buffered rows and URL frontier) instead of
    starting over. Checkpoints older than 24h are ignored."""
    t0 = time.monotonic()
    max_pages = max_pages or adapter.max_pages
    fetcher = fetcher or make_fetcher(adapter)
    storage = Storage(data_dir, adapter.name, keep_raw=keep_raw)
    res = RunResult(adapter.name)
    prev_run = storage.last_run()
    queue = deque(adapter.seeds())
    seen_urls: set[str] = set()
    if resume and (cp := storage.load_checkpoint()):
        queue, seen_urls = deque(cp["queue"]), set(cp["seen_urls"])
        res.stats.update(cp["stats"])
        res.errors = list(cp["errors"])
        log.info("resuming %s from checkpoint: %d pages done, %d queued",
                 adapter.name, res.stats["pages"], len(queue))
    workers = 1 if adapter.render else max(1, adapter.concurrency)  # Playwright sync API
    pool = ThreadPoolExecutor(workers) if workers > 1 else None
    since_checkpoint = 0
    try:
        while queue and res.stats["pages"] < max_pages:
            batch: list[str] = []
            room = min(workers, max_pages - res.stats["pages"])
            while queue and len(batch) < room:
                url = queue.popleft()
                if url not in seen_urls:
                    seen_urls.add(url)
                    batch.append(url)
            if pool:
                results = list(pool.map(lambda u: _try_fetch(adapter, fetcher, storage, u), batch))
            else:
                results = [_try_fetch(adapter, fetcher, storage, u) for u in batch]
            # processed in crawl order -> deterministic
            for url, out in zip(batch, results, strict=True):
                if isinstance(out, FetchError):
                    res.stats["fetch_failed"] += 1
                    res.errors.append(str(out))
                    continue
                raw, raw_hash, not_modified = out
                res.stats["pages"] += 1
                res.stats["not_modified"] += not_modified
                try:
                    records = adapter.parse(raw)
                except Exception as e:  # keep going; raw is saved for `reparse`
                    log.exception("parse failed for %s", url)
                    res.stats["parse_failed"] += 1
                    res.errors.append(f"parse failed for {url}: {e!r}")
                    continue
                if not records:
                    res.stats["empty_pages"] += 1
                for rec in _validate(adapter, records, url, res, storage):
                    res.stats[storage.write_if_changed(adapter.key(rec), rec, raw_hash,
                                                       adapter.volatile_fields,
                                                       adapter.track_diff)] += 1
                queue.extend(u for u in adapter.next_links(raw) if u not in seen_urls)
            since_checkpoint += len(batch)
            if checkpoint_every and since_checkpoint >= checkpoint_every:
                storage.save_checkpoint({"queue": list(queue), "seen_urls": sorted(seen_urls),
                                         "stats": dict(res.stats), "errors": res.errors[:50]})
                since_checkpoint = 0

        _health_check(adapter, res, prev_run)
        # Only trust "missing => removed" when the run was complete and clean.
        complete = not queue and not res.stats["fetch_failed"] and res.ok
        if adapter.track_removals and complete:
            res.stats["removed"] = storage.mark_removed()
        storage.commit()
        storage.clear_checkpoint()
    finally:
        if pool:
            pool.shutdown()
        fetcher.close()
        res.duration_s = time.monotonic() - t0
        storage.log_run(res.as_row(storage.ts))

    if alert and not res.ok:
        notify(f"âš ï¸ crawlkit `{adapter.name}` failed: {dict(res.stats)}\n"
               + "\n".join(res.warnings + res.errors[:5]))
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
        for rec in _validate(adapter, records, row["url"], res, out):
            res.stats[out.write_if_changed(adapter.key(rec), rec, row["hash"],
                                           adapter.volatile_fields,
                                           adapter.track_diff)] += 1
    out.flush()  # records only; out.state is never committed
    res.duration_s = time.monotonic() - t0
    return res
