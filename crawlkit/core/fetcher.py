"""Polite fetchers.

HttpFetcher: robots.txt, per-host rate limit, retry with exponential backoff + jitter,
             honours Retry-After, optional proxy (CRAWLKIT_PROXY).
BrowserFetcher: Playwright for JS-rendered pages (optional extra: `pip install crawlkit[browser]`).
"""
from __future__ import annotations

import logging
import os
import random
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

from .adapter import RawResponse

log = logging.getLogger("crawlkit.fetcher")
USER_AGENT = os.getenv(
    "CRAWLKIT_USER_AGENT",
    "crawlkit/0.2 (+https://github.com/phatnguyen196-solverboiz/crawlkit)",
)
RETRYABLE = {408, 425, 429, 500, 502, 503, 504}


class FetchError(Exception):
    pass


class _Polite:
    def __init__(self, min_delay: float, respect_robots: bool):
        self.min_delay = min_delay
        self.respect_robots = respect_robots
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _robots_txt(self, base: str) -> str | None:  # overridden per transport
        return None

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            body = self._robots_txt(base)
            if body is None:
                self._robots[base] = None  # no robots.txt -> allowed
            else:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(body.splitlines())
                self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        wait = self._last.get(host, 0) + self.min_delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()


class HttpFetcher(_Polite):
    def __init__(self, min_delay: float = 1.0, respect_robots: bool = True,
                 headers: dict[str, str] | None = None, retries: int = 3,
                 timeout: float = 20.0, transport: httpx.BaseTransport | None = None,
                 backoff: float = 1.0):
        super().__init__(min_delay, respect_robots)
        self.retries = retries
        self.backoff = backoff
        proxy = os.getenv("CRAWLKIT_PROXY") if transport is None else None
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            timeout=timeout, follow_redirects=True, transport=transport, proxy=proxy,
        )

    def _robots_txt(self, base: str) -> str | None:
        try:
            r = self.client.get(f"{base}/robots.txt")
            return r.text if r.status_code == 200 else None
        except httpx.HTTPError:
            return None

    def close(self) -> None:
        self.client.close()

    def fetch(self, url: str) -> RawResponse:
        if not self.allowed(url):
            raise FetchError(f"blocked by robots.txt: {url}")
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self.throttle(url)
            try:
                r = self.client.get(url)
                if r.status_code in RETRYABLE:
                    ra = r.headers.get("retry-after", "")
                    last = FetchError(f"HTTP {r.status_code}")
                    if ra.isdigit():
                        time.sleep(min(int(ra), 120))
                        continue
                elif r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code} for {url}")  # not retryable
                else:
                    return RawResponse(url, r.status_code, r.content,
                                       r.headers.get("content-type", ""), str(r.url))
            except httpx.HTTPError as e:
                last = e
            log.warning("fetch %s failed (%d/%d): %s", url, attempt, self.retries, last)
            if attempt < self.retries:
                time.sleep(self.backoff * (2 ** (attempt - 1)) + random.uniform(0, 0.5))
        raise FetchError(f"giving up on {url}: {last}")


class BrowserFetcher(_Polite):
    """Headless Chromium via Playwright. Use only when there is no JSON/RSS alternative."""

    def __init__(self, min_delay: float = 2.0, respect_robots: bool = True,
                 headers: dict[str, str] | None = None, wait_until: str = "networkidle"):
        super().__init__(min_delay, respect_robots)
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "Playwright not installed: pip install 'crawlkit[browser]' "
                "&& playwright install chromium") from e
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        self._ctx = self._browser.new_context(user_agent=USER_AGENT,
                                              extra_http_headers=headers or {})
        self.wait_until = wait_until

    def _robots_txt(self, base: str) -> str | None:
        try:
            r = httpx.get(f"{base}/robots.txt", headers={"User-Agent": USER_AGENT}, timeout=10)
            return r.text if r.status_code == 200 else None
        except httpx.HTTPError:
            return None

    def fetch(self, url: str) -> RawResponse:
        if not self.allowed(url):
            raise FetchError(f"blocked by robots.txt: {url}")
        self.throttle(url)
        page = self._ctx.new_page()
        try:
            resp = page.goto(url, wait_until=self.wait_until)
            html = page.content().encode()
            return RawResponse(url, resp.status if resp else 0, html, "text/html", page.url)
        finally:
            page.close()

    def close(self) -> None:
        self._browser.close()
        self._pw.stop()


def make_fetcher(adapter) -> HttpFetcher | BrowserFetcher:
    cls = BrowserFetcher if adapter.render else HttpFetcher
    return cls(min_delay=adapter.min_delay, respect_robots=adapter.respect_robots,
               headers=adapter.headers)


# backwards-compatible name
Fetcher = HttpFetcher
