"""Orchestrates: seeds -> fetch -> save raw -> parse -> validate -> diff -> store."""
from __future__ import annotations

import importlib
import logging
import pkgutil
from collections import Counter, deque

from pydantic import ValidationError

from .adapter import Adapter
from .fetcher import Fetcher
from .storage import Storage

log = logging.getLogger("crawlkit.runner")


def list_adapters() -> list[str]:
    import crawlkit.adapters as pkg

    return sorted(m.name for m in pkgutil.iter_modules(pkg.__path__) if m.ispkg)


def load_adapter(name: str) -> Adapter:
    mod = importlib.import_module(f"crawlkit.adapters.{name}")
    return mod.ADAPTER()


def run(adapter: Adapter, data_dir: str = "data", max_pages: int = 50,
        fetcher: Fetcher | None = None) -> Counter:
    fetcher = fetcher or Fetcher(adapter.min_delay, adapter.respect_robots, adapter.headers)
    storage = Storage(data_dir, adapter.name)
    stats: Counter = Counter()
    queue = deque(adapter.seeds())
    seen: set[str] = set()
    try:
        while queue and stats["pages"] < max_pages:
            url = queue.popleft()
            if url in seen:
                continue
            seen.add(url)
            raw = fetcher.fetch(url)
            if raw is None:
                stats["fetch_failed"] += 1
                continue
            stats["pages"] += 1
            raw_hash = storage.save_raw(raw.content)
            try:
                records = adapter.parse(raw)
            except Exception:
                log.exception("parse failed for %s (raw kept: %s)", url, raw_hash)
                stats["parse_failed"] += 1
                continue
            for rec in records:
                try:
                    rec = adapter.schema.model_validate(rec)
                except ValidationError as e:
                    log.warning("invalid record from %s: %s", url, e.errors()[:1])
                    stats["invalid"] += 1
                    continue
                stats[storage.write_if_changed(adapter.key(rec), rec, raw_hash)] += 1
            queue.extend(adapter.next_links(raw))
    finally:
        storage.commit()
        fetcher.close()
    return stats
