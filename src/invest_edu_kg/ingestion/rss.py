"""Phase 4: batched, checkpointed ingestion of official RSS 2.0 / Atom feeds.

Design:
  - Python stdlib only (xml.etree, email.utils, html) on top of the existing CachedHttpClient.
  - Raw XML is cached at data/cache/rss/<feed_id>_<YYYY-MM-DD>.xml (plus a .meta.json sidecar).
  - One SQLite checkpoint per feed and UTC day: source='rss',
    cursor_or_window_utc='<feed_id>:<YYYY-MM-DD>'. Written as 'running' before the fetch and
    'done'/'failed' right after the feed is processed and committed.
  - Deterministic article ids identical to GDELT: na_<sha1(normalise(url))[:16]>.
  - Existing rows (for example from GDELT) are never overwritten: only an empty
    news_articles.summary is filled, and the RSS Source row is linked via article_sources.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from invest_edu_kg.config import match_trusted_source
from invest_edu_kg.ingestion.base import CachedHttpClient, normalize_url, sha1_hex, sha256_hex
from invest_edu_kg.ingestion.classify import classify_article
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import format_utc, is_canonical_utc, now_utc

CLASSIFIER_RSS = "rss_feed+trusted_sources+multi_keywords_title_summary_v1"
CLASSIFIER_RSS_FALLBACK = "rss_feed+trusted_sources+feed_fallback_v1"
RSS_LICENCE_NOTE = "Official RSS 2.0 feed metadata (title, summary, link); article text belongs to publisher."

DC_NS = "{http://purl.org/dc/elements/1.1/}"
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
ATOM_NS = "{http://www.w3.org/2005/Atom}"


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in ("p", "div", "li", "tr"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def clean_text(raw: str | None, *, max_chars: int | None = None) -> str:
    """Strip HTML tags, decode entities, collapse whitespace; truncate at a word boundary."""
    if not raw:
        return ""
    text = raw
    if "<" in text or "&" in text:
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        except Exception:
            text = re.sub(r"<[^>]+>", " ", text)
        text = unescape(text)
    text = " ".join(text.replace("\xa0", " ").split())
    if max_chars is not None and len(text) > max_chars:
        cut = text[: max_chars - 3]
        if " " in cut:
            cut = cut[: cut.rfind(" ")]
        text = cut.rstrip(" ,;:.") + "..."
    return text


def parse_feed_datetime(raw: str | None) -> str | None:
    """Parse RFC-822 (pubDate) or ISO-8601 (dc:date, published, updated) to YYYY-MM-DDTHH:MM:SSZ.

    Naive timestamps are treated as UTC. Returns None if unparseable.
    """
    text = (raw or "").strip()
    if not text:
        return None
    dt: datetime | None = None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        iso = text
        if iso.endswith(("Z", "z")):
            iso = iso[:-1] + "+00:00"
        # Normalise "+0100" offsets to "+01:00" for fromisoformat on all supported versions.
        iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    out = format_utc(dt)
    return out if is_canonical_utc(out) else None


def canonical_feed_url(url: str) -> str:
    """Collapse repeated slashes in the path (the ECB feed emits 'ecb.europa.eu//press/...')."""
    parts = urlsplit((url or "").strip())
    path = re.sub(r"/{2,}", "/", parts.path)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def article_id_for_url(url: str) -> str:
    return "na_" + sha1_hex(normalize_url(canonical_feed_url(url)))[:16]


@dataclass
class FeedItem:
    title: str
    url: str
    published_at_utc: str | None
    summary: str
    raw_date: str = ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(el: ET.Element, *names: str) -> str:
    """Return text of the first child whose qualified or local name is in names (priority order)."""
    for name in names:
        for child in el:
            if child.tag == name or _local(child.tag) == name:
                text = "".join(child.itertext()).strip()
                if text:
                    return text
                href = child.get("href")
                if href:
                    return href.strip()
    return ""


def _atom_link(el: ET.Element) -> str:
    fallback = ""
    for child in el:
        if child.tag in (f"{ATOM_NS}link", "link"):
            href = (child.get("href") or "").strip()
            rel = child.get("rel") or "alternate"
            if href and rel == "alternate":
                return href
            if href and not fallback:
                fallback = href
            text = (child.text or "").strip()
            if text and not fallback:
                fallback = text
    return fallback


def parse_feed(xml_text: str, *, summary_max_chars: int = 1000) -> list[FeedItem]:
    """Parse an RSS 2.0 or Atom document into FeedItems (CDATA handled by ElementTree)."""
    text = xml_text.lstrip("\ufeff").strip()
    root = ET.fromstring(text)
    items: list[FeedItem] = []
    entries = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    for el in entries:
        is_atom = _local(el.tag) == "entry"
        title = clean_text(_child_text(el, "title"))
        if is_atom:
            url = _atom_link(el)
        else:
            url = _child_text(el, "link") or _child_text(el, "guid")
        url = (url or "").strip()
        raw_date = _child_text(el, "pubDate", f"{DC_NS}date", "date", "published", "updated")
        summary_raw = _child_text(el, "description", "summary", f"{CONTENT_NS}encoded", "encoded", "content")
        summary = clean_text(summary_raw, max_chars=summary_max_chars)
        items.append(
            FeedItem(
                title=title,
                url=url,
                published_at_utc=parse_feed_datetime(raw_date),
                summary=summary,
                raw_date=raw_date,
            )
        )
    return items


# ---------------------------------------------------------------------------
# Cache and fetch
# ---------------------------------------------------------------------------

def rss_cache_path(cache_dir: Path, feed_id: str, day: date) -> Path:
    return cache_dir / "rss" / f"{feed_id}_{day.isoformat()}.xml"


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def fetch_feed_xml(
    client: CachedHttpClient,
    *,
    feed_id: str,
    url: str,
    cache_dir: Path,
    day: date,
    min_delay_sec: float = 2.0,
    reuse_same_day_cache: bool = True,
    force_refresh: bool = False,
) -> tuple[str, str, bool]:
    """Return (xml_text, retrieved_at_utc, from_cache). Raw XML cached on disk."""
    path = rss_cache_path(cache_dir, feed_id, day)
    meta_path = path.with_suffix(".meta.json")
    if reuse_same_day_cache and not force_refresh and path.exists():
        body = path.read_text(encoding="utf-8", errors="replace")
        retrieved = now_utc()
        if meta_path.exists():
            try:
                retrieved = json.loads(meta_path.read_text(encoding="utf-8")).get("retrieved_at_utc") or retrieved
            except Exception:
                pass
        return body, retrieved, True

    # Download through a temporary JSON wrapper path, then store the raw XML.
    tmp_json = path.with_suffix(".download.json")
    resp = client.get_cached(
        source_key="rss",
        url=url,
        cache_path=tmp_json,
        headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5"},
        min_delay_sec=min_delay_sec,
        force_refresh=True,
    )
    body = resp.body
    _write_atomic_bytes(path, body.encode("utf-8"))
    _write_atomic_bytes(
        meta_path,
        json.dumps(
            {
                "feed_id": feed_id,
                "request_url": resp.request_url,
                "retrieved_at_utc": resp.retrieved_at_utc,
                "http_status": resp.http_status,
                "content_type": resp.content_type,
                "sha256": sha256_hex(body),
            },
            indent=2,
        ).encode("utf-8"),
    )
    if tmp_json.exists():
        tmp_json.unlink()
    return body, resp.retrieved_at_utc, False


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def find_existing_article(conn: sqlite3.Connection, url: str) -> str | None:
    """Find an existing article by deterministic id, also trying the http/https scheme variant."""
    canon = canonical_feed_url(url)
    candidates = [canon]
    parts = urlsplit(canon)
    if parts.scheme == "https":
        candidates.append(urlunsplit(("http", parts.netloc, parts.path, parts.query, parts.fragment)))
    elif parts.scheme == "http":
        candidates.append(urlunsplit(("https", parts.netloc, parts.path, parts.query, parts.fragment)))
    for cand in candidates:
        aid = "na_" + sha1_hex(normalize_url(cand))[:16]
        if conn.execute("SELECT 1 FROM news_articles WHERE article_id = ?", (aid,)).fetchone():
            return aid
    return None


def _has_summary_column(conn: sqlite3.Connection) -> bool:
    return "summary" in {str(r[1]) for r in conn.execute("PRAGMA table_info(news_articles)")}


@dataclass
class FeedStats:
    feed_id: str
    status: str = "pending"
    from_cache: bool = False
    items_parsed: int = 0
    stored_new: int = 0
    deduplicated_existing: int = 0
    summaries_enriched_existing: int = 0
    duplicate_within_run: int = 0
    dropped_no_category: int = 0
    dropped_untrusted: int = 0
    dropped_missing_fields: int = 0
    dropped_bad_timestamp: int = 0
    fallback_category_applied: int = 0
    matched_with_summary: int = 0
    new_with_summary: int = 0
    error: str | None = None
    categories: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def process_feed_items(
    conn: sqlite3.Connection,
    items: list[FeedItem],
    *,
    feed: dict[str, Any],
    trusted_config: dict[str, Any],
    categories_config: dict[str, Any],
    retrieved_at_utc: str,
    seen_in_run: set[str] | None = None,
) -> FeedStats:
    """Classify and store feed items. Caller commits."""
    stats = FeedStats(feed_id=str(feed["id"]))
    stats.items_parsed = len(items)
    seen = seen_in_run if seen_in_run is not None else set()
    feed_domain = str(feed.get("domain") or feed.get("url") or "")
    fallback = feed.get("fallback_category") or None
    valid_categories = set((categories_config.get("categories") or {}).keys())
    if fallback is not None and fallback not in valid_categories:
        raise ValueError(f"Feed {feed['id']}: unknown fallback_category {fallback!r}")
    if not _has_summary_column(conn):
        raise RuntimeError("news_articles.summary column missing; run init_db() to migrate.")
    ingested_at = now_utc()

    for item in items:
        if not item.title or not item.url:
            stats.dropped_missing_fields += 1
            continue
        if not item.published_at_utc:
            stats.dropped_bad_timestamp += 1
            continue
        url = canonical_feed_url(item.url)
        trust = match_trusted_source(url, trusted_config) or match_trusted_source(feed_domain, trusted_config)
        if trust is None:
            stats.dropped_untrusted += 1
            continue
        trust_tier, matched_domain = trust

        text = (item.title + " " + item.summary).strip()
        result = classify_article(
            title=text,
            url=url,
            domain=matched_domain,
            trusted_config=trusted_config,
            categories_config=categories_config,
        )
        if result is not None:
            primary = result.primary_category
            categories = list(result.categories)
            terms = list(result.matched_terms)
            terms_by_cat = dict(result.terms_by_category)
            classifier = CLASSIFIER_RSS
        elif fallback is not None:
            primary = str(fallback)
            categories = [primary]
            terms = []
            terms_by_cat = {primary: []}
            classifier = CLASSIFIER_RSS_FALLBACK
            stats.fallback_category_applied += 1
        else:
            stats.dropped_no_category += 1
            continue

        new_id = article_id_for_url(url)
        if new_id in seen:
            stats.duplicate_within_run += 1
            continue
        seen.add(new_id)

        if item.summary:
            stats.matched_with_summary += 1
        for c in categories:
            stats.categories[c] = stats.categories.get(c, 0) + 1

        existing_id = find_existing_article(conn, url)
        url_hash = new_id[3:]
        rss_source_id = f"src_rss_{feed['id']}_{url_hash}"

        if existing_id is not None:
            stats.deduplicated_existing += 1
            if item.summary:
                cur = conn.execute(
                    "UPDATE news_articles SET summary = ? WHERE article_id = ? AND (summary IS NULL OR summary = '')",
                    (item.summary, existing_id),
                )
                if cur.rowcount:
                    stats.summaries_enriched_existing += 1
            article_id = existing_id
        else:
            repo.upsert_news_article(
                conn,
                article_id=new_id,
                title=item.title,
                primary_category=primary,
                categories=categories,
                published_at_utc=item.published_at_utc,
                url=url,
                language="English",
                classifier=classifier,
                classifier_terms=terms,
                terms_by_category=terms_by_cat,
                ingested_at_utc=ingested_at,
            )
            conn.execute(
                "UPDATE news_articles SET summary = ? WHERE article_id = ?",
                (item.summary or None, new_id),
            )
            stats.stored_new += 1
            if item.summary:
                stats.new_with_summary += 1
            article_id = new_id

        repo.upsert_source(
            conn,
            source_id=rss_source_id,
            source_type="news_article",
            publisher=matched_domain,
            trust_tier=trust_tier,
            title=item.title,
            url=url,
            published_at_utc=item.published_at_utc,
            retrieved_at_utc=retrieved_at_utc,
            licence_note=RSS_LICENCE_NOTE,
        )
        repo.link_article_source(conn, article_id, rss_source_id)

    return stats


def ingest_rss_feeds(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    rss_config: dict[str, Any],
    trusted_config: dict[str, Any],
    categories_config: dict[str, Any],
    today: date | None = None,
    force_refresh: bool = False,
    only_feeds: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch, parse, classify and store every enabled feed; checkpoint after each feed."""
    defaults = rss_config.get("defaults") or {}
    min_delay = float(defaults.get("min_delay_sec", 2.0))
    max_chars = int(defaults.get("summary_max_chars", 1000))
    reuse_cache = bool(defaults.get("reuse_same_day_cache", True))
    day = today or datetime.now(UTC).date()

    totals: dict[str, Any] = {"day_utc": day.isoformat(), "feeds": {}}
    seen_in_run: set[str] = set()

    for feed in rss_config.get("feeds") or []:
        feed_id = str(feed["id"])
        if not feed.get("enabled", True):
            continue
        if only_feeds and feed_id not in only_feeds:
            continue
        key = f"{feed_id}:{day.isoformat()}"
        repo.set_checkpoint(conn, source="rss", cursor_or_window_utc=key, status="running")
        conn.commit()
        try:
            xml_text, retrieved, from_cache = fetch_feed_xml(
                client,
                feed_id=feed_id,
                url=str(feed["url"]),
                cache_dir=cache_dir,
                day=day,
                min_delay_sec=min_delay,
                reuse_same_day_cache=reuse_cache,
                force_refresh=force_refresh,
            )
            items = parse_feed(xml_text, summary_max_chars=max_chars)
            stats = process_feed_items(
                conn,
                items,
                feed=feed,
                trusted_config=trusted_config,
                categories_config=categories_config,
                retrieved_at_utc=retrieved,
                seen_in_run=seen_in_run,
            )
            stats.from_cache = from_cache
            stats.status = "done"
            repo.set_checkpoint(conn, source="rss", cursor_or_window_utc=key, status="done")
            conn.commit()
        except Exception as exc:  # keep going with the next feed; record failure
            conn.rollback()
            stats = FeedStats(feed_id=feed_id, status="failed", error=str(exc)[:500])
            repo.set_checkpoint(
                conn, source="rss", cursor_or_window_utc=key, status="failed", error_note=str(exc)[:500]
            )
            conn.commit()
        totals["feeds"][feed_id] = stats.as_dict()

    agg: dict[str, int] = {}
    for fs in totals["feeds"].values():
        for k, v in fs.items():
            if isinstance(v, int) and not isinstance(v, bool):
                agg[k] = agg.get(k, 0) + v
    totals["totals"] = agg
    totals["feeds_done"] = sum(1 for fs in totals["feeds"].values() if fs["status"] == "done")
    totals["feeds_failed"] = sum(1 for fs in totals["feeds"].values() if fs["status"] == "failed")
    return totals
