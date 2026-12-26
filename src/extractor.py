from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

import trafilatura
from bs4 import BeautifulSoup


def estimate_tokens(markdown: str) -> int:
    return max(0, (len(markdown) + 3) // 4)


def _clean(value: str | None) -> str | None:
    cleaned = " ".join((value or "").split())
    return cleaned or None


def _schema_names(soup: BeautifulSoup) -> list[str]:
    names: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            kind = node.get("@type", [])
            types = {kind} if isinstance(kind, str) else set(kind) if isinstance(kind, list) else set()
            if types.intersection({"Organization", "LocalBusiness", "Corporation"}):
                name = node.get("name")
                if isinstance(name, str) and name.strip():
                    names.add(name.strip())
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            visit(json.loads(script.string or script.get_text()))
        except (json.JSONDecodeError, TypeError):
            continue
    return sorted(names)


def _chunks(markdown: str, max_chars: int = 4000) -> list[dict[str, Any]]:
    sections: list[tuple[str, list[str]]] = []
    heading = "Introduction"
    body: list[str] = []
    for line in markdown.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if match:
            if body:
                sections.append((heading, body))
            heading = match.group(2).strip()
            body = [line.strip()]
        elif line.strip():
            body.append(line.strip())
    if body:
        sections.append((heading, body))
    if not sections and markdown.strip():
        sections = [("Content", [markdown.strip()])]

    chunks: list[dict[str, Any]] = []
    for section, lines in sections:
        current: list[str] = []
        current_len = 0
        for line in lines:
            # Split exceptionally long paragraphs so each chunk has a bounded size.
            pieces = [line[i : i + max_chars] for i in range(0, len(line), max_chars)] or [line]
            for piece in pieces:
                if current and current_len + len(piece) + 1 > max_chars:
                    text = "\n".join(current)
                    chunks.append({"heading": section, "text": text, "estimated_tokens": estimate_tokens(text)})
                    current, current_len = [], 0
                current.append(piece)
                current_len += len(piece) + 1
        if current:
            text = "\n".join(current)
            chunks.append({"heading": section, "text": text, "estimated_tokens": estimate_tokens(text)})
    return chunks


def extract_document(html_text: str, page_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(html_text, "html.parser")
    title = _clean(
        (soup.select_one('meta[property="og:title"]') or {}).get("content")
        or (soup.title.get_text(" ", strip=True) if soup.title else None)
    )
    description = _clean(
        (soup.select_one('meta[name="description"]') or {}).get("content")
        or (soup.select_one('meta[property="og:description"]') or {}).get("content")
    )
    language = _clean((soup.html or {}).get("lang")) if soup.html else None
    canonical_tag = soup.select_one('link[rel~="canonical"][href]')
    canonical_url = urljoin(page_url, canonical_tag["href"]) if canonical_tag else None

    markdown = ""
    extracted = trafilatura.extract(
        html_text,
        output_format="markdown",
        include_links=True,
        include_images=False,
        include_tables=True,
        include_comments=False,
        favor_precision=True,
    )
    if isinstance(extracted, str):
        markdown = extracted.strip()
    if not markdown:
        main = soup.select_one("main, article, [role='main']") or soup.body or soup
        markdown = main.get_text("\n", strip=True)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()

    return {
        "canonical_url": canonical_url,
        "title": title,
        "description": description,
        "language": language,
        "markdown": markdown,
        "markdown_chars": len(markdown),
        "estimated_tokens": estimate_tokens(markdown),
        "chunks": _chunks(markdown),
        "schema_org_names": _schema_names(soup),
    }


def tech_signals(html_text: str, headers: dict[str, str] | None = None) -> list[str]:
    soup = BeautifulSoup(html_text, "html.parser")
    source = html_text.lower()
    signals: set[str] = set()
    header_map = {key.lower(): value.lower() for key, value in (headers or {}).items()}
    generator = (soup.select_one('meta[name="generator"]') or {}).get("content", "").lower()
    fingerprints = {
        "WordPress": ("wp-content", "wordpress"),
        "Shopify": ("cdn.shopify.com", "shopify"),
        "Webflow": ("webflow.js", "webflow.io"),
        "Squarespace": ("static.squarespace.com", "squarespace"),
        "Next.js": ("__next_data__", "_next/static"),
        "React": ("reactdom", "react.production"),
        "Vue.js": ("vue.js", "vue.min.js"),
    }
    for name, markers in fingerprints.items():
        if any(marker in source or marker in generator for marker in markers):
            signals.add(name)
    if "x-powered-by" in header_map:
        signals.add("Powered by " + header_map["x-powered-by"][:80])
    return sorted(signals)
