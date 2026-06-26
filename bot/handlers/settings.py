"""Настройки пользователя: бюджет и категории."""

from __future__ import annotations

import math

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from config import get_settings
from database.db import connect
from database.queries import get_user_by_telegram_id, update_budget

router = Router()


def _normalize_budget(raw_value: str) -> float | None:
    """Преобразует пользовательский текст в положительное конечное число."""

    cleaned = raw_value.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        budget = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(budget) or budget <= 0:
        return None
    return round(budget, 2)


@router.message(Command("budget"))
async def cmd_budget(message: Message) -> None:
    """Устанавливает новый месячный бюджет."""

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Используйте: /budget 100000")
        return
    budget = _normalize_budget(parts[1])
    if budget is None:
        await message.answer("Бюджет должен быть конечным числом больше нуля.")
        return

    if message.from_user is None:
        await message.answer("Не удалось определить Telegram ID.")
        return

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return
        await update_budget(connection, user.id, budget)
    await message.answer(f"✅ Бюджет обновлён: {budget:,.0f} тг".replace(",", " "))
