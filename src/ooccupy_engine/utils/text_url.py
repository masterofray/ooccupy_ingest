#!/usr/bin/env python3

from __future__ import annotations
"""URL canonicalization, stable identifiers, and host helpers."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-03"

import hashlib
from urllib.parse import (parse_qsl, 
                          urlencode, 
                          urlsplit, 
                          urlunsplit)
from ..configs    import logger
from .constants   import TRACKING_QUERY_KEYS, UTM_PREFIX

def _strip_tracking_params(query: str) -> list[tuple[str, str]]:
    try:
        return [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=True)
        if not key.lower().startswith(UTM_PREFIX)
        and key.lower() not in TRACKING_QUERY_KEYS]
    except Exception:  # parse_qsl is very permissive; be defensive anyway
        logger.warning("Could not parse query string %r; dropping it", query)
        return list()


def canonicalize_url(url: str) -> str:
    """Normalize a URL and remove common tracking parameters without changing path case."""
    value  = (url or "").strip()
    parts  = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        logger.warning("Rejecting non-HTTP(S) URL: %r", url)
        raise ValueError(f"Expected an absolute HTTP(S) URL, got {url!r}")
    if parts.username or parts.password:
        logger.warning("Rejecting URL with embedded credentials: %r", url)
        raise ValueError("URLs containing embedded credentials are not accepted")

    hostname = parts.hostname.lower()
    try:
        port = parts.port
    except ValueError as exc:
        logger.warning("Rejecting URL with invalid port: %r", url)
        raise ValueError(f"Invalid port in URL {url!r}") from exc
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc       = hostname if port is None or default_port else f"{hostname}:{port}"

    query_items = _strip_tracking_params(parts.query)
    path        = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query_items, doseq=True), ""))


def stable_job_id(canonical_url: str) -> str:
    """Return the first 32 hex chars of SHA-256 for a canonical URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:32]


def is_valid_url(url: str) -> bool:
    """True if the URL can be canonicalized (does not raise)."""
    try:
        canonicalize_url(url)
        return True
    except (ValueError, TypeError):
        return False


def extract_host(url: str) -> str | None:
    """Return the lowercase hostname for a valid URL, otherwise ``None``."""
    try:
        return urlsplit(canonicalize_url(url)).hostname
    except (ValueError, TypeError):
        return None


def strip_www_host(host: str) -> str:
    """Lowercase and strip a leading ``www.`` from a hostname."""
    lowered = (host or "").strip().lower()
    return lowered[4:] if lowered.startswith("www.") else lowered


if __name__ == "__main__":
    sample    = "https://Example.com/Path/To/Job/?utm_source=x&ref=y&a=1#frag"
    canonical = canonicalize_url(sample)
    assert canonical                 == "https://example.com/Path/To/Job?a=1", canonical
    assert stable_job_id(canonical)  == stable_job_id(canonical)
    assert is_valid_url(sample)      is True
    assert is_valid_url("not-a-url") is False
    assert extract_host(sample)      == "example.com"
    assert strip_www_host("WWW.example.com") == "example.com"
    try:
        canonicalize_url("https://user:pass@example.com/x")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for embedded credentials")
    logger.info("text_url: all self-tests passed")