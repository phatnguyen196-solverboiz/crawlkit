"""Polite HTTP fetcher: robots.txt, per-host rate limit, retry with backoff."""
from __future__ import annotations

import logging
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

from .adapter import RawResponse

log = logging.getLogger("crawlkit.fetcher")
USER_AGENT = "crawlkit/0.1 (+https://github.com/phatnguyen196-solverboiz/crawlkit)"


class Fetcher:
    def __init__(self, min_delay: float = 1.0, respect_robots: bool = True,
                 headers: dict[str, str] | None = None, retries: int = 3,
                 timeout: float = 20.0, transport: httpx.BaseTransport | None = None):
        self.min_delay = min_delay
        self.respect_robots = respect_robots
        self.retries = retries
        h = {"User-Agent": USER_AGENT, **(headers or {})}
        self.client = httpx.Client(headers=h, timeout=timeout, follow_redirects=True,
                                   transport=transport)
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def close(self) -> None:
        self.client.close()

    def _allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(f"{base}/robots.txt")
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                    self._robots[base] = rp
                else:
                    self._robots[base] = None  # no robots.txt -> allowed
            except httpx.HTTPError:
                self._robots[base] = None
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def _throttle(self, host: str) -> None:
        wait = self._last.get(host, 0) + self.min_delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def fetch(self, url: str) -> RawResponse | None:
        if not self._allowed(url):
            log.warning("blocked by robots.txt: %s", url)
            return None
        host = urlparse(url).netloc
        for attempt in range(1, self.retries + 1):
            self._throttle(host)
            try:
                r = self.client.get(url)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
                r.raise_for_status()
                return RawResponse(url, r.status_code, r.content,
                                   r.headers.get("content-type", ""))
            except httpx.HTTPError as e:
                log.warning("fetch %s failed (%d/%d): %s", url, attempt, self.retries, e)
                time.sleep(min(2 ** attempt, 30))
        return None
