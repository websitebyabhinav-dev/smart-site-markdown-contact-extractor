# Smart Site Markdown & Contact Extractor

An Apify Actor that turns public websites into clean, crawlable Markdown and structured public-business signals. It fetches pages with bounded streaming HTTP requests first, respects `robots.txt` by default, and can render JavaScript shells in Chromium when explicitly enabled.

## What buyers get

- Markdown without navigation boilerplate, plus an approximate token count and optional heading-aware RAG chunks.
- Page title, description, language, canonical URL, Open Graph-ready metadata, JSON-LD organization names, and lightweight framework fingerprints.
- Public business emails, validated phone candidates, and social profile links. Contact extraction is optional; this Actor is not intended to identify private individuals or collect non-public personal data.
- Per-page fault isolation, size/time/concurrency limits, persistent URL/content deduplication, and a Key-Value Store run summary.

### Before and after

**Typical HTML response (simplified):**

```html
<header><nav>Products · Pricing · Login</nav></header>
<main><h1>Acme Works</h1><p>We build dependable tools for teams.</p></main>
<footer>Copyright ...</footer><script>...</script>
```

**Markdown output:**

```markdown
# Acme Works

We build dependable tools for teams.
```

## Input

`start_urls` is required. `max_pages` (50), `max_depth` (2), and `max_concurrency` (5) provide conservative defaults. Requests are capped at 2 MB per page. Set `include_subdomains` to crawl sibling subdomains, `enable_playwright_fallback` to render likely JS-only pages, or choose `rag_chunks` / `full` to include section chunks.

Apify Proxy is enabled by default through the standard `proxy_configuration` input; turn it off in the input when it is not needed. Run only against websites you are authorized to access, and follow the site’s terms and applicable privacy rules.

## Output

One dataset item is emitted for each processed page, including errors. Every item has a consistent page shape: URL/domain/status/engine, metadata, Markdown, token estimate, chunks (empty in `compact` mode), contacts, technology signals, content hash, duplicate flag, and crawl timestamp. Failures add an `error` object rather than terminating the run. The Apify Console table view focuses on URL, title, domain, HTTP status, token count, and duplicate state.

`RUN_SUMMARY` in the default Key-Value Store contains `pages_attempted`, `pages_succeeded`, `fallback_count`, `unique_contacts`, `duplicates_skipped`, `top_failure_reasons`, and `estimated_cost_efficiency`.

## Pay per event

To enable pay-per-event billing, select the PAY_PER_EVENT pricing model in the Apify Actor monetization settings and configure the `page-extracted` and `contact-bundle-found` event names there. Event prices are managed by the Apify platform, not the source manifest. The Actor charges only after a successful dataset write. Empty Markdown, failed requests, and duplicate content are not charged.

| Event | When it is charged | Suggested price per event |
| --- | --- | ---: |
| `page-extracted` | A unique page with non-empty Markdown is saved | $0.005 |
| `contact-bundle-found` | That saved page includes at least one email, phone, or social profile | $0.005 |

A contact-bearing page therefore costs $0.010; a page without a contact bundle costs $0.005. Apify applies the configured Actor pricing and any platform fees. Local runs do not invoke real billing. Set `ACTOR_TEST_PAY_PER_EVENT=true` while testing locally to exercise the test-mode path; this logs simulated billing and still performs all output/guard checks. On Apify, the SDK charge API is used and a payment-limit response stops the run cleanly after preserving output and state.

## Integrations

### Apify API / n8n

Run it with the Apify API, then read the dataset returned by the run:

```bash
curl -X POST \
  "https://api.apify.com/v2/acts/YOUR_USERNAME~smart-site-markdown-contact-extractor/runs?token=$APIFY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"start_urls":["https://example.com"],"max_pages":20,"output_mode":"rag_chunks"}'
```

In n8n, use **Apify → Run Actor** with the same JSON input, then **Get Dataset Items** with the run’s default dataset ID. In Make, use the Apify **Run an Actor** module followed by **Get dataset items**. Keep API tokens in the integration’s secret store.

### Python

```python
from apify_client import ApifyClient

client = ApifyClient("YOUR_APIFY_TOKEN")
run = client.actor("YOUR_USERNAME/smart-site-markdown-contact-extractor").call(
    run_input={
        "start_urls": ["https://example.com"],
        "max_pages": 20,
        "output_mode": "rag_chunks",
    }
)
for item in client.dataset(run["defaultDatasetId"]).iterate_items():
    print(item["url"], item["estimated_tokens"], len(item["chunks"]))
```

### MCP / agent workflows

Expose the Actor through an Apify MCP server or your MCP tool bridge, passing the Actor input object as the tool input. Consume the returned dataset items as page documents and use each `chunks[].text` with its heading as retrieval context. Do not pass credentials in prompts or dataset fields.

## Run locally

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
playwright install chromium
pytest
ACTOR_TEST_PAY_PER_EVENT=true python src/main.py
```

For a local Actor run with Apify storage and input handling, use `apify run` after installing the Apify CLI and provide an input object containing at least one `start_urls` value.

## Resilience and operational notes

- HTTP fetches retry transient timeout/network/protocol failures with bounded exponential jitter; DNS, TLS, status, robots, malformed-encoding, and byte-limit issues become structured page errors.
- Responses are streamed and capped before parsing; concurrency is bounded and requests are delayed per domain.
- Persistent `DEDUP_STATE`, `CRAWL_STATE`, `CHARGED_EVENTS`, and `RUN_SUMMARY` values support run continuation and avoid rebilling pages already committed to the dataset.
- Chromium fallback requires the image’s bundled Playwright browser and has its own bounded navigation/wait time. Leave it disabled when static HTML is sufficient.
- `trafilatura` is preferred for extraction; a BeautifulSoup text fallback is used if it cannot produce Markdown.
- A persisted page is marked complete before billing, so an interruption cannot rebill it on resume. As with separate storage and billing systems, a hard process kill at the exact boundary between dataset persistence and state persistence cannot be made transactionally atomic; review Apify run logs and storage state when manually replaying such a run.

## Troubleshooting

| Symptom | Suggested action |
| --- | --- |
| Many `RobotsDenied` records | Confirm crawl permission; do not disable robots unless authorized. |
| `ResponseTooLarge` | Raise `max_bytes_per_page` within the configured cap, or crawl a lighter URL. |
| Empty Markdown | Check whether the page is client-rendered; enable Playwright fallback and confirm browser memory is available. |
| TLS / DNS failures | Verify the URL is publicly reachable from the selected region and proxy. |
| No contacts found | Check that the public business contact details are present in fetched HTML; contact extraction does not infer missing data. |
| Run stops after several records | Inspect `RUN_SUMMARY` and Actor logs for a pay-per-event limit or page failures. |

## Development

Dependencies are pinned in both `requirements.txt` and `pyproject.toml`. The focused unit tests cover contact decoding, URL/content deduplication, metadata/chunk extraction, and charge guard behavior.
