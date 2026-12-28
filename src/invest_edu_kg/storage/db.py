"""SQLite connection management and schema initialisation."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def connect(db_path: Path) -> sqlite3.Connection:
    """Open SQLite connection with required PRAGMAs."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def migrate_schema(conn: sqlite3.Connection) -> list[str]:
    """Apply additive, non-destructive column migrations to existing databases.

    CREATE TABLE IF NOT EXISTS never alters an existing table, so columns added later
    (Phase 4: news_articles.summary) are added here with ALTER TABLE when missing.
    """
    applied: list[str] = []
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(news_articles)")}
    if cols and "summary" not in cols:
        conn.execute("ALTER TABLE news_articles ADD COLUMN summary TEXT")
        applied.append("news_articles.summary")
    # Phase 5A (KG schema v1.2): tag existing 0-24h news links as window = '24h_immediate'.
    link_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(article_movement_links)")}
    if link_cols and "window" not in link_cols:
        conn.execute(
            "ALTER TABLE article_movement_links "
            "ADD COLUMN window TEXT NOT NULL DEFAULT '24h_immediate'"
        )
        applied.append("article_movement_links.window")
    return applied


def init_db(db_path: Path) -> None:
    """Apply schema.sql idempotently and run additive migrations."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = connect(db_path)
    try:
        conn.executescript(schema_sql)
        migrate_schema(conn)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def session(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Transactional context manager for SQLite operations."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
