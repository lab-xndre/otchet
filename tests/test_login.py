"""Tests for PIN-based profile binding."""

from __future__ import annotations

import asyncio
from pathlib import Path

from database.db import SCHEMA, connect
from database.queries import (
    LOGIN_PIN_ALREADY_LINKED,
    LOGIN_PIN_ATTACHED,
    LOGIN_PIN_INVALID,
    LOGIN_PIN_TELEGRAM_CONFLICT,
    attach_telegram_id_by_pin,
    create_user,
    get_user_by_telegram_id,
)


async def _prepare_database(database_path: Path):
    connection = await connect(database_path)
    await connection.executescript(SCHEMA)
    await connection.commit()
    return connection


def _run(coro):
    return asyncio.run(coro)


def test_login_pin_attaches_new_telegram_id(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    async def _case() -> None:
        async with await _prepare_database(database_path) as connection:
            user_id, pin = await create_user(connection, "old-telegram", "User One", 100000)

            status, user = await attach_telegram_id_by_pin(connection, "new-telegram", pin)

            assert status == LOGIN_PIN_ATTACHED
            assert user is not None
            assert user.id == user_id
            assert user.telegram_id == "new-telegram"
            assert await get_user_by_telegram_id(connection, "old-telegram") is None
            rebound = await get_user_by_telegram_id(connection, "new-telegram")
            assert rebound is not None
            assert rebound.id == user_id

    _run(_case())


def test_login_pin_accepts_already_linked_profile(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    async def _case() -> None:
        async with await _prepare_database(database_path) as connection:
            user_id, pin = await create_user(connection, "1001", "User One", 100000)

            status, user = await attach_telegram_id_by_pin(connection, "1001", pin)

            assert status == LOGIN_PIN_ALREADY_LINKED
            assert user is not None
            assert user.id == user_id
            assert user.telegram_id == "1001"

    _run(_case())


def test_login_pin_rejects_wrong_pin_without_rebinding(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    async def _case() -> None:
        async with await _prepare_database(database_path) as connection:
            user_id, _pin = await create_user(connection, "1001", "User One", 100000)

            status, user = await attach_telegram_id_by_pin(connection, "2002", "000000")

            assert status == LOGIN_PIN_INVALID
            assert user is None
            original = await get_user_by_telegram_id(connection, "1001")
            assert original is not None
            assert original.id == user_id
            assert await get_user_by_telegram_id(connection, "2002") is None

    _run(_case())


def test_login_pin_does_not_overwrite_existing_telegram_profile(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"

    async def _case() -> None:
        async with await _prepare_database(database_path) as connection:
            first_user_id, first_pin = await create_user(connection, "1001", "User One", 100000)
            second_user_id, _second_pin = await create_user(connection, "2002", "User Two", 200000)

            status, user = await attach_telegram_id_by_pin(connection, "2002", first_pin)

            assert status == LOGIN_PIN_TELEGRAM_CONFLICT
            assert user is None
            first_user = await get_user_by_telegram_id(connection, "1001")
            second_user = await get_user_by_telegram_id(connection, "2002")
            assert first_user is not None
            assert second_user is not None
            assert first_user.id == first_user_id
            assert second_user.id == second_user_id

    _run(_case())
