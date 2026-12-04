"""Actor entry point: hydrate state -> crawl (in a thread) -> deliver changes -> persist state.

Delivery order matters. Changes are pushed to the Dataset BEFORE the new state is saved, so a
crash in between means the changes are reported again next run (at-least-once) instead of
being lost. Rows that do not fit in the user's spending limit are parked in the `PENDING`
record and delivered first on the next run.
"""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import os
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from apify import Actor

from ..core.runner import run
from . import bridge

CHARGE_EVENT = "result"  # define the same event name in the Actor's pay-per-event pricing
PUSH_BATCH = 500
CHECKPOINT_SYNC_SECS = 10
CHECKPOINT_EVERY_PAGES = 10


async def _sync_checkpoint(path: Path, store, stop: asyncio.Event) -> None:
    """Mirror the crawl checkpoint into the run's own key-value store, which survives
    platform migrations / resurrection (the container's disk does not)."""
    last = None
    while not stop.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), CHECKPOINT_SYNC_SECS)
        if path.exists() and path.stat().st_mtime_ns != last:
            last = path.stat().st_mtime_ns
            await store.set_value("CHECKPOINT", gzip.compress(path.read_bytes()),
                                  content_type="application/gzip")


async def _deliver(rows: list[dict]) -> list[dict]:
    """Push `rows` to the dataset (charged per row). Returns the rows we could not afford."""
    if not rows:
        return []
    budget = Actor.get_charging_manager().calculate_max_event_charge_count_within_limit(
        CHARGE_EVENT)
    now, later = bridge.split_by_budget(rows, budget)
    for i in range(0, len(now), PUSH_BATCH):
        await Actor.push_data(now[i:i + PUSH_BATCH], charged_event_name=CHARGE_EVENT)
    return later


async def main() -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        try:
            adapter = bridge.build_adapter(inp)
        except bridge.InputError as e:
            await Actor.fail(status_message=f"Invalid input: {e}")
            return

        monitor = (inp.get("monitorId") or "default").lower()
        state_store = await Actor.open_key_value_store(name=f"crawlkit-{monitor}")
        run_store = await Actor.open_key_value_store()  # this run only: holds the checkpoint
        state_key, last_key = f"STATE-{adapter.name}", f"LAST-RUN-{adapter.name}"

        data_dir = tempfile.mkdtemp(prefix="crawlkit-")
        try:
            bridge.hydrate(data_dir, adapter.name,
                           bridge.unpack(await state_store.get_value(state_key)),
                           await state_store.get_value(last_key))
            checkpoint = bridge.checkpoint_path(data_dir, adapter.name)
            if blob := await run_store.get_value("CHECKPOINT"):  # resurrected / migrated run
                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                checkpoint.write_bytes(gzip.decompress(blob))
                Actor.log.info("restored crawl checkpoint from the previous attempt")

            # leftovers from a previous run that hit the spending limit go out first
            pending = bridge.unpack(await state_store.get_value("PENDING")) or []
            pending = await _deliver(pending)

            proxy = await Actor.create_proxy_configuration(
                actor_proxy_input=inp.get("proxyConfiguration"))
            if proxy and (url := await proxy.new_url()):
                os.environ["CRAWLKIT_PROXY"] = url

            await Actor.set_status_message(f"Crawling up to {adapter.max_pages} pages...")
            stop = asyncio.Event()
            syncer = asyncio.create_task(_sync_checkpoint(checkpoint, run_store, stop))
            try:
                res = await asyncio.to_thread(
                    run, adapter, data_dir=data_dir, keep_raw=False, alert=False,
                    resume=True, checkpoint_every=CHECKPOINT_EVERY_PAGES)
            finally:
                stop.set()
                await syncer

            state, last_run = bridge.dehydrate(data_dir, adapter.name)
            changes = bridge.read_change_rows(data_dir, adapter.name)
            pending += await _deliver(changes)
            if inp.get("outputMode") == "snapshot":
                await Actor.push_data(bridge.snapshot_rows(state))

            # state is saved only after delivery (see module docstring)
            await state_store.set_value(state_key, bridge.pack(state),
                                        content_type="application/gzip")
            await state_store.set_value(last_key, last_run)
            await state_store.set_value("PENDING", bridge.pack(pending) if pending else None,
                                        content_type="application/gzip")
            await run_store.set_value("CHECKPOINT", None)

            counts = Counter(r["_status"] for r in changes)
            summary = {"adapter": adapter.name, "monitorId": monitor, "ok": res.ok,
                       "stats": dict(res.stats), "changes": dict(counts),
                       "warnings": res.warnings, "errors": res.errors[:10],
                       "pendingRows": len(pending)}
            await Actor.set_value("OUTPUT", summary)

            msg = (f"{res.stats['pages']} pages | new {counts['new']} | changed "
                   f"{counts['changed']} | removed {counts['removed']}")
            if res.warnings:
                msg += " | WARNING: " + "; ".join(res.warnings)
            if pending:
                msg += f" | {len(pending)} rows held back by your spending limit (next run)"
            if res.stats["pages"] == 0:
                await Actor.fail(status_message="No page could be fetched. " + "; ".join(
                    res.errors[:3]))
                return
            await Actor.set_status_message(msg, is_terminal=True)
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)
