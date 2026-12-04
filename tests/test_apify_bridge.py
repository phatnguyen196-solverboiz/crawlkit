"""Offline unit tests for the SDK-free Apify Actor bridge."""
import httpx
import pytest

from crawlkit.adapters.rss_news import RssNews
from crawlkit.apify_actor import bridge
from crawlkit.core.fetcher import HttpFetcher
from crawlkit.core.runner import run

RSS = b"""<rss><channel>
<item><title>A</title><link>http://x/a</link><description>s1</description></item>
<item><title>B</title><link>http://x/b</link><description>s2</description></item>
</channel></rss>"""


class Feed(RssNews):
    name = "t_rss"

    def seeds(self):
        return ["http://x/feed"]


def fetcher_for(body: bytes):
    return HttpFetcher(min_delay=0, respect_robots=False, backoff=0,
                       transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body)))


def test_build_adapter_from_builtin():
    a = bridge.build_adapter({"adapter": "books", "maxPages": 7, "minDelaySecs": 0.5,
                              "concurrency": 4, "respectRobots": False})
    assert a.name == "books"
    assert a.max_pages == 7
    assert a.min_delay == 0.5
    assert a.concurrency == 4
    assert a.respect_robots is False
    assert a.render is False


def test_build_adapter_from_yaml_and_start_urls():
    spec = """
name: shop
format: html
seeds: ["https://example.com/p1"]
items: div.item
key: [id]
fields:
  id: {css: ".id", required: true}
  price: {css: ".price", type: int}
"""
    a = bridge.build_adapter({"adapterYaml": spec, "startUrls": ["https://override.test/1"]})
    assert a.name == "shop"
    assert a.seeds() == ["https://override.test/1"]


@pytest.mark.parametrize("bad_input", [
    {"adapter": "nonexistent"},
    {"adapterYaml": "not a mapping"},
    {"adapterYaml": "name: BAD NAME!\nseeds: [https://x]\nfields: {a: {css: a}}"},
    {"adapterYaml": "name: ok\nfields: {a: {css: a}}"},  # missing seeds
    {"adapterYaml": "name: ok\nseeds: [https://x/{page}]\npages: [1, 5000]\nfields: {a: {css: a}}"},
    {"adapter": "books", "startUrls": ["ftp://example.com/a"]},
])
def test_build_adapter_rejects_bad_input(bad_input):
    with pytest.raises(bridge.InputError):
        bridge.build_adapter(bad_input)


def test_hydrate_dehydrate_and_read_changes(tmp_path):
    d1 = tmp_path / "run1"
    run(Feed(), d1, fetcher=fetcher_for(RSS), keep_raw=False, alert=False)
    state1, last1 = bridge.dehydrate(d1, "t_rss")
    assert len(state1) == 2 and last1["pages"] == 1
    assert len(bridge.read_change_rows(d1, "t_rss")) == 2

    # pack / unpack round-trip across runs
    d2 = tmp_path / "run2"
    bridge.hydrate(d2, "t_rss", bridge.unpack(bridge.pack(state1)), last1)
    run(Feed(), d2, fetcher=fetcher_for(RSS.replace(b">A<", b">A2<")), keep_raw=False, alert=False)
    changes = bridge.read_change_rows(d2, "t_rss")
    assert len(changes) == 1
    assert changes[0]["_status"] == "changed"
    assert changes[0]["_changes"] == {"title": {"old": "A", "new": "A2"}}

    state2, _ = bridge.dehydrate(d2, "t_rss")
    snap = bridge.snapshot_rows(state2)
    assert len(snap) == 2 and all(r["_status"] == "current" for r in snap)


def test_split_by_budget():
    rows = [{"i": i} for i in range(5)]
    assert bridge.split_by_budget(rows, None) == (rows, [])
    assert bridge.split_by_budget(rows, 2) == (rows[:2], rows[2:])
    assert bridge.split_by_budget(rows, 0) == ([], rows)
    assert bridge.split_by_budget(rows, -3) == ([], rows)
