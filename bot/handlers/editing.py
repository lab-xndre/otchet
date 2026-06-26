"""Редактирование и удаление расходов."""

from __future__ import annotations

from datetime import date

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import category_keyboard, confirm_delete_keyboard, edit_field_keyboard
from bot.states import EditExpenseState
from config import get_settings
from core.date_parser import parse_date_text
from database.db import connect
from database.models import Expense, User
from database.queries import (
    delete_expense,
    get_active_report,
    get_user_by_telegram_id,
    list_expenses,
    update_expense,
)

router = Router()


@router.message(Command("edit"))
async def cmd_edit(message: Message, state: FSMContext) -> None:
    """Начинает редактирование записи по номеру из команды /list."""

    await state.clear()
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используйте: /edit номер_из_списка, например /edit 3")
        return

    user, expense = await _resolve_expense_by_number(message, int(parts[1]))
    if not user or not expense:
        return

    await state.update_data(edit_expense_id=expense.id)
    await state.set_state(EditExpenseState.waiting_field)
    await message.answer(
        _expense_summary(expense) + "\n\nЧто изменить?",
        reply_markup=edit_field_keyboard(expense.id),
    )


@router.callback_query(StateFilter(EditExpenseState.waiting_field), F.data.startswith("edit:field:"))
async def edit_field_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Запоминает выбранное поле и просит новое значение."""

    _, _, raw_expense_id, field = callback.data.split(":", maxsplit=3)
    if field not in {"date", "amount", "category"} or not raw_expense_id.isdigit():
        await callback.answer()
        return
    await state.update_data(edit_expense_id=int(raw_expense_id), edit_field=field)
    await state.set_state(EditExpenseState.waiting_new_value)

    prompts = {
        "date": "Введите новую дату: 22.01.2026 или 2026-01-22",
        "amount": "Введите новую сумму, например 5420",
        "category": "Выберите категорию или напишите свою.",
    }
    if field == "category":
        await callback.message.answer(prompts[field], reply_markup=category_keyboard("edit_category"))
    else:
        await callback.message.answer(prompts[field])
    await callback.answer()


@router.callback_query(F.data == "edit:cancel")
async def edit_cancel_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Отменяет редактирование записи."""

    await state.clear()
    await callback.message.edit_text("Редактирование отменено.")
    await callback.answer()


@router.callback_query(StateFilter(EditExpenseState.waiting_new_value), F.data.startswith("edit_category:"))
async def edit_category_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обновляет категорию через inline-кнопку."""

    category = callback.data.split(":", maxsplit=1)[1]
    await _apply_edit(callback.message, callback.from_user.id, state, category)
    await callback.answer()


@router.message(EditExpenseState.waiting_new_value)
async def edit_new_value(message: Message, state: FSMContext) -> None:
    """Принимает новое значение поля расхода и сохраняет его."""

    await _apply_edit(message, message.from_user.id, state, message.text or "")


@router.message(Command("delete"))
async def cmd_delete(message: Message, state: FSMContext) -> None:
    """Просит подтвердить удаление расхода по номеру из /list."""

    await state.clear()
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используйте: /delete номер_из_списка, например /delete 3")
        return

    _, expense = await _resolve_expense_by_number(message, int(parts[1]))
    if not expense:
        return
    await message.answer(
        _expense_summary(expense) + "\n\nУдалить эту запись?",
        reply_markup=confirm_delete_keyboard(expense.id),
    )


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


async def _resolve_expense_by_number(message: Message, number: int) -> tuple[User | None, Expense | None]:
    """Находит расход по порядковому номеру текущего отчёта."""

    if number < 1:
        await message.answer("Номер записи должен быть больше нуля.")
        return None, None

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return None, None
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return user, None
        expenses = await list_expenses(connection, report.id, limit=1000)

    if number > len(expenses):
        await message.answer(f"Записи с номером {number} нет. Проверь /list.")
        return user, None
    return user, expenses[number - 1]


async def _apply_edit(message: Message, telegram_id: int, state: FSMContext, raw_value: str) -> None:
    """Проверяет и сохраняет новое значение выбранного поля."""

    data = await state.get_data()
    expense_id = data.get("edit_expense_id")
    field = data.get("edit_field")
    if not expense_id or not field:
        await state.clear()
        await message.answer("Не нашёл редактируемую запись. Начните заново через /edit.")
        return

    try:
        update_fields = _build_update_fields(str(field), raw_value)
    except ValueError as exc:
        await message.answer(str(exc))
        return

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(telegram_id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return
        updated = await update_expense(connection, int(expense_id), user.id, **update_fields)

    await state.clear()
    await message.answer("✅ Запись обновлена." if updated else "Не удалось обновить запись.")


def _build_update_fields(field: str, raw_value: str) -> dict:
    """Преобразует пользовательский ввод в поля для SQL-обновления."""

    value = raw_value.strip()
    if field == "date":
        parsed = parse_date_text(value) or _parse_iso_date(value)
        if parsed is None:
            raise ValueError("Не понял дату. Пример: 22.01.2026 или 2026-01-22")
        return {"expense_date": parsed, "manually_edited": True}
    if field == "amount":
        try:
            amount = float(value.replace(" ", "").replace(",", "."))
        except ValueError as exc:
            raise ValueError("Сумма должна быть числом, например 5420") from exc
        if amount < 0:
            raise ValueError("Сумма не может быть отрицательной.")
        return {"amount": amount, "manually_edited": True}
    if field == "category":
        if not value:
            raise ValueError("Категория не может быть пустой.")
        return {"category": value, "manually_edited": True}
    raise ValueError("Неизвестное поле для редактирования.")


def _parse_iso_date(value: str) -> date | None:
    """Пробует разобрать дату в формате ISO."""

    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _expense_summary(expense: Expense) -> str:
    """Формирует короткое описание расхода."""

    amount = f"{expense.amount:,.0f}".replace(",", " ")
    return f"{expense.expense_date.strftime('%d.%m.%Y')} | {expense.category} | {amount} тг"
