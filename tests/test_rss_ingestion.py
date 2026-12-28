"""Phase 4: official RSS 2.0 feed ingestion (isolated tmp_path databases; no network)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from invest_edu_kg.config import find_project_root, load_event_categories, load_rss_feeds, load_trusted_sources
from invest_edu_kg.ingestion.base import normalize_url, sha1_hex
from invest_edu_kg.ingestion.rss import (
    article_id_for_url,
    canonical_feed_url,
    clean_text,
    ingest_rss_feeds,
    parse_feed,
    parse_feed_datetime,
)
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import connect, init_db

ROOT = find_project_root()
TRUSTED = load_trusted_sources(ROOT / "config")
CATEGORIES = load_event_categories(ROOT / "config")

RSS_SAMPLE = """\ufeff<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Sample</title>
    <item>
      <title><![CDATA[Fed raises interest rate by 25 basis points]]></title>
      <link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm]]></link>
      <description><![CDATA[<p>The Federal <b>Open Market</b> Committee &amp; Board decided&nbsp;to raise.</p>]]></description>
      <pubDate><![CDATA[Wed, 9 Dec 2026 19:00:00 GMT]]></pubDate>
    </item>
    <item>
      <title>ECB monetary policy statement</title>
      <link>https://www.ecb.europa.eu//press/press_conference/monetary-policy-statement/2026/html/x.en.html</link>
      <pubDate>Thu, 17 Dec 2026 15:45:00 +0100</pubDate>
    </item>
    <item>
      <title>Bitcoin ETF inflows rise</title>
      <link>https://www.coindesk.com/markets/2026/12/20/bitcoin-etf</link>
      <content:encoded><![CDATA[<div>Spot bitcoin <i>ETF</i> inflows climbed.</div>]]></content:encoded>
      <dc:date>2026-12-20T14:30:00+02:00</dc:date>
    </item>
  </channel>
</rss>
"""

ATOM_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom sample</title>
  <entry>
    <title>Gold rises as inflation fears grow</title>
    <link rel="alternate" href="https://www.cnbc.com/2026/12/01/gold-inflation.html"/>
    <summary type="html">&lt;p&gt;Gold prices climbed.&lt;/p&gt;</summary>
    <updated>2026-12-01T10:00:00Z</updated>
  </entry>
</feed>
"""


def test_parse_rss_cdata_html_and_timestamps() -> None:
    items = parse_feed(RSS_SAMPLE)
    assert len(items) == 3
    assert items[0].title == "Fed raises interest rate by 25 basis points"
    assert items[0].summary == "The Federal Open Market Committee & Board decided to raise."
    assert items[0].published_at_utc == "2026-12-09T19:00:00Z"
    # +0100 offset converted to UTC
    assert items[1].published_at_utc == "2026-12-17T14:45:00Z"
    assert items[1].summary == ""
    # content:encoded fallback, +02:00 offset
    assert items[2].summary == "Spot bitcoin ETF inflows climbed."
    assert items[2].published_at_utc == "2026-12-20T12:30:00Z"


def test_parse_atom_entry() -> None:
    items = parse_feed(ATOM_SAMPLE)
    assert len(items) == 1
    assert items[0].url == "https://www.cnbc.com/2026/12/01/gold-inflation.html"
    assert items[0].published_at_utc == "2026-12-01T10:00:00Z"
    assert items[0].summary == "Gold prices climbed."


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Wed, 9 Dec 2026 19:00:00 GMT", "2026-12-09T19:00:00Z"),
        ("Thu, 24 Dec 2026 08:00:00 +0100", "2026-12-24T07:00:00Z"),
        ("Thu, 24 Dec 2026 06:41 GMT", "2026-12-24T06:41:00Z"),
        ("Thu, 24 Dec 2026 23:30:00 -0500", "2026-12-25T04:30:00Z"),
        ("2026-12-20T14:30:00+02:00", "2026-12-20T12:30:00Z"),
        ("2026-12-20T14:30:00Z", "2026-12-20T14:30:00Z"),
        ("2026-12-20T14:30:00", "2026-12-20T14:30:00Z"),
        ("not a date", None),
        ("", None),
    ],
)
def test_parse_feed_datetime(raw: str, expected: str | None) -> None:
    assert parse_feed_datetime(raw) == expected


def test_clean_text_truncates_gracefully() -> None:
    text = clean_text("<p>" + "word " * 400 + "</p>", max_chars=100)
    assert len(text) <= 100
    assert text.endswith("...")
    assert "<" not in text


def test_canonical_url_collapses_double_slash_and_matches_gdelt_id() -> None:
    ecb = "https://www.ecb.europa.eu//press/pr/date/2026/html/ecb.pr1.en.html"
    assert canonical_feed_url(ecb) == "https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.pr1.en.html"
    plain = "https://www.cnbc.com/2026/12/10/cpi.html"
    assert article_id_for_url(plain) == "na_" + sha1_hex(normalize_url(plain))[:16]


class _FakeResponse:
    def __init__(self, body: str) -> None:
        self.body = body
        self.request_url = "https://example.test/feed"
        self.retrieved_at_utc = "2026-12-24T12:00:00Z"
        self.http_status = 200
        self.content_type = "application/rss+xml"
        self.from_cache = False


class _FakeClient:
    def __init__(self, bodies: dict[str, str]) -> None:
        self.bodies = bodies
        self.calls = 0

    def get_cached(self, *, url: str, cache_path: Path, **_: object) -> _FakeResponse:
        self.calls += 1
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text("{}", encoding="utf-8")
        return _FakeResponse(self.bodies[url])


def _rss(items: list[tuple[str, str, str, str]]) -> str:
    body = "".join(
        f"<item><title><![CDATA[{t}]]></title><link>{u}</link>"
        f"<description><![CDATA[{d}]]></description><pubDate>{p}</pubDate></item>"
        for t, u, d, p in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


def _seed_gdelt_article(db: Path, url: str, title: str) -> str:
    aid = "na_" + sha1_hex(normalize_url(url))[:16]
    conn = connect(db)
    try:
        repo.upsert_source(
            conn, source_id="src_gdelt_" + aid[3:], source_type="news_article", publisher="cnbc.com",
            trust_tier=2, title=title, url=url, published_at_utc="2026-12-10T15:00:00Z",
            retrieved_at_utc="2026-12-24T00:00:00Z",
        )
        repo.upsert_news_article(
            conn, article_id=aid, title=title, primary_category="inflation", categories=["inflation"],
            published_at_utc="2026-12-10T15:00:00Z", url=url, language="English",
            classifier="gdelt_query+trusted_sources+multi_keywords_v2", classifier_terms=["inflation"],
            ingested_at_utc="2026-12-24T00:00:00Z",
        )
        repo.link_article_source(conn, aid, "src_gdelt_" + aid[3:])
        conn.commit()
    finally:
        conn.close()
    return aid


def test_ingest_dedup_enrichment_categories_and_checkpoints(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    init_db(db)
    gdelt_url = "https://www.cnbc.com/2026/12/10/cpi-inflation-report-november-2026.html"
    gdelt_id = _seed_gdelt_article(db, gdelt_url, "CPI inflation report November 2026 :")

    fed_url = "https://www.federalreserve.gov/feeds/press_monetary.xml"
    cnbc_url = "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"
    bodies = {
        fed_url: _rss([
            ("Federal Reserve issues FOMC statement",
             "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm",
             "Federal Reserve issues FOMC statement", "Wed, 9 Dec 2026 19:00:00 GMT"),
            ("Minutes of the Board's discount rate meetings on October 19 and October 28, 2026",
             "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261124a.htm",
             "", "Tue, 24 Nov 2026 19:00:00 GMT"),
        ]),
        cnbc_url: _rss([
            ("U.S. consumer prices dip in November, but annual rate still 3.7%", gdelt_url,
             "Consumer prices fell in November.", "Thu, 10 Dec 2026 22:57:00 GMT"),
            ("European Central Bank follows Fed with rate hike after surprise UK hold",
             "https://www.cnbc.com/2026/12/17/ecb-rate-hike.html",
             "The ECB raised rates as inflation stayed high.", "Thu, 17 Dec 2026 15:09:00 GMT"),
            ("Christmas tree indicator points to cautious consumer spending",
             "https://www.cnbc.com/2026/12/22/christmas-tree.html",
             "Shoppers are cautious.", "Tue, 22 Dec 2026 15:27:00 GMT"),
        ]),
    }
    cfg = {
        "defaults": {"min_delay_sec": 0},
        "feeds": [
            {"id": "fed_monetary_policy", "url": fed_url, "domain": "federalreserve.gov", "trust_tier": 1,
             "fallback_category": "central_banks_rates", "enabled": True},
            {"id": "cnbc_economy", "url": cnbc_url, "domain": "cnbc.com", "trust_tier": 2,
             "fallback_category": None, "enabled": True},
            {"id": "disabled", "url": "https://example.test/none", "domain": "cnbc.com", "enabled": False},
        ],
    }
    client = _FakeClient(bodies)
    conn = connect(db)
    try:
        out = ingest_rss_feeds(
            conn, client, tmp_path / "cache", rss_config=cfg, trusted_config=TRUSTED,
            categories_config=CATEGORIES, today=date(2026, 12, 24),
        )
        assert out["feeds_done"] == 2 and out["feeds_failed"] == 0
        assert "disabled" not in out["feeds"]
        fed = out["feeds"]["fed_monetary_policy"]
        assert fed["items_parsed"] == 2 and fed["stored_new"] == 2
        assert fed["fallback_category_applied"] == 1  # discount-rate minutes match no keyword

        cnbc = out["feeds"]["cnbc_economy"]
        assert cnbc["items_parsed"] == 3
        assert cnbc["deduplicated_existing"] == 1
        assert cnbc["summaries_enriched_existing"] == 1
        assert cnbc["stored_new"] == 1
        assert cnbc["dropped_no_category"] == 1

        # Existing GDELT row preserved, summary enriched.
        row = conn.execute("SELECT * FROM news_articles WHERE article_id = ?", (gdelt_id,)).fetchone()
        assert row["title"] == "CPI inflation report November 2026 :"
        assert row["classifier"] == "gdelt_query+trusted_sources+multi_keywords_v2"
        assert row["published_at_utc"] == "2026-12-10T15:00:00Z"
        assert row["summary"] == "Consumer prices fell in November."

        # Multi-label categories from title + summary.
        ecb_id = article_id_for_url("https://www.cnbc.com/2026/12/17/ecb-rate-hike.html")
        cats = {r[0] for r in conn.execute("SELECT category FROM article_categories WHERE article_id = ?", (ecb_id,))}
        assert {"central_banks_rates", "inflation"} <= cats

        fb = conn.execute(
            "SELECT classifier, primary_category, summary FROM news_articles WHERE url LIKE '%monetary20261124a%'"
        ).fetchone()
        assert fb["classifier"] == "rss_feed+trusted_sources+feed_fallback_v1"
        assert fb["primary_category"] == "central_banks_rates"

        cps = conn.execute(
            "SELECT cursor_or_window_utc, status FROM ingestion_checkpoints WHERE source = 'rss' ORDER BY 1"
        ).fetchall()
        assert [(r[0], r[1]) for r in cps] == [
            ("cnbc_economy:2026-12-24", "done"),
            ("fed_monetary_policy:2026-12-24", "done"),
        ]
        assert (tmp_path / "cache" / "rss" / "fed_monetary_policy_2026-12-24.xml").exists()

        # Same-day re-run uses the raw XML cache and is idempotent.
        before = conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0]
        calls = client.calls
        out2 = ingest_rss_feeds(
            conn, client, tmp_path / "cache", rss_config=cfg, trusted_config=TRUSTED,
            categories_config=CATEGORIES, today=date(2026, 12, 24),
        )
        assert client.calls == calls
        assert all(f["from_cache"] for f in out2["feeds"].values())
        assert conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0] == before
        assert out2["feeds"]["cnbc_economy"]["stored_new"] == 0
    finally:
        conn.close()


def test_failed_feed_records_failed_checkpoint(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    init_db(db)
    cfg = {"defaults": {}, "feeds": [{"id": "bad", "url": "https://example.test/bad", "domain": "cnbc.com"}]}

    class _Boom:
        def get_cached(self, **_: object) -> None:
            raise RuntimeError("HTTP 429")

    conn = connect(db)
    try:
        out = ingest_rss_feeds(
            conn, _Boom(), tmp_path / "cache", rss_config=cfg, trusted_config=TRUSTED,
            categories_config=CATEGORIES, today=date(2026, 12, 24),
        )
        assert out["feeds_failed"] == 1
        st = conn.execute(
            "SELECT status, error_note FROM ingestion_checkpoints WHERE source='rss' AND cursor_or_window_utc='bad:2026-12-24'"
        ).fetchone()
        assert st["status"] == "failed" and "429" in st["error_note"]
    finally:
        conn.close()


def test_migration_adds_summary_to_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = connect(db)
    conn.execute(
        """CREATE TABLE news_articles (article_id TEXT PRIMARY KEY, title TEXT NOT NULL,
        primary_category TEXT NOT NULL, published_at_utc TEXT NOT NULL, occurred_at_utc TEXT,
        language TEXT, source_country TEXT, url TEXT NOT NULL, classifier TEXT NOT NULL,
        classifier_terms TEXT, ingested_at_utc TEXT NOT NULL)"""
    )
    conn.execute(
        "INSERT INTO news_articles VALUES ('na_x','t','inflation','2026-01-01T00:00:00Z',NULL,NULL,NULL,'u','c',NULL,'2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    init_db(db)
    conn = connect(db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(news_articles)")}
        assert "summary" in cols
        assert conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0] == 1
    finally:
        conn.close()


def test_rss_config_registry() -> None:
    cfg = load_rss_feeds(ROOT / "config")
    ids = [f["id"] for f in cfg["feeds"]]
    assert ids == ["fed_monetary_policy", "ecb_press", "cnbc_economy", "cnbc_finance", "coindesk"]
    for f in cfg["feeds"]:
        from invest_edu_kg.config import match_trusted_source
        m = match_trusted_source(f["domain"], TRUSTED)
        assert m is not None and m[0] == f["trust_tier"]
