from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ActorInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    start_urls: list[str] = Field(min_length=1)
    max_pages: int = Field(default=50, ge=1, le=10_000)
    max_depth: int = Field(default=2, ge=0, le=20)
    include_subdomains: bool = False
    respect_robots_txt: bool = True
    enable_playwright_fallback: bool = False
    extract_contacts: bool = True
    output_mode: Literal["compact", "rag_chunks", "full"] = "compact"
    max_bytes_per_page: int = Field(default=2_000_000, ge=65_536, le=20_000_000)
    request_timeout_seconds: float = Field(default=30, ge=2, le=120)
    max_concurrency: int = Field(default=5, ge=1, le=20)
    domain_delay_seconds: float = Field(default=1, ge=0, le=30)
    proxy_configuration: dict[str, object] = Field(default_factory=dict)

    @field_validator("start_urls")
    @classmethod
    def validate_urls(cls, urls: list[str]) -> list[str]:
        result: list[str] = []
        for url in urls:
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                raise ValueError(f"Only absolute HTTP(S) URLs are supported: {url}")
            if parts.username or parts.password:
                raise ValueError("URLs containing credentials are not supported")
            try:
                parts.port
            except ValueError as exc:
                raise ValueError(f"Invalid port in URL: {url}") from exc
            result.append(url)
        return result
