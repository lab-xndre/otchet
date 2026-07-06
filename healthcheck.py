"""Локальная проверка готовности проекта перед деплоем."""

from __future__ import annotations

import asyncio
import subprocess
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


async def main() -> None:
    """Проверяет окружение, базу данных, хранилище и генерацию документов."""

    from config import ensure_runtime_dirs, get_settings
    from database.db import init_db

    _check_git_does_not_track_runtime_data()
    settings = get_settings()
    ensure_runtime_dirs(settings)
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан в окружении.")

    await init_db(settings.database_path)
    _check_storage_is_writable(settings.storage_dir)
    _check_exports()
    print("healthcheck ok")


def _check_git_does_not_track_runtime_data() -> None:
    """Проверяет git index без чтения содержимого секретных файлов."""

    repo_root = Path(__file__).resolve().parent
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=False,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return

    tracked_files = [item.decode("utf-8", errors="replace") for item in result.stdout.split(b"\0") if item]
    blocked = [path for path in tracked_files if _is_sensitive_tracked_path(path)]
    if blocked:
        raise RuntimeError(
            "В git отслеживаются runtime/secret-файлы, их нужно убрать из индекса: "
            + ", ".join(blocked[:10])
        )


def _is_sensitive_tracked_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = Path(normalized).name
    suffix = Path(name).suffix.lower()
    if normalized == ".env" or (normalized.startswith(".env.") and normalized != ".env.example"):
        return True
    if normalized.startswith("storage/") or normalized.startswith("logs/"):
        return True
    if suffix in {".db", ".sqlite", ".sqlite3", ".log", ".docx", ".xlsx", ".pem", ".key", ".p12", ".pfx"}:
        return True
    if name.startswith(("id_rsa", "id_ed25519")):
        return True
    return False


def _check_storage_is_writable(storage_dir: Path) -> None:
    """Проверяет, что в STORAGE_DIR можно записывать файлы."""

    marker = storage_dir / f".healthcheck-{uuid4().hex}"
    marker.write_text("ok", encoding="utf-8")
    marker.unlink(missing_ok=True)


def _check_exports() -> None:
    """Проверяет, что Word и Excel отчеты успешно создаются."""

    from database.models import Expense, Report
    from exporters.excel_exporter import build_excel_report
    from exporters.word_exporter import build_word_report

    report = Report(
        id=1,
        user_id=1,
        title="2026-01",
        period_start=date(2026, 1, 1),
        period_end=None,
        status="active",
        total_expenses=23420,
        budget=100000,
        balance=76580,
    )
    expenses = [
        Expense(
            id=1,
            report_id=1,
            user_id=1,
            expense_date=date(2026, 1, 22),
            category="Питание",
            amount=5420,
        ),
        Expense(
            id=2,
            report_id=1,
            user_id=1,
            expense_date=date(2026, 1, 23),
            category="Аренда кв",
            amount=18000,
        ),
    ]

    with TemporaryDirectory() as tmp:
        output_dir = Path(tmp)
        docx = build_word_report(output_dir / "report.docx", report, "Тест Пользователь", expenses)
        xlsx = build_excel_report(output_dir / "report.xlsx", report, "Тест Пользователь", expenses)
        if not docx.exists() or docx.stat().st_size == 0:
            raise RuntimeError("Word-экспорт не создал файл.")
        if not xlsx.exists() or xlsx.stat().st_size == 0:
            raise RuntimeError("Excel-экспорт не создал файл.")


if __name__ == "__main__":
    asyncio.run(main())
