from pathlib import Path

from extractor import _chunks, estimate_tokens, extract_document

FIXTURE = Path(__file__).parent / "fixtures" / "business.html"


def test_extracts_metadata_markdown_and_schema_org_name():
    document = extract_document(FIXTURE.read_text(), "https://acme.example/contact")
    assert document["canonical_url"] == "https://www.acme.example/contact"
    assert document["title"] == "Acme Works"
    assert document["description"] == "Public business contact page"
    assert document["language"] == "en"
    assert document["schema_org_names"] == ["Acme Works"]
    assert "Acme Works" in document["markdown"]
    assert document["estimated_tokens"] == estimate_tokens(document["markdown"])


def test_chunks_preserve_heading_and_bound_chunk_size():
    source = "# Intro\n" + ("paragraph " * 1000) + "\n\n## Details\nShort."
    chunks = _chunks(source, max_chars=200)
    assert len(chunks) > 1
    assert all(len(chunk["text"]) <= 200 for chunk in chunks)
    assert any(chunk["heading"] == "Details" for chunk in chunks)
