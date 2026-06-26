"""Проверки Telegram-команд отчётов и экспорта."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from bot.handlers import reports
from database.db import SCHEMA


class FakeMessage:
    """Минимальная заглушка Telegram-сообщения для handler-тестов."""

    def __init__(self, text: str, user_id: int = 12345) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id)
        self.answers: list[tuple[str, object | None]] = []
        self.documents: list[object] = []

    async def answer(self, text: str, reply_markup=None) -> None:
        self.answers.append((text, reply_markup))

    async def answer_document(self, document) -> None:
        self.documents.append(document)

    @property
    def last_answer(self) -> str:
        assert self.answers
        return self.answers[-1][0]


def _run(coro):
    return asyncio.run(coro)


async def _seed_database(
    database_path: Path,
    *,
    telegram_id: int = 12345,
    include_active_report: bool = True,
    include_closed_reports: bool = True,
) -> None:
    async with aiosqlite.connect(database_path) as connection:
        connection.row_factory = aiosqlite.Row
        await connection.executescript(SCHEMA)
        await connection.execute(
            """
            INSERT INTO users (id, telegram_id, full_name, pin_hash, monthly_budget, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (1, str(telegram_id), "Тест Пользователь", "hash", 100000),
        )
        if include_active_report:
            await connection.execute(
                """
                INSERT INTO reports (
                    id, user_id, title, period_start, period_end,
                    status, total_expenses, budget, balance
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (1, 1, "2026-06", "2026-06-01", None, "active", 23420, 100000, 76580),
            )
            await connection.executemany(
                """
                INSERT INTO expenses (report_id, user_id, expense_date, category, amount)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (1, 1, "2026-06-01", "Питание", 1000),
                    (1, 1, "2026-06-02", "Питание", 2000),
                    (1, 1, "2026-06-03", "Аренда кв", 3000),
                    (1, 1, "2026-06-04", "Питание", 4000),
                    (1, 1, "2026-06-05", "Аренда кв", 5000),
                    (1, 1, "2026-06-06", "Питание", 6000),
                    (1, 1, "2026-06-07", "Аренда кв", 7000),
                    (1, 1, "2026-06-08", "Питание", 8000),
                    (1, 1, "2026-06-09", "Аренда кв", 9000),
                    (1, 1, "2026-06-10", "Питание", 10000),
                    (1, 1, "2026-06-11", "Аренда кв", 11000),
                ],
            )
        if include_closed_reports:
            await connection.executemany(
                """
                INSERT INTO reports (
                    id, user_id, title, period_start, period_end,
                    status, total_expenses, budget, balance
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (2, 1, "2026-05", "2026-05-01", "2026-05-31", "closed", 42000, 100000, 58000),
                    (3, 1, "2026-04", "2026-04-01", "2026-04-30", "closed", 30000, 100000, 70000),
                ],
            )
        await connection.commit()


def _settings(database_path: Path, exports_dir: Path) -> SimpleNamespace:
    return SimpleNamespace(database_path=database_path, exports_dir=exports_dir)


def _patch_settings(database_path: Path, exports_dir: Path):
    return patch.object(reports, "get_settings", return_value=_settings(database_path, exports_dir))


def test_status_shows_active_report_summary(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/status")
        _run(reports.cmd_status(message))

    assert "2026-06" in message.last_answer
    assert "Расходов: 23 420 тг" in message.last_answer
    assert "Остаток: 76 580 тг" in message.last_answer


def test_status_without_active_report_suggests_new_report(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path, include_active_report=False))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/status")
        _run(reports.cmd_status(message))

    assert message.last_answer == "У тебя нет активного отчёта. Начни новый: /new_report"


def test_list_paginates_active_report_expenses(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        first_page = FakeMessage("/list")
        second_page = FakeMessage("/list 2")
        _run(reports.cmd_list(first_page))
        _run(reports.cmd_list(second_page))

    assert "1. 2026-06-01 | Питание | 1 000 тг" in first_page.last_answer
    assert "10. 2026-06-10 | Питание | 10 000 тг" in first_page.last_answer
    assert "Страница 1/2. Следующая: /list 2" in first_page.last_answer
    assert second_page.last_answer.startswith("11. 2026-06-11 | Аренда кв | 11 000 тг")
    assert "Страница 2/2." in second_page.last_answer


def test_list_rejects_invalid_page_number(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        non_numeric = FakeMessage("/list nope")
        zero_page = FakeMessage("/list 0")
        _run(reports.cmd_list(non_numeric))
        _run(reports.cmd_list(zero_page))

    assert non_numeric.last_answer == "Используйте: /list или /list 2"
    assert zero_page.last_answer == "Номер страницы должен быть больше нуля."


def test_history_shows_only_closed_reports(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/history")
        _run(reports.cmd_history(message))

    assert "2026-05" in message.last_answer
    assert "2026-04" in message.last_answer
    assert "2026-06" not in message.last_answer
    assert "Расходы: 42 000 тг" in message.last_answer


def test_history_without_closed_reports_is_empty(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path, include_closed_reports=False))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/history")
        _run(reports.cmd_history(message))

    assert message.last_answer == "Закрытых отчётов пока нет."


def test_close_report_marks_active_report_closed(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/close_report")
        _run(reports.cmd_close_report(message))

    assert "Отчёт закрыт: 2026-06" in message.last_answer

    async def _fetch_closed_report() -> tuple[str, str]:
        async with aiosqlite.connect(database_path) as connection:
            connection.row_factory = aiosqlite.Row
            cursor = await connection.execute("SELECT status, period_end FROM reports WHERE id = 1")
            row = await cursor.fetchone()
            return row["status"], row["period_end"]

    status, period_end = _run(_fetch_closed_report())
    assert status == "closed"
    assert period_end == date.today().isoformat()


def test_export_both_builds_and_sends_word_and_excel_files(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    exports_dir = tmp_path / "exports"
    _run(_seed_database(database_path))

    generated_files: list[tuple[str, Path, str, int]] = []

    def fake_word_report(output_path, report, user_full_name, expenses):
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("word", encoding="utf-8")
        generated_files.append(("word", output_path, user_full_name, len(expenses)))
        return output_path

    def fake_excel_report(output_path, report, user_full_name, expenses):
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("excel", encoding="utf-8")
        generated_files.append(("excel", output_path, user_full_name, len(expenses)))
        return output_path

    with _patch_settings(database_path, exports_dir):
        message = FakeMessage("/export both")
        with patch.object(reports, "build_word_report", side_effect=fake_word_report), patch.object(
            reports, "build_excel_report", side_effect=fake_excel_report
        ), patch.object(reports, "FSInputFile", side_effect=lambda path: Path(path)):
            _run(reports.cmd_export(message))

    word_path = exports_dir / "1" / "2026-06" / "report.docx"
    excel_path = exports_dir / "1" / "2026-06" / "report.xlsx"
    assert generated_files == [
        ("word", word_path, "Тест Пользователь", 11),
        ("excel", excel_path, "Тест Пользователь", 11),
    ]
    assert word_path.read_text(encoding="utf-8") == "word"
    assert excel_path.read_text(encoding="utf-8") == "excel"
    assert message.documents == [word_path, excel_path]


def test_export_rejects_unknown_format(tmp_path) -> None:
    database_path = tmp_path / "autoreports.db"
    _run(_seed_database(database_path))

    with _patch_settings(database_path, tmp_path / "exports"):
        message = FakeMessage("/export pdf")
        _run(reports.cmd_export(message))

    assert message.last_answer == "Используйте: /export word, /export excel или /export both"
