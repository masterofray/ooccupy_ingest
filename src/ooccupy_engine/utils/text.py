"""URL, HTML, and text normalization helpers used by every source adapter."""

from __future__ import annotations

import hashlib
import html as html_module
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    from selectolax.parser import HTMLParser as SelectolaxHTMLParser
except ImportError:  # pragma: no cover - only used in minimal/offline development environments
    SelectolaxHTMLParser = None  # type: ignore[assignment,misc]

_TRACKING_KEYS = {"ref", "source", "gh_jid", "fbclid"}
_LEGAL_SUFFIX = re.compile(
    r"(?:\s*,?\s+)(?:incorporated|inc|limited|ltd|llc|l\.l\.c|corp|corporation|"
    r"plc|gmbh|sarl|pte|pty|llp|lp)\.?\s*$",
    re.IGNORECASE,
)
_PUNCTUATION = re.compile(r"[^a-z0-9+#]+")
_WHITESPACE = re.compile(r"\s+")
_SECRET_QUERY_VALUE = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|secret|client_secret|key)=)[^&#\s]+"
)


def canonicalize_url(url: str) -> str:
    """Normalize a URL and remove common tracking parameters without changing its path case."""
    value = url.strip()
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"Expected an absolute HTTP(S) URL, got {url!r}")
    if parts.username or parts.password:
        raise ValueError("URLs containing embedded credentials are not accepted")

    hostname = parts.hostname.lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL {url!r}") from exc
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = hostname if port is None or default_port else f"{hostname}:{port}"

    query_items = [
        (key, item)
        for key, item in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_KEYS
    ]
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query_items, doseq=True), ""))


def stable_job_id(canonical_url: str) -> str:
    """Return the first 32 hexadecimal characters of SHA-256 for a canonical URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:32]


def clean_html(value: str | None) -> str:
    """Remove active/hidden HTML and return entity-decoded, whitespace-normalized text.

    selectolax is the production parser. A stdlib fallback keeps the utility testable in
    deliberately minimal offline environments before dependencies have been installed.
    """
    if not value:
        return ""
    if SelectolaxHTMLParser is not None:
        parser = SelectolaxHTMLParser(value)
        for node in parser.css("script, style, noscript, template"):
            node.decompose()
        text = parser.body.text(separator=" ", strip=True) if parser.body else parser.text()
    else:
        from html.parser import HTMLParser as StdHTMLParser

        class TextExtractor(StdHTMLParser):
            def __init__(self) -> None:
                super().__init__(convert_charrefs=True)
                self.parts: list[str] = list()
                self.hidden_depth = 0

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                if tag.lower() in {"script", "style", "noscript", "template"}:
                    self.hidden_depth += 1

            def handle_endtag(self, tag: str) -> None:
                if tag.lower() in {"script", "style", "noscript", "template"} and self.hidden_depth:
                    self.hidden_depth -= 1

            def handle_data(self, data: str) -> None:
                if not self.hidden_depth:
                    self.parts.append(data)

        fallback = TextExtractor()
        fallback.feed(value)
        text = " ".join(fallback.parts)
    text = html_module.unescape(text)
    text = text.replace("\u00a0", " ").replace("\u200b", " ")
    return _WHITESPACE.sub(" ", text).strip()


def normalize_company(company: str) -> str:
    """Create a case-folded company key, removing legal suffixes only at the end."""
    value = company.casefold().strip()
    while True:
        stripped = _LEGAL_SUFFIX.sub("", value).strip()
        if stripped == value:
            break
        value = stripped
    value = _PUNCTUATION.sub(" ", value)
    return _WHITESPACE.sub(" ", value).strip()


def normalize_title(title: str) -> str:
    """Create a stable title key while retaining useful technical symbols such as C++ and C#."""
    value = title.casefold().strip()
    value = _PUNCTUATION.sub(" ", value)
    return _WHITESPACE.sub(" ", value).strip()


def redact_secrets(value: str, *, limit: int = 500) -> str:
    """Redact common API-token query parameters before writing error text to logs/artifacts."""
    return _SECRET_QUERY_VALUE.sub(r"\1[REDACTED]", value)[:limit]
