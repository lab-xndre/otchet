"""Safe SQLite queries for the app."""

from __future__ import annotations

import secrets
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

import aiosqlite
import bcrypt

from database.models import (
    DEFAULT_CATEGORIES,
    ActivityLog,
    Category,
    Expense,
    ExpenseDraft,
    PendingJob,
    Report,
    User,
)

LOGIN_PIN_ATTACHED = "attached"
LOGIN_PIN_ALREADY_LINKED = "already_linked"
LOGIN_PIN_INVALID = "invalid"
LOGIN_PIN_TELEGRAM_CONFLICT = "telegram_conflict"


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
        draft.receipt_type,
        draft.article,
        draft.target_direction,
        path_to_db(draft.receipt_original_path),
        path_to_db(draft.receipt_processed_path),
        draft.ocr_raw_text,
        draft.ocr_confidence,
        int(draft.manually_edited),
        draft.notes,
        draft.telegram_file_id,
    )


def _pending_receipt_payload(draft: ExpenseDraft) -> dict[str, Any]:
    """Serializes an ``ExpenseDraft`` for durable retry."""

    return {
        "user_id": draft.user_id,
        "report_id": draft.report_id,
        "expense_date": draft.expense_date.isoformat(),
        "category": draft.category,
        "amount": float(draft.amount),
        "receipt_type": draft.receipt_type,
        "article": draft.article,
        "target_direction": draft.target_direction,
        "receipt_original_path": path_to_db(draft.receipt_original_path),
        "receipt_processed_path": path_to_db(draft.receipt_processed_path),
        "ocr_raw_text": draft.ocr_raw_text,
        "ocr_confidence": draft.ocr_confidence,
        "manually_edited": bool(draft.manually_edited),
        "notes": draft.notes,
        "telegram_file_id": draft.telegram_file_id,
    }


def _expense_draft_from_payload(payload: Mapping[str, Any]) -> ExpenseDraft:
    """Rebuilds an ``ExpenseDraft`` from pending job payload."""

    return ExpenseDraft(
        user_id=int(payload["user_id"]),
        report_id=int(payload["report_id"]),
        expense_date=date.fromisoformat(str(payload["expense_date"])),
        category=str(payload["category"]),
        amount=float(payload["amount"]),
        receipt_type=payload.get("receipt_type"),
        article=payload.get("article"),
        target_direction=payload.get("target_direction"),
        receipt_original_path=path_from_db(payload.get("receipt_original_path")),
        receipt_processed_path=path_from_db(payload.get("receipt_processed_path")),
        ocr_raw_text=payload.get("ocr_raw_text"),
        ocr_confidence=(
            float(payload["ocr_confidence"])
            if payload.get("ocr_confidence") is not None
            else None
        ),
        manually_edited=bool(payload.get("manually_edited")),
        notes=payload.get("notes"),
        telegram_file_id=payload.get("telegram_file_id"),
    )


def _status_filter(statuses: str | Iterable[str] | None) -> tuple[list[str], str]:
    """Normalizes pending job status filters for parameterized SQL."""

    if statuses is None:
        values: list[str] = []
    elif isinstance(statuses, str):
        values = [statuses]
    else:
        values = [str(status) for status in statuses]
    placeholders = ", ".join("?" for _ in values)
    return values, placeholders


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


async def get_any_user_by_telegram_id(
    connection: aiosqlite.Connection,
    telegram_id: str,
) -> User | None:
    """Fetches any user bound to a Telegram id, including inactive rows."""

    cursor = await connection.execute(
        """
        SELECT *
        FROM users
        WHERE telegram_id = ?
        ORDER BY is_active DESC, id DESC
        LIMIT 1
        """,
        (telegram_id,),
    )
    row = await cursor.fetchone()
    return User.from_row(row) if row else None


async def get_active_user_by_pin(
    connection: aiosqlite.Connection,
    pin: str,
) -> User | None:
    """Finds an active user whose bcrypt PIN hash matches ``pin``."""

    cursor = await connection.execute(
        "SELECT * FROM users WHERE is_active = 1 ORDER BY id ASC"
    )
    rows = await cursor.fetchall()
    for row in rows:
        user = User.from_row(row)
        try:
            if verify_pin(pin, user.pin_hash):
                return user
        except ValueError:
            continue
    return None


async def attach_telegram_id_by_pin(
    connection: aiosqlite.Connection,
    telegram_id: str,
    pin: str,
) -> tuple[str, User | None]:
    """Binds ``telegram_id`` to the active profile protected by ``pin``.

    The function never overwrites a profile already bound to the incoming
    Telegram id. It returns a small status code so handlers can keep UX clear
    without leaking which unrelated profile exists.
    """

    target_user = await get_active_user_by_pin(connection, pin)
    if target_user is None:
        return LOGIN_PIN_INVALID, None

    existing_user = await get_any_user_by_telegram_id(connection, telegram_id)
    if existing_user is not None:
        if existing_user.is_active and existing_user.id == target_user.id:
            await touch_user(connection, target_user.id)
            refreshed = await get_user_by_id(connection, target_user.id)
            return LOGIN_PIN_ALREADY_LINKED, refreshed or target_user
        return LOGIN_PIN_TELEGRAM_CONFLICT, None

    try:
        cursor = await connection.execute(
            """
            UPDATE users
            SET telegram_id = ?,
                last_active = CURRENT_TIMESTAMP
            WHERE id = ? AND is_active = 1
            """,
            (telegram_id, target_user.id),
        )
        if cursor.rowcount == 0:
            await connection.rollback()
            return LOGIN_PIN_INVALID, None
        await log_action(connection, target_user.id, "login_attach", "Telegram ID updated by PIN login")
        await connection.commit()
        refreshed = await get_user_by_id(connection, target_user.id)
        return LOGIN_PIN_ATTACHED, refreshed or target_user
    except aiosqlite.IntegrityError:
        await connection.rollback()
        return LOGIN_PIN_TELEGRAM_CONFLICT, None
    except Exception:
        await connection.rollback()
        raise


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


async def update_report_budget(
    connection: aiosqlite.Connection,
    report_id: int,
    user_id: int,
    budget: float,
) -> None:
    """Updates one report budget without changing the user's future-month default."""

    try:
        await _ensure_report_belongs_to_user(connection, report_id, user_id)
        await connection.execute(
            "UPDATE reports SET budget = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (float(budget), report_id),
        )
        await recalculate_report(connection, report_id)
        await log_action(connection, user_id, "update_report_budget", str(budget))
        await connection.commit()
    except Exception:
        await connection.rollback()
        raise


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
                receipt_type, article, target_direction,
                receipt_original_path, receipt_processed_path, ocr_raw_text,
                ocr_confidence, manually_edited, notes, telegram_file_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


async def create_pending_job(
    connection: aiosqlite.Connection,
    job_type: str,
    payload: Mapping[str, Any],
    user_id: int | None = None,
    report_id: int | None = None,
    error_message: str | None = None,
    status: str = "pending",
) -> int:
    """Stores a durable job for later manual or scheduled retry."""

    try:
        cursor = await connection.execute(
            """
            INSERT INTO pending_jobs (
                job_type, status, user_id, report_id, payload_json, error_message
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                job_type,
                status,
                user_id,
                report_id,
                json.dumps(dict(payload), sort_keys=True),
                error_message,
            ),
        )
        job_id = int(cursor.lastrowid)
        await log_action(connection, user_id, "pending_job_created", f"job_id={job_id};type={job_type}")
        await connection.commit()
        return job_id
    except Exception:
        await connection.rollback()
        raise


async def enqueue_pending_receipt(
    connection: aiosqlite.Connection,
    draft: ExpenseDraft,
    error_message: str | None = None,
) -> int:
    """Stores a receipt expense draft that failed to save."""

    return await create_pending_job(
        connection,
        job_type="receipt_expense",
        payload=_pending_receipt_payload(draft),
        user_id=draft.user_id,
        report_id=draft.report_id,
        error_message=error_message,
    )


async def get_pending_job(connection: aiosqlite.Connection, job_id: int) -> PendingJob | None:
    """Fetches one pending job by id."""

    cursor = await connection.execute("SELECT * FROM pending_jobs WHERE id = ?", (job_id,))
    row = await cursor.fetchone()
    return PendingJob.from_row(row) if row else None


async def list_pending_jobs(
    connection: aiosqlite.Connection,
    user_id: int | None = None,
    job_type: str | None = None,
    statuses: str | Iterable[str] | None = ("pending", "failed"),
    limit: int | None = 20,
    offset: int | None = 0,
) -> list[PendingJob]:
    """Lists durable jobs that can be inspected or retried."""

    filters: list[str] = []
    params: list[Any] = []
    status_values, status_placeholders = _status_filter(statuses)
    if status_values:
        filters.append(f"status IN ({status_placeholders})")
        params.extend(status_values)
    if user_id is not None:
        filters.append("user_id = ?")
        params.append(user_id)
    if job_type is not None:
        filters.append("job_type = ?")
        params.append(job_type)

    where_sql = f"WHERE {' AND '.join(filters)}" if filters else ""
    params.extend([_normalize_limit(limit, default=20, maximum=100), _normalize_offset(offset)])
    cursor = await connection.execute(
        f"""
        SELECT *
        FROM pending_jobs
        {where_sql}
        ORDER BY created_at ASC, id ASC
        LIMIT ? OFFSET ?
        """,
        params,
    )
    return [PendingJob.from_row(row) for row in await cursor.fetchall()]


async def retry_pending_receipt(connection: aiosqlite.Connection, job_id: int) -> int:
    """Retries a queued receipt expense and marks the job result."""

    job = await get_pending_job(connection, job_id)
    if job is None:
        raise ValueError("Pending job was not found.")
    if job.job_type != "receipt_expense":
        raise ValueError("Pending job is not a receipt expense.")
    if job.status == "done":
        raise ValueError("Pending job is already done.")

    payload = json.loads(job.payload_json)
    draft = _expense_draft_from_payload(payload)
    try:
        await connection.execute(
            """
            UPDATE pending_jobs
            SET status = 'processing',
                attempts = attempts + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (job_id,),
        )
        await connection.commit()
        expense_id = await add_expense(connection, draft)
        await connection.execute(
            """
            UPDATE pending_jobs
            SET status = 'done',
                error_message = NULL,
                completed_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (job_id,),
        )
        await log_action(connection, draft.user_id, "pending_receipt_retried", f"job_id={job_id};expense_id={expense_id}")
        await connection.commit()
        return expense_id
    except Exception as exc:
        await connection.rollback()
        await connection.execute(
            """
            UPDATE pending_jobs
            SET status = 'failed',
                error_message = ?,
                next_retry_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (str(exc), job_id),
        )
        await connection.commit()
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
        "receipt_type",
        "article",
        "target_direction",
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
