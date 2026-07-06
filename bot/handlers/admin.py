"""Админ-команды владельца бота."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from config import get_settings
from database.db import connect

router = Router()
logger = logging.getLogger(__name__)


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    """Обрабатывает команды владельца бота."""

    guard_message = _admin_guard_message(message)
    if guard_message is not None:
        await message.answer(guard_message)
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) == 1:
        await message.answer(_admin_help())
        return

    action = parts[1].lower()
    payload = parts[2] if len(parts) == 3 else ""
    if action == "users":
        if payload:
            await message.answer("Команда не принимает дополнительные параметры. Используй: /admin users")
            return
        await _send_users(message)
    elif action == "stats":
        if payload:
            await message.answer("Команда не принимает дополнительные параметры. Используй: /admin stats")
            return
        await _send_stats(message)
    elif action == "broadcast":
        await _broadcast(message, payload)
    elif action == "delete_user":
        await _delete_user(message, payload)
    else:
        await message.answer(_admin_help())


def _admin_guard_message(message: Message) -> str | None:
    """Возвращает причину отказа или None, если отправитель является админом."""

    admin_id = get_settings().admin_telegram_id
    if not admin_id:
        return "Админ-доступ не настроен. Укажи ADMIN_TELEGRAM_ID в переменных окружения."
    if message.from_user is None:
        return "Не удалось определить Telegram ID. Открой личный чат с ботом и повтори команду."
    if str(message.from_user.id) != str(admin_id):
        return "Эта команда доступна только администратору."
    return None


def _is_admin(message: Message) -> bool:
    """Проверяет Telegram ID отправителя по ADMIN_TELEGRAM_ID."""

    return _admin_guard_message(message) is None


def _admin_help() -> str:
    """Возвращает справку по админ-командам."""

    return (
        "Админ-команды:\n"
        "/admin users — список пользователей\n"
        "/admin stats — общая статистика\n"
        "/admin broadcast текст — отправить сообщение всем активным пользователям\n"
        "/admin delete_user id — удалить пользователя и его данные"
    )


async def _send_users(message: Message) -> None:
    """Отправляет список активных пользователей."""

    settings = get_settings()
    async with await connect(settings.database_path) as connection:
        cursor = await connection.execute(
            """
            SELECT
                u.id,
                u.telegram_id,
                u.full_name,
                u.monthly_budget,
                u.created_at,
                COUNT(e.id) AS expense_count
            FROM users u
            LEFT JOIN expenses e ON e.user_id = u.id
            WHERE u.is_active = 1
            GROUP BY u.id
            ORDER BY u.created_at DESC
            LIMIT 50
            """
        )
        users = await cursor.fetchall()

    if not users:
        await message.answer("Пользователей пока нет.")
        return

    lines = ["Пользователи:"]
    for user in users:
        lines.append(
            f"{user['id']}. {user['full_name']} | tg:{user['telegram_id']} | "
            f"бюджет {_money(user['monthly_budget'])} | записей {user['expense_count']}"
        )
    await message.answer("\n".join(lines))


async def _send_stats(message: Message) -> None:
    """Отправляет общую статистику бота."""

    settings = get_settings()
    async with await connect(settings.database_path) as connection:
        stats = {}
        for key, query in {
            "users": "SELECT COUNT(*) AS value FROM users WHERE is_active = 1",
            "reports": "SELECT COUNT(*) AS value FROM reports",
            "expenses": "SELECT COUNT(*) AS value FROM expenses",
            "total": "SELECT COALESCE(SUM(amount), 0) AS value FROM expenses",
        }.items():
            cursor = await connection.execute(query)
            row = await cursor.fetchone()
            stats[key] = row["value"] if row else 0

    await message.answer(
        "Статистика:\n"
        f"Пользователей: {stats['users']}\n"
        f"Отчётов: {stats['reports']}\n"
        f"Расходов: {stats['expenses']}\n"
        f"Сумма расходов: {_money(stats['total'])} тг"
    )


async def _broadcast(message: Message, payload: str) -> None:
    """Рассылает текст всем активным пользователям."""

    text = payload.strip()
    if not text:
        await message.answer("Используйте: /admin broadcast текст сообщения")
        return

    bot = _get_message_bot(message)
    if bot is None:
        await message.answer("Не удалось получить доступ к Telegram API для рассылки. Повтори команду позже.")
        return

    settings = get_settings()
    async with await connect(settings.database_path) as connection:
        cursor = await connection.execute(
            "SELECT telegram_id FROM users WHERE is_active = 1 ORDER BY id"
        )
        users = await cursor.fetchall()

    sent = 0
    failed = 0
    for user in users:
        try:
            await bot.send_message(chat_id=user["telegram_id"], text=text)
            sent += 1
        except Exception as exc:
            failed += 1
            logger.warning("Не удалось отправить broadcast пользователю %s: %s", user["telegram_id"], exc)

    await message.answer(f"Рассылка завершена. Отправлено: {sent}, ошибок: {failed}.")


async def _delete_user(message: Message, payload: str) -> None:
    """Удаляет пользователя и связанные данные через каскады SQLite."""

    raw_user_id = payload.strip()
    if not raw_user_id.isdigit() or int(raw_user_id) <= 0:
        await message.answer("Используйте: /admin delete_user id")
        return

    settings = get_settings()
    async with await connect(settings.database_path) as connection:
        cursor = await connection.execute(
            "SELECT full_name FROM users WHERE id = ?",
            (int(raw_user_id),),
        )
        user = await cursor.fetchone()
        if not user:
            await message.answer("Пользователь не найден.")
            return
        await connection.execute("DELETE FROM users WHERE id = ?", (int(raw_user_id),))
        await connection.commit()

    await message.answer(f"Пользователь удалён: {user['full_name']}")


def _get_message_bot(message: Message) -> Any | None:
    """Безопасно достаёт bot из Message для тестов и редких контекстов без bot."""

    try:
        return message.bot
    except (AttributeError, RuntimeError):
        return None


def _money(value: float) -> str:
    """Форматирует сумму для Telegram-сообщений."""

    return f"{float(value or 0):,.0f}".replace(",", " ")
