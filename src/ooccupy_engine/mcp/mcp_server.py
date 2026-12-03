#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-28"


import os
import sys
from typing          import Any
from collections.abc import AsyncIterator
from contextlib      import asynccontextmanager
from .api_client     import AssistantApi
from .tools          import register_tools


def create_server(api_client: AssistantApi | None = None) -> Any:
    """Create the MCP server lazily so the core package has no MCP dependency."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - exercised only without optional extra
        raise RuntimeError("Install the MCP extra with `uv sync --extra mcp`") from exc

    # Use injected client for testing or initialize from environment variables
    if api_client is not None:
        api : AssistantApi = api_client
    else:
        base_url     : str = os.getenv("NEON_INGEST_URL", "")
        fallback_url : str = os.getenv("NEON_INGEST_FALLBACK_URL", "")
        api_key      : str = os.getenv("APPLIER_API_KEY", "")
        api                = AssistantApi(base_url, api_key, fallback_url=fallback_url)

    @asynccontextmanager
    async def lifespan(_: Any) -> AsyncIterator[None]:
        """Guarantee HTTP connection pool cleanup on server shutdown."""
        try:
            yield
        finally:
            await api.close()

    server : Any = FastMCP("ooccupy-data-engine", lifespan=lifespan)
    register_tools(server, api)
    return server


def main() -> None:
    """Start the MCP server over stdio with clean startup error handling."""
    try:
        server : Any = create_server()
        server.run(transport="stdio")
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Write startup failures to stderr so MCP stdio framing on stdout stays intact
        logger.info(f"[ooccupy-data-engine] Fatal startup error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()