#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-20"
__modified__   = "2026-12-20"

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import pytest

from ..scheduling import make_server


class _OllamaFixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({"models": [{"name": "fixture-model:latest"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        request_body = self.rfile.read(length)
        body = json.dumps({"received": json.loads(request_body)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _get(url: str, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return urlopen(Request(url, headers=headers), timeout=3)


def test_gateway_requires_bearer_and_forwards_only_allowed_paths() -> None:
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaFixtureHandler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    gateway = make_server(
        token="fixture-token-with-more-than-24-chars",
        host="127.0.0.1",
        port=0,
        upstream_port=upstream.server_port,
    )
    gateway_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
    gateway_thread.start()
    base = f"http://127.0.0.1:{gateway.server_port}"
    token = "fixture-token-with-more-than-24-chars"
    try:
        with pytest.raises(HTTPError) as unauthorized:
            _get(f"{base}/api/tags")
        assert unauthorized.value.code == 401

        with pytest.raises(HTTPError) as wrong_token:
            _get(f"{base}/api/tags", "wrong-token-value-that-is-long-enough")
        assert wrong_token.value.code == 401

        with _get(f"{base}/api/tags", token) as response:
            assert response.status == 200
            assert json.loads(response.read())["models"][0]["name"] == "fixture-model:latest"

        with pytest.raises(HTTPError) as disallowed:
            _get(f"{base}/admin", token)
        assert disallowed.value.code == 404

        payload = json.dumps({"model": "fixture-model", "messages": []}).encode()
        request = Request(
            f"{base}/api/chat",
            data=payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=3) as response:
            assert json.loads(response.read())["received"]["model"] == "fixture-model"
    finally:
        gateway.shutdown()
        gateway.server_close()
        upstream.shutdown()
        upstream.server_close()
        gateway_thread.join(timeout=2)
        upstream_thread.join(timeout=2)


def test_gateway_requires_a_long_token() -> None:
    with pytest.raises(ValueError, match="at least 24"):
        make_server(token="short", host="127.0.0.1", port=0)
