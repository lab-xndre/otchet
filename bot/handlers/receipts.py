"""Прием, распознавание и подтверждение чеков."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.keyboards import category_keyboard, main_menu_keyboard, receipt_confirmation_keyboard, receipt_type_keyboard
from bot.states import ReceiptState
from config import get_settings
from core.classifier import guess_category
from core.date_parser import parse_date_text
from core.image_processor import process_receipt_image
from core.ocr import read_and_extract
from core.report_fields import RECEIPT_TYPES, default_article, default_target_direction
from database.db import connect
from database.models import ExpenseDraft
from database.queries import (
    add_expense,
    create_report,
    enqueue_pending_receipt,
    get_active_report,
    get_user_by_telegram_id,
    list_pending_jobs,
    retry_pending_receipt,
)

router = Router()

MAX_RECEIPT_PHOTO_BYTES = 10 * 1024 * 1024


@router.message(StateFilter(None), F.text == "Отправить чек")
async def prompt_receipt_photo(message: Message) -> None:
    """Prompts the user to send a receipt photo from the main menu."""

    await message.answer("Пришлите фото чека. После распознавания я спрошу тип чека и основание расхода.")


@router.message(Command("retry_pending"))
async def cmd_retry_pending(message: Message) -> None:
    """Retries queued receipt expenses for the current Telegram user."""

    if message.from_user is None:
        await message.answer("Не смог определить пользователя Telegram.")
        return

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return

        jobs = await list_pending_jobs(
            connection,
            user_id=user.id,
            job_type="receipt_expense",
            statuses=("pending", "failed"),
            limit=10,
        )
        if not jobs:
            await message.answer("Очередь чеков пуста.")
            return

        retried = 0
        failed = 0
        for job in jobs:
            try:
                await retry_pending_receipt(connection, job.id)
            except Exception:
                failed += 1
            else:
                retried += 1

    await message.answer(f"Очередь обработана: сохранено {retried}, осталось с ошибкой {failed}.")


@router.message(StateFilter(None), F.photo)
async def handle_receipt_photo(message: Message, state: FSMContext) -> None:
    """Скачивает фото чека, распознает данные и просит подтверждение."""

    if message.from_user is None:
        await message.answer("Не смог определить Telegram ID. Открой личный чат с ботом и повтори отправку.")
        return

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(message.from_user.id))
        if not user:
            await message.answer("Сначала зарегистрируйся: /register")
            return
        report = await get_active_report(connection, user.id)
        if not report:
            period_start = date.today().replace(day=1)
            await create_report(
                connection,
                user.id,
                period_start,
                float(user.monthly_budget or 0),
                title=period_start.strftime("%Y-%m"),
            )
            report = await get_active_report(connection, user.id)
            if not report:
                await message.answer("Не смог создать текущий отчет. Попробуй /new_report")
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

        amount_options: list[float] = []
        ocr_failed = False
        try:
            receipt_data = read_and_extract(processed_path)
            amount_options = _unique_amount_options(receipt_data.amount_options, receipt_data.amount)
            if receipt_data.amount <= 0 and not amount_options:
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

        recognized_amount = receipt_data.amount if receipt_data.amount > 0 else (amount_options[0] if amount_options else 0.0)
        await state.update_data(
            draft={
                "user_id": user.id,
                "report_id": report.id,
                "expense_date": receipt_data.receipt_date.isoformat(),
                "amount": recognized_amount,
                "category": category,
                "receipt_type": None,
                "article": default_article(category),
                "target_direction": default_target_direction(category),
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
        if amount_options:
            await state.update_data(amount_options=amount_options)

    if ocr_failed:
        await state.set_state(ReceiptState.waiting_amount_edit)
        await message.answer(
            "Не смог уверенно прочитать сумму на чеке. Введите сумму вручную, например 5324."
        )
        return

    if len(amount_options) > 1:
        await state.set_state(ReceiptState.waiting_confirm)
        await state.update_data(awaiting_amount_choice=True)
        await message.answer(_amount_choice_text(amount_options), reply_markup=_amount_choice_keyboard(amount_options))
        return

    await _ask_receipt_type(message, state)


@router.callback_query(StateFilter(ReceiptState.waiting_confirm), F.data.startswith("receipt:"))
async def receipt_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает inline-кнопки подтверждения чека."""

    action = callback.data.split(":", maxsplit=1)[1]
    if action != "cancel" and (await state.get_data()).get("awaiting_amount_choice"):
        await callback.answer("Сначала выбери сумму на чеке.", show_alert=True)
        return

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


@router.callback_query(StateFilter(ReceiptState.waiting_confirm), F.data.startswith("receipt_amount:"))
async def receipt_amount_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает выбор суммы, когда OCR нашёл несколько кандидатов."""

    action = callback.data.split(":", maxsplit=1)[1]
    if action == "cancel":
        await state.clear()
        if callback.message is not None:
            await callback.message.edit_text("Чек отменён.")
        await callback.answer()
        return

    if action == "manual":
        await state.update_data(awaiting_amount_choice=False)
        await state.set_state(ReceiptState.waiting_amount_edit)
        if callback.message is not None:
            await callback.message.edit_text("Введите сумму вручную, например 5324.")
        await callback.answer()
        return

    data = await state.get_data()
    amount_options = data.get("amount_options") or []
    try:
        selected_index = int(action)
        selected_amount = float(amount_options[selected_index])
    except (ValueError, IndexError, TypeError):
        await callback.answer("Не смог выбрать сумму. Попробуй ручной ввод.", show_alert=True)
        return

    await _update_draft_field(state, "amount", selected_amount)
    await state.update_data(awaiting_amount_choice=False)
    if callback.message is not None:
        await callback.message.edit_text("Сумму выбрал.")
        await _ask_receipt_type(callback.message, state)
    await callback.answer()


@router.callback_query(StateFilter(ReceiptState.waiting_receipt_type), F.data.startswith("receipt_type:"))
async def receipt_type_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Handles receipt type selection for the Excel report."""

    receipt_type = callback.data.split(":", maxsplit=1)[1]
    if receipt_type not in RECEIPT_TYPES:
        await callback.answer("Не понял тип чека.", show_alert=True)
        return
    await _update_draft_field(state, "receipt_type", receipt_type)
    if callback.message is not None:
        await callback.message.edit_text(f"Тип чека: {receipt_type}")
        await _ask_category(callback.message, state)
    await callback.answer()


@router.message(ReceiptState.waiting_receipt_type)
async def receipt_type_text(message: Message, state: FSMContext) -> None:
    """Handles receipt type typed manually."""

    receipt_type = (message.text or "").strip().casefold()
    if receipt_type not in RECEIPT_TYPES:
        await message.answer("Выбери тип чека кнопкой: физический или электронный.", reply_markup=receipt_type_keyboard())
        return
    await _update_draft_field(state, "receipt_type", receipt_type)
    await _ask_category(message, state)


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
    await state.update_data(awaiting_amount_choice=False)
    if _draft_has_receipt_type(await state.get_data()):
        await state.set_state(ReceiptState.waiting_confirm)
        await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())
        return
    await _ask_receipt_type(message, state)


@router.message(ReceiptState.waiting_category_edit)
async def edit_receipt_category(message: Message, state: FSMContext) -> None:
    """Обновляет категорию текстом."""

    category = (message.text or "").strip()
    if not category:
        await message.answer("Введите название категории.")
        return
    await _update_draft_field(state, "category", category)
    await _update_draft_field(state, "article", default_article(category))
    await _update_draft_field(state, "target_direction", default_target_direction(category))
    await _update_draft_field(state, "manually_edited", True)
    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


@router.callback_query(StateFilter(ReceiptState.waiting_category_edit), F.data.startswith("receipt_category:"))
async def category_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обновляет категорию через inline-кнопку."""

    category = callback.data.split(":", maxsplit=1)[1]
    await _update_draft_field(state, "category", category)
    await _update_draft_field(state, "article", default_article(category))
    await _update_draft_field(state, "target_direction", default_target_direction(category))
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


async def _ask_receipt_type(message: Message, state: FSMContext) -> None:
    """Asks whether the receipt is physical or electronic."""

    await state.set_state(ReceiptState.waiting_receipt_type)
    await message.answer("Какой это тип чека?", reply_markup=receipt_type_keyboard())


async def _ask_category(message: Message, state: FSMContext) -> None:
    """Asks for the expense basis used in reports."""

    await state.set_state(ReceiptState.waiting_category_edit)
    data = await state.get_data()
    draft = data.get("draft", {})
    guessed = draft.get("category")
    hint = f"\nПредложение OCR: {guessed}" if guessed else ""
    await message.answer(
        "Выбери основание расхода для отчета или напиши свое." + hint,
        reply_markup=category_keyboard("receipt_category"),
    )


def _draft_has_receipt_type(data: dict) -> bool:
    """Checks whether the draft has already passed the report-field steps."""

    draft = data.get("draft") or {}
    return bool(draft.get("receipt_type"))


async def _save_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Сохраняет подтверждённый черновик в базе данных."""

    data = await state.get_data()
    draft = data.get("draft")
    if not draft:
        await state.clear()
        if callback.message is not None:
            await callback.message.edit_text("Черновик чека не найден. Отправь фото заново.")
        return

    expense = _expense_draft_from_state(draft)
    app_settings = get_settings()
    try:
        async with await connect(app_settings.database_path) as connection:
            await add_expense(connection, expense)
            report = await get_active_report(connection, expense.user_id)
            cursor = await connection.execute(
                "SELECT COUNT(*) AS total FROM expenses WHERE report_id = ?",
                (expense.report_id,),
            )
            row = await cursor.fetchone()
            expense_count = int(row["total"] if row else 0)
    except Exception as exc:
        pending_job_id = None
        try:
            async with await connect(app_settings.database_path) as connection:
                pending_job_id = await enqueue_pending_receipt(connection, expense, str(exc))
        except Exception:
            pending_job_id = None

        await state.clear()
        if callback.message is not None:
            if pending_job_id is None:
                await callback.message.edit_text(
                    "Не смог сохранить чек и очередь тоже недоступна. Отправь чек ещё раз позже."
                )
            else:
                await callback.message.edit_text(
                    f"Не смог сохранить чек сразу, но поставил его в очередь #{pending_job_id}. "
                    "Позже запусти /retry_pending."
                )
        return

    await state.clear()
    if callback.message is not None:
        await callback.message.edit_text(
            (
                "✅ Добавлено! "
                f"Итого за месяц: {float(report.total_expenses):,.0f} тг "
                f"(записей: {expense_count})"
            ).replace(",", " ")
        )
        await callback.message.answer("Можно отправлять следующий чек или выгрузить отчет.", reply_markup=main_menu_keyboard())


def _expense_draft_from_state(draft: dict) -> ExpenseDraft:
    """Builds an ``ExpenseDraft`` from FSM data."""

    return ExpenseDraft(
        user_id=draft["user_id"],
        report_id=draft["report_id"],
        expense_date=date.fromisoformat(draft["expense_date"]),
        category=draft["category"],
        amount=float(draft["amount"]),
        receipt_type=draft.get("receipt_type"),
        article=draft.get("article"),
        target_direction=draft.get("target_direction"),
        receipt_original_path=Path(draft["receipt_original_path"]),
        receipt_processed_path=Path(draft["receipt_processed_path"]),
        ocr_raw_text=draft.get("ocr_raw_text"),
        ocr_confidence=draft.get("ocr_confidence"),
        manually_edited=bool(draft.get("manually_edited")),
        telegram_file_id=draft.get("telegram_file_id"),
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
    amount = _format_amount(float(draft["amount"]))
    expense_date = date.fromisoformat(draft["expense_date"]).strftime("%d.%m.%Y")
    return (
        "📋 Распознано из чека:\n"
        f"📅 Дата: {expense_date}\n"
        f"💰 Сумма: {amount} тг\n"
        f"🧾 Тип чека: {draft.get('receipt_type') or 'не указан'}\n"
        f"📂 Основание расхода: {draft['category']}\n"
        f"Статья: {draft.get('article') or default_article(draft['category'])}\n"
        f"Целевое направление: {draft.get('target_direction') or default_target_direction(draft['category'])}"
    )


def _amount_choice_text(amount_options: list[float]) -> str:
    """Формирует сообщение выбора суммы, если OCR нашёл несколько вариантов."""

    lines = ["Нашёл несколько сумм на чеке. Выбери правильную:"]
    lines.extend(f"{index + 1}. {_format_amount(amount)} тг" for index, amount in enumerate(amount_options))
    return "\n".join(lines)


def _amount_choice_keyboard(amount_options: list[float]) -> InlineKeyboardMarkup:
    """Возвращает inline-кнопки с кандидатами суммы из OCR."""

    rows: list[list[InlineKeyboardButton]] = []
    for index in range(0, len(amount_options), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{_format_amount(amount)} тг",
                    callback_data=f"receipt_amount:{index + offset}",
                )
                for offset, amount in enumerate(amount_options[index : index + 2])
            ]
        )
    rows.append([InlineKeyboardButton(text="✍️ Ввести вручную", callback_data="receipt_amount:manual")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="receipt_amount:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _unique_amount_options(options: tuple[float, ...], selected_amount: float) -> list[float]:
    """Убирает повторы OCR-сумм, сохраняя порядок и лучшую сумму первой."""

    ordered = []
    if selected_amount > 0:
        ordered.append(float(selected_amount))
    ordered.extend(float(option) for option in options if option > 0)

    unique: list[float] = []
    for amount in ordered:
        rounded = round(amount, 2)
        if not any(abs(rounded - existing) < 0.01 for existing in unique):
            unique.append(rounded)
    return unique


def _format_amount(amount: float) -> str:
    """Форматирует сумму для сообщений и кнопок."""

    if amount.is_integer():
        return f"{amount:,.0f}".replace(",", " ")
    return f"{amount:,.2f}".replace(",", " ").replace(".", ",")


def _manual_receipt_data():
    """Возвращает безопасные данные, если OCR не смог прочитать чек."""

    class ManualReceiptData:
        """Минимальный объект с теми же полями, что и результат OCR."""

        receipt_date = date.today()
        amount = 0.0
        amount_options: tuple[float, ...] = ()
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
