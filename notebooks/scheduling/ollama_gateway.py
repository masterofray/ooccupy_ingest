#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# -----------------------------------------------------------------------------
# OOCCUPY ENGINE - Ollama Authentication Gateway
# Version: 1.0.0
# Description: Bearer-token proxy for a loopback-only Ollama API.
# -----------------------------------------------------------------------------
"""Expose this gateway through a notebook tunnel, never Ollama's own port.
Only the minimal Ollama endpoints used by the application are forwarded.
"""
from __future__ import annotations

import hmac
import http.client
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

_ALLOWED_PATHS = frozenset({"/api/chat", "/api/tags", "/api/show", "/api/ps"})


def make_server(
    *,
    token: str,
    host: str = "127.0.0.1",
    port: int = 0,
    upstream_host: str = "127.0.0.1",
    upstream_port: int = 11434,
    max_body_bytes: int = 10 * 1024 * 1024,
    upstream_timeout_sec: float = 180.0,
) -> ThreadingHTTPServer:
    """Build a server; injectable bind/upstream values keep tests local-only."""
    if len(token.strip()) < 24:
        raise ValueError("OLLAMA_GATEWAY_TOKEN must be at least 24 characters.")

    class GatewayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "OOccupyOllamaGateway"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            # Do not log request paths, headers, tokens, or prompt bodies.
            return

        def _reply(self, status: int, message: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(message)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(message)

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            scheme, _, supplied = header.partition(" ")
            return (
                scheme.casefold() == "bearer"
                and bool(supplied)
                and hmac.compare_digest(supplied.encode(), token.encode())
            )

        def _forward(self) -> None:
            if not self._authorized():
                self._reply(401, b"unauthorized")
                return

            parsed = urlsplit(self.path)
            if parsed.path not in _ALLOWED_PATHS:
                self._reply(404, b"not found")
                return
            allowed_methods = {"GET": {"/api/tags", "/api/ps"},
                               "POST": {"/api/chat", "/api/show", "/api/tags", "/api/ps"}}
            if parsed.path not in allowed_methods.get(self.command, set()):
                self._reply(405, b"method not allowed")
                return

            body = b""
            if self.command == "POST":
                raw_length = self.headers.get("Content-Length", "")
                try:
                    length = int(raw_length)
                except ValueError:
                    self._reply(411, b"content-length required")
                    return
                if length < 0 or length > max_body_bytes:
                    self._reply(413, b"request too large")
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    self._reply(400, b"incomplete request body")
                    return

            headers = {}
            content_type = self.headers.get("Content-Type")
            if content_type:
                headers["Content-Type"] = content_type
            headers["Accept"] = self.headers.get("Accept", "application/json")
            connection = http.client.HTTPConnection(upstream_host, upstream_port, timeout=upstream_timeout_sec)
            try:
                path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                connection.request(self.command, path, body=body, headers=headers)
                response = connection.getresponse()
                payload = response.read()
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, http.client.HTTPException):
                self._reply(502, b"ollama upstream unavailable")
            finally:
                connection.close()

        def do_GET(self) -> None:  # noqa: N802
            self._forward()

        def do_POST(self) -> None:  # noqa: N802
            self._forward()

        def do_HEAD(self) -> None:  # noqa: N802
            self._reply(405, b"method not allowed")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._reply(405, b"method not allowed")

    server = ThreadingHTTPServer((host, port), GatewayHandler)
    server.daemon_threads = True
    return server


def main() -> int:
    token = os.getenv("OLLAMA_GATEWAY_TOKEN", "").strip()
    host = os.getenv("OLLAMA_GATEWAY_HOST", "0.0.0.0").strip()
    port = int(os.getenv("OLLAMA_GATEWAY_PORT", "11435"))
    max_body = int(os.getenv("OLLAMA_GATEWAY_MAX_BODY_BYTES", str(10 * 1024 * 1024)))
    upstream_timeout = float(os.getenv("OLLAMA_GATEWAY_UPSTREAM_TIMEOUT_SEC", "180"))
    server = make_server(
        token=token, host=host, port=port,
        max_body_bytes=max_body, upstream_timeout_sec=upstream_timeout,
    )
    print(f"Ollama auth gateway listening on {host}:{port}; upstream is loopback-only.", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
