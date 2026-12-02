import httpx

from crawlkit.core.adapter import Adapter, RawResponse
from crawlkit.core.fetcher import Fetcher
from crawlkit.core.runner import run
from crawlkit.adapters.rss_news import RssNews
from pydantic import BaseModel

RSS = b"""<rss><channel>
<item><title>A</title><link>http://x/a</link><description>&lt;b&gt;s1&lt;/b&gt;</description></item>
<item><title>B</title><link>http://x/b</link><description>s2</description></item>
</channel></rss>"""


def make_fetcher(body):
    t = httpx.MockTransport(lambda req: httpx.Response(200, content=body))
    return Fetcher(min_delay=0, respect_robots=False, transport=t)


def test_rss_parse_and_cleaning():
    recs = RssNews().parse(RawResponse("https://h/feed", 200, RSS))
    assert [r.title for r in recs] == ["A", "B"]
    assert recs[0].summary == "s1"


class One(RssNews):
    name = "t_rss"

    def seeds(self):
        return ["http://x/feed"]


def test_diff_new_unchanged_changed(tmp_path):
    s1 = run(One(), str(tmp_path), fetcher=make_fetcher(RSS))
    assert s1["new"] == 2
    s2 = run(One(), str(tmp_path), fetcher=make_fetcher(RSS))
    assert s2["unchanged"] == 2 and s2["new"] == 0
    s3 = run(One(), str(tmp_path), fetcher=make_fetcher(RSS.replace(b">A<", b">A edited<")))
    assert s3["changed"] == 1 and s3["unchanged"] == 1


def test_new_adapter_needs_no_core_change(tmp_path):
    class Item(BaseModel):
        id: int

    class Json(Adapter):
        name = "t_json"
        schema = Item

        def seeds(self):
            return ["http://x/api"]

        def parse(self, raw):
            return [Item(id=i) for i in raw.json()]

        def key(self, r):
            return str(r.id)

    s = run(Json(), str(tmp_path), fetcher=make_fetcher(b"[1,2,3]"))
    assert s["new"] == 3
