"""Python adapter example: RSS news (XML). Tracks new articles and edited titles/summaries."""
import re
import xml.etree.ElementTree as ET

from pydantic import BaseModel

from crawlkit.core.adapter import Adapter, RawResponse

FEEDS = [
    "https://vnexpress.net/rss/tin-moi-nhat.rss",
    "https://vnexpress.net/rss/kinh-doanh.rss",
    "https://tuoitre.vn/home.rss",
]


class Article(BaseModel):
    source: str
    url: str
    title: str
    summary: str = ""
    published: str = ""


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


class RssNews(Adapter):
    name = "rss_news"
    description = "VnExpress / Tuoi Tre RSS - new articles and edits."
    schema = Article

    def seeds(self):
        return FEEDS

    def parse(self, raw: RawResponse):
        root = ET.fromstring(raw.content)
        host = raw.url.split("/")[2]
        return [
            Article(
                source=host,
                url=(it.findtext("link") or "").strip(),
                title=_clean(it.findtext("title")),
                summary=_clean(it.findtext("description")),
                published=(it.findtext("pubDate") or "").strip(),
            )
            for it in root.iter("item")
            if (it.findtext("link") or "").strip()
        ]

    def key(self, record: Article) -> str:
        return record.url


ADAPTER = RssNews
