"""Tests for durable pending job retries."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from database.db import SCHEMA, connect
from database.models import ExpenseDraft
from database.queries import (
    enqueue_pending_receipt,
    get_pending_job,
    get_report_by_id,
    list_pending_jobs,
    retry_pending_receipt,
)


def _run(coro):
    """Runs an async test helper."""

    return asyncio.run(coro)


async def _seed_user_with_report(database_path: Path) -> None:
    """Creates one active report for pending receipt tests."""

    async with await connect(database_path) as connection:
        await connection.executescript(SCHEMA)
        await connection.execute(
            """
            INSERT INTO users (id, telegram_id, full_name, pin_hash, monthly_budget, is_active)
            VALUES (1, '1001', 'User One', 'hash', 1000, 1)
            """
        )
        await connection.execute(
            """
            INSERT INTO reports (id, user_id, title, period_start, status, budget, balance)
            VALUES (1, 1, '2026-06', '2026-06-01', 'active', 1000, 1000)
            """
        )
        await connection.commit()


def test_enqueue_pending_receipt_stores_serialized_draft(tmp_path) -> None:
    """A failed receipt save can be stored as a durable pending job."""

    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_report(database_path))

    async def _enqueue_and_fetch():
        async with await connect(database_path) as connection:
            draft = ExpenseDraft(
                user_id=1,
                report_id=1,
                expense_date=date(2026, 6, 15),
                category="Food",
                amount=2500,
                receipt_original_path=tmp_path / "original.jpg",
                receipt_processed_path=tmp_path / "processed.jpg",
                ocr_raw_text="TOTAL 2500",
                telegram_file_id="telegram-file-id",
            )
            job_id = await enqueue_pending_receipt(connection, draft, "temporary database error")
            job = await get_pending_job(connection, job_id)
            jobs = await list_pending_jobs(connection, user_id=1, job_type="receipt_expense")
            assert job is not None
            return job, jobs

    job, jobs = _run(_enqueue_and_fetch())

    assert job.job_type == "receipt_expense"
    assert job.status == "pending"
    assert job.user_id == 1
    assert job.report_id == 1
    assert job.error_message == "temporary database error"
    assert "telegram-file-id" in job.payload_json
    assert [item.id for item in jobs] == [job.id]


def test_retry_pending_receipt_creates_expense_and_marks_done(tmp_path) -> None:
    """Retrying a pending receipt inserts the expense and closes the job."""

    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_report(database_path))

    async def _retry_and_fetch_state():
        async with await connect(database_path) as connection:
            draft = ExpenseDraft(
                user_id=1,
                report_id=1,
                expense_date=date(2026, 6, 15),
                category="Food",
                amount=250,
                receipt_original_path=tmp_path / "original.jpg",
                receipt_processed_path=tmp_path / "processed.jpg",
                ocr_raw_text="TOTAL 250",
                telegram_file_id="telegram-file-id",
            )
            job_id = await enqueue_pending_receipt(connection, draft, "first save failed")
            expense_id = await retry_pending_receipt(connection, job_id)
            job = await get_pending_job(connection, job_id)
            report = await get_report_by_id(connection, 1)
            cursor = await connection.execute("SELECT COUNT(*) AS total FROM expenses")
            expense_count = int((await cursor.fetchone())["total"])
            assert job is not None
            assert report is not None
            return expense_id, job.status, job.attempts, expense_count, report.total_expenses, report.balance

    expense_id, status, attempts, expense_count, total_expenses, balance = _run(_retry_and_fetch_state())

    assert expense_id == 1
    assert status == "done"
    assert attempts == 1
    assert expense_count == 1
    assert total_expenses == 250
    assert balance == 750


def test_retry_pending_receipt_marks_failed_when_report_is_wrong(tmp_path) -> None:
    """A retry failure is kept in the queue with a failed status."""

    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_report(database_path))

    async def _retry_invalid_job():
        async with await connect(database_path) as connection:
            draft = ExpenseDraft(
                user_id=1,
                report_id=1,
                expense_date=date(2026, 6, 15),
                category="Food",
                amount=250,
            )
            job_id = await enqueue_pending_receipt(connection, draft, "first save failed")
            await connection.execute("DELETE FROM reports WHERE id = 1")
            await connection.commit()
            try:
                await retry_pending_receipt(connection, job_id)
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid pending receipt should not be marked done.")
            job = await get_pending_job(connection, job_id)
            cursor = await connection.execute("SELECT COUNT(*) AS total FROM expenses")
            expense_count = int((await cursor.fetchone())["total"])
            assert job is not None
            return job.status, job.attempts, expense_count

    status, attempts, expense_count = _run(_retry_invalid_job())

    assert status == "failed"
    assert attempts == 1
    assert expense_count == 0
