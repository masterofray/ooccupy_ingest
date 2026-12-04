#!/usr/bin/env python3

from __future__ import annotations
"""
Resolve HTTP auth headers / tuples 
from a SourceConfig's auth block."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"

import os
import httpx
from ..configs import logger, SourceConfig

def _auth_for_source(source: SourceConfig,
    ) -> tuple[dict[str, str], 
               httpx.Auth | 
               tuple[str, str] | None, 
               dict]:
    """Return (headers, auth, params) for the given source, with failover defaults."""
    try:
        headers    = dict(source.headers)
        params     = dict(source.params)
        auth_kind  = source.auth.get("kind")
        secret_env = source.auth.get("env")
        secret     = os.getenv(str(secret_env)) if secret_env else None
        auth: httpx.Auth | tuple[str, str] | None = None

        if auth_kind == "bearer" and secret:
            headers["Authorization"]     = f"Bearer {secret}"
        elif auth_kind == "header" and secret:
            prefix                       = str(source.auth.get("prefix", ""))
            headers[str(source.auth.get("header", "X-API-Key"))]  = f"{prefix}{secret}"
        elif auth_kind == "basic_key" and secret:
            auth                         = (secret, "")
        elif auth_kind == "query" and secret:
            params[str(source.auth.get("query_param", "api_key"))] = secret
        return headers, auth, params
    except Exception as exc:
        logger.debug("_auth_for_source failed for %s: %s", getattr(source, "name", "?"), exc)
        return dict(), None, dict()

# ---------------------------------------------------------------------------
# Internal smoke tests. Run as:  python -m scrapers.auth
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from types import SimpleNamespace

    # --- 1. Bearer token auth ---
    os.environ["TEST_BEARER_TOKEN"] = "tok_123"
    bearer_source                   = SimpleNamespace(
        name    = "bearer_src",
        headers = {"Accept": "application/json"},
        params  = {"page": 1},
        auth    = {"kind": "bearer", "env": "TEST_BEARER_TOKEN"})
    headers, auth, params = _auth_for_source(bearer_source)
    assert headers["Accept"]        == "application/json"
    assert headers["Authorization"] == "Bearer tok_123"
    assert auth                     is None
    assert params                   == {"page": 1}

    # --- 2. Custom header + prefix auth ---
    os.environ["TEST_HEADER_KEY"] = "sec_456"
    header_source                 = SimpleNamespace(
        name    = "header_src",
        headers = dict(),
        params  = dict(),
        auth    = {"kind": "header", "env": "TEST_HEADER_KEY", "header": "X-Custom-Auth", "prefix": "Token "})
    headers, auth, params = _auth_for_source(header_source)
    assert headers["X-Custom-Auth"] == "Token sec_456"
    assert auth                     is None

    # --- 3. Basic key auth ---
    os.environ["TEST_BASIC_KEY"] = "key_789"
    basic_source                 = SimpleNamespace(
        name    = "basic_src",
        headers = dict(),
        params  = dict(),
        auth    = {"kind": "basic_key", "env": "TEST_BASIC_KEY"})
    headers, auth, params = _auth_for_source(basic_source)
    assert auth == ("key_789", "")

    # --- 4. Query param auth ---
    os.environ["TEST_QUERY_KEY"] = "q_abc"
    query_source                 = SimpleNamespace(
        name    = "query_src",
        headers = dict(),
        params  = {"q": "python"},
        auth    = {"kind": "query", "env": "TEST_QUERY_KEY", "query_param": "token"})
    headers, auth, params = _auth_for_source(query_source)
    assert params == {"q": "python", "token": "q_abc"}
    assert auth   is None

    # --- 5. Missing env secret -> no auth applied ---
    os.environ.pop("TEST_MISSING_ENV", None)
    missing_source        = SimpleNamespace(
        name    = "missing_src",
        headers = {"X-Static": "1"},
        params  = dict(),
        auth    = {"kind": "bearer", "env": "TEST_MISSING_ENV"})
    headers, auth, params = _auth_for_source(missing_source)
    assert headers         == {"X-Static": "1"}
    assert "Authorization" not in headers
    assert auth            is None

    # --- 6. Failover on invalid source object ---
    broken_source         = SimpleNamespace(name="broken_src")
    headers, auth, params = _auth_for_source(broken_source)
    assert headers == dict()
    assert auth    is None
    assert params  == dict()

    # Cleanup test env vars
    for env_key in ("TEST_BEARER_TOKEN", "TEST_HEADER_KEY", "TEST_BASIC_KEY", "TEST_QUERY_KEY"):
        os.environ.pop(env_key, None)

    logger.info("\n[OK] All auth internal tests passed.")