from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


def canonicalize_url(url: str) -> str:
    """Normalize harmless URL differences while preserving meaningful query parameters."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL: {url}")
    port = parts.port
    netloc = host if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443) else f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_KEYS
        )
    )
    return urlunsplit((scheme, netloc, path, query, ""))


def content_hash(markdown: str) -> str:
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


class DedupStore:
    """Small persistent ledger; writes happen only after output is safely stored."""

    def __init__(
        self,
        get_value: Callable[[str], Awaitable[object]],
        set_value: Callable[[str, object], Awaitable[object]],
    ) -> None:
        self._get_value = get_value
        self._set_value = set_value
        self.completed_urls: set[str] = set()
        self.content_hashes: set[str] = set()

    async def load(self) -> None:
        state = await self._get_value("DEDUP_STATE")
        if isinstance(state, dict):
            self.completed_urls = set(state.get("completed_urls", []))
            self.content_hashes = set(state.get("content_hashes", []))

    def is_url_complete(self, url: str) -> bool:
        return canonicalize_url(url) in self.completed_urls

    def is_content_duplicate(self, digest: str) -> bool:
        return digest in self.content_hashes

    async def mark_complete(self, url: str, digest: str | None = None) -> None:
        self.completed_urls.add(canonicalize_url(url))
        if digest:
            self.content_hashes.add(digest)
        await self._set_value(
            "DEDUP_STATE",
            {"completed_urls": sorted(self.completed_urls), "content_hashes": sorted(self.content_hashes)},
        )
