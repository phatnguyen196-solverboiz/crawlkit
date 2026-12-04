"""Polite fetchers.

HttpFetcher: robots.txt, per-host rate limit, retry with exponential backoff + jitter,
             honours Retry-After, optional proxy (CRAWLKIT_PROXY).
BrowserFetcher: Playwright for JS-rendered pages (optional extra: `pip install crawlkit[browser]`).
"""
from __future__ import annotations

import ipaddress
import logging
import os
import random
import socket
import threading
import time
import urllib.robotparser
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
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


MAX_BYTES = int(os.getenv("CRAWLKIT_MAX_BYTES", str(50 * 1024 * 1024)))
MAX_CRAWL_DELAY = 30.0


def _allow_private_env() -> bool:
    return os.getenv("CRAWLKIT_ALLOW_PRIVATE", "").lower() in ("1", "true", "yes")


def assert_public_url(url: str, allow_private: bool = False) -> None:
    """SSRF guard: refuse URLs that resolve to loopback/private/link-local/reserved addresses
    (e.g. cloud metadata at 169.254.169.254). Required when URLs come from untrusted users."""
    if allow_private:
        return
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise FetchError(f"blocked URL (scheme/host): {url}")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror:
        return  # unresolvable: the real request will fail on its own
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise FetchError(f"blocked private/internal address {ip} for {url}")


def _retry_after_seconds(value: str) -> float | None:
    """Retry-After is either delta-seconds or an HTTP-date."""
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())


class _Polite:
    def __init__(self, min_delay: float, respect_robots: bool):
        self.min_delay = min_delay
        self.respect_robots = respect_robots
        self._last: dict[str, float] = {}  # host -> time its last request slot starts
        self._lock = threading.Lock()
        self._crawl_delay: dict[str, float] = {}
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
                cd = rp.crawl_delay(USER_AGENT)
                if cd:
                    self._crawl_delay[p.netloc] = min(float(cd), MAX_CRAWL_DELAY)
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def throttle(self, url: str) -> None:
        """Reserve the next request slot for this host, then sleep until it starts.
        Thread-safe: concurrent workers on one host are spaced `delay` apart, while
        different hosts proceed in parallel."""
        host = urlparse(url).netloc
        delay = max(self.min_delay, self._crawl_delay.get(host, 0.0))
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._last.get(host, 0.0) + delay)
            self._last[host] = slot
        if slot > now:
            time.sleep(slot - now)


class HttpFetcher(_Polite):
    def __init__(self, min_delay: float = 1.0, respect_robots: bool = True,
                 headers: dict[str, str] | None = None, retries: int = 3,
                 timeout: float = 20.0, transport: httpx.BaseTransport | None = None,
                 backoff: float = 1.0, max_bytes: int = MAX_BYTES,
                 allow_private: bool | None = None):
        super().__init__(min_delay, respect_robots)
        self.retries = retries
        self.backoff = backoff
        self.max_bytes = max_bytes
        proxy = os.getenv("CRAWLKIT_PROXY") if transport is None else None
        # The SSRF guard runs on every request incl. redirects. It is skipped for injected
        # transports (tests) and when explicitly allowed (local development).
        if allow_private is None:
            allow_private = _allow_private_env()
        hooks = {}
        if transport is None and not allow_private:
            hooks = {"request": [lambda req: assert_public_url(str(req.url))]}
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            timeout=timeout, follow_redirects=True, transport=transport, proxy=proxy,
            event_hooks=hooks,
        )

    def _robots_txt(self, base: str) -> str | None:
        try:
            r = self.client.get(f"{base}/robots.txt")
            return r.text if r.status_code == 200 else None
        except httpx.HTTPError:
            return None

    def close(self) -> None:
        self.client.close()

    def _get(self, url: str, headers: dict[str, str] | None) -> tuple[httpx.Response, bytes]:
        """GET with a hard cap on body size (streamed, so huge bodies are never buffered)."""
        with self.client.stream("GET", url, headers=headers) as r:
            declared = r.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > self.max_bytes:
                raise FetchError(f"response too large ({declared} bytes) for {url}")
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > self.max_bytes:
                    raise FetchError(f"response too large (> {self.max_bytes} bytes) for {url}")
            return r, bytes(buf)

    def fetch(self, url: str, extra_headers: dict[str, str] | None = None) -> RawResponse:
        """`extra_headers` is used for conditional requests (If-None-Match / If-Modified-Since);
        a 304 comes back as RawResponse(status=304, content=b"")."""
        if not self.allowed(url):
            raise FetchError(f"blocked by robots.txt: {url}")
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self.throttle(url)
            try:
                r, body = self._get(url, extra_headers)
                if r.status_code in RETRYABLE:
                    last = FetchError(f"HTTP {r.status_code}")
                    wait = _retry_after_seconds(r.headers.get("retry-after", ""))
                    if wait is not None:
                        time.sleep(min(wait, 120))
                        continue
                elif r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code} for {url}")  # not retryable
                else:
                    meta = {k: r.headers[k] for k in ("etag", "last-modified") if k in r.headers}
                    return RawResponse(url, r.status_code, body,
                                       r.headers.get("content-type", ""), str(r.url), meta)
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
