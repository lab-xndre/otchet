"""SQLite connection and schema bootstrap helpers."""

from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import Any, Self

import aiosqlite


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    monthly_budget REAL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_active TIMESTAMP,
    is_active BOOLEAN DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT,
    period_start DATE NOT NULL,
    period_end DATE,
    status TEXT NOT NULL DEFAULT 'active',
    total_expenses REAL DEFAULT 0,
    budget REAL DEFAULT 0,
    balance REAL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK (status IN ('active', 'closed'))
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expense_date DATE NOT NULL,
    category TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    receipt_type TEXT,
    article TEXT,
    target_direction TEXT,
    receipt_original_path TEXT,
    receipt_processed_path TEXT,
    ocr_raw_text TEXT,
    ocr_confidence REAL CHECK (ocr_confidence IS NULL OR (ocr_confidence >= 0 AND ocr_confidence <= 1)),
    manually_edited BOOLEAN DEFAULT 0,
    notes TEXT,
    telegram_file_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    usage_count INTEGER NOT NULL DEFAULT 0,
    last_used TIMESTAMP,
    UNIQUE(user_id, name)
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    details TEXT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    report_id INTEGER REFERENCES reports(id) ON DELETE SET NULL,
    payload_json TEXT NOT NULL,
    error_message TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    CHECK (status IN ('pending', 'processing', 'done', 'failed', 'cancelled'))
);

CREATE INDEX IF NOT EXISTS idx_reports_user_status ON reports(user_id, status);
CREATE INDEX IF NOT EXISTS idx_reports_user_period ON reports(user_id, period_start DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_report_date ON expenses(report_id, expense_date, id);
CREATE INDEX IF NOT EXISTS idx_expenses_user_category ON expenses(user_id, category);
CREATE INDEX IF NOT EXISTS idx_activity_log_user_timestamp ON activity_log(user_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_pending_jobs_status_next_retry ON pending_jobs(status, next_retry_at, id);
CREATE INDEX IF NOT EXISTS idx_pending_jobs_user_status ON pending_jobs(user_id, status, id);
"""


async def _configure_connection(connection: aiosqlite.Connection) -> None:
    """Applies connection pragmas used by the app."""

    await connection.execute("PRAGMA foreign_keys = ON")
    await connection.execute("PRAGMA journal_mode = WAL")
    await connection.execute("PRAGMA synchronous = NORMAL")
    await connection.execute("PRAGMA busy_timeout = 5000")


class ManagedConnection:
    """Lazy SQLite connection compatible with existing await/context usage."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path
        self._connection: aiosqlite.Connection | None = None

    def __await__(self):
        return self._open().__await__()

    async def __aenter__(self) -> Self:
        await self._open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    def __getattr__(self, name: str) -> Any:
        if self._connection is None:
            raise RuntimeError("Database connection is not open.")
        return getattr(self._connection, name)

    async def _open(self) -> Self:
        if self._connection is None:
            self._database_path.parent.mkdir(parents=True, exist_ok=True)
            connection = await aiosqlite.connect(self._database_path)
            connection.row_factory = aiosqlite.Row
            await _configure_connection(connection)
            self._connection = connection
        return self


def connect(database_path: Path) -> ManagedConnection:
    """Opens an SQLite connection with app-specific defaults."""

    return ManagedConnection(database_path)


async def init_db(database_path: Path) -> None:
    """Creates tables, indexes and pragmas on first startup."""

    async with await connect(database_path) as connection:
        await connection.executescript(SCHEMA)
        await _migrate_expense_report_fields(connection)
        await connection.commit()


async def _migrate_expense_report_fields(connection: aiosqlite.Connection) -> None:
    """Adds newer report columns to existing SQLite databases."""

    cursor = await connection.execute("PRAGMA table_info(expenses)")
    existing = {str(row["name"]) for row in await cursor.fetchall()}
    for column_name in ("receipt_type", "article", "target_direction"):
        if column_name not in existing:
            await connection.execute(f"ALTER TABLE expenses ADD COLUMN {column_name} TEXT")
