"""
Knowledge Journal + Spaced Repetition.

Every Q&A Clicky has gets logged to a SQLite db at:
    %LOCALAPPDATA%\\Clicky\\journal.db

Voice queries that surface this:
    "what did I learn today"            → today's entries
    "what did I learn this week"        → past 7 days
    "show me my journal"                → all-time
    "quiz me on what I learned"         → spaced-repetition pull

Spaced review uses a fixed, deterministic interval schedule (not SM-2):
    intervals after correct reviews (days):  1, 3, 7, 14, 30, 60, 120
    each entry has `next_review_at` and `streak` columns
    "correct" answer  → streak +1, push next_review out
    "wrong"  answer   → reset streak to 0, due tomorrow
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


_INTERVALS_DAYS = (1, 3, 7, 14, 30, 60, 120)


def _db_path() -> Path:
    from storage import data_dir
    return data_dir() / "journal.db"


@contextmanager
def _connect():
    conn = sqlite3.connect(_db_path())
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at      REAL NOT NULL,
                app_key         TEXT,
                window_title    TEXT,
                question        TEXT NOT NULL,
                answer          TEXT NOT NULL,
                provider        TEXT,
                model           TEXT,
                streak          INTEGER DEFAULT 0,
                next_review_at  REAL,
                tags            TEXT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_entries_created "
            "ON entries (created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_entries_due "
            "ON entries (next_review_at) WHERE next_review_at IS NOT NULL"
        )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ─── Logging ──────────────────────────────────────────────────────────────────

def log_qa(
    question: str,
    answer: str,
    *,
    app_key: str = "",
    window_title: str = "",
    provider: str = "",
    model: str = "",
    tags: str = "",
) -> int:
    if not question.strip() or not answer.strip():
        return -1
    now = time.time()
    # First review tomorrow by default
    next_review = now + _INTERVALS_DAYS[0] * 86400
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO entries (created_at, app_key, window_title, question, "
            "answer, provider, model, streak, next_review_at, tags) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (now, app_key, window_title, question.strip(), answer.strip(),
             provider, model, next_review, tags),
        )
        return cur.lastrowid


# ─── Query helpers ────────────────────────────────────────────────────────────

def entries_since(seconds_ago: float) -> list[dict]:
    cutoff = time.time() - seconds_ago
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM entries WHERE created_at >= ? ORDER BY created_at DESC",
            (cutoff,),
        ).fetchall()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(entries)").fetchall()]
    return [dict(zip(cols, r)) for r in rows]


def entries_today() -> list[dict]:
    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return entries_since(time.time() - today_start.timestamp())


def entries_this_week() -> list[dict]:
    return entries_since(7 * 86400)


def entries_all() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM entries ORDER BY created_at DESC LIMIT 500"
        ).fetchall()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(entries)").fetchall()]
    return [dict(zip(cols, r)) for r in rows]


def due_for_review(limit: int = 5) -> list[dict]:
    """Return at most 100 entries whose next review time is due."""
    if type(limit) is not int:
        raise ValueError("Review limit must be an integer")
    limit = max(0, min(limit, 100))
    now = time.time()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM entries WHERE next_review_at IS NOT NULL AND "
            "next_review_at <= ? ORDER BY next_review_at ASC LIMIT ?",
            (now, limit),
        ).fetchall()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(entries)").fetchall()]
    return [dict(zip(cols, r)) for r in rows]


def mark_reviewed(entry_id: int, correct: bool) -> None:
    """Update streak + next review interval."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT streak FROM entries WHERE id = ?", (entry_id,)
        ).fetchone()
        if not row:
            return
        streak = row[0] or 0
        if correct:
            streak += 1
            interval_days = _INTERVALS_DAYS[min(streak, len(_INTERVALS_DAYS) - 1)]
        else:
            streak = 0
            interval_days = 1
        next_review = time.time() + interval_days * 86400
        conn.execute(
            "UPDATE entries SET streak = ?, next_review_at = ? WHERE id = ?",
            (streak, next_review, entry_id),
        )


# ─── Summarisers — used for "what did I learn today" voice replies ────────────

def summarise(entries: list[dict], header: str = "") -> str:
    if not entries:
        return f"{header}Nothing logged yet."
    lines = [header.strip()] if header else []
    for e in entries[:10]:
        when = datetime.fromtimestamp(e["created_at"]).strftime("%I:%M %p")
        q = e["question"][:80]
        lines.append(f"• {when} — {q}")
    if len(entries) > 10:
        lines.append(f"…and {len(entries) - 10} more.")
    return "\n".join(lines)
