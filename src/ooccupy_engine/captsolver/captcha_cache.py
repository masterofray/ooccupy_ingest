#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"

"""TTL-bounded token cache for within-run and GitHub Actions cross-run reuse."""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(slots=True)
class CachedToken:
    token: str
    vendor: str
    solver: str
    expires_at: float


class TokenCache:
    """Simple host+type keyed token cache with safe JSON persistence."""

    def __init__(
        self,
        *,
        path: str | Path = "",
        ttl_sec: float = 90.0,
        persist: bool = False,
    ) -> None:
        self._path = Path(path) if str(path).strip() else None
        self._ttl_sec = max(0.0, float(ttl_sec))
        self._persist = bool(persist and self._path is not None)
        self._entries: dict[str, CachedToken] = {}
        if self._persist:
            self.load()

    @staticmethod
    def make_key(url: str, captcha_type: str = "") -> str:
        host = (urlparse(url or "").netloc or "unknown").casefold()
        ctype = (captcha_type or "any").casefold()
        return f"{host}::{ctype}"

    def _prune(self, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        expired = [k for k, v in self._entries.items() if v.expires_at <= ts]
        for key in expired:
            self._entries.pop(key, None)

    def get(self, url: str, captcha_type: str = "") -> CachedToken | None:
        if self._ttl_sec <= 0:
            return None
        self._prune()
        key = self.make_key(url, captcha_type)
        entry = self._entries.get(key)
        if entry is not None:
            return entry
        return self._entries.get(self.make_key(url, "any"))

    def put(
        self,
        url: str,
        token: str,
        *,
        captcha_type: str = "",
        vendor: str = "",
        solver: str = "",
        ttl_sec: float | None = None,
    ) -> None:
        if not token:
            return
        ttl = self._ttl_sec if ttl_sec is None else max(0.0, float(ttl_sec))
        if ttl <= 0:
            return
        key = self.make_key(url, captcha_type or vendor)
        self._entries[key] = CachedToken(
            token=token,
            vendor=vendor or captcha_type,
            solver=solver,
            expires_at=time.time() + ttl,
        )
        if self._persist:
            self.save()

    def load(self) -> int:
        if self._path is None or not self._path.is_file():
            return 0
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(raw, dict):
            return 0
        loaded = 0
        now = time.time()
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            token = str(item.get("token") or "")
            expires_at = float(item.get("expires_at") or 0.0)
            if not token or expires_at <= now:
                continue
            self._entries[str(key)] = CachedToken(
                token=token,
                vendor=str(item.get("vendor") or ""),
                solver=str(item.get("solver") or ""),
                expires_at=expires_at,
            )
            loaded += 1
        return loaded

    def save(self) -> bool:
        if self._path is None:
            return False
        self._prune()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                key: {
                    "token": entry.token,
                    "vendor": entry.vendor,
                    "solver": entry.solver,
                    "expires_at": entry.expires_at,
                }
                for key, entry in self._entries.items()
            }
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            return True
        except Exception:
            return False