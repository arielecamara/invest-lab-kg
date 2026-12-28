# invest-edu-kg — Data Audit (Phase 4 Official RSS 2.0 Feed Ingestion)

- **Audit date (UTC):** `2026-12-24` (verified at about `21:35Z`, 22:35 Europe/Amsterdam)
- **Schema version:** `1.1`. Phase 4 adds one nullable column, `news_articles.summary`, and an optional `summary` property on `NewsArticle` nodes. Labels, relations, and deterministic IDs are unchanged.
- **Database:** `data/sqlite/invest_edu.db` (SQLite WAL mode, strict `YYYY-MM-DDTHH:MM:SSZ` UTC CHECK constraints; opened read-only at serving time)
- **Embedded KG:** `data/graph/kg.json` (deterministic `networkx.MultiDiGraph`, node-link JSON, `schema_version` `1.1`)
- **Neo4j export:** `data/exports/neo4j/` (8 CSVs + `import.cypher` + `manifest.json`, schema `1.1`)
- **Personal data / secrets:** None. All config, code, graph labels, and documentation are in English.
- **Supersedes:** the previous audit (commit `e7b2f15`, 1,347 GDELT articles, after the resume of pending GDELT slices).

All counts below were verified by read-only queries on the SQLite database and by reading `kg.json` and the Neo4j export files. The database was not wiped or recreated. A pre-write safety copy was taken with the SQLite backup API: `data/backups/invest_edu_before_rss_20261224.db` (integrity check `ok`; 1,347 articles, 656 macro observations, 975 macro links). The previous graph was copied to `data/backups/kg_before_rss_20261224.json`.

## 0. Before vs After

"Before" is the state committed in `e7b2f15`. "After" is the current verified state, after one live run of the 5 approved official RSS feeds (`.venv/bin/python -m invest_edu_kg ingest-rss`), re-linking, graph rebuild, and Neo4j export.

| Metric | Before (`e7b2f15`) | After (Phase 4 RSS) |
|---|---:|---:|
| `news_articles` | 1,347 | **1,412** (+65 net-new RSS articles) |
| `article_categories` | 1,615 | **1,704** |
| Multi-category articles | 230 | **253** |
| Articles with non-empty `summary` | 0 (column did not exist) | **51** (50 new RSS articles + 1 enriched GDELT article) |
| December 1–24, 2026 articles | 7 | **59** |
| November 2026 articles | 6 | **9** |
| `article_sources` | 1,347 | **1,413** |
| `sources` | 1,350 | **1,416** (+66 RSS source rows: 65 new articles + 1 existing article) |
| `macro_observations` | 656 | **656** (preserved) |
| `article_movement_links` | 885 | **938** (+53) |
| `article_movement_links` `in_window` 1 / 0 | 452 / 433 | **476 / 462** |
| `macro_movement_links` | 975 | **975** (preserved, identical rows) |
| Movements linked to news (of 105) | 91 | **96** |
| Movements linked to news or macro (of 105) | 105 | **105** |
| Future-leakage violations (news and macro) | 0 | **0** |
| `prices` / `price_movements` | 617 / 105 | **617 / 105** (unchanged) |
| RSS checkpoints (`source = 'rss'`) | 0 | **5 `done`**, 0 `failed` |
| `kg.json` nodes | 3,460 | **3,591** |
| `kg.json` edges | 3,968 | **4,087** |
| Neo4j `nodes_NewsArticle.csv` rows | 1,347 | **1,412** |
| Neo4j `rels_ASSOCIATED_WITH.csv` rows | 1,860 | **1,913** |
| Neo4j `rels_CITED_IN.csv` rows | 2,003 | **2,069** |

Preservation check against the backup: all 1,347 pre-existing `news_articles` rows are byte-identical on their original columns (the only change is the filled `summary` on 1 existing row); all pre-existing `article_categories`, `sources`, `prices`, `price_movements`, and `macro_observations` rows are unchanged; all 885 previous `article_movement_links` are still present after the rebuild; `macro_movement_links` is identical (975 rows).

---

## 1. Price Coverage per Asset (`prices`)

Unchanged by Phase 4.

| Asset | Source ID | Rows | Date Range (UTC) | Min Price (USD) | Max Price (USD) | Notes |
|---|---|---:|---|---:|---:|---|
| `BTC` (Bitcoin) | `src_coingecko` | 365 | `2025-12-25T23:59:59Z` .. `2026-12-24T23:59:59Z` | 43,042.39 | 96,898.76 | CoinGecko daily close normalised to `23:59:59Z`. |
| `XAU` (Gold) | `yahoo_finance_gc_f` | 252 | `2025-12-24T23:59:59Z` .. `2026-12-24T23:59:59Z` | 3,515.40 | 5,318.40 | Primary Gold feed: Yahoo Finance Gold Futures (`GC=F`) (Decision 7), with CoinGecko `pax-gold` as automatic fallback. |
| **Total** | — | **617** | — | — | — | — |

---

## 2. Detected `PriceMovement` Rows (`price_movements`)

Rule `daily_close_to_close_abs_return_v1` (Decision 5: `>= 1.5%` for `XAU`, `>= 5.0%` for `BTC`). Unchanged.

| Asset | Threshold | Total Movements | Up | Down |
|---|---:|---:|---:|---:|
| `BTC` | 5.0% | 24 | 13 | 11 |
| `XAU` | 1.5% | 81 | 43 | 38 |
| **Total** | — | **105** | **56** | **49** |

---

## 3. Phase 4 RSS Ingestion

Registry: `config/rss_feeds.yaml` (5 approved free official RSS 2.0 feeds). Module: `src/invest_edu_kg/ingestion/rss.py` (Python stdlib XML/HTML/date parsing, no new dependencies). CLI: `ingest-rss` or `ingest --source rss`; `ingest --source all` also includes RSS.

Behaviour:
- **Timestamps:** RFC-822 `pubDate` and ISO-8601 `dc:date` / `published` / `updated` are converted to strict UTC `YYYY-MM-DDTHH:MM:SSZ` (offsets such as `+0100` are applied; naive values are treated as UTC). 0 stored rows have a non-canonical timestamp.
- **Summaries:** `<description>`, `<summary>` or `<content:encoded>` is stripped of HTML, entity-decoded, whitespace-collapsed, and truncated at 1,000 characters on a word boundary.
- **Deduplication:** deterministic id `na_<sha1(normalise(url))[:16]>`, the same rule as GDELT. Repeated slashes in the path are collapsed first (the ECB feed emits `ecb.europa.eu//press/...`), and the `http`/`https` scheme variant is also checked. An existing row is never overwritten: only an empty `summary` is filled, and the RSS `Source` row (`src_rss_<feed_id>_<hash>`) is linked through `article_sources`.
- **Categories:** the existing deterministic multi-label classifier with `config/event_categories.yaml`, matched against `title + " " + summary`. Items from Tier 2/3 feeds that match no category are dropped (same rule as GDELT).
- **Tier 1 fallback:** `fed_monetary_policy` and `ecb_press` set `fallback_category: central_banks_rates`. It is applied only when `title + summary` matches no category keyword; such rows get `classifier = rss_feed+trusted_sources+feed_fallback_v1`. Keyword-classified RSS rows get `rss_feed+trusted_sources+multi_keywords_title_summary_v1`.
- **Cache and checkpoints:** raw XML is cached at `data/cache/rss/<feed_id>_<YYYY-MM-DD>.xml` with a `.meta.json` sidecar; a same-day re-run reuses the cache. One checkpoint per feed and UTC day (`source = 'rss'`, `cursor_or_window_utc = '<feed_id>:<YYYY-MM-DD>'`) is written as `running` before the fetch and `done`/`failed` right after that feed is committed. A failed feed does not stop the others.

### Per-Feed Results (live run, `2026-12-24`)

| Feed | Tier | Items Parsed | Feed Date Range (UTC) | Stored (matched) | Net-New | Deduplicated vs Existing | Existing Summaries Enriched | Dropped (no category) | Fallback Category Applied | Stored with Non-Empty `summary` | Article Links from Stored Items |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Federal Reserve Monetary Policy (`fed_monetary_policy`) | 1 | 15 | `2026-07-09T19:00:00Z` .. `2026-12-09T19:00:00Z` | 15 | 15 | 0 | 0 | 0 | 7 | 15 | 11 |
| ECB Press Releases (`ecb_press`) | 1 | 15 | `2026-12-04T08:15:00Z` .. `2026-12-24T07:00:00Z` | 15 | 15 | 0 | 0 | 0 | 6 | 0 (feed has no `<description>`) | 13 |
| CNBC Economy (`cnbc_economy`) | 2 | 30 | `2026-12-07T00:52:54Z` .. `2026-12-24T06:41:17Z` | 17 | 16 | 1 | 1 | 13 | 0 | 17 | 16 |
| CNBC Finance (`cnbc_finance`) | 2 | 30 | `2026-12-09T02:19:47Z` .. `2026-12-24T16:34:28Z` | 15 | 15 | 0 | 0 | 15 | 0 | 15 | 12 |
| CoinDesk Official RSS (`coindesk`) | 3 | 15 | `2026-12-22T13:42:49Z` .. `2026-12-24T13:17:43Z` | 4 | 4 | 0 | 0 | 11 | 0 | 4 | 3 |
| **Total** | — | **105** | — | **66** | **65** | **1** | **1** | **39** | **13** | **51** | **55** |

- The single deduplicated item is the CNBC Economy article `https://www.cnbc.com/2026/12/10/cpi-inflation-report-november-2026.html`, already stored from GDELT as `na_1e28aa776a0aa7d6`. Its empty `summary` was filled from the RSS description; its title, categories, classifier, and timestamp were left unchanged.
- No item was dropped for an untrusted domain, missing fields, or a bad timestamp. No item was duplicated within the run.
- "Article Links from Stored Items" counts links of articles that carry that feed's RSS source. The column sums to 55 because it includes the 2 links of the enriched GDELT article, which already existed before Phase 4. The rebuild added **53** new links, all on the 65 net-new RSS articles.
- RSS checkpoints: `fed_monetary_policy:2026-12-24`, `ecb_press:2026-12-24`, `cnbc_economy:2026-12-24`, `cnbc_finance:2026-12-24`, `coindesk:2026-12-24`, all `done` (written `21:32:09Z` .. `21:32:18Z`, 22:32 Europe/Amsterdam). No HTTP 429 or other errors occurred.
- RSS feeds only expose their most recent items (about 2 days for CoinDesk, about 2–3 weeks for CNBC, December for the ECB, July–December for the Fed). They improve recent coverage but cannot backfill the whole 12-month window.

### Classifier Notes

- **`reserve` keyword:** `etfs_institutional` lists `reserve` as an include keyword, so Federal Reserve titles also match `etfs_institutional` (8 Fed RSS articles carry both `central_banks_rates` and `etfs_institutional`). This is existing classifier behaviour, left unchanged; it is a candidate for a keyword review.
- **Plural forms:** short keywords are matched on word boundaries, so `ETFs` does not match `etf` (for example a CNBC Finance article about "fixed income ETFs" was dropped).
- **Fallback rows:** the 13 fallback rows are official releases whose titles contain none of the category keywords, for example "Minutes of the Federal Open Market Committee, ..." and several ECB interviews and speeches.

---

## 4. `NewsArticle` Rows (GDELT DOC 2.0 + RSS)

- **Total `news_articles` rows:** **1,412** (before: 1,347)
- **By classifier:** `gdelt_query+trusted_sources+multi_keywords_v2`: 1,347; `rss_feed+trusted_sources+multi_keywords_title_summary_v1`: 52; `rss_feed+trusted_sources+feed_fallback_v1`: 13.
- **Total `article_categories` rows:** **1,704** (before: 1,615)
- **Published timestamp range (UTC):** `2025-12-24T10:00:00Z` .. `2026-12-24T07:00:00Z` (before: .. `2026-12-23T14:30:00Z`)
- **Multi-category articles:** **253** (214 with 2 categories, 39 with 3); 1,159 have exactly 1 category.
- **Articles with non-empty `summary`:** **51**
- **`article_sources` rows:** 1,413

### Breakdown by Category

| Category Key | Primary Category Count | Multi-Label Count (`article_categories`) |
|---|---:|---:|
| `central_banks_rates` | 499 (before: 459) | 636 (before: 584) |
| `etfs_institutional` | 272 (before: 258) | 282 (before: 268) |
| `geopolitics` | 232 (before: 231) | 286 (before: 284) |
| `inflation` | 190 (before: 187) | 278 (before: 264) |
| `crypto_regulation` | 165 (before: 161) | 168 (before: 164) |
| `hacks_incidents` | 54 (before: 51) | 54 (before: 51) |
| **Total** | **1,412** | **1,704** |

### Articles by Publication Month (UTC)

| Month | 2025-12 | 2026-01 | 2026-02 | 2026-03 | 2026-04 | 2026-05 | 2026-06 | 2026-07 | 2026-08 | 2026-09 | 2026-10 | 2026-11 | 2026-12 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Before (`e7b2f15`) | 18 | 126 | 92 | 190 | 151 | 144 | 170 | 153 | 137 | 101 | 52 | 6 | 7 |
| **After (current)** | **18** | **126** | **92** | **190** | **151** | **144** | **170** | **156** | **139** | **103** | **55** | **9** | **59** |

**December 1–24, 2026:** **59** articles (before: 7). Of the 65 new RSS articles, 52 are dated December 1–24, 2026, 3 are dated November 2026, and 10 are dated July–October 2026 (Federal Reserve releases).

### Multi-Label Articles by Category and Month (UTC, current)

| Category | 2025-12 | 2026-01 | 2026-02 | 2026-03 | 2026-04 | 2026-05 | 2026-06 | 2026-07 | 2026-08 | 2026-09 | 2026-10 | 2026-11 | 2026-12 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `central_banks_rates` | 6 | 61 | 40 | 52 | 52 | 43 | 88 | 86 | 73 | 60 | 27 | 6 | 42 |
| `inflation` | 2 | 20 | 15 | 21 | 21 | 33 | 27 | 35 | 41 | 31 | 11 | 5 | 16 |
| `geopolitics` | 0 | 24 | 15 | 85 | 52 | 31 | 20 | 30 | 16 | 7 | 4 | 0 | 2 |
| `crypto_regulation` | 3 | 14 | 10 | 22 | 16 | 35 | 23 | 13 | 13 | 7 | 7 | 0 | 5 |
| `etfs_institutional` | 7 | 24 | 21 | 34 | 28 | 27 | 38 | 25 | 31 | 24 | 13 | 1 | 9 |
| `hacks_incidents` | 3 | 7 | 2 | 1 | 13 | 4 | 4 | 5 | 5 | 2 | 5 | 0 | 3 |

### GDELT Checkpoint Status (unchanged)

| Status | Count |
|---|---:|
| `done` | 70 |
| `failed` | 3 (all HTTP 429) |
| `running` | 0 |

The 3 remaining failed GDELT slices were not retried in this task.

---

## 5. Source Breakdown

Distinct articles per publisher and tier, counted through `article_sources` (an article cited by both GDELT and RSS is counted once):

| Trust Tier | Before (`e7b2f15`) | After | Publishers (after) |
|---|---:|---:|---|
| Tier 1 (Central Banks & Regulators) | 46 | **76** | `ecb.europa.eu` (55; before 40), `federalreserve.gov` (21; before 6) |
| Tier 2 (Established Financial & News Wires) | 697 | **728** | `cnbc.com` (600; before 569), `bloomberg.com` (128) |
| Tier 3 (Specialist Crypto & Commodities Press) | 604 | **608** | `coindesk.com` (389; before 385), `kitco.com` (219) |
| **News articles total** | **1,347** | **1,412** | — |

`sources` table rows: 1,416 = 1,347 `src_gdelt_*` + 66 `src_rss_*` + 2 price providers + 1 macro provider.

---

## 6. Anti-Leakage News Linking (`article_movement_links`, `ASSOCIATED_WITH`)

Rule `strict_utc_lookback_24h_v1`: an article links to a movement only if `published_at_utc <= window_end_utc`, it is no earlier than 24 hours before `window_start_utc`, and at least one of its categories is relevant to the movement's asset. `in_window = 1` means published inside the movement window; `in_window = 0` means published in the 24-hour lookback before `window_start_utc`. Re-run with `link_events_and_macro(..., rebuild=True)`.

| Asset | Movements | Movements with Linked Articles | Article Links |
|---|---:|---:|---:|
| `BTC` | 24 | 19 (before: 18) | 169 (before: 143) |
| `XAU` | 81 | 77 (before: 73) | 769 (before: 742) |
| **Total** | **105** | **96** (before: 91) | **938** (before: 885) |

- `in_window = 1`: **476** links; `in_window = 0`: **462** links (before: 452 / 433).
- Distinct articles linked to at least one movement: 735 (before: 693); 42 of the 65 new RSS articles are linked.
- Observed `lag_hours` range: `0.2497` .. `110.4997` hours.
- **Future-leakage violations:** **0**. Articles linked earlier than 24 hours before `window_start_utc`: **0**.

### Macro Linking (`macro_movement_links`)

Unchanged: 656 `macro_observations`, 975 `macro_movement_links` (`BTC` 214, `XAU` 761), rule `strict_utc_macro_lookback_72h_v1`, 0 macro observations released after `window_end_utc`.

### Linked vs Unlinked Movements

| Asset | Movements | Linked to News | Unlinked to News | Linked to News or Macro |
|---|---:|---:|---:|---:|
| `BTC` | 24 | 19 | 5 | 24 |
| `XAU` | 81 | 77 | 4 | 81 |
| **Total** | **105** | **96** | **9** | **105** |

The 9 movements still unlinked to news (all linked to macro):

- `BTC` (5): `pm_BTC_20260919T235959Z`, `pm_BTC_20261106T235959Z`, `pm_BTC_20261115T235959Z`, `pm_BTC_20261206T235959Z`, `pm_BTC_20261207T235959Z`
- `XAU` (4): `pm_XAU_20261030T235959Z`, `pm_XAU_20261102T235959Z`, `pm_XAU_20261104T235959Z`, `pm_XAU_20261127T235959Z`

Newly linked to news by RSS: `pm_BTC_20261205T235959Z`, `pm_XAU_20261014T235959Z`, `pm_XAU_20261118T235959Z`, `pm_XAU_20261119T235959Z`, `pm_XAU_20261218T235959Z`.

---

## 7. Knowledge Graph (`data/graph/kg.json`)

- `schema_version`: `1.1`
- **Total nodes: 3,591** (before: 3,460)
  - `Asset`: 2
  - `PriceMovement`: 105
  - `NewsArticle`: 1,412
  - `MacroObservation`: 656
  - `Source`: 1,416
- **Total edges: 4,087** (before: 3,968)
  - `OF_ASSET` (`PriceMovement -> Asset`): 105
  - `ASSOCIATED_WITH`: 1,913 (`NewsArticle -> PriceMovement`: 938; `MacroObservation -> PriceMovement`: 975)
  - `CITED_IN`: 2,069 (`NewsArticle -> Source`: 1,413; `MacroObservation -> Source`: 656)
- `NewsArticle` nodes now carry `summary` (`null` when unknown); 51 nodes have a non-empty summary.
- Dangling endpoints: **0**.

| Invariant | Result |
|---|---|
| Labels `NewsArticle` and `MacroObservation`; no `Event`/`MacroIndicator` | Holds |
| `MacroObservation` nodes keep `realtime_start` / `realtime_end` (656) | Holds |
| All 1,412 `NewsArticle` nodes carry a non-empty `categories` list | Holds |
| `OF_ASSET` only `PriceMovement -> Asset` | Holds |
| `in_window` kept on news `ASSOCIATED_WITH` edges (476 true, 462 false) | Holds |
| Node and edge counts equal SQLite counts | Holds (938 + 975 = 1,913; 1,413 + 656 = 2,069) |

---

## 8. Neo4j Export (`data/exports/neo4j/`)

`manifest.json`: schema version `1.1`, exported at `2026-12-24T21:32:25Z` (22:32 Europe/Amsterdam).

| File | Data Rows | Before |
|---|---:|---:|
| `nodes_Asset.csv` | 2 | 2 |
| `nodes_PriceMovement.csv` | 105 | 105 |
| `nodes_NewsArticle.csv` | 1,412 | 1,347 |
| `nodes_MacroObservation.csv` | 656 | 656 |
| `nodes_Source.csv` | 1,416 | 1,350 |
| `rels_OF_ASSET.csv` | 105 | 105 |
| `rels_ASSOCIATED_WITH.csv` | 1,913 | 1,860 |
| `rels_CITED_IN.csv` | 2,069 | 2,003 |

- `nodes_NewsArticle.csv` has a new `summary` column (before `:LABEL`), and `import.cypher` sets `n.summary` (empty becomes `NULL`).
- Manifest counts match CSV row counts; node ID sets and relationship triples are identical between the CSVs and `kg.json` (4,087 = 4,087); 0 dangling endpoints.

---

## 9. Paper Portfolio Storage

Unchanged: separate SQLite file `data/sqlite/paper_portfolio.db`.

---

## 10. Tests

`.venv/bin/pytest -v`: **148 passed**, 1 deprecation warning (Starlette `TestClient` / `httpx`). This includes 17 new tests in `tests/test_rss_ingestion.py` (RSS/Atom parsing with CDATA and HTML summaries, RFC-822/ISO to UTC conversion, canonical URL deduplication and summary enrichment of an existing GDELT row, multi-label categories, Tier 1 fallback, `source = 'rss'` checkpoints, failure checkpoints, same-day cache reuse, and the additive `summary` migration). The snapshot expectations in `tests/test_phase31_decision6_schema.py` were updated to the current state (1,412 `NewsArticle`, 1,416 `Source`, 3,591 nodes, 1,913 `ASSOCIATED_WITH`, 2,069 `CITED_IN`, 4,087 edges).

---

## 11. Phase 5A — Data Freshness, Incremental Refresh, and KG Schema v1.2

- **Audit date (UTC):** `2026-12-27` (about `16:05Z`, 17:05 Europe/Amsterdam).
- **Schema version:** `1.2` in `kg.json` (`graph.schema_version`), `data/exports/neo4j/manifest.json`, and the `import.cypher` header. The stored format stays a bare number, as in `1.1`.
- **External calls:** none. Linking, the graph build, and the Neo4j export ran only against the existing local SQLite database. The incremental refresh (`refresh_incremental`) was exercised only by unit tests with mocked HTTP/RSS/FRED responses and temporary databases.
- **Pre-write backups:** `data/backups/invest_edu_before_phase5a_20261227T160109Z.db` (SQLite backup API) and `data/backups/kg_before_phase5a_20261227T160109Z.json`.
- **Preserved rows:** 617 prices, 105 movements, 1,412 `NewsArticle`, 1,704 `article_categories`, 656 `MacroObservation`, 938 `article_movement_links`, 975 `macro_movement_links`. The database was not wiped or recreated.

### 11.1 SQLite changes (additive only)

| Change | Detail |
|---|---|
| `article_movement_links.window` | New column, `NOT NULL DEFAULT '24h_immediate'`, added with `ALTER TABLE` when missing. All 938 existing rows read `24h_immediate`. Primary key `(article_id, movement_id)` unchanged. |
| `article_movement_buildup_links` | New table for `7d_buildup` links, primary key `(article_id, movement_id)`. Columns: `buildup_category`, `lag_hours`, `in_window` (always 0), `category_match`, `link_rule`, `window` (`7d_buildup`), `buildup_ratio`, `days_elevated`, `baseline_30d_avg`, `trust_tier` (1 or 2). Kept separate so existing queries over `article_movement_links` keep counting only 24h links. |
| `movement_narrative_buildup` | New table with per-movement, per-category statistics (triggered or not), used by `get_narrative_buildup`. |

### 11.2 Buildup rule (`config/pipeline.yaml` → `linking`)

- Movement date D = UTC date of `window_end_utc`. Buildup window: days D-7..D-2 (6 days). Baseline: days D-37..D-8 (30 days).
- `baseline_30d_avg = baseline_total / 30`; `effective_baseline = max(baseline_30d_avg, 0.0333)`; `buildup_ratio = round((buildup_count / 6) / effective_baseline, 4)`.
- `days_elevated` = buildup days with at least 1 article and a count strictly above `baseline_30d_avg`.
- Trigger: `buildup_ratio >= 1.5` AND `days_elevated >= 2` AND `buildup_count >= 2`. Only categories whose `relevant_assets` include the movement asset are evaluated.
- Linked articles: in the buildup window, `published_at_utc <= window_end_utc`, strictly before the 24h immediate lookback starts (`window_start_utc - 24h`), and best trust tier <= 2. Counts use all tiers; only Tier 1/2 articles are linked.
- `ASSOCIATED_WITH.window` values: `24h_immediate` (news, 0–24h), `7d_buildup` (news), `72h_macro` (MacroObservation → PriceMovement, 72h macro lookback).

### 11.3 Knowledge graph v1.2 and Neo4j export v1.2

| Item | v1.1 | v1.2 |
|---|---:|---:|
| Nodes (unchanged labels) | 3,591 | 3,591 |
| `OF_ASSET` | 105 | 105 |
| `CITED_IN` | 2,069 | 2,069 |
| `ASSOCIATED_WITH` news `24h_immediate` | 938 | 938 |
| `ASSOCIATED_WITH` news `7d_buildup` | — | 548 |
| `ASSOCIATED_WITH` macro `72h_macro` | 975 | 975 |
| `ASSOCIATED_WITH` total | 1,913 | 2,461 |
| Edges total | 4,087 | 4,635 |

- Movements with at least one `7d_buildup` link: **63 of 105** (XAU 48 of 81, BTC 15 of 24). Triggered movement/category pairs: 95 (geopolitics 25, central_banks_rates 23, inflation 21, etfs_institutional 20, crypto_regulation 4, hacks_incidents 2); 5 of them had an empty baseline.
- `7d_buildup` links by tier: Tier 1 = 55, Tier 2 = 493, Tier 3 = 0.
- `7d_buildup` links by category: central_banks_rates 241, geopolitics 156, inflation 82, etfs_institutional 63, crypto_regulation 4, hacks_incidents 2.
- Temporal leakage: **0** `ASSOCIATED_WITH` edges (news 24h, news buildup, macro) point to an article or release after `window_end_utc`. All 548 buildup links fall on days -7..-2 and none lies inside the 24h immediate lookback; overlap with `24h_immediate` pairs: 0. No duplicate `(source, target)` `ASSOCIATED_WITH` pairs.
- Neo4j parity: relationship triples identical between `kg.json` and the CSVs (4,635 = 4,635); node ID sets identical per label; 0 dangling endpoints. `rels_ASSOCIATED_WITH.csv` adds `window`, `buildup_ratio:double`, `days_elevated:int`, `baseline_30d_avg:double`, `buildup_category`.

### 11.4 Freshness (read-only, as of 2026-12-27 UTC)

| Source | Latest | Days behind |
|---|---|---:|
| XAU prices | 2026-12-24T23:59:59Z | 3 |
| BTC prices | 2026-12-24T23:59:59Z | 3 |
| News articles | 2026-12-24T07:00:00Z | 3 |
| Macro observations (observation_date) | 2026-12-22 | 5 |

All sources are stale (`days_behind >= 1`). No refresh was run, per the Phase 5A rule of no live downloads.

### 11.5 Tests

`.venv/bin/pytest -v`: **164 passed** (152 before Phase 5A, plus 12 new tests in `tests/test_phase5a_refresh_and_buildup.py`). Snapshot expectations in `tests/test_phase31_decision6_schema.py` now expect schema `1.2` and 2,461 `ASSOCIATED_WITH` edges (4,635 total).
