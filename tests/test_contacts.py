from contacts import _decode_cfemail, extract_contacts


def _encode_cfemail(value: str, key: int = 42) -> str:
    return bytes([key, *(ord(char) ^ key for char in value)]).hex()


def test_extracts_visible_mailto_phone_and_social_contacts():
    html = """
    <p>Write hello@acme.example or call +1 (415) 555-0182</p>
    <a href="mailto:sales@acme.example">Sales</a>
    <a href="https://www.linkedin.com/company/acme">LinkedIn</a>
    """
    contacts = extract_contacts(html, "Write hello@acme.example or call +1 (415) 555-0182")
    assert contacts["emails"] == ["hello@acme.example", "sales@acme.example"]
    assert contacts["phones"] == ["+1 (415) 555-0182"]
    assert contacts["socials"] == {"linkedin": ["https://www.linkedin.com/company/acme"]}


def test_decodes_cloudflare_obfuscated_email_and_ignores_malformed_value():
    address = "public@example.org"
    assert _decode_cfemail(_encode_cfemail(address)) == address
    contacts = extract_contacts(
        '<span data-cfemail="malformed">email protected</span>'
        f'<span data-cfemail="{_encode_cfemail(address)}"></span>',
        "email protected",
    )
    assert contacts["emails"] == [address]


def test_normalizes_common_at_and_dot_obfuscation():
    contacts = extract_contacts("", "Write to hello [at] acme [dot] example")
    assert contacts["emails"] == ["hello@acme.example"]
