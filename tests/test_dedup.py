import pytest

from dedup import canonicalize_url, content_hash


def test_canonicalization_removes_tracking_and_normalizes_origin():
    assert canonicalize_url("HTTPS://Example.COM:443/a//b/?utm_source=x&z=2#part") == "https://example.com/a/b?z=2"


def test_rejects_non_http_and_hash_is_stable():
    with pytest.raises(ValueError):
        canonicalize_url("mailto:hello@example.com")
    assert content_hash("same") == content_hash("same")
    assert content_hash("same") != content_hash("different")
