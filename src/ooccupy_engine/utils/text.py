"""Public text helpers (URL, HTML, normalization). Re-exports from split modules.

Kept as a stable façade so existing imports keep working:

    from utils.text import canonicalize_url, clean_html, ...

Adds (advanced, non-breaking):
    is_valid_url, extract_host, strip_www_host,
    extract_links,
    normalize_whitespace, slugify, truncate_text, dedupe_preserving_order
"""

from __future__ import annotations

try:
    from .text_url import (
        canonicalize_url,
        extract_host,
        is_valid_url,
        stable_job_id,
        strip_www_host,
    )
    from .text_html import clean_html, extract_links
    from .text_normalize import (
        dedupe_preserving_order,
        normalize_company,
        normalize_title,
        normalize_whitespace,
        redact_secrets,
        slugify,
        truncate_text,
    )
except ImportError:  # standalone execution fallback
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from text_url import (  # type: ignore
        canonicalize_url,
        extract_host,
        is_valid_url,
        stable_job_id,
        strip_www_host,
    )
    from text_html import clean_html, extract_links  # type: ignore
    from text_normalize import (  # type: ignore
        dedupe_preserving_order,
        normalize_company,
        normalize_title,
        normalize_whitespace,
        redact_secrets,
        slugify,
        truncate_text,
    )

__all__ = [
    "canonicalize_url",
    "stable_job_id",
    "clean_html",
    "normalize_company",
    "normalize_title",
    "redact_secrets",
    # advanced
    "is_valid_url",
    "extract_host",
    "strip_www_host",
    "extract_links",
    "normalize_whitespace",
    "slugify",
    "truncate_text",
    "dedupe_preserving_order",
]


if __name__ == "__main__":
    # End-to-end smoke test through the façade
    url = "https://Example.com/jobs/?utm_source=news&job=1"
    canon = canonicalize_url(url)
    assert canon == "https://example.com/jobs?job=1", canon

    assert normalize_company("Acme Corp.") == "acme"
    assert normalize_title("Sr. C# Engineer") == "sr c# engineer"
    assert clean_html("<p>Hi&nbsp;<b>there</b></p>") == "Hi there"
    assert redact_secrets("?api_key=abc&x=1") == "?api_key=[REDACTED]&x=1"

    print("text: all façade self-tests passed")