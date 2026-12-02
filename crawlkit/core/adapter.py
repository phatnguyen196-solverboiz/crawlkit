"""The contract every niche implements. The core never needs to change per niche."""
from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from pydantic import BaseModel


@dataclass
class RawResponse:
    url: str
    status: int
    content: bytes
    content_type: str = ""

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        import json

        return json.loads(self.content)


class Adapter:
    """Subclass this to add a niche.

    Required: name, schema, seeds(), parse().
    Optional: next_links() for pagination/discovery, key() for identity.
    """

    name: ClassVar[str]
    schema: ClassVar[type[BaseModel]]
    min_delay: ClassVar[float] = 1.0  # seconds between requests to the same host
    respect_robots: ClassVar[bool] = True
    headers: ClassVar[dict[str, str]] = {}

    def seeds(self) -> list[str]:
        raise NotImplementedError

    def parse(self, raw: RawResponse) -> list[BaseModel]:
        raise NotImplementedError

    def next_links(self, raw: RawResponse) -> list[str]:
        return []

    def key(self, record: BaseModel) -> str:
        """Identity of a record across snapshots. Same key + different content = changed."""
        raise NotImplementedError
