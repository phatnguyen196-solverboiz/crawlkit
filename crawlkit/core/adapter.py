"""The contract every niche implements. The core never needs to change per niche."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel


@dataclass
class RawResponse:
    url: str
    status: int
    content: bytes
    content_type: str = ""
    final_url: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)

    def html(self):
        """Parsed HTML tree (selectolax / lexbor)."""
        from selectolax.lexbor import LexborHTMLParser

        return LexborHTMLParser(self.content)


class Adapter:
    """Subclass this to add a niche (or write a YAML spec, see core/declarative.py).

    Required: name, schema, seeds(), parse(), key().
    Optional: next_links() for pagination/discovery.
    """

    name: ClassVar[str]
    schema: ClassVar[type[BaseModel]]
    description: ClassVar[str] = ""

    # politeness / transport
    min_delay: ClassVar[float] = 1.0      # seconds between requests to the same host
    respect_robots: ClassVar[bool] = True
    headers: ClassVar[dict[str, str]] = {}
    render: ClassVar[bool] = False         # True -> fetch with Playwright (JS pages)

    # crawl behaviour
    max_pages: ClassVar[int] = 50
    # True when every run sees the FULL set (e.g. all listings of a category):
    # keys missing from a successful run are recorded as `removed`.
    track_removals: ClassVar[bool] = False
    # fields stored but ignored for change detection (e.g. "updated 3 min ago", fetch time)
    volatile_fields: ClassVar[tuple[str, ...]] = ()

    def seeds(self) -> list[str]:
        raise NotImplementedError

    def parse(self, raw: RawResponse) -> list[BaseModel | dict]:
        raise NotImplementedError

    def next_links(self, raw: RawResponse) -> list[str]:
        return []

    def key(self, record: BaseModel) -> str:
        """Identity of a record across snapshots. Same key + different content = changed."""
        raise NotImplementedError
