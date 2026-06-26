"""Прием, распознавание и подтверждение чеков."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import category_keyboard, receipt_confirmation_keyboard
from bot.states import ReceiptState
from config import get_settings
from core.classifier import guess_category
from core.date_parser import parse_date_text
from core.image_processor import process_receipt_image
from core.ocr import read_and_extract
from database.db import connect
from database.models import ExpenseDraft
from database.queries import add_expense, get_active_report, get_user_by_telegram_id

router = Router()

MAX_RECEIPT_PHOTO_BYTES = 10 * 1024 * 1024


@router.message(StateFilter(None), F.photo)
async def handle_receipt_photo(message: Message, state: FSMContext) -> None:
    """Скачивает фото чека, распознает данные и просит подтверждение."""

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return

        period_key = str(report.title or date.today().strftime("%Y-%m"))
        original_dir = app_settings.receipts_dir / str(user.id) / period_key / "original"
        processed_dir = app_settings.receipts_dir / str(user.id) / period_key / "processed"
        original_dir.mkdir(parents=True, exist_ok=True)
        processed_dir.mkdir(parents=True, exist_ok=True)

        photo = message.photo[-1]
        if photo.file_size and photo.file_size > MAX_RECEIPT_PHOTO_BYTES:
            await message.answer("Фото слишком большое. Сожми его или сделай новое до 10 MB.")
            return

        original_path = original_dir / f"{photo.file_unique_id}.jpg"
        processed_path = processed_dir / f"{photo.file_unique_id}.jpg"
        await message.bot.download(photo, destination=original_path)
        process_receipt_image(original_path, processed_path)

        ocr_failed = False
        try:
            receipt_data = read_and_extract(processed_path)
            if receipt_data.amount <= 0:
                ocr_failed = True
            category, category_score = await guess_category(
                connection,
                user.id,
                receipt_data.merchant,
                receipt_data.raw_text,
            )
        except Exception:
            receipt_data = _manual_receipt_data()
            category, category_score = "Прочее", 0.0
            ocr_failed = True

        await state.update_data(
            draft={
                "user_id": user.id,
                "report_id": report.id,
                "expense_date": receipt_data.receipt_date.isoformat(),
                "amount": receipt_data.amount,
                "category": category,
                "receipt_original_path": str(original_path),
                "receipt_processed_path": str(processed_path),
                "ocr_raw_text": receipt_data.raw_text,
                "ocr_confidence": receipt_data.confidence,
                "telegram_file_id": photo.file_id,
                "manually_edited": False,
                "category_score": category_score,
                "ocr_failed": ocr_failed,
            }
        )

    if ocr_failed:
        await state.set_state(ReceiptState.waiting_amount_edit)
        await message.answer(
            "Не смог уверенно прочитать сумму на чеке. Введите сумму вручную, например 5324."
        )
        return

    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


@router.callback_query(StateFilter(ReceiptState.waiting_confirm), F.data.startswith("receipt:"))
async def receipt_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает inline-кнопки подтверждения чека."""

    action = callback.data.split(":", maxsplit=1)[1]
    if action == "confirm":
        await _save_draft(callback, state)
    elif action == "cancel":
        await state.clear()
        if callback.message is not None:
            await callback.message.edit_text("Чек отменён.")
    elif action == "edit_date":
        await state.set_state(ReceiptState.waiting_date_edit)
        if callback.message is not None:
            await callback.message.answer("Введите новую дату: 22.01.2026, 2026-01-22 или сегодня.")
    elif action == "edit_amount":
        await state.set_state(ReceiptState.waiting_amount_edit)
        if callback.message is not None:
            await callback.message.answer("Введите новую сумму.")
    elif action == "edit_category":
        await state.set_state(ReceiptState.waiting_category_edit)
        if callback.message is not None:
            await callback.message.answer(
                "Выберите категорию или напишите свою.",
                reply_markup=category_keyboard("receipt_category"),
            )
    await callback.answer()


@router.message(ReceiptState.waiting_date_edit)
async def edit_receipt_date(message: Message, state: FSMContext) -> None:
    """Обновляет дату в черновике чека."""

    parsed = parse_date_text(message.text or "", fallback=date.today()) or _parse_iso_date(message.text or "")
    if parsed is None:
        await message.answer("Не понял дату. Пример: 22.01.2026, 2026-01-22 или сегодня.")
        return
    await _update_draft_field(state, "expense_date", parsed.isoformat())
    await _update_draft_field(state, "manually_edited", True)
    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


@router.message(ReceiptState.waiting_amount_edit)
async def edit_receipt_amount(message: Message, state: FSMContext) -> None:
    """Обновляет сумму в черновике чека."""

    try:
        amount = _parse_amount(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _update_draft_field(state, "amount", amount)
    await _update_draft_field(state, "manually_edited", True)
    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


@router.message(ReceiptState.waiting_category_edit)
async def edit_receipt_category(message: Message, state: FSMContext) -> None:
    """Обновляет категорию текстом."""

    category = (message.text or "").strip()
    if not category:
        await message.answer("Введите название категории.")
        return
    await _update_draft_field(state, "category", category)
    await _update_draft_field(state, "manually_edited", True)
    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


@router.callback_query(StateFilter(ReceiptState.waiting_category_edit), F.data.startswith("receipt_category:"))
async def category_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обновляет категорию через inline-кнопку."""

    category = callback.data.split(":", maxsplit=1)[1]
    await _update_draft_field(state, "category", category)
    await _update_draft_field(state, "manually_edited", True)
    await state.set_state(ReceiptState.waiting_confirm)
    await callback.message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())
    await callback.answer()


@router.message(StateFilter(None), ~F.photo)
async def handle_non_photo(message: Message) -> None:
    """Отвечает на произвольный текст, который не является командой или фото."""

    text = message.text or ""
    if text.startswith("/"):
        return
    await message.answer("Отправь фото чека или используй /help")


async def _save_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Сохраняет подтверждённый черновик в базе данных."""

    data = await state.get_data()
    draft = data.get("draft")
    if not draft:
        await state.clear()
        if callback.message is not None:
            await callback.message.edit_text("Черновик чека не найден. Отправь фото заново.")
        return

    expense = ExpenseDraft(
        user_id=draft["user_id"],
        report_id=draft["report_id"],
        expense_date=date.fromisoformat(draft["expense_date"]),
        category=draft["category"],
        amount=float(draft["amount"]),
        receipt_original_path=Path(draft["receipt_original_path"]),
        receipt_processed_path=Path(draft["receipt_processed_path"]),
        ocr_raw_text=draft.get("ocr_raw_text"),
        ocr_confidence=draft.get("ocr_confidence"),
        manually_edited=bool(draft.get("manually_edited")),
        telegram_file_id=draft.get("telegram_file_id"),
    )
    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        await add_expense(connection, expense)
        report = await get_active_report(connection, expense.user_id)
        cursor = await connection.execute(
            "SELECT COUNT(*) AS total FROM expenses WHERE report_id = ?",
            (expense.report_id,),
        )
        row = await cursor.fetchone()
        expense_count = int(row["total"] if row else 0)
    await state.clear()
    if callback.message is not None:
        await callback.message.edit_text(
            (
                "✅ Добавлено! "
                f"Итого за месяц: {float(report.total_expenses):,.0f} тг "
                f"(записей: {expense_count})"
            ).replace(",", " ")
        )


async def _update_draft_field(state: FSMContext, key: str, value) -> None:
    """Обновляет одно поле в сохранённом FSM-черновике."""

    data = await state.get_data()
    draft = data["draft"]
    draft[key] = value
    await state.update_data(draft=draft)


def _draft_text(data: dict) -> str:
    """Формирует сообщение подтверждения распознанного чека."""

    draft = data["draft"]
    amount = f"{float(draft['amount']):,.0f}".replace(",", " ")
    expense_date = date.fromisoformat(draft["expense_date"]).strftime("%d.%m.%Y")
    return (
        "📋 Распознано из чека:\n"
        f"📅 Дата: {expense_date}\n"
        f"💰 Сумма: {amount} тг\n"
        f"📂 Категория: {draft['category']}"
    )


def _manual_receipt_data():
    """Возвращает безопасные данные, если OCR не смог прочитать чек."""

    class ManualReceiptData:
        """Минимальный объект с теми же полями, что и результат OCR."""

        receipt_date = date.today()
        amount = 0.0
        merchant = None
        raw_text = ""
        confidence = None

    return ManualReceiptData()


def _parse_iso_date(value: str) -> date | None:
    """Пробует разобрать дату в формате ISO."""

    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_amount(value: str) -> float:
    """Преобразует сумму из пользовательского ввода."""

    cleaned = value.strip().replace(" ", "").replace(",", ".")
    try:
        amount = float(cleaned)
    except ValueError as exc:
        raise ValueError("Сумма должна быть числом, например 5324.") from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Сумма должна быть больше нуля.")
    return amount
