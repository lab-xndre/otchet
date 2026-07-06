"""Tests for budget parsing and the /budget command."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bot.handlers import settings
from database.db import SCHEMA, connect


class FakeMessage:
    """Small message double for command handler tests."""

    def __init__(self, text: str, user_id: int | None = 1001) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id) if user_id is not None else None
        self.answers: list[str] = []

    async def answer(self, text: str, reply_markup=None) -> None:
        self.answers.append(text)

    @property
    def last_answer(self) -> str:
        assert self.answers
        return self.answers[-1]


def _run(coro):
    return asyncio.run(coro)


async def _seed_user_with_active_report(database_path: Path) -> None:
    async with await connect(database_path) as connection:
        await connection.executescript(SCHEMA)
        await connection.execute(
            """
            INSERT INTO users (id, telegram_id, full_name, pin_hash, monthly_budget, is_active)
            VALUES (1, '1001', 'User One', 'hash', 100000, 1)
            """
        )
        await connection.execute(
            """
            INSERT INTO reports (
                id, user_id, title, period_start, status,
                total_expenses, budget, balance
            )
            VALUES (1, 1, '2026-06', '2026-06-01', 'active', 25000, 100000, 75000)
            """
        )
        await connection.execute(
            """
            INSERT INTO expenses (id, report_id, user_id, expense_date, category, amount)
            VALUES (1, 1, 1, '2026-06-15', 'Food', 25000)
            """
        )
        await connection.commit()


async def _fetch_budget_state(database_path: Path) -> tuple[float, float, float]:
    async with await connect(database_path) as connection:
        user = await connection.execute("SELECT monthly_budget FROM users WHERE id = 1")
        report = await connection.execute(
            "SELECT total_expenses, budget, balance FROM reports WHERE id = 1"
        )
        user_row = await user.fetchone()
        report_row = await report.fetchone()
        return (
            float(user_row["monthly_budget"]),
            float(report_row["budget"]),
            float(report_row["balance"]),
        )


def _patch_settings(database_path: Path):
    return patch.object(settings, "get_settings", return_value=SimpleNamespace(database_path=database_path))


def test_normalize_budget_accepts_spaces_commas_and_rounds() -> None:
    assert settings._normalize_budget(" 123 456,789 ") == 123456.79


def test_normalize_budget_rejects_empty_non_finite_and_non_positive_values() -> None:
    for raw_value in ("", "nope", "0", "-10", "nan", "inf"):
        assert settings._normalize_budget(raw_value) is None


def test_budget_command_updates_user_and_active_report(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_active_report(database_path))

    with _patch_settings(database_path):
        message = FakeMessage("/budget 150000")
        _run(settings.cmd_budget(message))

    user_budget, report_budget, report_balance = _run(_fetch_budget_state(database_path))
    assert user_budget == 150000
    assert report_budget == 150000
    assert report_balance == 125000
    assert "150 000" in message.last_answer


def test_budget_command_rejects_invalid_values_without_touching_database(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_active_report(database_path))

    with _patch_settings(database_path):
        message = FakeMessage("/budget nan")
        _run(settings.cmd_budget(message))

    assert _run(_fetch_budget_state(database_path)) == (100000.0, 100000.0, 75000.0)
    assert message.answers


def test_budget_command_requires_registered_user(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_active_report(database_path))

    with _patch_settings(database_path):
        message = FakeMessage("/budget 50000", user_id=9999)
        _run(settings.cmd_budget(message))

    assert _run(_fetch_budget_state(database_path)) == (100000.0, 100000.0, 75000.0)
    assert message.answers


def test_budget_command_requires_sender_id(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_user_with_active_report(database_path))

    with _patch_settings(database_path):
        message = FakeMessage("/budget 50000", user_id=None)
        _run(settings.cmd_budget(message))

    assert _run(_fetch_budget_state(database_path)) == (100000.0, 100000.0, 75000.0)
    assert "Telegram ID" in message.last_answer
