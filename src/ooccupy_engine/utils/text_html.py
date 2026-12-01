"""HTML → clean text and link extraction helpers."""

from __future__ import annotations

import html as html_module
import re
from urllib.parse import urljoin

try:
    from ..config import logger
except (ImportError, ValueError):
    import logging
    logger = logging.getLogger(__name__)

try:
    from selectolax.parser import HTMLParser as SelectolaxHTMLParser
except ImportError:  # pragma: no cover - minimal offline environment
    SelectolaxHTMLParser = None  # type: ignore[assignment,misc]

try:
    from .constants import HIDDEN_HTML_TAGS, WHITESPACE_PATTERN
except ImportError:
    from constants import HIDDEN_HTML_TAGS, WHITESPACE_PATTERN  # type: ignore

_LINK_HREF_PATTERN = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_INVALID_LINK_PREFIXES = ("#", "javascript:", "mailto:", "tel:")


# ── public helpers ──────────────────────────────────────────────────────────
def clean_html(value: str | None) -> str:
    """Remove active/hidden HTML and return entity-decoded, whitespace-normalized text."""
    if not value:
        return ""
    try:
        if SelectolaxHTMLParser is not None:
            parser = SelectolaxHTMLParser(value)
            for node in parser.css(", ".join(sorted(HIDDEN_HTML_TAGS))):
                node.decompose()
            text = parser.body.text(separator=" ", strip=True) if parser.body else parser.text()
        else:
            text = _stdlib_text_extract(value)
    except Exception:
        logger.exception("HTML parsing failed; falling back to raw text")
        text = value

    text = html_module.unescape(text)
    text = text.replace("\u00a0", " ").replace("\u200b", " ")
    return WHITESPACE_PATTERN.sub(" ", text).strip()


def extract_links(html: str, *, base_url: str | None = None) -> list[str]:
    """Extract absolute (or base-resolved) ``href`` values from an HTML document."""
    if not html:
        return []
    try:
        if SelectolaxHTMLParser is not None:
            parser = SelectolaxHTMLParser(html)
            raw = [n.attributes.get("href", "") for n in parser.css("a[href]")]
        else:
            raw = _LINK_HREF_PATTERN.findall(html)
    except Exception:
        logger.exception("Link extraction failed; returning empty list")
        return []

    result: list[str] = []
    for link in raw:
        link = (link or "").strip()
        if not link or link.startswith(_INVALID_LINK_PREFIXES):
            continue
        if base_url and not link.startswith(("http://", "https://")):
            try:
                link = urljoin(base_url, link)
            except ValueError:
                logger.warning("Could not join base_url %r with link %r", base_url, link)
                continue
        result.append(link)
    return result


# ── internal fallback (no selectolax) ───────────────────────────────────────
def _stdlib_text_extract(value: str) -> str:
    from html.parser import HTMLParser as StdHTMLParser

    class _TextExtractor(StdHTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self.hidden_depth = 0

        def handle_starttag(self, tag, attrs):  # noqa: D401
            if tag.lower() in HIDDEN_HTML_TAGS:
                self.hidden_depth += 1

        def handle_endtag(self, tag):
            if tag.lower() in HIDDEN_HTML_TAGS and self.hidden_depth:
                self.hidden_depth -= 1

        def handle_data(self, data):
            if not self.hidden_depth:
                self.parts.append(data)

    extractor = _TextExtractor()
    extractor.feed(value)
    return " ".join(extractor.parts)


# ── self-test ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    sample = "<html><body><p>Hello&nbsp;<b>World</b></p><script>bad()</script></body></html>"
    assert clean_html(sample) == "Hello World"
    assert clean_html(None) == ""
    links = extract_links(
        '<a href="/a">A</a><a href="https://x.com/b">B</a><a href="#frag">C</a>',
        base_url="https://example.com/root",
    )
    assert links == ["https://example.com/a", "https://x.com/b"], links
    print("text_html: all self-tests passed")