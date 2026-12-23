#!/usr/bin/env python3

from __future__ import annotations
"""RSS / Atom / feedparser-backed parser."""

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

try:
    import feedparser
except ImportError:  # JSON-only pipelines should not fail to import without this optional parser.
    feedparser = None  # type: ignore[assignment]
from datetime        import UTC
from typing          import Any
from collections.abc import Mapping
from urllib.parse    import urljoin
from email.utils     import parsedate_to_datetime
from xml.etree import ElementTree
from ..core          import RawJob
from ..utils         import clean_html
from ..configs       import logger, SourceConfig
from .parse_helpers  import _string, _iso_date
from .metadata       import _source_attribution_meta


def _rss_published(entry: Mapping[str, Any]) -> str | None:
    """Return an ISO date string from common RSS date keys."""
    try:
        for key in ("published", "updated", "created"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                try:
                    parsed = parsedate_to_datetime(value)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    return parsed.astimezone(UTC).isoformat()
                except (TypeError, ValueError, OverflowError) as exc:
                    logger.debug("_rss_published date parse fallback: %s", exc)
                    return _iso_date(value)
        return None
    except Exception as exc:
        logger.debug("_rss_published failed: %s", exc)
        return None


def _extract_company_from_title(title: str) -> str | None:
    """Try to extract a company name from a job title like `Dev at Acme` or `Acme: Dev`."""
    try:
        if not isinstance(title, str):
            return None
        if ":" in title:
            prefix = title.split(":", 1)[0].strip()
            if 2 <= len(prefix) <= 80:
                return prefix
        lowered = title.casefold()
        if " at " in lowered:
            candidate = title[lowered.rfind(" at ") + 4:].strip()
            if 2 <= len(candidate) <= 80:
                return candidate
        return None
    except Exception as exc:
        logger.debug("_extract_company_from_title failed: %s", exc)
        return None


def _stdlib_rss_entries(content: bytes) -> tuple[list[dict[str, Any]], bool]:
    """Small RSS/Atom fallback used when the optional feedparser wheel is absent."""
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return [], True

    def child_text(node: ElementTree.Element, *names: str) -> str | None:
        for child in list(node):
            local = child.tag.rsplit("}", 1)[-1].split(":")[-1].casefold()
            if local in names and child.text and child.text.strip():
                return child.text.strip()
        return None

    entries: list[dict[str, Any]] = []
    for node in root.iter():
        local = node.tag.rsplit("}", 1)[-1].split(":")[-1].casefold()
        if local not in {"item", "entry"}:
            continue
        link = None
        for child in list(node):
            child_name = child.tag.rsplit("}", 1)[-1].split(":")[-1].casefold()
            if child_name == "link":
                link = child.attrib.get("href") or (child.text.strip() if child.text else None)
                if link:
                    break
        tags = []
        for child in list(node):
            if child.tag.rsplit("}", 1)[-1].split(":")[-1].casefold() == "category":
                term = child.attrib.get("term") or child.text
                if term:
                    tags.append({"term": term.strip()})
        description = child_text(node, "summary", "description", "encoded", "content")
        author = child_text(node, "author", "creator")
        entries.append({
            "title": child_text(node, "title"),
            "link": link,
            "summary": description,
            "description": description,
            "published": child_text(node, "published", "pubdate", "date"),
            "updated": child_text(node, "updated"),
            "author": author,
            "dc_creator": author,
            "tags": tags,
        })
    return entries, False


def parse_rss(content: bytes, source: SourceConfig) -> list[RawJob]:
    """Parse RSS 2.0, Atom 1.0, RSS 1.0 and supported feedparser extensions."""
    logger.debug("parse_rss start source=%s bytes=%d", source.name, len(content or b""))
    try:
        if feedparser is not None:
            feed = feedparser.parse(content)
            entries = list(feed.entries)
            malformed = bool(getattr(feed, "bozo", False))
        else:
            entries, malformed = _stdlib_rss_entries(content)
        jobs: list[RawJob] = list()

        for entry in entries:
            try:
                title = _string(entry.get("title"))
                url   = _string(entry.get("link"))
                if not title or not url:
                    continue
                author        = _string(entry.get("author")) or _string(entry.get("dc_creator"))
                content_list  = entry.get("content", list())
                content_value = (
                    content_list[0].get("value")
                    if isinstance(content_list, list) and content_list and isinstance(content_list[0], Mapping)
                    else None)
                description = entry.get("summary") or content_value or entry.get("description")
                categories  = [
                    str(item.get("term")) for item in entry.get("tags", list())
                    if isinstance(item, Mapping) and item.get("term")
                ]
                resolved = urljoin(source.url, url)
                jobs.append(RawJob(
                    title        = title,
                    company      = author or _extract_company_from_title(title) or source.company_name,
                    url          = resolved,
                    apply_url    = _string(entry.get("apply_url")) or _string(entry.get("application_link")),
                    description  = clean_html(description if isinstance(description, str) else None),
                    source       = source.name,
                    published_at = _rss_published(entry),
                    location     = _string(entry.get("location")),
                    raw_meta     = {
                        "categories"          : categories,
                        "author"              : author,
                        "source_payload_keys" : sorted(str(key) for key in entry.keys()),
                        "ooccupy_source"      : _source_attribution_meta(source),
                    }))
            except Exception as exc:
                logger.debug("parse_rss skipped one entry for %s: %s", source.name, exc)
                continue

        if malformed:
            logger.warning("Feed parser reported malformed XML", extra = {"source": source.name})
        logger.debug("parse_rss done source=%s items=%d", source.name, len(jobs))
        return jobs
    except Exception as exc:
        logger.debug("parse_rss failed for %s: %s", getattr(source, "name", "?"), exc)
        return list()

# -----------------------------------------------------------
# Local test drive. Run as:  python -m scrapers.rss_parsers
if __name__ == "__main__":
# -----------------------------------------------------------
    from types import SimpleNamespace

    sample_source = SimpleNamespace(
        name                   = "sample_rss",
        url                    = "https://jobs.example.test",
        company_name           = "Fallback Corp",
        source_group           = "feeds",
        category               = "jobs",
        remote_scope           = "global",
        attribution_name       = "Sample RSS",
        attribution_url        = "https://jobs.example.test/rss",
        attribution_required   = False,
        policy_url             = None,
        policy_status          = None,
        usage_scope            = None,
        redistribution_allowed = None)

    sample_feed = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Sample Engineering Feed</title>
    <link>https://jobs.example.test</link>
    <item>
      <title>Backend Engineer at Nusantara Cloud</title>
      <link>/jobs/backend-engineer</link>
      <description>&lt;p&gt;Build &lt;b&gt;distributed&lt;/b&gt; APIs.&lt;/p&gt;</description>
      <pubDate>Tue, 01 Dec 2026 05:00:00 GMT</pubDate>
      <category>python</category>
      <category>remote</category>
    </item>
    <item>
      <title>Awan Data: Staff Data Engineer</title>
      <link>https://jobs.example.test/jobs/staff-data</link>
      <description>&lt;p&gt;Streaming pipelines &amp;amp; lakehouse.&lt;/p&gt;</description>
      <pubDate>2026-12-01T10:30:00+08:00</pubDate>
      <category>data</category>
    </item>
    <item>
      <title>Broken Entry Without Link</title>
    </item>
  </channel>
</rss>"""

    parsed_jobs = parse_rss(sample_feed, sample_source)
    logger.debug(f"Parsed jobs count : {len(parsed_jobs)}\n")

    for idx, job in enumerate(parsed_jobs, start=1):
        logger.debug(f"--- Job #{idx} ---")
        logger.debug("  Title        :", job.title)
        logger.debug("  Company      :", job.company)
        logger.debug("  URL          :", job.url)
        logger.debug("  Published At :", job.published_at)
        logger.debug("  Categories   :", job.raw_meta.get("categories"))
        logger.debug("  Description  :", job.description)
