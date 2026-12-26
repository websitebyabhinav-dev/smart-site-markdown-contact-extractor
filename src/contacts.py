from __future__ import annotations

import html
import re
from collections import defaultdict
from urllib.parse import unquote

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"(?i)(?<![\w.+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s()./-]{5,}\d)(?!\w)")
SOCIAL_HOSTS = {
    "facebook.com": "facebook",
    "instagram.com": "instagram",
    "linkedin.com": "linkedin",
    "twitter.com": "twitter",
    "x.com": "twitter",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "tiktok.com": "tiktok",
}


def _decode_cfemail(encoded: str) -> str | None:
    try:
        raw = bytes.fromhex(encoded.strip())
        if len(raw) < 2:
            return None
        key = raw[0]
        return "".join(chr(byte ^ key) for byte in raw[1:])
    except (ValueError, TypeError):
        return None


def _valid_email(value: str) -> bool:
    return len(value) <= 254 and ".." not in value and not value.startswith(".") and not value.endswith(".")


def _valid_phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 7 <= len(digits) <= 15


def extract_contacts(html_text: str, visible_text: str) -> dict[str, object]:
    soup = BeautifulSoup(html_text or "", "html.parser")
    text = html.unescape(visible_text or "")
    text = re.sub(r"(?i)\s*(?:\[at\]|\(at\)|\{at\})\s*", "@", text)
    text = re.sub(r"(?i)\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", text)
    email_candidates = set(EMAIL_RE.findall(text))
    email_candidates.update(EMAIL_RE.findall(html.unescape(html_text or "")))

    for node in soup.select("[data-cfemail]"):
        decoded = _decode_cfemail(node.get("data-cfemail", ""))
        if decoded:
            email_candidates.add(decoded)
    for node in soup.select("a[href^='mailto:']"):
        address = unquote(node.get("href", "").split(":", 1)[1].split("?", 1)[0])
        email_candidates.update(EMAIL_RE.findall(address))
    emails = sorted({value.strip(".,;:") for value in email_candidates if _valid_email(value.strip(".,;:"))})
    phone_candidates = set(PHONE_RE.findall(visible_text or ""))
    for node in soup.select("a[href^='tel:']"):
        phone_candidates.add(unquote(node.get("href", "").split(":", 1)[1].split("?", 1)[0]))
    phones = sorted({re.sub(r"\s+", " ", value).strip() for value in phone_candidates if _valid_phone(value)})

    socials: dict[str, set[str]] = defaultdict(set)
    for node in soup.select("a[href]"):
        href = html.unescape(node.get("href", ""))
        match = re.search(r"(?i)(?:https?://)?(?:www\.)?([^/:?#]+)", href)
        if not match:
            continue
        host = match.group(1).lower()
        for domain, category in SOCIAL_HOSTS.items():
            if host == domain or host.endswith("." + domain):
                socials[category].add(href)
                break

    return {
        "emails": emails,
        "phones": phones,
        "socials": {key: sorted(values) for key, values in sorted(socials.items())},
        "schema_org_names": [],
    }
