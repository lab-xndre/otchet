"""Команды отчётов, списка расходов и экспорта."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import FSInputFile, Message

from config import get_settings
from core.date_parser import parse_command_period_start
from database.db import connect
from database.queries import category_totals, create_report, get_active_report, get_user_by_telegram_id, list_expenses
from exporters.excel_exporter import build_excel_report
from exporters.word_exporter import build_word_report

router = Router()


@router.message(Command("new_report"))
async def cmd_new_report(message: Message) -> None:
    """Создаёт новый активный отчёт с указанной даты."""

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
        report_id = await create_report(
            connection,
            user.id,
            period_start,
            float(user.monthly_budget or 0),
            title=period_start.strftime("%Y-%m"),
        )
    await message.answer(f"✅ Новый отчёт создан. ID: {report_id}")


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


@router.message(Command("list"))
async def cmd_list(message: Message) -> None:
    """Показывает расходы активного отчёта с пагинацией по 10 записей."""

    user, connection = await _get_user_context(message)
    if not user:
        return
    parts = (message.text or "").split(maxsplit=1)
    try:
        page = int(parts[1]) if len(parts) == 2 else 1
    except ValueError:
        await message.answer("Используйте: /list или /list 2")
        return
    if page < 1:
        await message.answer("Номер страницы должен быть больше нуля.")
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
        cursor = await connection.execute(
            """
            SELECT title, period_start, total_expenses, balance
            FROM reports
            WHERE user_id = ? AND status = 'closed'
            ORDER BY period_start DESC
            """,
            (user.id,),
        )
        reports = await cursor.fetchall()
    if not reports:
        await message.answer("Закрытых отчётов пока нет.")
        return
    await message.answer(
        "\n".join(
            f"{row['title'] or row['period_start']} | Расходы: {_money(row['total_expenses'])} | Остаток: {_money(row['balance'])}"
            for row in reports
        )
    )


@router.message(Command("export"))
async def cmd_export(message: Message) -> None:
    """Генерирует Word, Excel или оба файла и отправляет их пользователю."""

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
        expenses = await list_expenses(connection, report.id, limit=1000)

    export_dir = app_settings.exports_dir / str(user.id) / str(report.title or report.period_start)
    files: list[Path] = []
    period_title = str(report.title or report.period_start)
    if export_type in {"word", "both"}:
        files.append(
            build_word_report(
                export_dir / "report.docx",
                report,
                user.full_name,
                expenses,
            )
        )
    if export_type in {"excel", "both"}:
        files.append(
            build_excel_report(
                export_dir / "report.xlsx",
                report,
                user.full_name,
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
