"""Команды отчётов, списка расходов и экспорта."""

from __future__ import annotations

import asyncio
import math
from datetime import date
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery
from aiogram.types import FSInputFile, Message

from bot.keyboards import category_keyboard, processing_mode_keyboard, report_exists_keyboard
from bot.states import ReceiptState, ReportState
from config import get_settings
from core.date_parser import parse_command_period_start, parse_date_text
from core.report_fields import default_article, default_target_direction
from database.db import connect
from database.models import ExpenseDraft
from database.queries import (
    add_expense,
    category_totals,
    close_report,
    create_report,
    get_active_report,
    get_user_by_telegram_id,
    list_expenses,
    list_reports,
    update_report_budget,
)
from exporters.excel_exporter import build_excel_report
from exporters.word_exporter import build_word_report

router = Router()


class ExportBudgetState(StatesGroup):
    """State used while the report export waits for its final budget."""

    waiting_budget = State()


@router.message(Command("new_report"))
async def cmd_new_report(message: Message, state: FSMContext) -> None:
    """Создаёт новый активный отчёт с указанной даты."""

    await state.clear()
    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        parts = (message.text or "").split(maxsplit=1)
        try:
            period_start = parse_command_period_start(parts[1]) if len(parts) == 2 else date.today().replace(day=1)
        except ValueError as exc:
            await message.answer(str(exc))
            return
        active_report = await get_active_report(connection, user.id)
        if active_report:
            await state.set_state(ReportState.waiting_period_start)
            await state.update_data(pending_period_start=period_start.isoformat())
            await message.answer(
                f"У тебя уже есть активный отчёт: {active_report.title or active_report.period_start}.\n"
                "Продолжить его или создать новый?",
                reply_markup=report_exists_keyboard(period_start.isoformat()),
            )
            return
        report_id = await create_report(
            connection,
            user.id,
            period_start,
            float(user.monthly_budget or 0),
            title=period_start.strftime("%Y-%m"),
        )
    await state.set_state(ReceiptState.waiting_processing_mode)
    await message.answer(
        f"✅ Новый отчёт создан. ID: {report_id}\n\n"
        "Перед отправкой чеков выберите режим обработки. Если чек уже обрезан сканером телефона или получен в электронном виде, выберите первый вариант: бот не станет обрезать его и только один раз повернёт вправо.",
        reply_markup=processing_mode_keyboard(),
    )


@router.callback_query(StateFilter(ReportState.waiting_period_start), F.data.startswith("report:"))
async def report_choice_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает выбор при уже существующем активном отчёте."""

    if callback.message is None:
        await callback.answer()
        return

    if callback.data == "report:continue":
        await state.clear()
        await callback.message.edit_text("Ок, продолжаем текущий активный отчёт.")
        await callback.answer()
        return

    _, _, raw_period_start = callback.data.partition("report:create:")
    try:
        period_start = date.fromisoformat(raw_period_start)
    except ValueError:
        data = await state.get_data()
        pending_period_start = data.get("pending_period_start")
        if not pending_period_start:
            await state.clear()
            await callback.message.edit_text("Не удалось восстановить дату нового отчёта. Начни заново через /new_report.")
            await callback.answer()
            return
        period_start = date.fromisoformat(pending_period_start)

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        user = await get_user_by_telegram_id(connection, str(callback.from_user.id))
        if not user:
            await callback.message.edit_text("Сначала зарегистрируйся: /register")
            await callback.answer()
            return
        report_id = await create_report(
            connection,
            user.id,
            period_start,
            float(user.monthly_budget or 0),
            title=period_start.strftime("%Y-%m"),
        )

    await state.set_state(ReceiptState.waiting_processing_mode)
    await callback.message.edit_text(
        f"✅ Новый отчёт создан. ID: {report_id}\n\n"
        "Перед отправкой чеков выберите режим обработки. Если чек уже обрезан сканером телефона или получен в электронном виде, выберите первый вариант: бот не станет обрезать его и только один раз повернёт вправо.",
        reply_markup=processing_mode_keyboard(),
    )
    await callback.answer()


@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext) -> None:
    """Начинает ручное добавление расхода без фотографии чека."""

    await state.clear()
    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        report = await get_active_report(connection, user.id)
    if not report:
        await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
        return

    await state.update_data(manual_user_id=user.id, manual_report_id=report.id)
    await state.set_state(ReportState.waiting_manual_date)
    await message.answer("Введите дату расхода: 22.01.2026 или слово сегодня.")


@router.message(ReportState.waiting_manual_date)
async def manual_date(message: Message, state: FSMContext) -> None:
    """Сохраняет дату ручного расхода и просит сумму."""

    parsed = parse_date_text(message.text or "", fallback=date.today())
    if parsed is None:
        await message.answer("Не понял дату. Пример: 22.01.2026 или сегодня.")
        return
    await state.update_data(manual_date=parsed.isoformat())
    await state.set_state(ReportState.waiting_manual_amount)
    await message.answer("Введите сумму расхода, например 5420.")


@router.message(ReportState.waiting_manual_amount)
async def manual_amount(message: Message, state: FSMContext) -> None:
    """Сохраняет сумму ручного расхода и просит категорию."""

    try:
        amount = _parse_amount(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(manual_amount=amount)
    await state.set_state(ReportState.waiting_manual_category)
    await message.answer("Выберите категорию или напишите свою.", reply_markup=category_keyboard("manual_category"))


@router.message(ReportState.waiting_manual_category)
async def manual_category_text(message: Message, state: FSMContext) -> None:
    """Сохраняет ручной расход с категорией, введённой текстом."""

    category = (message.text or "").strip()
    if not category:
        await message.answer("Категория не может быть пустой.")
        return
    await _save_manual_expense(message, state, category)


@router.callback_query(ReportState.waiting_manual_category, F.data.startswith("manual_category:"))
async def manual_category_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Сохраняет ручной расход с категорией из inline-кнопки."""

    category = callback.data.split(":", maxsplit=1)[1]
    await _save_manual_expense(callback.message, state, category)
    await callback.answer()


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    """Показывает краткую сводку активного отчёта."""

    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        report = await get_active_report(connection, user.id)
    if not report:
        await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
        return
    await message.answer(
        f"📊 {report.title or report.period_start} | "
        f"Расходов: {_money(report.total_expenses)} тг | "
        f"Остаток: {_money(report.balance)} тг"
    )


@router.message(Command("close_report"))
async def cmd_close_report(message: Message) -> None:
    """Закрывает текущий активный отчёт."""

    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return
        await close_report(connection, report.id, period_end=date.today())
    await message.answer(
        f"✅ Отчёт закрыт: {report.title or report.period_start}. "
        "Теперь он доступен в /history."
    )


@router.message(Command("list"))
async def cmd_list(message: Message) -> None:
    """Показывает расходы активного отчёта с пагинацией по 10 записей."""

    parts = (message.text or "").split(maxsplit=1)
    try:
        page = int(parts[1]) if len(parts) == 2 else 1
    except ValueError:
        await message.answer("Используйте: /list или /list 2")
        return
    if page < 1:
        await message.answer("Номер страницы должен быть больше нуля.")
        return

    user, connection = await _get_user_context(message)
    if not user:
        return

    page_size = 10
    offset = (page - 1) * page_size
    async with connection:
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return
        expenses = await list_expenses(connection, report.id, limit=page_size, offset=offset)
        cursor = await connection.execute(
            "SELECT COUNT(*) AS total FROM expenses WHERE report_id = ?",
            (report.id,),
        )
        total = int((await cursor.fetchone())["total"])
    if not expenses:
        await message.answer("В текущем отчёте пока нет расходов." if page == 1 else "На этой странице записей нет.")
        return
    rows = [
        f"{index}. {item.expense_date} | {item.category} | {_money(item.amount)} тг"
        for index, item in enumerate(expenses, start=offset + 1)
    ]
    total_pages = max(1, (total + page_size - 1) // page_size)
    rows.append(f"\nСтраница {page}/{total_pages}. Следующая: /list {page + 1}" if page < total_pages else f"\nСтраница {page}/{total_pages}.")
    await message.answer("\n".join(rows))


@router.message(Command("categories"))
async def cmd_categories(message: Message) -> None:
    """Показывает суммы расходов по категориям."""

    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return
        totals = await category_totals(connection, report.id)
    if not totals:
        await message.answer("Категории пока пустые.")
        return
    await message.answer("\n".join(f"{row['category']}: {_money(row['total'])} тг" for row in totals))


@router.message(Command("history"))
async def cmd_history(message: Message) -> None:
    """Показывает закрытые отчёты пользователя."""

    user, connection = await _get_user_context(message)
    if not user:
        return
    async with connection:
        reports = [
            report
            for report in await list_reports(connection, user.id, limit=10)
            if report.status == "closed"
        ]
    if not reports:
        await message.answer("Закрытых отчётов пока нет.")
        return
    await message.answer(
        "\n".join(
            f"{index}. {report.title or report.period_start} | "
            f"Расходы: {_money(report.total_expenses)} тг | "
            f"Остаток: {_money(report.balance)} тг"
            for index, report in enumerate(reports, start=1)
        )
    )


@router.message(Command("export"))
@router.message(F.text == "Выдать отчет")
async def cmd_export(message: Message, state: FSMContext) -> None:
    """Генерирует Word, Excel или оба файла и отправляет их пользователю."""

    if (message.text or "").strip() == "Выдать отчет":
        export_type = "both"
    else:
        parts = (message.text or "").split(maxsplit=1)
        export_type = parts[1].strip().lower() if len(parts) == 2 else "both"
    if export_type not in {"word", "excel", "both"}:
        await message.answer("Используйте: /export word, /export excel или /export both")
        return

    user, connection = await _get_user_context(message)
    if not user:
        return
    app_settings = get_settings()
    async with connection:
        report = await get_active_report(connection, user.id)
        if not report:
            await message.answer("У тебя нет активного отчёта. Начни новый: /new_report")
            return

    await state.clear()
    await state.update_data(export_report_id=report.id, export_type=export_type)
    await state.set_state(ExportBudgetState.waiting_budget)
    await message.answer(
        "Введите общую сумму бюджета для текущего отчёта. "
        "После сохранения остаток будет пересчитан, и бот сформирует файл отчёта."
    )


@router.message(ExportBudgetState.waiting_budget)
async def export_budget(message: Message, state: FSMContext) -> None:
    """Stores the final report budget before building both export files."""

    if (message.text or "").strip().casefold() in {"отмена", "/cancel"}:
        await state.clear()
        await message.answer("Выгрузка отменена.")
        return

    try:
        budget = _parse_amount(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return

    data = await state.get_data()
    report_id = data.get("export_report_id")
    export_type = str(data.get("export_type") or "both")
    if not isinstance(report_id, int):
        await state.clear()
        await message.answer("Не удалось восстановить отчёт для выгрузки. Нажмите «Выдать отчет» ещё раз.")
        return

    user, connection = await _get_user_context(message)
    if not user:
        return
    app_settings = get_settings()
    async with connection:
        report = await get_active_report(connection, user.id)
        if report is None or report.id != report_id:
            await state.clear()
            await message.answer("Текущий отчёт изменился. Нажмите «Выдать отчет» ещё раз.")
            return
        await update_report_budget(connection, report.id, user.id, budget)
        report = await get_active_report(connection, user.id)
        expenses = await list_expenses(connection, report_id, limit=1000)

    await state.clear()
    await _build_and_send_export(message, app_settings, report, user.full_name, expenses, export_type)


async def _build_and_send_export(
    message: Message,
    app_settings,
    report,
    user_full_name: str,
    expenses,
    export_type: str,
) -> None:
    """Builds the requested documents and sends them to the user."""

    export_dir = app_settings.exports_dir / str(report.user_id) / _report_folder_name(report)
    files: list[Path] = []
    if export_type in {"word", "both"}:
        files.append(
            await asyncio.to_thread(
                build_word_report,
                export_dir / "report.docx",
                report,
                user_full_name,
                expenses,
            )
        )
    if export_type in {"excel", "both"}:
        files.append(
            await asyncio.to_thread(
                build_excel_report,
                export_dir / "report.xlsx",
                report,
                user_full_name,
                expenses,
            )
        )
    for path in files:
        await message.answer_document(FSInputFile(path))


async def _get_user_context(message: Message):
    """Возвращает пользователя и подключение к БД или пишет просьбу зарегистрироваться."""

    app_settings = get_settings()
    connection = await connect(app_settings.database_path)
    user = await get_user_by_telegram_id(connection, str(message.from_user.id))
    if not user:
        await connection.close()
        await message.answer("Сначала зарегистрируйся: /register")
        return None, None
    return user, connection


def _money(value: float) -> str:
    """Форматирует сумму для Telegram-сообщений."""

    return f"{float(value):,.0f}".replace(",", " ")


def _report_folder_name(report) -> str:
    """Возвращает безопасное имя папки для экспорта отчёта."""

    raw_name = str(report.title or report.period_start.isoformat()).strip()
    safe_name = "".join("_" if char in '<>:"/\\|?*' else char for char in raw_name)
    return safe_name or report.period_start.isoformat()


async def _save_manual_expense(message: Message, state: FSMContext, category: str) -> None:
    """Сохраняет расход, введённый вручную."""

    data = await state.get_data()
    draft = ExpenseDraft(
        user_id=int(data["manual_user_id"]),
        report_id=int(data["manual_report_id"]),
        expense_date=date.fromisoformat(data["manual_date"]),
        category=category,
        amount=float(data["manual_amount"]),
        receipt_type="физический",
        article=default_article(category),
        target_direction=default_target_direction(category),
        manually_edited=True,
        notes="manual",
    )

    app_settings = get_settings()
    async with await connect(app_settings.database_path) as connection:
        await add_expense(connection, draft)
        report = await get_active_report(connection, draft.user_id)

    await state.clear()
    await message.answer(
        f"✅ Расход добавлен вручную. Итого за месяц: {_money(report.total_expenses)} тг"
    )


def _parse_amount(raw_value: str) -> float:
    """Преобразует пользовательскую сумму в число."""

    cleaned = raw_value.strip().replace(" ", "").replace(",", ".")
    try:
        amount = float(cleaned)
    except ValueError as exc:
        raise ValueError("Сумма должна быть числом, например 5420.") from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Сумма должна быть больше нуля.")
    return amount
