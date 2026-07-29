"""Прием, распознавание и подтверждение чеков."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import date
from pathlib import Path
from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from bot.keyboards import (
    article_keyboard,
    image_review_keyboard,
    main_menu_keyboard,
    processing_mode_keyboard,
    receipt_confirmation_keyboard,
    receipt_type_keyboard,
    target_direction_keyboard,
)
from bot.states import ReceiptState
from config import get_settings
from core.date_parser import parse_date_text
from core.image_processor import process_receipt_image
from core.ocr import read_and_extract
from core.report_fields import (
    ARTICLE_OPTIONS,
    RECEIPT_TYPES,
    TARGET_DIRECTIONS,
)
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
logger = logging.getLogger(__name__)

MAX_RECEIPT_PHOTO_BYTES = 10 * 1024 * 1024
MINIMUM_OCR_AMOUNT_CONFIDENCE = 0.82
RECEIPT_IMAGE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/tiff": ".tiff",
    "image/bmp": ".bmp",
}
RETAKE_RECEIPT_MESSAGE = (
    "Не удалось надежно выделить границы физического чека. "
    "Пересними его на ровной поверхности, убери руку из кадра и оставь видимыми все четыре края. "
    "Если изображение уже обрезано сканером телефона, выберите вариант без обрезки. "
    "Если это электронный чек, подтвердите его тип отдельной кнопкой ниже. "
    "Пока что снимок не добавлен в отчет."
)


def _uncropped_decision_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Переснять физический чек", callback_data="uncropped:retake")],
            [
                InlineKeyboardButton(
                    text="Уже отсканирован — не обрезать",
                    callback_data="uncropped:no_crop",
                )
            ],
            [InlineKeyboardButton(text="Это электронный чек", callback_data="uncropped:electronic")],
            [InlineKeyboardButton(text="Отмена", callback_data="uncropped:cancel")],
        ]
    )


def _new_receipt_attempt_id(file_unique_id: str) -> str:
    """Keeps every upload isolated from previously saved receipt files."""

    return f"{file_unique_id}_{uuid4().hex}"


def _discard_receipt_files(*paths: Path) -> None:
    for path in paths:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            continue


async def _discard_pending_receipt(state: FSMContext) -> None:
    data = await state.get_data()
    draft = data.get("draft") or {}
    paths = [
        Path(value)
        for value in (
            draft.get("receipt_original_path"),
            draft.get("receipt_processed_path"),
        )
        if value
    ]
    if paths:
        await asyncio.to_thread(_discard_receipt_files, *paths)
    await state.clear()


async def _reprocess_draft_for_mode(state: FSMContext, mode: str) -> None:
    """Rebuilds the report image from the original, never from a prior edit."""

    data = await state.get_data()
    draft = data.get("draft") or {}
    if not draft.get("receipt_original_path") or not draft.get("receipt_processed_path"):
        # Compatibility with an already-created draft from an older FSM
        # session; there is no image to rebuild, so keep the user's choice.
        await state.update_data(processing_mode=mode)
        return
    original_path = Path(draft["receipt_original_path"])
    processed_path = Path(draft["receipt_processed_path"])
    ocr_path = processed_path.with_name(f".{processed_path.stem}.ocr.png")
    report_rotation = int(data.get("image_rotation_degrees", 90)) % 360
    processed_image = await asyncio.to_thread(
        process_receipt_image,
        original_path,
        processed_path,
        crop_mode=mode,
        ocr_output_path=ocr_path,
        report_rotation_degrees=report_rotation,
    )
    try:
        receipt_data = await asyncio.to_thread(
            read_and_extract,
            processed_image.ocr_path,
            report_oriented=False,
        )
        amount_options = _unique_amount_options(receipt_data.amount_options, receipt_data.amount)
        recognized_amount = receipt_data.amount if receipt_data.amount > 0 else (amount_options[0] if amount_options else 0.0)
        ocr_failed = recognized_amount <= 0
        amount_uncertain = _amount_needs_confirmation(amount_options, receipt_data.confidence, receipt_data.total_confident)
    except Exception:
        receipt_data = _manual_receipt_data()
        amount_options = []
        recognized_amount = 0.0
        ocr_failed = True
        amount_uncertain = True
    finally:
        if processed_image.ocr_path is not None:
            await asyncio.to_thread(_discard_receipt_files, processed_image.ocr_path)
    draft.update(
        expense_date=receipt_data.receipt_date.isoformat(),
        amount=recognized_amount,
        ocr_raw_text=receipt_data.raw_text,
        ocr_confidence=receipt_data.confidence,
        ocr_failed=ocr_failed,
        amount_uncertain=amount_uncertain,
        total_confident=bool(receipt_data.total_confident),
    )
    await state.update_data(
        draft=draft,
        amount_options=amount_options,
        processing_mode=mode,
        image_rotation_degrees=processed_image.rotated_degrees,
    )


def _image_review_caption(data: dict) -> str:
    mode = data.get("processing_mode", "auto_crop")
    mode_text = "автообрезка" if mode == "auto_crop" else "без обрезки"
    rotation = int(data.get("image_rotation_degrees", 90)) % 360
    return (
        "Проверьте изображение, которое попадёт в Word-отчёт.\n"
        f"Режим: {mode_text}. Поворот от оригинала: {rotation}° вправо.\n"
        "Если всё читается и ни один край не потерян — подтвердите."
    )


async def _show_image_review(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    draft = data.get("draft") or {}
    processed_path = draft.get("receipt_processed_path")
    if not processed_path:
        await state.clear()
        await message.answer("Не удалось открыть обработанное изображение. Отправьте чек заново.")
        return
    await state.set_state(ReceiptState.waiting_image_review)
    await message.answer_photo(
        photo=FSInputFile(processed_path),
        caption=_image_review_caption(data),
        reply_markup=image_review_keyboard(),
    )


async def _rebuild_report_preview(state: FSMContext, rotation: int) -> Path:
    """Rebuild only the report preview; OCR data stays tied to the original."""

    data = await state.get_data()
    draft = data.get("draft") or {}
    original_path = Path(draft["receipt_original_path"])
    processed_path = Path(draft["receipt_processed_path"])
    processed_image = await asyncio.to_thread(
        process_receipt_image,
        original_path,
        processed_path,
        crop_mode=data.get("processing_mode", "auto_crop"),
        report_rotation_degrees=rotation,
    )
    await state.update_data(image_rotation_degrees=processed_image.rotated_degrees)
    return processed_path


async def _continue_after_image_review(message: Message, state: FSMContext) -> None:
    """Continue the receipt dialog after the report image is approved."""

    data = await state.get_data()
    draft = data.get("draft") or {}
    amount_options = data.get("amount_options") or []
    if draft.get("amount_uncertain") and len(amount_options) <= 1:
        await state.set_state(ReceiptState.waiting_amount_edit)
        await message.answer(
            "Не смог уверенно прочитать сумму на чеке. Введите сумму вручную, например 5324."
        )
        return
    if draft.get("amount_uncertain"):
        await state.set_state(ReceiptState.waiting_confirm)
        await state.update_data(awaiting_amount_choice=True)
        await message.answer(
            _amount_choice_text(amount_options),
            reply_markup=_amount_choice_keyboard(amount_options),
        )
        return
    if draft.get("receipt_type"):
        await _ask_expense_basis(message, state)
        return
    await _ask_receipt_type(message, state)


@router.message(StateFilter(None), F.text == "Отправить чек")
async def prompt_receipt_photo(message: Message, state: FSMContext) -> None:
    """Prompts the user to send a receipt photo from the main menu."""

    await state.set_state(ReceiptState.waiting_processing_mode)
    await message.answer(
        "Перед отправкой выберите режим обработки. Если чек уже обрезан сканером телефона или получен в электронном виде, выберите первый вариант: бот не станет обрезать его и только один раз повернёт вправо.",
        reply_markup=processing_mode_keyboard(),
    )


@router.callback_query(StateFilter(ReceiptState.waiting_processing_mode), F.data.startswith("processing_mode:"))
async def processing_mode_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Stores the explicit image-processing mode before the next upload."""

    mode = callback.data.split(":", maxsplit=1)[1]
    if mode not in {"auto_crop", "pre_scanned"}:
        await callback.answer("Неизвестный режим обработки.", show_alert=True)
        return
    await state.update_data(processing_mode=mode)
    await state.set_state(ReceiptState.waiting_receipt_photo)
    if callback.message is not None:
        await callback.message.edit_text(
            "Теперь отправьте фото или файл изображения чека. Режим: "
            + ("обрезать обычное фото" if mode == "auto_crop" else "уже отсканирован, только поворот вправо")
            + "."
        )
    await callback.answer()


@router.callback_query(
    StateFilter(ReceiptState.waiting_image_review),
    F.data.startswith("image_review:"),
)
async def image_review_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Apply non-destructive preview edits or approve the report image."""

    action = callback.data.split(":", maxsplit=1)[1]
    if callback.message is None:
        await callback.answer("Не удалось открыть предпросмотр. Отправьте чек заново.", show_alert=True)
        return

    if action == "accept":
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer()
        await _continue_after_image_review(callback.message, state)
        return

    if action == "cancel":
        await _discard_pending_receipt(state)
        await callback.message.edit_caption(caption="Загрузка чека отменена.", reply_markup=None)
        await callback.answer()
        return

    data = await state.get_data()
    current_rotation = int(data.get("image_rotation_degrees", 90)) % 360
    try:
        if action == "right":
            processed_path = await _rebuild_report_preview(
                state,
                (current_rotation + 90) % 360,
            )
        elif action == "left":
            processed_path = await _rebuild_report_preview(
                state,
                (current_rotation - 90) % 360,
            )
        elif action == "180":
            processed_path = await _rebuild_report_preview(
                state,
                (current_rotation + 180) % 360,
            )
        elif action == "reset":
            processed_path = await _rebuild_report_preview(state, 90)
        elif action == "no_crop":
            await _reprocess_draft_for_mode(state, "pre_scanned")
            processed_path = Path((await state.get_data())["draft"]["receipt_processed_path"])
        else:
            await callback.answer("Неизвестное действие.", show_alert=True)
            return
    except Exception:
        logger.exception("Receipt preview rebuild failed")
        await callback.answer("Не удалось изменить изображение. Попробуйте отправить чек заново.", show_alert=True)
        return

    refreshed_data = await state.get_data()
    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=FSInputFile(processed_path),
                caption=_image_review_caption(refreshed_data),
            ),
            reply_markup=image_review_keyboard(),
        )
    except Exception:
        logger.exception("Receipt preview edit failed; sending a new preview")
        await callback.message.answer_photo(
            photo=FSInputFile(processed_path),
            caption=_image_review_caption(refreshed_data),
            reply_markup=image_review_keyboard(),
        )
    await state.set_state(ReceiptState.waiting_image_review)
    await callback.answer()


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
@router.message(StateFilter(None), F.document)
@router.message(ReceiptState.waiting_receipt_photo, F.photo)
@router.message(ReceiptState.waiting_receipt_photo, F.document)
@router.message(ReceiptState.waiting_uncropped_decision, F.photo)
@router.message(ReceiptState.waiting_uncropped_decision, F.document)
async def handle_receipt_photo(message: Message, state: FSMContext) -> None:
    """Download a receipt photo/image file, OCR it, and request confirmation."""

    state_data = await state.get_data()
    if not state_data.get("processing_mode"):
        await state.set_state(ReceiptState.waiting_processing_mode)
        await message.answer(
            "Сначала выберите режим обработки чека, затем отправьте фото ещё раз.",
            reply_markup=processing_mode_keyboard(),
        )
        return

    selected_mode = state_data.get("processing_mode", "auto_crop")
    if state_data.get("pending_uncropped"):
        await _discard_pending_receipt(state)
        await state.update_data(processing_mode=selected_mode)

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

    upload = message.photo[-1] if message.photo else message.document
    if upload is None:
        await message.answer("Не удалось открыть изображение чека.")
        return
    if message.document is not None:
        mime_type = (message.document.mime_type or "").casefold()
        if mime_type not in RECEIPT_IMAGE_EXTENSIONS:
            await message.answer("Отправьте чек как фото либо как файл JPEG, PNG, WebP, TIFF или BMP.")
            return
    if upload.file_size and upload.file_size > MAX_RECEIPT_PHOTO_BYTES:
        await message.answer("Изображение слишком большое. Отправьте файл до 10 MB.")
        return

    attempt_id = _new_receipt_attempt_id(upload.file_unique_id)
    extension = (
        RECEIPT_IMAGE_EXTENSIONS.get((message.document.mime_type or "").casefold(), ".jpg")
        if message.document
        else ".jpg"
    )
    original_path = original_dir / f"{attempt_id}{extension}"
    processed_path = processed_dir / f"{attempt_id}.jpg"
    ocr_path = processed_dir / f".{attempt_id}.ocr.png"
    await message.bot.download(upload, destination=original_path)
    try:
        processed_image = await asyncio.to_thread(
            process_receipt_image,
            original_path,
            processed_path,
            crop_mode=selected_mode,
            ocr_output_path=ocr_path,
        )
    except Exception:
        await asyncio.to_thread(
            _discard_receipt_files,
            original_path,
            processed_path,
            ocr_path,
        )
        await state.clear()
        await message.answer(RETAKE_RECEIPT_MESSAGE)
        return

    amount_options: list[float] = []
    ocr_failed = False
    amount_confidence: float | None = None
    total_confident = False
    try:
        receipt_data = await asyncio.to_thread(
            read_and_extract,
            processed_image.ocr_path,
            report_oriented=False,
        )
        amount_options = _unique_amount_options(receipt_data.amount_options, receipt_data.amount)
        amount_confidence = receipt_data.confidence
        total_confident = bool(receipt_data.total_confident)
        if receipt_data.amount <= 0 and not amount_options:
            ocr_failed = True
    except Exception:
        receipt_data = _manual_receipt_data()
        ocr_failed = True
    finally:
        if processed_image.ocr_path is not None:
            await asyncio.to_thread(_discard_receipt_files, processed_image.ocr_path)

    recognized_amount = receipt_data.amount if receipt_data.amount > 0 else (amount_options[0] if amount_options else 0.0)
    amount_uncertain = _amount_needs_confirmation(amount_options, amount_confidence, total_confident)
    await state.update_data(
        draft={
            "user_id": user.id,
            "report_id": report.id,
            "expense_date": receipt_data.receipt_date.isoformat(),
            "amount": recognized_amount,
            "category": None,
            "receipt_type": None,
            "article": None,
            "target_direction": None,
            "receipt_original_path": str(original_path),
            "receipt_processed_path": str(processed_path),
            "ocr_raw_text": receipt_data.raw_text,
            "ocr_confidence": receipt_data.confidence,
            "telegram_file_id": upload.file_id,
            "manually_edited": False,
            "ocr_failed": ocr_failed,
            "amount_uncertain": amount_uncertain,
            "total_confident": total_confident,
        }
    )
    await state.update_data(
        amount_options=amount_options,
        image_rotation_degrees=processed_image.rotated_degrees,
    )

    if not processed_image.detected_receipt:
        await state.update_data(pending_uncropped=True)
        await state.set_state(ReceiptState.waiting_uncropped_decision)
        await message.answer(
            RETAKE_RECEIPT_MESSAGE,
            reply_markup=_uncropped_decision_keyboard(),
        )
        return

    await _show_image_review(message, state)


@router.callback_query(
    StateFilter(ReceiptState.waiting_uncropped_decision),
    F.data.startswith("uncropped:"),
)
async def uncropped_receipt_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Asks the user instead of guessing whether an uncropped image is electronic."""

    action = callback.data.split(":", maxsplit=1)[1]
    if action in {"retake", "cancel"}:
        await _discard_pending_receipt(state)
        if callback.message is not None:
            text = "Пришли новое фото без руки и со всеми четырьмя краями чека."
            if action == "cancel":
                text = "Загрузка чека отменена."
            await callback.message.edit_text(text)
        await callback.answer()
        return

    if action not in {"no_crop", "electronic"}:
        await callback.answer("Не понял выбор.", show_alert=True)
        return

    data = await state.get_data()
    if not data.get("pending_uncropped") or not data.get("draft"):
        await state.clear()
        await callback.answer("Черновик не найден. Отправь чек заново.", show_alert=True)
        return

    if action == "electronic":
        await _update_draft_field(state, "receipt_type", "электронный")
    # Pre-scanned and electronic receipts are never cropped. Rebuild from the
    # untouched original so a previous, bad crop can never survive this choice.
    await _reprocess_draft_for_mode(state, "pre_scanned")
    await state.update_data(pending_uncropped=False)

    if callback.message is None:
        await callback.answer("Не смог открыть сообщение. Отправь чек заново.", show_alert=True)
        return

    decision_text = (
        "Электронный чек принят без обрезки."
        if action == "electronic"
        else "Скан принят без обрезки; тип чека спросим после проверки."
    )
    await callback.message.edit_text(
        f"{decision_text} Проверьте итоговое изображение."
    )
    await _show_image_review(callback.message, state)
    await callback.answer()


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
    elif action == "edit_basis":
        await state.set_state(ReceiptState.waiting_expense_basis)
        if callback.message is not None:
            await callback.message.answer("На что потрачено? Укажите основание, например: вода, еда или Wi-Fi.")
    elif action == "edit_article" and callback.message is not None:
        await _ask_article(callback.message, state)
    elif action == "edit_target_direction" and callback.message is not None:
        await _ask_target_direction(callback.message, state)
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
        if _draft_has_receipt_type(await state.get_data()):
            await _ask_expense_basis(callback.message, state)
        else:
            await _ask_receipt_type(callback.message, state)
    await callback.answer()


@router.callback_query(StateFilter(ReceiptState.waiting_receipt_type), F.data.startswith("receipt_type:"))
async def receipt_type_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Handles receipt type selection for the Excel report."""

    receipt_type = callback.data.split(":", maxsplit=1)[1]
    if receipt_type not in RECEIPT_TYPES:
        await callback.answer("Не понял тип чека.", show_alert=True)
        return
    previous_mode = (await state.get_data()).get("processing_mode")
    await _update_draft_field(state, "receipt_type", receipt_type)
    if receipt_type == "электронный" and previous_mode != "pre_scanned":
        await _reprocess_draft_for_mode(state, "pre_scanned")
        if callback.message is not None:
            await callback.message.edit_text(
                "Электронный чек пересобран из оригинала без обрезки. Проверьте изображение ещё раз."
            )
            await _show_image_review(callback.message, state)
        await callback.answer()
        return
    if callback.message is not None:
        await callback.message.edit_text(f"Тип чека: {receipt_type}")
        await _ask_expense_basis(callback.message, state)
    await callback.answer()


@router.message(ReceiptState.waiting_receipt_type)
async def receipt_type_text(message: Message, state: FSMContext) -> None:
    """Handles receipt type typed manually."""

    receipt_type = (message.text or "").strip().casefold()
    if receipt_type not in RECEIPT_TYPES:
        await message.answer("Выбери тип чека кнопкой: физический или электронный.", reply_markup=receipt_type_keyboard())
        return
    previous_mode = (await state.get_data()).get("processing_mode")
    await _update_draft_field(state, "receipt_type", receipt_type)
    if receipt_type == "электронный" and previous_mode != "pre_scanned":
        await _reprocess_draft_for_mode(state, "pre_scanned")
        await message.answer(
            "Электронный чек пересобран из оригинала без обрезки. Проверьте изображение ещё раз."
        )
        await _show_image_review(message, state)
        return
    await _ask_expense_basis(message, state)


@router.message(ReceiptState.waiting_date_edit)
async def edit_receipt_date(message: Message, state: FSMContext) -> None:
    """Обновляет дату в черновике чека."""

    parsed = parse_date_text(message.text or "", fallback=date.today()) or _parse_iso_date(message.text or "")
    if parsed is None:
        await message.answer("Не понял дату. Пример: 22.01.2026, 2026-01-22 или сегодня.")
        return
    await _update_draft_field(state, "expense_date", parsed.isoformat())
    await _update_draft_field(state, "manually_edited", True)
    await _show_confirmation(message, state)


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
        await _ask_expense_basis(message, state)
        return
    await _ask_receipt_type(message, state)


@router.message(ReceiptState.waiting_expense_basis)
async def receipt_expense_basis(message: Message, state: FSMContext) -> None:
    """Stores the user's free-text expense basis before choosing an article."""

    category = (message.text or "").strip()
    if not category:
        await message.answer("Укажите, на что потрачено: например вода, еда или Wi-Fi.")
        return
    await _update_draft_field(state, "category", category)
    await _update_draft_field(state, "article", None)
    await _update_draft_field(state, "target_direction", None)
    await _update_draft_field(state, "manually_edited", True)
    await _ask_article(message, state)


@router.callback_query(StateFilter(ReceiptState.waiting_article), F.data.startswith("receipt_article:"))
async def article_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Stores the selected report article independently from the basis."""

    article = callback.data.split(":", maxsplit=1)[1]
    if article == "custom":
        await state.set_state(ReceiptState.waiting_custom_article)
        if callback.message is not None:
            await callback.message.answer("Введите свою статью.")
        await callback.answer()
        return
    if article not in ARTICLE_OPTIONS:
        await callback.answer("Не понял статью.", show_alert=True)
        return
    await _update_draft_field(state, "article", article)
    await _update_draft_field(state, "manually_edited", True)
    if callback.message is not None:
        await _continue_after_article(callback.message, state)
    await callback.answer()


@router.message(ReceiptState.waiting_article)
async def receipt_article_text(message: Message) -> None:
    """Directs the user to a standard or custom article button."""

    await message.answer(
        "Выберите статью кнопкой или нажмите «Ввести свою статью».",
        reply_markup=article_keyboard(),
    )


@router.message(ReceiptState.waiting_custom_article)
async def custom_article_text(message: Message, state: FSMContext) -> None:
    """Stores a custom report article and continues to target direction."""

    article = " ".join((message.text or "").split()).strip()
    if not article:
        await message.answer("Введите название своей статьи текстом.")
        return
    await _update_draft_field(state, "article", article)
    await _update_draft_field(state, "target_direction", None)
    await _update_draft_field(state, "manually_edited", True)
    await _continue_after_article(message, state)


@router.callback_query(StateFilter(ReceiptState.waiting_target_direction), F.data.startswith("receipt_target_direction:"))
async def target_direction_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Stores the target direction selected for the chosen article."""

    target_direction = callback.data.split(":", maxsplit=1)[1]
    if target_direction == "custom":
        await state.set_state(ReceiptState.waiting_custom_target_direction)
        if callback.message is not None:
            await callback.message.answer("Введите своё целевое направление.")
        await callback.answer()
        return
    if target_direction not in TARGET_DIRECTIONS:
        await callback.answer("Не понял целевое направление.", show_alert=True)
        return
    await _update_draft_field(state, "target_direction", target_direction)
    await _update_draft_field(state, "manually_edited", True)
    if callback.message is not None:
        await _show_confirmation(callback.message, state)
    await callback.answer()


@router.message(ReceiptState.waiting_target_direction)
async def target_direction_text(message: Message) -> None:
    """Directs the user to a standard or custom target-direction button."""

    await message.answer(
        "Выберите целевое направление кнопкой или нажмите «Ввести своё направление».",
        reply_markup=target_direction_keyboard(),
    )


@router.message(ReceiptState.waiting_custom_target_direction)
async def custom_target_direction_text(message: Message, state: FSMContext) -> None:
    """Stores a custom target direction and returns to confirmation."""

    target_direction = " ".join((message.text or "").split()).strip()
    if not target_direction:
        await message.answer("Введите своё целевое направление текстом.")
        return
    await _update_draft_field(state, "target_direction", target_direction)
    await _update_draft_field(state, "manually_edited", True)
    await _show_confirmation(message, state)


@router.message(StateFilter(None), ~F.photo, ~F.document)
async def handle_non_photo(message: Message) -> None:
    """Отвечает на произвольный текст, который не является командой или фото."""

    text = message.text or ""
    if text.startswith("/"):
        return
    await message.answer("Отправь фото или файл изображения чека либо используй /help")


async def _ask_receipt_type(message: Message, state: FSMContext) -> None:
    """Asks whether the receipt is physical or electronic."""

    await state.set_state(ReceiptState.waiting_receipt_type)
    await message.answer("Какой это тип чека?", reply_markup=receipt_type_keyboard())


async def _ask_expense_basis(message: Message, state: FSMContext) -> None:
    """Asks for the user-provided free-text expense basis."""

    await state.set_state(ReceiptState.waiting_expense_basis)
    await message.answer("На что потрачено? Укажите основание, например: вода, еда или Wi-Fi.")


async def _ask_article(message: Message, state: FSMContext) -> None:
    """Asks for the report article after the free-text basis is known."""

    await state.set_state(ReceiptState.waiting_article)
    await message.answer("Выберите статью для отчета.", reply_markup=article_keyboard())


async def _ask_target_direction(message: Message, state: FSMContext) -> None:
    """Asks for the target direction only when the user needs to select it."""

    await state.set_state(ReceiptState.waiting_target_direction)
    await message.answer("Выберите целевое направление.", reply_markup=target_direction_keyboard())


async def _continue_after_article(message: Message, state: FSMContext) -> None:
    """Always requests an explicit target direction after an article."""

    await _update_draft_field(state, "target_direction", None)
    await _ask_target_direction(message, state)


async def _show_confirmation(message: Message, state: FSMContext) -> None:
    """Shows the complete draft after all required report fields are filled."""

    await state.set_state(ReceiptState.waiting_confirm)
    await message.answer(_draft_text(await state.get_data()), reply_markup=receipt_confirmation_keyboard())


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
        f"📂 Основание расхода: {draft.get('category') or 'не указано'}\n"
        f"Статья: {draft.get('article') or 'не указана'}\n"
        f"Целевое направление: {draft.get('target_direction') or 'не указано'}"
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


def _amount_needs_confirmation(
    amount_options: list[float],
    confidence: float | None,
    total_confident: bool = False,
) -> bool:
    """Returns whether OCR needs the user to confirm or enter the receipt amount."""

    if total_confident:
        return not amount_options or amount_options[0] <= 0
    return (
        not amount_options
        or len(amount_options) > 1
        or confidence is None
        or confidence < MINIMUM_OCR_AMOUNT_CONFIDENCE
    )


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
        total_confident = False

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
