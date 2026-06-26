"""Настройки пользователя: бюджет и категории."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from config import get_settings
from database.db import connect
from database.queries import get_user_by_telegram_id, update_budget

router = Router()


@router.message(Command("budget"))
async def cmd_budget(message: Message) -> None:
    """Устанавливает новый месячный бюджет."""

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Используйте: /budget 100000")
        return
    try:
        budget = float(parts[1].replace(" ", "").replace(",", "."))
    except ValueError:
        await message.answer("Бюджет должен быть числом.")
        return
    if budget <= 0:
        await message.answer("Бюджет должен быть больше нуля.")
        return

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return
        await update_budget(connection, user.id, budget)
    await message.answer(f"✅ Бюджет обновлён: {budget:,.0f} тг".replace(",", " "))
