from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

logger = logging.getLogger(__name__)


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int | None = None
    html: str = ""
    engine: str | None = None
    error: dict[str, str] | None = None
    links: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)


class ResponseTooLarge(Exception):
    pass


class MalformedEncoding(Exception):
    pass


class SiteCrawler:
    def __init__(
        self,
        *,
        timeout: float,
        max_bytes: int,
        respect_robots: bool,
        enable_playwright: bool,
        domain_delay: float,
        proxy_url: str | None = None,
    ) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.respect_robots = respect_robots
        self.enable_playwright = enable_playwright
        self.domain_delay = domain_delay
        self._robots: dict[str, RobotFileParser | None] = {}
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._playwright_lock = asyncio.Semaphore(1)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={"User-Agent": "SmartSiteMarkdownContactExtractor/0.1 (+https://apify.com)"},
            proxy=proxy_url,
        )
        self.proxy_url = proxy_url

    async def close(self) -> None:
        await self._client.aclose()

    async def _wait_for_domain(self, url: str) -> None:
        domain = (urlsplit(url).hostname or "").lower()
        lock = self._domain_locks.setdefault(domain, asyncio.Lock())
        async with lock:
            delay = self.domain_delay - (time.monotonic() - self._last_request.get(domain, 0))
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request[domain] = time.monotonic()

    async def _robots_parser(self, url: str) -> RobotFileParser | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        parser = RobotFileParser()
        parser.set_url(f"{origin}/robots.txt")
        try:
            response = await self._client.get(parser.url)
            if response.status_code < 400:
                parser.parse(response.text.splitlines())
                self._robots[origin] = parser
            else:
                self._robots[origin] = None
        except (httpx.HTTPError, UnicodeError) as exc:
            logger.warning("robots_fetch_failed", extra={"url": parser.url, "error": str(exc)})
            self._robots[origin] = None
        return self._robots[origin]

    async def _allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parser = await self._robots_parser(url)
        return parser is None or parser.can_fetch("*", url)

    async def _read_limited(self, response: httpx.Response) -> bytes:
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > self.max_bytes:
            raise ResponseTooLarge(f"Content-Length {length} exceeds {self.max_bytes} byte limit")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > self.max_bytes:
                raise ResponseTooLarge(f"Response exceeded {self.max_bytes} byte limit")
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _decode_body(body: bytes, encoding: str | None) -> str:
        try:
            return body.decode(encoding or "utf-8", errors="strict")
        except (UnicodeError, LookupError) as exc:
            raise MalformedEncoding(f"Response body is not valid {encoding or 'utf-8'} text") from exc

    @staticmethod
    def _is_js_shell(html_text: str) -> bool:
        compact = " ".join(html_text.lower().split())
        if len(compact) > 50_000:
            compact = compact[:50_000]
        shell_markers = ("<div id=\"root\"></div>", "<div id=\"app\"></div>", "enable javascript", "javascript is required")
        return any(marker in compact for marker in shell_markers) or (
            compact.count("<script") >= 8 and len(compact) < 12_000 and len(BeautifulText(compact)) < 500
        )

    async def _render(self, url: str) -> tuple[str, str]:
        from playwright.async_api import async_playwright

        async with self._playwright_lock:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    headless=True,
                    proxy={"server": self.proxy_url} if self.proxy_url else None,
                )
                try:
                    page = await browser.new_page()
                    await page.route(
                        "**/*",
                        lambda route: route.abort()
                        if route.request.resource_type in {"image", "media", "font"}
                        else route.continue_(),
                    )
                    await page.goto(url, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                    try:
                        await page.wait_for_load_state("networkidle", timeout=min(8000, int(self.timeout * 1000)))
                    except Exception:
                        pass
                    html_text = await page.content()
                    if len(html_text.encode("utf-8", errors="replace")) > self.max_bytes:
                        raise ResponseTooLarge(f"Rendered page exceeded {self.max_bytes} byte limit")
                    return html_text, page.url
                finally:
                    await browser.close()

    async def fetch(self, url: str) -> FetchResult:
        result = FetchResult(requested_url=url, final_url=url)
        if not await self._allowed_by_robots(url):
            result.error = {"type": "RobotsDenied", "message": "Disallowed by robots.txt"}
            return result

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                await self._wait_for_domain(url)
                async with self._client.stream("GET", url) as response:
                    result.status_code = response.status_code
                    result.final_url = str(response.url)
                    result.headers = dict(response.headers)
                    if response.status_code >= 500:
                        last_error = httpx.HTTPStatusError(
                            f"HTTP {response.status_code}",
                            request=response.request,
                            response=response,
                        )
                        if attempt < 2:
                            await asyncio.sleep((0.25 * (2**attempt)) + random.uniform(0, 0.3))
                            continue
                        result.error = {"type": "HTTPStatusError", "message": f"HTTP {response.status_code}"}
                        return result
                    if response.status_code >= 400:
                        result.error = {
                            "type": "HTTPStatusError",
                            "message": f"HTTP {response.status_code}",
                        }
                        return result
                    body = await self._read_limited(response)
                    try:
                        result.html = self._decode_body(body, response.encoding)
                    except MalformedEncoding as exc:
                        result.error = {"type": "MalformedEncoding", "message": str(exc)}
                        logger.warning(
                            "malformed_response_encoding",
                            extra={"url": url, "encoding": response.encoding, "error": str(exc)},
                        )
                        return result
                    result.engine = "http"
                break
            except ResponseTooLarge as exc:
                result.error = {"type": "ResponseTooLarge", "message": str(exc)}
                return result
            except (httpx.TimeoutException, httpx.NetworkError, httpx.ProtocolError, UnicodeError) as exc:
                last_error = exc
                logger.warning(
                    "page_fetch_retry",
                    extra={"url": url, "attempt": attempt + 1, "error_type": type(exc).__name__},
                )
                if attempt < 2:
                    await asyncio.sleep((0.25 * (2**attempt)) + random.uniform(0, 0.3))
            except httpx.HTTPError as exc:
                result.error = {"type": type(exc).__name__, "message": str(exc)[:500]}
                return result

        if last_error is not None and not result.html:
            result.error = {"type": type(last_error).__name__, "message": str(last_error)[:500]}
            return result

        if self.enable_playwright and self._is_js_shell(result.html):
            try:
                await self._wait_for_domain(result.final_url)
                rendered, final_url = await self._render(result.final_url)
                if rendered:
                    result.html = rendered
                    result.final_url = final_url
                    result.engine = "playwright"
            except Exception as exc:
                logger.warning(
                    "playwright_fallback_failed",
                    extra={"url": url, "error_type": type(exc).__name__, "error": str(exc)[:300]},
                )
                if isinstance(exc, ResponseTooLarge):
                    result.error = {"type": "ResponseTooLarge", "message": str(exc)}
                    return result

        from bs4 import BeautifulSoup

        soup = BeautifulSoup(result.html, "html.parser")
        result.links = [
            urljoin(result.final_url, anchor.get("href", ""))
            for anchor in soup.select("a[href]")
            if anchor.get("href")
        ]
        return result


def BeautifulText(value: str) -> str:
    """Cheap text-size estimate used before invoking a full HTML parser."""
    import re

    return re.sub(r"<[^>]+>", " ", value)
