"""Проверки SQLite-слоя запросов."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from database.db import SCHEMA, connect
from database.models import ExpenseDraft
from database.queries import add_expense, get_report_by_id, list_user_categories


def _run(coro):
    """Запускает async-корутины в синхронном тесте."""

    return asyncio.run(coro)


async def _seed_two_users_with_reports(database_path: Path) -> None:
    """Создаёт двух пользователей с отдельными активными отчётами."""

    async with await connect(database_path) as connection:
        await connection.executescript(SCHEMA)
        await connection.executemany(
            """
            INSERT INTO users (id, telegram_id, full_name, pin_hash, monthly_budget, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            [
                (1, "1001", "User One", "hash", 1000),
                (2, "1002", "User Two", "hash", 2000),
            ],
        )
        await connection.executemany(
            """
            INSERT INTO reports (id, user_id, title, period_start, status, budget, balance)
            VALUES (?, ?, ?, ?, 'active', ?, ?)
            """,
            [
                (1, 1, "2026-06", "2026-06-01", 1000, 1000),
                (2, 2, "2026-06", "2026-06-01", 2000, 2000),
            ],
        )
        await connection.commit()


def test_add_expense_rejects_report_owned_by_another_user(tmp_path) -> None:
    """Нельзя добавить расход одного пользователя в отчёт другого."""

    database_path = tmp_path / "autoreports.db"
    _run(_seed_two_users_with_reports(database_path))

    async def _attempt_cross_user_insert() -> tuple[int, float, float]:
        async with await connect(database_path) as connection:
            draft = ExpenseDraft(
                user_id=1,
                report_id=2,
                expense_date=date(2026, 6, 10),
                category="Food",
                amount=125,
            )
            try:
                await add_expense(connection, draft)
            except ValueError as exc:
                assert "не принадлежит пользователю" in str(exc)
            else:
                raise AssertionError("Расход в чужой отчёт должен быть отклонён.")

            report = await get_report_by_id(connection, 2)
            cursor = await connection.execute("SELECT COUNT(*) AS total FROM expenses")
            expense_count = int((await cursor.fetchone())["total"])
            assert report is not None
            return expense_count, report.total_expenses, report.balance

    expense_count, total_expenses, balance = _run(_attempt_cross_user_insert())

    assert expense_count == 0
    assert total_expenses == 0
    assert balance == 2000


def test_add_expense_updates_only_own_report_and_category_usage(tmp_path) -> None:
    """A valid expense updates the owner's report totals and category usage."""

    database_path = tmp_path / "autoreports.db"
    _run(_seed_two_users_with_reports(database_path))

    async def _insert_and_fetch_state() -> tuple[int, float, float, int, float, float]:
        async with await connect(database_path) as connection:
            draft = ExpenseDraft(
                user_id=1,
                report_id=1,
                expense_date=date(2026, 6, 10),
                category="Food",
                amount=125,
            )
            expense_id = await add_expense(connection, draft)
            own_report = await get_report_by_id(connection, 1)
            other_report = await get_report_by_id(connection, 2)
            categories = await list_user_categories(connection, 1)
            food = next(category for category in categories if category.name == "Food")
            assert own_report is not None
            assert other_report is not None
            return (
                expense_id,
                own_report.total_expenses,
                own_report.balance,
                int(food.usage_count),
                other_report.total_expenses,
                other_report.balance,
            )

    expense_id, own_total, own_balance, food_usage, other_total, other_balance = _run(_insert_and_fetch_state())

    assert expense_id == 1
    assert own_total == 125
    assert own_balance == 875
    assert food_usage == 1
    assert other_total == 0
    assert other_balance == 2000
