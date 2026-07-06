"""Tests for owner-only /admin commands."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bot.handlers import admin
from database.db import SCHEMA, connect


_NO_BOT = object()


class FakeBot:
    """Small bot double for broadcast tests."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    async def send_message(self, chat_id: str, text: str) -> None:
        self.messages.append((chat_id, text))


class FakeMessage:
    """Small message double for admin command tests."""

    def __init__(self, text: str, user_id: int | None = 42, bot=_NO_BOT) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id) if user_id is not None else None
        self._bot = bot
        self.answers: list[str] = []

    @property
    def bot(self):
        if self._bot is _NO_BOT:
            raise RuntimeError("Bot instance is not attached")
        return self._bot

    async def answer(self, text: str, reply_markup=None) -> None:
        self.answers.append(text)

    @property
    def last_answer(self) -> str:
        assert self.answers
        return self.answers[-1]


def _run(coro):
    return asyncio.run(coro)


async def _seed_database(database_path: Path) -> None:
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
            INSERT INTO users (id, telegram_id, full_name, pin_hash, monthly_budget, is_active)
            VALUES (2, '1002', 'User Two', 'hash', 150000, 1)
            """
        )
        await connection.execute(
            """
            INSERT INTO reports (id, user_id, title, period_start, status, budget, balance)
            VALUES (1, 2, '2026-06', '2026-06-01', 'active', 150000, 150000)
            """
        )
        await connection.commit()


async def _user_exists(database_path: Path, user_id: int) -> bool:
    async with await connect(database_path) as connection:
        cursor = await connection.execute("SELECT id FROM users WHERE id = ?", (user_id,))
        return await cursor.fetchone() is not None


def _patch_admin(database_path: Path, admin_id: str | None = "42"):
    return patch.object(
        admin,
        "get_settings",
        return_value=SimpleNamespace(database_path=database_path, admin_telegram_id=admin_id),
    )


def test_admin_command_rejects_regular_user(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path):
        message = FakeMessage("/admin users", user_id=1001)
        _run(admin.cmd_admin(message))

    assert "только администратору" in message.last_answer


def test_admin_command_requires_sender_id(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path):
        message = FakeMessage("/admin users", user_id=None)
        _run(admin.cmd_admin(message))

    assert "Telegram ID" in message.last_answer


def test_admin_command_reports_missing_admin_configuration(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path, admin_id=None):
        message = FakeMessage("/admin users", user_id=42)
        _run(admin.cmd_admin(message))

    assert "не настроен" in message.last_answer


def test_admin_users_rejects_unexpected_payload(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path):
        message = FakeMessage("/admin users now")
        _run(admin.cmd_admin(message))

    assert "/admin users" in message.last_answer


def test_admin_broadcast_requires_text(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path):
        message = FakeMessage("/admin broadcast")
        _run(admin.cmd_admin(message))

    assert "/admin broadcast" in message.last_answer


def test_admin_broadcast_requires_bot_instance(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_admin(database_path):
        message = FakeMessage("/admin broadcast Hello")
        _run(admin.cmd_admin(message))

    assert "Telegram API" in message.last_answer


def test_admin_broadcast_sends_to_active_users(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))
    fake_bot = FakeBot()

    with _patch_admin(database_path):
        message = FakeMessage("/admin broadcast Hello", bot=fake_bot)
        _run(admin.cmd_admin(message))

    assert fake_bot.messages == [("1001", "Hello"), ("1002", "Hello")]
    assert "Отправлено: 2" in message.last_answer


def test_admin_delete_user_rejects_bad_payload(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    with _patch_admin(database_path):
        for command in ("/admin delete_user", "/admin delete_user nope", "/admin delete_user 0"):
            message = FakeMessage(command)
            _run(admin.cmd_admin(message))
            assert "/admin delete_user" in message.last_answer


def test_admin_delete_user_removes_existing_user(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_admin(database_path):
        message = FakeMessage("/admin delete_user 2")
        _run(admin.cmd_admin(message))

    assert not _run(_user_exists(database_path, 2))
    assert "User Two" in message.last_answer
