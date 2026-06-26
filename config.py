"""Настройки приложения и подготовка рабочих папок."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    """Хранит настройки приложения, полученные из переменных окружения."""

    telegram_bot_token: str
    admin_telegram_id: str | None
    database_path: Path
    storage_dir: Path
    receipts_dir: Path
    exports_dir: Path
    logs_dir: Path
    log_level: str


def get_settings() -> Settings:
    """Возвращает настройки и приводит все пути к абсолютному виду."""

    storage_dir = Path(os.getenv("STORAGE_DIR", "storage"))
    if not storage_dir.is_absolute():
        storage_dir = BASE_DIR / storage_dir

    database_path = Path(os.getenv("DATABASE_PATH", "autoreports.db"))
    if not database_path.is_absolute():
        database_path = BASE_DIR / database_path

    return Settings(
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        admin_telegram_id=os.getenv("ADMIN_TELEGRAM_ID") or None,
        database_path=database_path,
        storage_dir=storage_dir,
        receipts_dir=storage_dir / "receipts",
        exports_dir=storage_dir / "exports",
        logs_dir=BASE_DIR / "logs",
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


def ensure_runtime_dirs(settings: Settings) -> None:
    """Создаёт папки, которые нужны боту при первом запуске."""

    for path in (
        settings.storage_dir,
        settings.receipts_dir,
        settings.exports_dir,
        settings.logs_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)


def setup_logging(settings: Settings) -> None:
    """Включает логирование одновременно в консоль и файл."""

    ensure_runtime_dirs(settings)
    log_file = settings.logs_dir / "autoreports.log"
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
