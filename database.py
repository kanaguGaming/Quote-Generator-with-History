"""SQLite persistence layer for quote history."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Iterator

from quote_api import FetchedQuote


@dataclass(frozen=True)
class QuoteRecord:
    """Stored quote entry from the SQLite database."""

    id: int
    text: str
    author: str
    source_api: str
    external_id: str | None
    is_favorite: bool
    created_at: str


@contextmanager
def _connect(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with row mapping and clean commit/close handling."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _row_to_record(row: sqlite3.Row) -> QuoteRecord:
    """Convert a SQLite row into a QuoteRecord dataclass."""
    return QuoteRecord(
        id=int(row["id"]),
        text=str(row["quote_text"]),
        author=str(row["author"]),
        source_api=str(row["source_api"]),
        external_id=row["external_id"],
        is_favorite=bool(row["is_favorite"]),
        created_at=str(row["created_at"]),
    )


def init_db(db_path: Path | str) -> None:
    """Create the quote_history table and indexes if they do not exist."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quote_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quote_text TEXT NOT NULL,
                author TEXT NOT NULL,
                source_api TEXT NOT NULL,
                external_id TEXT,
                is_favorite INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_quote_history_created_at
            ON quote_history (id DESC)
            """
        )


def save_quote(db_path: Path | str, quote: FetchedQuote) -> QuoteRecord:
    """Persist a newly fetched quote into the history database."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with _connect(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO quote_history (quote_text, author, source_api, external_id, is_favorite, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (quote.text, quote.author, quote.source_api, quote.external_id, timestamp),
        )
        quote_id = int(cursor.lastrowid)
        row = conn.execute(
            "SELECT * FROM quote_history WHERE id = ?",
            (quote_id,),
        ).fetchone()
    return _row_to_record(row)


def get_quote_by_id(db_path: Path | str, quote_id: int) -> QuoteRecord | None:
    """Return a single stored quote by its primary key, or None if not found."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM quote_history WHERE id = ?",
            (quote_id,),
        ).fetchone()
    return _row_to_record(row) if row is not None else None


def get_latest_quote(db_path: Path | str) -> QuoteRecord | None:
    """Return the most recently saved quote, or None if history is empty."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM quote_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return _row_to_record(row) if row is not None else None


def list_quotes(
    db_path: Path | str,
    query: str = "",
    favorites_only: bool = False,
    limit: int = 100,
) -> list[QuoteRecord]:
    """List saved quotes in reverse chronological order with optional filters."""
    clauses: list[str] = []
    params: list[object] = []

    cleaned_query = query.strip()
    if cleaned_query:
        like_term = f"%{cleaned_query}%"
        clauses.append("(quote_text LIKE ? OR author LIKE ? OR source_api LIKE ?)")
        params.extend([like_term, like_term, like_term])

    if favorites_only:
        clauses.append("is_favorite = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM quote_history {where_sql} ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_record(row) for row in rows]


def toggle_favorite(db_path: Path | str, quote_id: int) -> bool:
    """Toggle the favorite flag for a stored quote. Returns True if updated."""
    with _connect(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE quote_history
            SET is_favorite = CASE WHEN is_favorite = 1 THEN 0 ELSE 1 END
            WHERE id = ?
            """,
            (quote_id,),
        )
        return cursor.rowcount > 0


def delete_quote(db_path: Path | str, quote_id: int) -> bool:
    """Delete a single quote from history. Returns True if a row was removed."""
    with _connect(db_path) as conn:
        cursor = conn.execute("DELETE FROM quote_history WHERE id = ?", (quote_id,))
        return cursor.rowcount > 0


def clear_history(db_path: Path | str) -> int:
    """Delete all quotes from history and return the number of rows removed."""
    with _connect(db_path) as conn:
        cursor = conn.execute("DELETE FROM quote_history")
        return int(cursor.rowcount)


def get_stats(db_path: Path | str) -> dict[str, int]:
    """Return summary counts for the quote history."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_quotes,
                COALESCE(SUM(CASE WHEN is_favorite = 1 THEN 1 ELSE 0 END), 0) AS favorite_quotes,
                COUNT(DISTINCT author) AS unique_authors
            FROM quote_history
            """
        ).fetchone()
    return {
        "total_quotes": int(row["total_quotes"]),
        "favorite_quotes": int(row["favorite_quotes"]),
        "unique_authors": int(row["unique_authors"]),
    }
