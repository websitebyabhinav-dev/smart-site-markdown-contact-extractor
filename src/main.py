from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

from apify import Actor, Event
from bs4 import BeautifulSoup

from charging import ChargeLimitReached, ChargingGuard, billing_enabled
from config import ActorInput
from contacts import extract_contacts
from crawler import FetchResult, SiteCrawler
from dedup import DedupStore, canonicalize_url, content_hash
from extractor import extract_document, tech_signals

logger = logging.getLogger("smart-site-markdown-contact-extractor")
EMPTY_CONTACTS = {"emails": [], "phones": [], "socials": {}, "schema_org_names": []}


def _diagnostic(url: str, error: dict[str, str]) -> None:
    logger.warning(
        "url_worker_failed",
        extra={"url": url, "error_type": error.get("type"), "error": error.get("message")},
    )


def _base_record(url: str, fetched_at: str) -> dict[str, object]:
    host = urlsplit(url).hostname or ""
    return {
        "url": url,
        "canonical_url": None,
        "domain": host,
        "status_code": None,
        "fetch_engine": "http",
        "title": None,
        "description": None,
        "language": None,
        "markdown": "",
        "markdown_chars": 0,
        "estimated_tokens": 0,
        "chunks": [],
        "contacts": dict(EMPTY_CONTACTS),
        "tech_signals": [],
        "content_hash": None,
        "is_duplicate": False,
        "crawled_at": fetched_at,
    }


def _is_in_scope(url: str, roots: set[str], include_subdomains: bool) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == root or (include_subdomains and host.endswith("." + root)) for root in roots)


def _normalize_input_urls(raw_input: object) -> object:
    if not isinstance(raw_input, dict):
        return raw_input
    normalized = dict(raw_input)
    urls = normalized.get("start_urls")
    if isinstance(urls, list):
        normalized_urls: list[str] = []
        for entry in urls:
            if isinstance(entry, dict):
                entry = entry.get("url")
            if not isinstance(entry, str):
                raise ValueError("Each start_urls entry must be a URL string or an object containing a URL string")
            normalized_urls.append(entry)
        normalized["start_urls"] = normalized_urls
    return normalized


async def _fetch_extract(crawler: SiteCrawler, url: str, get_contacts: bool) -> tuple[FetchResult, dict[str, object] | None]:
    fetched = await crawler.fetch(url)
    if fetched.error:
        return fetched, None
    try:
        document = extract_document(fetched.html, fetched.final_url)
        if get_contacts:
            visible = BeautifulSoup(fetched.html, "html.parser").get_text(" ", strip=True)
            contacts = extract_contacts(fetched.html, visible)
        else:
            contacts = dict(EMPTY_CONTACTS)
        contacts["schema_org_names"] = document["schema_org_names"]
        document["contacts"] = contacts
        document["tech_signals"] = tech_signals(fetched.html, fetched.headers)
        return fetched, document
    except Exception as exc:
        fetched.error = {"type": type(exc).__name__, "message": str(exc)[:500]}
        return fetched, None


async def main() -> None:
    await Actor.init()
    state: dict[str, object] = {"pending": [], "attempted_urls": []}
    crawler: SiteCrawler | None = None
    stopping = asyncio.Event()

    async def persist_state() -> None:
        await Actor.set_value("CRAWL_STATE", state)

    async def handle_aborting() -> None:
        logger.warning("actor_aborting_persisting_state")
        stopping.set()
        try:
            await persist_state()
        except Exception:
            logger.exception("abort_state_persist_failed")

    Actor.on(Event.ABORTING, handle_aborting)
    try:
        raw_input = _normalize_input_urls(await Actor.get_input() or {})
        config = ActorInput.model_validate(raw_input)
        proxy_url = None
        use_apify_proxy = config.proxy_configuration.get("useApifyProxy", True)
        if use_apify_proxy and (Actor.is_at_home() or os.getenv("APIFY_TOKEN")):
            proxy = await Actor.create_proxy_configuration(
                groups=config.proxy_configuration.get("apifyProxyGroups") or None,
                country_code=config.proxy_configuration.get("apifyProxyCountry") or None,
            )
            if proxy is None:
                raise ValueError("Apify proxy configuration could not be initialized")
            proxy_url = await proxy.new_url()
        elif use_apify_proxy:
            logger.info("apify_proxy_disabled_for_local_run_without_token")

        crawler = SiteCrawler(
            timeout=config.request_timeout_seconds,
            max_bytes=config.max_bytes_per_page,
            respect_robots=config.respect_robots_txt,
            enable_playwright=config.enable_playwright_fallback,
            domain_delay=config.domain_delay_seconds,
            proxy_url=proxy_url,
        )
        dedup = DedupStore(Actor.get_value, Actor.set_value)
        await dedup.load()
        guard = ChargingGuard(
            Actor.charge,
            Actor.get_value,
            Actor.set_value,
            enabled=billing_enabled(is_at_home=Actor.is_at_home()),
        )
        await guard.load()

        saved_state = await Actor.get_value("CRAWL_STATE")
        pending: list[tuple[str, int]] = []
        if isinstance(saved_state, dict):
            state.update(saved_state)
            for item in saved_state.get("pending", []):
                if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
                    pending.append((item[0], int(item[1])))
        if not pending:
            pending = [(url, 0) for url in config.start_urls]

        roots = {(urlsplit(url).hostname or "").lower().rstrip(".") for url in config.start_urls}
        queued = {canonicalize_url(url) for url, _ in pending}
        attempted_urls: set[str] = set()
        failed_for_resume: list[tuple[str, int]] = []
        stats = {
            "pages_attempted": 0,
            "pages_succeeded": 0,
            "fallback_count": 0,
            "duplicates_skipped": 0,
            "failure_reasons": {},
        }
        unique_contacts: set[str] = set()
        if isinstance(saved_state, dict):
            progress = saved_state.get("progress")
            if isinstance(progress, dict):
                for key in ("pages_attempted", "pages_succeeded", "fallback_count", "duplicates_skipped"):
                    if isinstance(progress.get(key), int):
                        stats[key] = progress[key]
                if isinstance(progress.get("failure_reasons"), dict):
                    stats["failure_reasons"] = progress["failure_reasons"]
            if isinstance(saved_state.get("unique_contacts"), list):
                unique_contacts = set(saved_state["unique_contacts"])

        memory_safe_concurrency = max(
            1,
            min(config.max_concurrency, 32_000_000 // config.max_bytes_per_page),
        )

        async def save_queue(active: list[tuple[str, int]]) -> None:
            queued_work = [*pending, *active, *failed_for_resume]
            state["pending"] = [[url, depth] for url, depth in queued_work]
            state["attempted_urls"] = []
            state["progress"] = {
                **{key: value for key, value in stats.items() if key != "failure_reasons"},
                "failure_reasons": stats["failure_reasons"],
            }
            state["unique_contacts"] = sorted(unique_contacts)
            await persist_state()

        while pending and stats["pages_attempted"] < config.max_pages and not stopping.is_set():
            batch: list[tuple[str, int]] = []
            while pending and len(batch) < memory_safe_concurrency and stats["pages_attempted"] + len(batch) < config.max_pages:
                item = pending.pop(0)
                key = canonicalize_url(item[0])
                queued.discard(key)
                if key in attempted_urls or dedup.is_url_complete(item[0]):
                    continue
                attempted_urls.add(key)
                batch.append(item)
            if not batch:
                await save_queue([])
                continue

            active_batch = list(batch)
            stats["pages_attempted"] += len(batch)
            await save_queue(active_batch)
            outcomes = await asyncio.gather(
                *(_fetch_extract(crawler, url, config.extract_contacts) for url, _ in batch),
                return_exceptions=True,
            )
            for (url, depth), outcome in zip(batch, outcomes, strict=True):
                fetched_at = datetime.now(timezone.utc).isoformat()
                record = _base_record(url, fetched_at)
                document: dict[str, object] | None = None
                if isinstance(outcome, BaseException):
                    error = {"type": type(outcome).__name__, "message": str(outcome)[:500]}
                    fetched = FetchResult(url, url, error=error)
                else:
                    fetched, document = outcome
                    record.update(
                        {
                            "url": fetched.final_url,
                            "status_code": fetched.status_code,
                            "fetch_engine": fetched.engine or "http",
                            "domain": urlsplit(fetched.final_url).hostname or "",
                        }
                    )

                if fetched.error:
                    record["error"] = fetched.error
                    reason = fetched.error.get("type", "UnknownError")
                    failure_reasons = stats["failure_reasons"]
                    failure_reasons[reason] = failure_reasons.get(reason, 0) + 1
                    _diagnostic(url, fetched.error)
                    try:
                        await Actor.push_data(record)
                    except Exception:
                        logger.exception("error_record_write_failed", extra={"url": url})
                    failed_for_resume.append((url, depth))
                    active_batch.remove((url, depth))
                    await save_queue(active_batch)
                    continue

                assert document is not None
                record.update({key: value for key, value in document.items() if key != "schema_org_names"})
                try:
                    record["canonical_url"] = canonicalize_url(
                        str(document.get("canonical_url") or fetched.final_url)
                    )
                except ValueError:
                    record["canonical_url"] = canonicalize_url(fetched.final_url)
                digest = content_hash(str(document["markdown"]))
                duplicate = dedup.is_content_duplicate(digest)
                record["content_hash"] = digest
                record["is_duplicate"] = duplicate
                if config.output_mode in {"rag_chunks", "full"}:
                    record["chunks"] = document["chunks"]
                else:
                    record["chunks"] = []
                if not str(document["markdown"]).strip():
                    record["error"] = {"type": "EmptyContent", "message": "No extractable page text was found"}
                    failure_reasons = stats["failure_reasons"]
                    failure_reasons["EmptyContent"] = failure_reasons.get("EmptyContent", 0) + 1

                meaningful = bool(str(document["markdown"]).strip())
                charge_page = meaningful and not duplicate
                page_charge_limit_reached = False
                try:
                    charge_result = (
                        await Actor.push_data(record, charged_event_name="page-extracted")
                        if charge_page
                        else await Actor.push_data(record)
                    )
                    if charge_result is not None and charge_result.event_charge_limit_reached:
                        page_charge_limit_reached = True
                        if charge_result.charged_count == 0:
                            await Actor.push_data(record)
                        stopping.set()
                except Exception:
                    logger.exception("page_record_write_failed", extra={"url": fetched.final_url})
                    failed_for_resume.append((url, depth))
                    active_batch.remove((url, depth))
                    await save_queue(active_batch)
                    continue

                if depth < config.max_depth:
                    for link in fetched.links:
                        try:
                            normalized = canonicalize_url(link)
                        except ValueError:
                            continue
                        if normalized not in queued and normalized not in attempted_urls and _is_in_scope(
                            normalized, roots, config.include_subdomains
                        ):
                            queued.add(normalized)
                            pending.append((normalized, depth + 1))

                # Preserve discovered links and in-flight URLs before committing completion/billing.
                await save_queue(active_batch)
                await dedup.mark_complete(fetched.final_url, digest if str(document["markdown"]).strip() else None)

                if fetched.engine == "playwright":
                    stats["fallback_count"] += 1
                if meaningful:
                    stats["pages_succeeded"] += 1
                if duplicate:
                    stats["duplicates_skipped"] += 1

                contacts = document["contacts"]
                emails = contacts["emails"]
                phones = contacts["phones"]
                socials = contacts["socials"]
                contact_keys = [f"email:{item.lower()}" for item in emails]
                contact_keys.extend(f"phone:{item}" for item in phones)
                contact_keys.extend(f"social:{kind}:{item}" for kind, values in socials.items() for item in values)
                unique_contacts.update(contact_keys)

                if meaningful and not duplicate and not page_charge_limit_reached:
                    try:
                        if contact_keys:
                            await guard.charge_saved(
                                "contact-bundle-found",
                                f"contacts:{canonicalize_url(fetched.final_url)}",
                                saved=True,
                                meaningful=True,
                            )
                    except ChargeLimitReached:
                        stopping.set()

                active_batch.remove((url, depth))
                await save_queue(active_batch)

            await save_queue([])

        summary = {
            "pages_attempted": stats["pages_attempted"],
            "pages_succeeded": stats["pages_succeeded"],
            "fallback_count": stats["fallback_count"],
            "unique_contacts": len(unique_contacts),
            "duplicates_skipped": stats["duplicates_skipped"],
            "top_failure_reasons": sorted(
                stats["failure_reasons"].items(), key=lambda item: (-item[1], item[0])
            )[:10],
            "estimated_cost_efficiency": round(
                stats["pages_succeeded"] / max(1, stats["pages_attempted"]), 4
            ),
        }
        await Actor.set_value("RUN_SUMMARY", summary)
        table_rows = [
            ("Pages attempted", summary["pages_attempted"]),
            ("Pages succeeded", summary["pages_succeeded"]),
            ("Playwright fallbacks", summary["fallback_count"]),
            ("Unique contacts", summary["unique_contacts"]),
            ("Duplicates skipped", summary["duplicates_skipped"]),
            ("Cost efficiency", summary["estimated_cost_efficiency"]),
        ]
        table = "\n".join(["Metric | Value", "-------|------", *(f"{label} | {value}" for label, value in table_rows)])
        logger.info("run_summary\n%s\nTop failures: %s", table, summary["top_failure_reasons"])
        if stopping.is_set():
            logger.info("run_stopped_cleanly", extra={"reason": "pay_per_event_limit"})
    except BaseException:
        logger.exception("actor_run_failed")
        if crawler:
            try:
                await crawler.close()
            except Exception:
                logger.exception("http_client_close_failed")
        await Actor.exit(exit_code=1)
        raise
    else:
        if crawler:
            try:
                await crawler.close()
            except Exception:
                logger.exception("http_client_close_failed")
        await Actor.exit()


if __name__ == "__main__":
    asyncio.run(main())
