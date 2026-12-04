"""Offline tests: every network call goes through httpx.MockTransport."""
import json

import httpx
import pytest
from pydantic import BaseModel

from crawlkit.adapters.rss_news import RssNews
from crawlkit.core.adapter import Adapter, RawResponse
from crawlkit.core.fetcher import FetchError, HttpFetcher
from crawlkit.core.runner import list_adapters, load_adapter, reparse, run

RSS = b"""<rss><channel>
<item><title>A</title><link>http://x/a</link><description>&lt;b&gt;s1&lt;/b&gt;</description></item>
<item><title>B</title><link>http://x/b</link><description>s2</description></item>
</channel></rss>"""


def fetcher_for(routes: dict[str, bytes | int] | bytes, **kw):
    """routes: url-path -> body (or status code). A bare bytes body answers every URL."""

    def handler(req: httpx.Request):
        if isinstance(routes, bytes):
            return httpx.Response(200, content=routes)
        v = routes.get(req.url.path, 404)
        return httpx.Response(v) if isinstance(v, int) else httpx.Response(200, content=v)

    kw.setdefault("respect_robots", False)
    return HttpFetcher(min_delay=0, transport=httpx.MockTransport(handler), backoff=0, **kw)


class Feed(RssNews):
    name = "t_rss"

    def seeds(self):
        return ["http://x/feed"]


# ---------------- core behaviour ----------------
def test_rss_parse_and_cleaning():
    recs = RssNews().parse(RawResponse("https://h/feed", 200, RSS))
    assert [r.title for r in recs] == ["A", "B"]
    assert recs[0].summary == "s1"


def test_diff_new_unchanged_changed(tmp_path):
    assert run(Feed(), tmp_path, fetcher=fetcher_for(RSS)).stats["new"] == 2
    s2 = run(Feed(), tmp_path, fetcher=fetcher_for(RSS)).stats
    assert s2["unchanged"] == 2 and s2["new"] == 0
    s3 = run(Feed(), tmp_path, fetcher=fetcher_for(RSS.replace(b">A<", b">A2<"))).stats
    assert s3["changed"] == 1 and s3["unchanged"] == 1
    rows = [json.loads(line) for f in (tmp_path / "records").rglob("*.jsonl")
            for line in f.read_text("utf-8").splitlines()]
    assert sorted(r["_status"] for r in rows) == ["changed", "new", "new"]


def test_removals_tracked_only_on_clean_runs(tmp_path):
    class Tracked(Feed):
        track_removals = True

    run(Tracked(), tmp_path, fetcher=fetcher_for(RSS))
    one_item = RSS.split(b"<item><title>B")[0] + b"</channel></rss>"
    assert run(Tracked(), tmp_path, fetcher=fetcher_for(one_item)).stats["removed"] == 1


def test_no_false_removals_when_fetch_fails(tmp_path):
    class Tracked(Feed):
        track_removals = True

    run(Tracked(), tmp_path, fetcher=fetcher_for(RSS))
    res = run(Tracked(), tmp_path, fetcher=fetcher_for({}), alert=False)
    assert not res.ok and res.stats["removed"] == 0
    state = json.loads((tmp_path / "state" / "t_rss.json").read_text("utf-8"))
    assert len(state) == 2


def test_volatile_fields_do_not_trigger_change(tmp_path):
    class Rec(BaseModel):
        id: int
        seen_at: str

    class Vol(Adapter):
        name, schema, volatile_fields = "t_vol", Rec, ("seen_at",)

        def seeds(self):
            return ["http://x/a"]

        def parse(self, raw):
            return [Rec(id=1, seen_at=raw.text)]

        def key(self, r):
            return str(r.id)

    run(Vol(), tmp_path, fetcher=fetcher_for(b"t1"))
    assert run(Vol(), tmp_path, fetcher=fetcher_for(b"t2")).stats["unchanged"] == 1


def test_parse_error_is_isolated_and_reparse_recovers(tmp_path):
    class Broken(Feed):
        def parse(self, raw):
            raise ValueError("selector changed")

    res = run(Broken(), tmp_path, fetcher=fetcher_for(RSS), alert=False)
    assert res.stats["parse_failed"] == 1 and not res.ok
    fixed = reparse(Feed(), tmp_path)  # raw was kept -> no refetch needed
    assert fixed.stats["new"] == 2
    assert list((tmp_path / "reparsed").rglob("*.jsonl"))


def test_invalid_records_are_counted_not_fatal(tmp_path):
    class Rec(BaseModel):
        n: int

    class Bad(Adapter):
        name, schema = "t_bad", Rec

        def seeds(self):
            return ["http://x/a"]

        def parse(self, raw):
            return [{"n": 1}, {"n": "oops"}]

        def key(self, r):
            return str(r.n)

    s = run(Bad(), tmp_path, fetcher=fetcher_for(b"")).stats
    assert s["new"] == 1 and s["invalid"] == 1


def test_pagination_follows_links_and_dedups(tmp_path):
    class Rec(BaseModel):
        page: str

    class Pager(Adapter):
        name, schema = "t_page", Rec

        def seeds(self):
            return ["http://x/1"]

        def parse(self, raw):
            return [Rec(page=raw.url)]

        def next_links(self, raw):
            return ["http://x/1", "http://x/2"] if raw.url.endswith("1") else ["http://x/1"]

        def key(self, r):
            return r.page

    s = run(Pager(), tmp_path, fetcher=fetcher_for(b"")).stats
    assert s["pages"] == 2 and s["new"] == 2


def test_run_log_written(tmp_path):
    run(Feed(), tmp_path, fetcher=fetcher_for(RSS))
    row = json.loads((tmp_path / "runs" / "t_rss.jsonl").read_text("utf-8"))
    assert row["ok"] and row["pages"] == 1


# ---------------- crash consistency / alerting ----------------
def _record_rows(root):
    return [json.loads(line) for f in (root / "records").rglob("*.jsonl")
            for line in f.read_text("utf-8").splitlines()]


class _TwoPage(Adapter):
    class Rec(BaseModel):
        page: str

    name, schema = "t_two", Rec

    def seeds(self):
        return ["http://x/1"]

    def parse(self, raw):
        return [self.Rec(page=raw.url)]

    def next_links(self, raw):
        return ["http://x/2"] if raw.url.endswith("1") else []

    def key(self, r):
        return r.page


class _CrashAfterFirst:
    """Fetcher stub: page 1 ok, then an unexpected (non-FetchError) crash."""

    def fetch(self, url):
        if url.endswith("1"):
            return RawResponse(url, 200, b"x")
        raise RuntimeError("process died")

    def close(self):
        pass


def test_crash_mid_run_does_not_duplicate_history(tmp_path):
    with pytest.raises(RuntimeError):
        run(_TwoPage(), tmp_path, fetcher=_CrashAfterFirst())
    run(_TwoPage(), tmp_path, fetcher=fetcher_for(b"x"))
    keys = [r["_key"] for r in _record_rows(tmp_path) if r["_status"] == "new"]
    assert sorted(keys) == ["http://x/1", "http://x/2"]  # each key exactly once


def test_partial_fetch_failures_raise_alert(tmp_path):
    class Many(_TwoPage):
        name = "t_many"
        max_error_ratio = 0.25

        def seeds(self):
            return [f"http://x/{i}" for i in range(4)]

        def next_links(self, raw):
            return []

    # 1 of 4 pages OK, 3 fail -> 75% errors: must not be reported healthy
    res = run(Many(), tmp_path, fetcher=fetcher_for({"/0": b"x"}), alert=False)
    assert res.stats["fetch_failed"] == 3 and not res.ok


def test_few_fetch_failures_within_tolerance(tmp_path):
    class Many(_TwoPage):
        name = "t_tol"
        max_error_ratio = 0.5

        def seeds(self):
            return [f"http://x/{i}" for i in range(4)]

        def next_links(self, raw):
            return []

    res = run(Many(), tmp_path, fetcher=fetcher_for({"/0": b"x", "/1": b"x", "/2": b"x"}),
              alert=False)
    assert res.stats["fetch_failed"] == 1 and res.ok


def test_volume_drop_is_flagged(tmp_path):
    class Vol(Adapter):
        class Rec(BaseModel):
            n: int

        name, schema = "t_drop", Rec

        def seeds(self):
            return ["http://x/a"]

        def parse(self, raw):
            return [self.Rec(n=i) for i in range(int(raw.text))]

        def key(self, r):
            return str(r.n)

    assert run(Vol(), tmp_path, fetcher=fetcher_for(b"20"), alert=False).ok
    res = run(Vol(), tmp_path, fetcher=fetcher_for(b"2"), alert=False)  # 20 -> 2 records
    assert not res.ok and any("volume" in w for w in res.warnings)


def test_invalid_records_are_quarantined(tmp_path):
    class Rec(BaseModel):
        n: int

    class Bad(Adapter):
        name, schema = "t_q", Rec

        def seeds(self):
            return ["http://x/a"]

        def parse(self, raw):
            return [{"n": 1}, {"n": "oops"}]

        def key(self, r):
            return str(r.n)

    run(Bad(), tmp_path, fetcher=fetcher_for(b""), alert=False)
    rows = [json.loads(line) for f in (tmp_path / "quarantine").rglob("*.jsonl")
            for line in f.read_text("utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["record"] == {"n": "oops"} and rows[0]["url"] == "http://x/a"


# ---------------- fetcher ----------------
def test_robots_txt_is_respected():
    f = fetcher_for({"/robots.txt": b"User-agent: *\nDisallow: /private", "/ok": b"hi"},
                    respect_robots=True)
    assert f.fetch("http://x/ok").content == b"hi"
    with pytest.raises(FetchError, match="robots"):
        f.fetch("http://x/private/page")


def test_retry_then_success():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, content=b"ok")

    f = HttpFetcher(min_delay=0, respect_robots=False, backoff=0,
                    transport=httpx.MockTransport(handler))
    assert f.fetch("http://x/").content == b"ok" and calls["n"] == 3


def test_404_is_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(404)

    f = HttpFetcher(min_delay=0, respect_robots=False, backoff=0,
                    transport=httpx.MockTransport(handler))
    with pytest.raises(FetchError):
        f.fetch("http://x/")
    assert calls["n"] == 1


# ---------------- discovery ----------------
def test_bundled_adapters_load():
    names = list_adapters()
    assert {"rss_news", "weather", "books", "vcb_fx"} <= set(names)
    for n in names:
        a = load_adapter(n)
        assert a.name and a.schema and a.seeds()


# ---------------- field-level diff ----------------
def test_changed_rows_carry_field_level_diff(tmp_path):
    class Rec(BaseModel):
        id: int
        price: int
        stock: int
        seen_at: str

    class P(Adapter):
        name, schema, volatile_fields = "t_diff", Rec, ("seen_at",)

        def seeds(self):
            return ["http://x/a"]

        def parse(self, raw):
            price, stock, seen = raw.text.split(",")
            return [Rec(id=1, price=int(price), stock=int(stock), seen_at=seen)]

        def key(self, r):
            return str(r.id)

    run(P(), tmp_path, fetcher=fetcher_for(b"120,5,t1"))
    run(P(), tmp_path, fetcher=fetcher_for(b"99,5,t2"))
    changed = [r for r in _record_rows(tmp_path) if r["_status"] == "changed"]
    assert len(changed) == 1
    # only real changes; volatile `seen_at` and unchanged `stock` are not reported
    assert changed[0]["_changes"] == {"price": {"old": 120, "new": 99}}
    new = [r for r in _record_rows(tmp_path) if r["_status"] == "new"]
    assert "_changes" not in new[0]


def test_diff_can_be_disabled_to_keep_state_small(tmp_path):
    class P(_TwoPage):
        name = "t_nodiff"
        track_diff = False

        def next_links(self, raw):
            return []

    run(P(), tmp_path, fetcher=fetcher_for(b"x"))
    state = json.loads((tmp_path / "state" / "t_nodiff.json").read_text("utf-8"))
    assert all("body" not in v for v in state.values())


# ---------------- fetcher hardening ----------------
def test_crawl_delay_from_robots_is_honoured(monkeypatch):
    sleeps = []
    monkeypatch.setattr("crawlkit.core.fetcher.time.sleep", sleeps.append)
    f = fetcher_for({"/robots.txt": b"User-agent: *\nCrawl-delay: 7", "/a": b"1", "/b": b"2"},
                    respect_robots=True)
    f.fetch("http://x/a")
    f.fetch("http://x/b")
    assert any(6 < s <= 7 for s in sleeps)  # waited ~Crawl-delay, not min_delay (0)


def test_retry_after_http_date(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    sleeps = []
    monkeypatch.setattr("crawlkit.core.fetcher.time.sleep", sleeps.append)
    when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": when})
        return httpx.Response(200, content=b"ok")

    f = HttpFetcher(min_delay=0, respect_robots=False, backoff=0,
                    transport=httpx.MockTransport(handler))
    assert f.fetch("http://x/").content == b"ok"
    assert any(20 < s <= 31 for s in sleeps)


def test_response_size_limit():
    big = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 500))
    f = HttpFetcher(min_delay=0, respect_robots=False, max_bytes=100, transport=big)
    with pytest.raises(FetchError, match="too large"):
        f.fetch("http://x/")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.5/", "http://[::1]/", "http://192.168.1.1/admin",
])
def test_ssrf_private_addresses_blocked(url):
    f = HttpFetcher(min_delay=0, respect_robots=False)  # real transport -> guard active
    with pytest.raises(FetchError, match="private|blocked"):
        f.fetch(url)


def test_ssrf_guard_can_be_disabled_for_local_dev():
    from crawlkit.core.fetcher import assert_public_url

    assert_public_url("http://127.0.0.1/", allow_private=True)  # no raise


def test_conditional_get_reuses_cached_body(tmp_path):
    seen_headers = []

    def handler(req):
        seen_headers.append(req.headers.get("if-none-match"))
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=RSS, headers={"etag": '"v1"'})

    def fetcher():
        return HttpFetcher(min_delay=0, respect_robots=False,
                           transport=httpx.MockTransport(handler))

    assert run(Feed(), tmp_path, fetcher=fetcher()).stats["new"] == 2
    s = run(Feed(), tmp_path, fetcher=fetcher()).stats
    assert seen_headers == [None, '"v1"']
    assert s["not_modified"] == 1 and s["unchanged"] == 2 and s["new"] == 0


# ---------------- checkpoint / resume ----------------
def test_resume_continues_from_checkpoint_without_refetching(tmp_path):
    with pytest.raises(RuntimeError):
        run(_TwoPage(), tmp_path, fetcher=_CrashAfterFirst(), resume=True, checkpoint_every=1)
    assert (tmp_path / "state" / "t_two.checkpoint.json").exists()

    fetched = []

    class Spy:
        def fetch(self, url):
            fetched.append(url)
            return RawResponse(url, 200, b"x")

        def close(self):
            pass

    res = run(_TwoPage(), tmp_path, fetcher=Spy(), resume=True, checkpoint_every=1)
    assert fetched == ["http://x/2"]  # page 1 was already done before the crash
    assert res.stats["new"] == 2 and res.stats["pages"] == 2
    keys = [r["_key"] for r in _record_rows(tmp_path) if r["_status"] == "new"]
    assert sorted(keys) == ["http://x/1", "http://x/2"]
    assert not (tmp_path / "state" / "t_two.checkpoint.json").exists()  # cleaned after commit


def test_without_resume_flag_checkpoint_is_ignored(tmp_path):
    with pytest.raises(RuntimeError):
        run(_TwoPage(), tmp_path, fetcher=_CrashAfterFirst(), resume=True, checkpoint_every=1)
    res = run(_TwoPage(), tmp_path, fetcher=fetcher_for(b"x"))  # fresh start
    assert res.stats["pages"] == 2 and res.stats["new"] == 2


def test_stale_checkpoint_is_discarded(tmp_path):
    with pytest.raises(RuntimeError):
        run(_TwoPage(), tmp_path, fetcher=_CrashAfterFirst(), resume=True, checkpoint_every=1)
    cp = tmp_path / "state" / "t_two.checkpoint.json"
    data = json.loads(cp.read_text("utf-8"))
    data["ts"] = "2000-01-01T00:00:00+00:00"
    cp.write_text(json.dumps(data), "utf-8")
    res = run(_TwoPage(), tmp_path, fetcher=fetcher_for(b"x"), resume=True)
    assert res.stats["pages"] == 2  # restarted from the seeds


# ---------------- concurrency ----------------
def _slow_handler(stats, delay=0.1):
    import threading
    import time

    lock = threading.Lock()

    def handler(req):
        with lock:
            stats["active"] += 1
            stats["max"] = max(stats["max"], stats["active"])
        time.sleep(delay)
        with lock:
            stats["active"] -= 1
        return httpx.Response(200, content=b"x")

    return httpx.MockTransport(handler)


class _Many(Adapter):
    class Rec(BaseModel):
        page: str

    name, schema = "t_conc", Rec

    def seeds(self):
        return [f"http://x/{i}" for i in range(8)]

    def parse(self, raw):
        return [self.Rec(page=raw.url)]

    def key(self, r):
        return r.page


def test_concurrency_fetches_in_parallel(tmp_path):
    stats = {"active": 0, "max": 0}

    class Par(_Many):
        concurrency = 4

    f = HttpFetcher(min_delay=0, respect_robots=False, transport=_slow_handler(stats))
    res = run(Par(), tmp_path, fetcher=f)
    assert res.stats["pages"] == 8 and res.stats["new"] == 8
    assert 1 < stats["max"] <= 4


def test_default_is_sequential(tmp_path):
    stats = {"active": 0, "max": 0}
    f = HttpFetcher(min_delay=0, respect_robots=False, transport=_slow_handler(stats, 0.01))
    run(_Many(), tmp_path, fetcher=f)
    assert stats["max"] == 1


def test_min_delay_still_enforced_per_host_under_concurrency(tmp_path):
    import time

    stats = {"active": 0, "max": 0}

    class Par(_Many):
        concurrency = 4

    f = HttpFetcher(min_delay=0.1, respect_robots=False, transport=_slow_handler(stats, 0))
    t0 = time.monotonic()
    run(Par(), tmp_path, fetcher=f)
    assert time.monotonic() - t0 >= 0.65  # 8 requests on one host -> 7 gaps of 0.1s


def test_concurrent_results_are_deterministic(tmp_path):
    class Par(_Many):
        concurrency = 4

    f = HttpFetcher(min_delay=0, respect_robots=False,
                    transport=_slow_handler({"active": 0, "max": 0}, 0.01))
    run(Par(), tmp_path, fetcher=f)
    keys = [r["_key"] for r in _record_rows(tmp_path)]
    assert keys == [f"http://x/{i}" for i in range(8)]


# ---------------- plugins ----------------
def test_adapter_plugins_via_entry_points(monkeypatch):
    from crawlkit.core import config

    class FakeEP:
        name = "plug_feed"

        def load(self):
            return Feed  # an Adapter class

    monkeypatch.setattr(config, "_plugins", lambda: {"plug_feed": FakeEP()})
    assert "plug_feed" in list_adapters()
    assert isinstance(load_adapter("plug_feed"), Feed)


def test_plugin_must_be_an_adapter(monkeypatch):
    from crawlkit.core import config

    class BadEP:
        name = "bad_plug"

        def load(self):
            return object()

    monkeypatch.setattr(config, "_plugins", lambda: {"bad_plug": BadEP()})
    with pytest.raises(TypeError):
        load_adapter("bad_plug")
