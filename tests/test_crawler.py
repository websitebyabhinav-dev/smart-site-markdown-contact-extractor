import pytest

from crawler import MalformedEncoding, ResponseTooLarge, SiteCrawler


class ChunkedResponse:
    headers = {}

    async def aiter_bytes(self):
        yield b"1234"
        yield b"56"


@pytest.mark.asyncio
async def test_streaming_response_limit_stops_before_collecting_unbounded_body():
    crawler = SiteCrawler(
        timeout=3,
        max_bytes=5,
        respect_robots=False,
        enable_playwright=False,
        domain_delay=0,
    )
    try:
        with pytest.raises(ResponseTooLarge):
            await crawler._read_limited(ChunkedResponse())
    finally:
        await crawler.close()


def test_detects_common_javascript_shell():
    assert SiteCrawler._is_js_shell('<html><div id="root"></div><script src="app.js"></script></html>')
    assert not SiteCrawler._is_js_shell("<html><body><main><p>Useful static content.</p></main></body></html>")


def test_malformed_utf8_is_reportable_without_crashing_the_crawler():
    with pytest.raises(MalformedEncoding):
        SiteCrawler._decode_body(b"\xff", "utf-8")
