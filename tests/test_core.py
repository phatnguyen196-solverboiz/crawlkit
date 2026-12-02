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
