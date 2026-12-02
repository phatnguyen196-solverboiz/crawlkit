import httpx

from crawlkit.core.adapter import RawResponse
from crawlkit.core.declarative import DeclarativeAdapter, convert
from crawlkit.core.fetcher import HttpFetcher
from crawlkit.core.runner import load_adapter, run

HTML = b"""<html><h1>Sach</h1>
<div class="item"><a href="/p/1">Phong tro Q1</a><span class="price">3.500.000 d</span>
  <ul><li>wifi</li><li>may lanh</li></ul></div>
<div class="item"><a href="/p/2">Phong tro Q3</a><span class="price">Thoa thuan</span></div>
<a class="next" href="/list?page=2">next</a></html>"""

SPEC = {
    "name": "t_rooms", "format": "html", "seeds": ["http://x/list?page={page}"],
    "pages": [1, 2], "items": "div.item", "key": ["url"],
    "page_fields": {"heading": {"css": "h1"}},
    "fields": {
        "title": {"css": "a", "required": True},
        "url": {"css": "a", "attr": "href", "absolute": True, "required": True},
        "price": {"css": ".price", "type": "vnd"},
        "amenities": {"css": "li", "all": True},
    },
    "next": {"css": "a.next", "attr": "href"},
}


def test_html_spec_extracts_fields():
    a = DeclarativeAdapter(SPEC)
    recs = a.parse(RawResponse("http://x/list?page=1", 200, HTML))
    assert recs[0] == {"heading": "Sach", "title": "Phong tro Q1", "url": "http://x/p/1",
                       "price": 3500000, "amenities": ["wifi", "may lanh"]}
    assert recs[1]["price"] is None and recs[1]["amenities"] == []
    assert a.seeds() == ["http://x/list?page=1", "http://x/list?page=2"]
    assert a.next_links(RawResponse("http://x/list?page=1", 200, HTML)) == [
        "http://x/list?page=2"]
    validated = a.schema.model_validate(recs[0])
    assert a.key(validated) == "http://x/p/1"


def test_json_spec_with_paths():
    a = DeclarativeAdapter({
        "name": "t_api", "format": "json", "seeds": ["http://x/api"],
        "items": "data.ads", "key": ["id"],
        "fields": {"id": {"path": "list_id", "type": "int", "required": True},
                   "area": {"path": "params.0.value", "type": "float"},
                   "img": {"path": "image", "absolute": True}},
    })
    body = (b'{"data":{"ads":[{"list_id":"7","params":[{"value":"25 m2"}],'
            b'"image":"/i.jpg"}]}}')
    assert a.parse(RawResponse("http://x/api", 200, body)) == [
        {"id": 7, "area": 25.0, "img": "http://x/i.jpg"}]


def test_xml_attributes_case_insensitive():
    a = load_adapter("vcb_fx")
    xml = (b'<ExrateList><DateTime>12/2/2026 6:45:00 PM</DateTime>'
           b'<Exrate CurrencyCode="USD" CurrencyName="US DOLLAR " Buy="25,100.00" '
           b'Transfer="25,130.00" Sell="25,460.00" /></ExrateList>')
    [r] = a.parse(RawResponse("http://x", 200, xml))
    assert r == {"as_of": "12/2/2026 6:45:00 PM", "currency": "USD", "name": "US DOLLAR",
                 "buy": 25100.0, "transfer": 25130.0, "sell": 25460.0}
    assert a.volatile_fields == ("as_of",)


def test_convert_helpers():
    assert convert("1.250.000 đ", {"type": "vnd"}) == 1250000
    assert convert("£51.77", {"type": "float"}) == 51.77
    assert convert("star-rating Three", {"regex": r"star-rating (\w+)", "map": {"Three": 3},
                                         "type": "int"}) == 3
    assert convert("  In stock ", {"type": "bool", "regex": "In stock"}) is True
    assert convert(None, {"default": 0}) == 0


def test_declarative_end_to_end(tmp_path):
    t = httpx.MockTransport(lambda req: httpx.Response(200, content=HTML))
    f = HttpFetcher(min_delay=0, respect_robots=False, transport=t)
    res = run(DeclarativeAdapter(SPEC), tmp_path, fetcher=f)
    assert res.ok and res.stats["new"] == 2 and res.stats["unchanged"] == 2
