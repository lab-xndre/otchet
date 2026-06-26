"""Safe SQLite queries for the app."""

from __future__ import annotations

import secrets
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

import aiosqlite
import bcrypt

from database.models import DEFAULT_CATEGORIES, ActivityLog, Category, Expense, ExpenseDraft, Report, User


def generate_pin() -> str:
    """Generates a six-digit PIN."""

    return f"{secrets.randbelow(1_000_000):06d}"


def hash_pin(pin: str) -> str:
    """Hashes a PIN using bcrypt."""

    return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_pin(pin: str, pin_hash: str) -> bool:
    """Verifies a PIN against its bcrypt hash."""

    return bcrypt.checkpw(pin.encode("utf-8"), pin_hash.encode("utf-8"))


def normalize_category_name(name: str) -> str:
    """Normalizes a category name before storing it."""

    normalized = " ".join(name.split()).strip()
    if not normalized:
        raise ValueError("Category name must not be empty.")
    return normalized


def _normalize_limit(limit: int | None, default: int = 20, maximum: int = 500) -> int:
    """Clamps pagination limits to a safe range."""

    if limit is None:
        return default
    value = int(limit)
    if value < 1:
        return 1
    return min(value, maximum)


def _normalize_offset(offset: int | None) -> int:
    """Ensures pagination offset is never negative."""

    if offset is None:
        return 0
    return max(0, int(offset))


def path_from_db(value: str | None) -> Path | None:
    """Converts a stored path back to ``Path``."""

    return Path(value) if value else None


def path_to_db(value: Path | None) -> str | None:
    """Serializes a filesystem path for SQLite."""

    return str(value) if value else None


def _row_list(rows: Iterable[aiosqlite.Row]) -> list[aiosqlite.Row]:
    """Materializes cursor results into a list."""

    return list(rows)


def _expense_params(draft: ExpenseDraft) -> tuple[Any, ...]:
    """Builds the parameter tuple for expense inserts."""

    return (
        draft.report_id,
        draft.user_id,
        draft.expense_date.isoformat(),
        normalize_category_name(draft.category),
        float(draft.amount),
        path_to_db(draft.receipt_original_path),
        path_to_db(draft.receipt_processed_path),
        draft.ocr_raw_text,
        draft.ocr_confidence,
        int(draft.manually_edited),
        draft.notes,
        draft.telegram_file_id,
    )


async def ensure_default_categories(
    connection: aiosqlite.Connection,
    user_id: int,
    categories: Iterable[str] = DEFAULT_CATEGORIES,
) -> None:
    """Ensures that a user has the base set of categories."""

    await connection.executemany(
        """
        INSERT OR IGNORE INTO categories (user_id, name)
        VALUES (?, ?)
        """,
        [(user_id, normalize_category_name(category)) for category in categories],
    )


async def list_user_categories(connection: aiosqlite.Connection, user_id: int) -> list[Category]:
    """Returns categories sorted by usage first."""

    cursor = await connection.execute(
        """
        SELECT *
        FROM categories
        WHERE user_id = ?
        ORDER BY usage_count DESC, name COLLATE NOCASE ASC
        """,
        (user_id,),
    )
    return [Category.from_row(row) for row in await cursor.fetchall()]


async def get_category(
    connection: aiosqlite.Connection,
    user_id: int,
    name: str,
) -> Category | None:
    """Fetches a single category by user and name."""

    cursor = await connection.execute(
        "SELECT * FROM categories WHERE user_id = ? AND name = ?",
        (user_id, normalize_category_name(name)),
    )
    row = await cursor.fetchone()
    return Category.from_row(row) if row else None


async def create_category(
    connection: aiosqlite.Connection,
    user_id: int,
    name: str,
) -> int:
    """Creates a custom category if it does not exist yet."""

    normalized = normalize_category_name(name)
    try:
        cursor = await connection.execute(
            """
            INSERT OR IGNORE INTO categories (user_id, name)
            VALUES (?, ?)
            """,
            (user_id, normalized),
        )
        if cursor.lastrowid:
            await connection.commit()
            return int(cursor.lastrowid)

        lookup = await connection.execute(
            "SELECT id FROM categories WHERE user_id = ? AND name = ?",
            (user_id, normalized),
        )
        row = await lookup.fetchone()
        await connection.commit()
        return int(row["id"]) if row else 0
    except Exception:
        await connection.rollback()
        raise


async def touch_user(connection: aiosqlite.Connection, user_id: int) -> None:
    """Updates the ``last_active`` field for a user."""

    try:
        await connection.execute(
            "UPDATE users SET last_active = CURRENT_TIMESTAMP WHERE id = ?",
            (user_id,),
        )
        await connection.commit()
    except Exception:
        await connection.rollback()
        raise


async def create_user(
    connection: aiosqlite.Connection,
    telegram_id: str,
    full_name: str,
    monthly_budget: float,
) -> tuple[int, str]:
    """Creates a user and seeds the default categories."""

    pin = generate_pin()
    try:
        cursor = await connection.execute(
            """
            INSERT INTO users (telegram_id, full_name, pin_hash, monthly_budget, last_active)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (telegram_id, full_name.strip(), hash_pin(pin), float(monthly_budget)),
        )
        user_id = int(cursor.lastrowid)
        await ensure_default_categories(connection, user_id)
        await log_action(connection, user_id, "register", "Profile created")
        await connection.commit()
        return user_id, pin
    except Exception:
        await connection.rollback()
        raise


async def get_user_by_id(connection: aiosqlite.Connection, user_id: int) -> User | None:
    """Fetches a user by primary key."""

    cursor = await connection.execute(
        "SELECT * FROM users WHERE id = ? AND is_active = 1",
        (user_id,),
    )
    row = await cursor.fetchone()
    return User.from_row(row) if row else None


async def get_user_by_telegram_id(
    connection: aiosqlite.Connection,
    telegram_id: str,
) -> User | None:
    """Fetches a user by Telegram id."""

    cursor = await connection.execute(
        "SELECT * FROM users WHERE telegram_id = ? AND is_active = 1",
        (telegram_id,),
    )
    row = await cursor.fetchone()
    return User.from_row(row) if row else None


async def set_user_active(
    connection: aiosqlite.Connection,
    user_id: int,
    is_active: bool,
) -> None:
    """Activates or deactivates a user."""

    try:
        await connection.execute(
            "UPDATE users SET is_active = ? WHERE id = ?",
            (int(is_active), user_id),
        )
        await connection.commit()
    except Exception:
        await connection.rollback()
        raise


async def create_report(
    connection: aiosqlite.Connection,
    user_id: int,
    period_start: date,
    budget: float,
    title: str | None = None,
    period_end: date | None = None,
) -> int:
    """Creates a new active report and closes the previous one."""

    try:
        await connection.execute(
            """
            UPDATE reports
            SET status = 'closed',
                updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ? AND status = 'active'
            """,
            (user_id,),
        )
        cursor = await connection.execute(
            """
            INSERT INTO reports (user_id, title, period_start, period_end, status, budget, balance)
            VALUES (?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                user_id,
                title,
                period_start.isoformat(),
                period_end.isoformat() if period_end else None,
                float(budget),
                float(budget),
            ),
        )
        report_id = int(cursor.lastrowid)
        await log_action(connection, user_id, "new_report", period_start.isoformat())
        await connection.commit()
        return report_id
    except Exception:
        await connection.rollback()
        raise


async def close_report(
    connection: aiosqlite.Connection,
    report_id: int,
    period_end: date | None = None,
) -> None:
    """Marks a report as closed."""

    try:
        await connection.execute(
            """
            UPDATE reports
            SET status = 'closed',
                period_end = COALESCE(?, period_end),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (period_end.isoformat() if period_end else None, report_id),
        )
        await connection.commit()
    except Exception:
        await connection.rollback()
        raise


async def get_active_report(connection: aiosqlite.Connection, user_id: int) -> Report | None:
    """Returns the active report for a user."""

    cursor = await connection.execute(
        """
        SELECT *
        FROM reports
        WHERE user_id = ? AND status = 'active'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (user_id,),
    )
    row = await cursor.fetchone()
    return Report.from_row(row) if row else None


async def get_report_by_id(connection: aiosqlite.Connection, report_id: int) -> Report | None:
    """Fetches a report by primary key."""

    cursor = await connection.execute("SELECT * FROM reports WHERE id = ?", (report_id,))
    row = await cursor.fetchone()
    return Report.from_row(row) if row else None


async def list_reports(
    connection: aiosqlite.Connection,
    user_id: int,
    limit: int | None = 20,
    offset: int | None = 0,
    include_closed: bool = True,
) -> list[Report]:
    """Lists reports for a user with pagination."""

    limit_value = _normalize_limit(limit)
    offset_value = _normalize_offset(offset)
    if include_closed:
        query = """
            SELECT *
            FROM reports
            WHERE user_id = ?
            ORDER BY period_start DESC, id DESC
            LIMIT ? OFFSET ?
        """
        params = (user_id, limit_value, offset_value)
    else:
        query = """
            SELECT *
            FROM reports
            WHERE user_id = ? AND status = 'active'
            ORDER BY period_start DESC, id DESC
            LIMIT ? OFFSET ?
        """
        params = (user_id, limit_value, offset_value)
    cursor = await connection.execute(query, params)
    return [Report.from_row(row) for row in await cursor.fetchall()]


async def recalculate_report(connection: aiosqlite.Connection, report_id: int) -> None:
    """Rebuilds expense totals and balance for a report."""

    cursor = await connection.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM expenses WHERE report_id = ?",
        (report_id,),
    )
    row = await cursor.fetchone()
    total = float(row["total"] if row else 0)
    await connection.execute(
        """
        UPDATE reports
        SET total_expenses = ?,
            balance = budget - ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (total, total, report_id),
    )


async def _ensure_report_belongs_to_user(
    connection: aiosqlite.Connection,
    report_id: int,
    user_id: int,
) -> None:
    """Проверяет, что отчёт принадлежит пользователю расхода."""

    cursor = await connection.execute(
        "SELECT 1 FROM reports WHERE id = ? AND user_id = ?",
        (report_id, user_id),
    )
    if await cursor.fetchone() is None:
        raise ValueError("Отчёт не принадлежит пользователю.")


async def add_expense(connection: aiosqlite.Connection, draft: ExpenseDraft) -> int:
    """Inserts an expense and updates the related counters."""

    try:
        await _ensure_report_belongs_to_user(connection, draft.report_id, draft.user_id)
        cursor = await connection.execute(
            """
            INSERT INTO expenses (
                report_id, user_id, expense_date, category, amount,
                receipt_original_path, receipt_processed_path, ocr_raw_text,
                ocr_confidence, manually_edited, notes, telegram_file_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            _expense_params(draft),
        )
        expense_id = int(cursor.lastrowid)
        category = normalize_category_name(draft.category)
        await connection.execute(
            """
            INSERT OR IGNORE INTO categories (user_id, name)
            VALUES (?, ?)
            """,
            (draft.user_id, category),
        )
        await connection.execute(
            """
            UPDATE categories
            SET usage_count = usage_count + 1,
                last_used = CURRENT_TIMESTAMP
            WHERE user_id = ? AND name = ?
            """,
            (draft.user_id, category),
        )
        await recalculate_report(connection, draft.report_id)
        await log_action(connection, draft.user_id, "add_expense", f"expense_id={expense_id}")
        await connection.commit()
        return expense_id
    except Exception:
        await connection.rollback()
        raise


async def get_expense_by_id(connection: aiosqlite.Connection, expense_id: int) -> Expense | None:
    """Fetches a single expense by id."""

    cursor = await connection.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,))
    row = await cursor.fetchone()
    return Expense.from_row(row) if row else None


async def list_expenses(
    connection: aiosqlite.Connection,
    report_id: int,
    limit: int | None = 10,
    offset: int | None = 0,
) -> list[Expense]:
    """Returns expenses for a report in a stable order."""

    cursor = await connection.execute(
        """
        SELECT *
        FROM expenses
        WHERE report_id = ?
        ORDER BY expense_date ASC, id ASC
        LIMIT ? OFFSET ?
        """,
        (report_id, _normalize_limit(limit), _normalize_offset(offset)),
    )
    return [Expense.from_row(row) for row in await cursor.fetchall()]


async def update_expense(
    connection: aiosqlite.Connection,
    expense_id: int,
    user_id: int,
    **fields: Any,
) -> bool:
    """Updates selected expense fields with a whitelist."""

    allowed_fields = {
        "expense_date",
        "category",
        "amount",
        "receipt_original_path",
        "receipt_processed_path",
        "ocr_raw_text",
        "ocr_confidence",
        "manually_edited",
        "notes",
        "telegram_file_id",
    }
    changes: list[str] = []
    values: list[Any] = []

    for key, value in fields.items():
        if key not in allowed_fields:
            continue
        if key == "category" and value is not None:
            value = normalize_category_name(str(value))
        elif key in {"receipt_original_path", "receipt_processed_path"}:
            value = path_to_db(value if isinstance(value, Path) else Path(str(value))) if value else None
        elif key == "expense_date" and value is not None:
            value = value.isoformat() if hasattr(value, "isoformat") else str(value)
        elif key == "amount" and value is not None:
            value = float(value)
        elif key == "ocr_confidence" and value is not None:
            value = float(value)
        elif key == "manually_edited" and value is not None:
            value = int(bool(value))
        changes.append(f"{key} = ?")
        values.append(value)

    if not changes:
        return False

    try:
        lookup = await connection.execute(
            "SELECT report_id, category FROM expenses WHERE id = ? AND user_id = ?",
            (expense_id, user_id),
        )
        existing = await lookup.fetchone()
        if existing is None:
            return False

        values.extend([expense_id, user_id])
        cursor = await connection.execute(
            f"""
            UPDATE expenses
            SET {", ".join(changes)},
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            values,
        )
        if cursor.rowcount == 0:
            await connection.rollback()
            return False
        if "category" in fields and fields["category"] is not None:
            new_category = normalize_category_name(str(fields["category"]))
            old_category = str(existing["category"])
            if new_category != old_category:
                await connection.execute(
                    """
                    UPDATE categories
                    SET usage_count = CASE WHEN usage_count > 0 THEN usage_count - 1 ELSE 0 END
                    WHERE user_id = ? AND name = ?
                    """,
                    (user_id, old_category),
                )
                await connection.execute(
                    """
                    INSERT OR IGNORE INTO categories (user_id, name)
                    VALUES (?, ?)
                    """,
                    (user_id, new_category),
                )
                await connection.execute(
                    """
                    UPDATE categories
                    SET usage_count = usage_count + 1,
                        last_used = CURRENT_TIMESTAMP
                    WHERE user_id = ? AND name = ?
                    """,
                    (user_id, new_category),
                )
        await recalculate_report(connection, int(existing["report_id"]))
        await log_action(connection, user_id, "update_expense", f"expense_id={expense_id}")
        await connection.commit()
        return True
    except Exception:
        await connection.rollback()
        raise


async def delete_expense(
    connection: aiosqlite.Connection,
    expense_id: int,
    user_id: int,
) -> bool:
    """Deletes an expense owned by a user and recalculates the report."""

    try:
        cursor = await connection.execute(
            "SELECT report_id, category FROM expenses WHERE id = ? AND user_id = ?",
            (expense_id, user_id),
        )
        row = await cursor.fetchone()
        if row is None:
            return False

        await connection.execute(
            "DELETE FROM expenses WHERE id = ? AND user_id = ?",
            (expense_id, user_id),
        )
        await connection.execute(
            """
            UPDATE categories
            SET usage_count = CASE WHEN usage_count > 0 THEN usage_count - 1 ELSE 0 END
            WHERE user_id = ? AND name = ?
            """,
            (user_id, str(row["category"])),
        )
        await recalculate_report(connection, int(row["report_id"]))
        await log_action(connection, user_id, "delete_expense", f"expense_id={expense_id}")
        await connection.commit()
        return True
    except Exception:
        await connection.rollback()
        raise


async def category_totals(
    connection: aiosqlite.Connection,
    report_id: int,
) -> list[Mapping[str, Any]]:
    """Returns totals grouped by category."""

    cursor = await connection.execute(
        """
        SELECT category, SUM(amount) AS total, COUNT(*) AS count
        FROM expenses
        WHERE report_id = ?
        GROUP BY category
        ORDER BY total DESC, category COLLATE NOCASE ASC
        """,
        (report_id,),
    )
    return await cursor.fetchall()


async def update_budget(
    connection: aiosqlite.Connection,
    user_id: int,
    budget: float,
) -> None:
    """Updates the monthly budget for a user and active report."""

    try:
        await connection.execute(
            "UPDATE users SET monthly_budget = ?, last_active = CURRENT_TIMESTAMP WHERE id = ?",
            (float(budget), user_id),
        )
        active_report = await get_active_report(connection, user_id)
        if active_report is not None:
            await connection.execute(
                "UPDATE reports SET budget = ? WHERE id = ?",
                (float(budget), active_report.id),
            )
            await recalculate_report(connection, active_report.id)
        await log_action(connection, user_id, "update_budget", str(budget))
        await connection.commit()
    except Exception:
        await connection.rollback()
        raise


async def get_report_summary(connection: aiosqlite.Connection, user_id: int) -> Mapping[str, Any] | None:
    """Returns lightweight totals for the active report."""

    cursor = await connection.execute(
        """
        SELECT
            r.id AS report_id,
            r.title,
            r.period_start,
            r.period_end,
            r.status,
            r.total_expenses,
            r.budget,
            r.balance,
            COUNT(e.id) AS expense_count
        FROM reports r
        LEFT JOIN expenses e ON e.report_id = r.id
        WHERE r.user_id = ? AND r.status = 'active'
        GROUP BY r.id
        LIMIT 1
        """,
        (user_id,),
    )
    return await cursor.fetchone()


async def log_action(
    connection: aiosqlite.Connection,
    user_id: int | None,
    action: str,
    details: str | None = None,
) -> None:
    """Writes a record into the activity log."""

    await connection.execute(
        "INSERT INTO activity_log (user_id, action, details) VALUES (?, ?, ?)",
        (user_id, action, details),
    )


async def list_activity_log(
    connection: aiosqlite.Connection,
    user_id: int | None = None,
    limit: int | None = 50,
    offset: int | None = 0,
) -> list[ActivityLog]:
    """Returns activity log entries with optional user filtering."""

    limit_value = _normalize_limit(limit, default=50, maximum=500)
    offset_value = _normalize_offset(offset)
    if user_id is None:
        query = """
            SELECT *
            FROM activity_log
            ORDER BY timestamp DESC, id DESC
            LIMIT ? OFFSET ?
        """
        params = (limit_value, offset_value)
    else:
        query = """
            SELECT *
            FROM activity_log
            WHERE user_id = ?
            ORDER BY timestamp DESC, id DESC
            LIMIT ? OFFSET ?
        """
        params = (user_id, limit_value, offset_value)

    cursor = await connection.execute(query, params)
    return [ActivityLog.from_row(row) for row in await cursor.fetchall()]


async def search_expenses_by_text(
    connection: aiosqlite.Connection,
    user_id: int,
    needle: str,
    limit: int | None = 20,
) -> list[Expense]:
    """Searches expenses by notes or OCR text using a parameterized pattern."""

    pattern = f"%{needle.strip()}%"
    if pattern == "%%":
        return []
    cursor = await connection.execute(
        """
        SELECT *
        FROM expenses
        WHERE user_id = ?
          AND (notes LIKE ? OR ocr_raw_text LIKE ? OR category LIKE ?)
        ORDER BY expense_date DESC, id DESC
        LIMIT ?
        """,
        (user_id, pattern, pattern, pattern, _normalize_limit(limit)),
    )
    return [Expense.from_row(row) for row in await cursor.fetchall()]


async def count_user_expenses(connection: aiosqlite.Connection, user_id: int) -> int:
    """Counts all expenses for a user."""

    cursor = await connection.execute(
        "SELECT COUNT(*) AS total FROM expenses WHERE user_id = ?",
        (user_id,),
    )
    row = await cursor.fetchone()
    return int(row["total"] if row else 0)


def get_month_range(reference: date | None = None) -> tuple[date, date]:
    """Returns the first and last day of the month for a reference date."""

    current = reference or date.today()
    first = current.replace(day=1)
    if first.month == 12:
        next_month = date(first.year + 1, 1, 1)
    else:
        next_month = date(first.year, first.month + 1, 1)
    last = next_month - timedelta(days=1)
    return first, last
