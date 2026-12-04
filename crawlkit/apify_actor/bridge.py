"""SDK-free helpers for the Apify Actor (kept separate so they are unit-testable offline).

Design: crawlkit keeps its state on local disk. The Actor *hydrates* a temp data dir from
Apify's Key-Value Store before the run and *dehydrates* it afterwards, so the core never
needs to know about Apify and the local CLI keeps working unchanged.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import yaml

from ..core.adapter import Adapter
from ..core.declarative import DeclarativeAdapter
from ..core.runner import load_adapter

BUILTIN = ("books", "vcb_fx", "rss_news", "weather")
MAX_PAGES_CAP = 2000
MAX_CONCURRENCY_CAP = 16


class InputError(ValueError):
    """The Actor input is unusable; the message is shown to the user."""


# ---------------- input -> adapter ----------------
def _start_urls(raw) -> list[str]:
    urls = []
    for item in raw or []:
        url = item.get("url") if isinstance(item, dict) else item
        if not isinstance(url, str) or not url.strip():
            continue
        url = url.strip()
        if not re.match(r"^https?://", url, re.I):
            raise InputError(f"start URL must be http(s): {url!r}")
        urls.append(url)
    return urls


def build_adapter(inp: dict) -> Adapter:
    """Create the adapter described by the Actor input.

    Only YAML specs and bundled adapters are accepted. Arbitrary Python adapters are never
    loaded from user input (that would be remote code execution).
    """
    yaml_text = (inp.get("adapterYaml") or "").strip()
    if yaml_text:
        try:
            spec = yaml.safe_load(yaml_text)
        except yaml.YAMLError as e:
            raise InputError(f"custom YAML spec is not valid YAML: {e}") from e
        if not isinstance(spec, dict):
            raise InputError("custom YAML spec must be a mapping (name, seeds, items, fields...)")
        spec.setdefault("name", "custom")
        if not re.fullmatch(r"[a-z0-9_]{1,40}", str(spec["name"])):
            raise InputError("spec `name` must match [a-z0-9_]{1,40}")
        try:
            adapter: Adapter = DeclarativeAdapter(spec)
            pages = spec.get("pages")
            if pages and int(pages[1]) - int(pages[0]) + 1 > MAX_PAGES_CAP:
                raise InputError(f"`pages` range may span at most {MAX_PAGES_CAP} pages")
        except InputError:
            raise
        except Exception as e:  # missing keys, bad selectors, unknown types ...
            raise InputError(f"invalid adapter spec: {e!r}") from e
    else:
        name = inp.get("adapter") or "books"
        if name not in BUILTIN:
            raise InputError(f"unknown built-in source {name!r}; choose one of {BUILTIN}")
        adapter = load_adapter(name)

    urls = _start_urls(inp.get("startUrls"))
    if urls:
        adapter.seeds = lambda: urls  # type: ignore[method-assign]
    adapter.max_pages = max(1, min(int(inp.get("maxPages") or adapter.max_pages), MAX_PAGES_CAP))
    if inp.get("minDelaySecs") is not None:
        adapter.min_delay = max(0.0, float(inp["minDelaySecs"]))
    adapter.concurrency = max(1, min(int(inp.get("concurrency") or 1), MAX_CONCURRENCY_CAP))
    adapter.respect_robots = bool(inp.get("respectRobots", True))
    adapter.render = False  # this image ships without Chromium
    try:
        has_seeds = bool(adapter.seeds())
    except KeyError:
        has_seeds = False
    if not has_seeds:
        raise InputError("no start URLs: the spec has no `seeds` and none were provided")
    return adapter


# ---------------- state <-> local data dir ----------------
def pack(obj) -> bytes:
    return gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def unpack(blob: bytes | None):
    return None if not blob else json.loads(gzip.decompress(blob).decode("utf-8"))


def hydrate(data_dir: str | Path, adapter: str, state: dict | None,
            last_run: dict | None) -> None:
    root = Path(data_dir)
    if state:
        (root / "state").mkdir(parents=True, exist_ok=True)
        (root / "state" / f"{adapter}.json").write_text(json.dumps(state), "utf-8")
    if last_run:
        (root / "runs").mkdir(parents=True, exist_ok=True)
        (root / "runs" / f"{adapter}.jsonl").write_text(json.dumps(last_run) + "\n", "utf-8")


def dehydrate(data_dir: str | Path, adapter: str) -> tuple[dict, dict | None]:
    """(state, last run row) as left by crawlkit.core.runner.run in `data_dir`."""
    root = Path(data_dir)
    sp = root / "state" / f"{adapter}.json"
    state = json.loads(sp.read_text("utf-8")) if sp.exists() else {}
    rp = root / "runs" / f"{adapter}.jsonl"
    lines = rp.read_text("utf-8").splitlines() if rp.exists() else []
    return state, (json.loads(lines[-1]) if lines else None)


def checkpoint_path(data_dir: str | Path, adapter: str) -> Path:
    return Path(data_dir) / "state" / f"{adapter}.checkpoint.json"


def read_change_rows(data_dir: str | Path, adapter: str) -> list[dict]:
    """new / changed / removed rows written by this run, in crawl order."""
    base = Path(data_dir) / "records" / adapter
    rows: list[dict] = []
    for f in sorted(base.rglob("*.jsonl")):
        rows += [json.loads(line) for line in f.read_text("utf-8").splitlines() if line]
    return rows


def snapshot_rows(state: dict) -> list[dict]:
    """Every record currently known (needs `track_diff`, which keeps the last body)."""
    return [{"_key": k, "_status": "current", **v.get("body", {}),
             "_first_seen": v.get("first_seen"), "_last_seen": v.get("last_seen")}
            for k, v in state.items()]


def split_by_budget(rows: list[dict], budget: int | None) -> tuple[list[dict], list[dict]]:
    """Rows we may still deliver within the user's spending limit, and the remainder.
    `budget=None` means unlimited."""
    if budget is None:
        return rows, []
    budget = max(0, budget)
    return rows[:budget], rows[budget:]
