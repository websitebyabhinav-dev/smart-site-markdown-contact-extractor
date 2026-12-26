import pytest

from config import ActorInput
from main import _normalize_input_urls


def test_accepts_string_urls_and_request_source_objects():
    strings = _normalize_input_urls({"start_urls": ["https://example.com"]})
    request_sources = _normalize_input_urls({"start_urls": [{"url": "https://example.org"}]})
    assert ActorInput.model_validate(strings).start_urls == ["https://example.com"]
    assert ActorInput.model_validate(request_sources).start_urls == ["https://example.org"]


def test_rejects_request_source_objects_without_a_url():
    with pytest.raises(ValueError, match="Each start_urls entry"):
        _normalize_input_urls({"start_urls": [{"method": "GET"}]})
