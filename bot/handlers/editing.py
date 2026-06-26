"""Редактирование и удаление расходов."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.keyboards import confirm_delete_keyboard
from config import get_settings
from database.db import connect
from database.queries import delete_expense, get_user_by_telegram_id

router = Router()


@router.message(Command("edit"))
async def cmd_edit(message: Message) -> None:
    """Сообщает о текущем статусе редактирования расходов."""

    await message.answer("Редактирование по полям будет добавлено в следующем этапе. Пока можно удалить запись через /delete ID.")


@router.message(Command("delete"))
async def cmd_delete(message: Message) -> None:
    """Просит подтвердить удаление расхода по ID."""

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используйте: /delete ID")
        return
    await message.answer("Удалить эту запись?", reply_markup=confirm_delete_keyboard(int(parts[1])))


@router.callback_query(F.data.startswith("delete:"))
async def delete_callback(callback: CallbackQuery) -> None:
    """Удаляет расход после подтверждения inline-кнопкой."""

    if callback.data == "delete:no":
        await callback.message.edit_text("Удаление отменено.")
        await callback.answer()
        return
    _, _, raw_id = callback.data.partition("delete:yes:")
    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(callback.from_user.id))
        if not user:
            await callback.message.edit_text("Сначала зарегистрируйся: /register")
            await callback.answer()
            return
        deleted = await delete_expense(connection, int(raw_id), user.id)
    await callback.message.edit_text("✅ Запись удалена." if deleted else "Запись не найдена.")
    await callback.answer()
