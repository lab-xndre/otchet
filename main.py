"""Точка входа Telegram-бота Автоотчёты."""

from __future__ import annotations

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

from bot.handlers import admin, editing, receipts, reports, settings as settings_handlers, start
from config import ensure_runtime_dirs, get_settings, setup_logging
from database.db import init_db

logger = logging.getLogger(__name__)


def build_dispatcher() -> Dispatcher:
    """Собирает диспетчер и подключает все роутеры команд."""

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(start.router)
    dispatcher.include_router(admin.router)
    dispatcher.include_router(reports.router)
    dispatcher.include_router(editing.router)
    dispatcher.include_router(settings_handlers.router)
    dispatcher.include_router(receipts.router)
    return dispatcher


async def run_bot() -> None:
    """Инициализирует окружение, базу данных и запускает polling."""

    app_settings = get_settings()
    setup_logging(app_settings)
    ensure_runtime_dirs(app_settings)
    await init_db(app_settings.database_path)

    if not app_settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан в .env или переменных окружения.")

    bot = Bot(token=app_settings.telegram_bot_token)
    dispatcher = build_dispatcher()

    stop_event = asyncio.Event()

    def request_stop() -> None:
        """Просит polling остановиться без резкого завершения процесса."""

        logger.info("Получен сигнал остановки, завершаем polling.")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, request_stop)
        except NotImplementedError:
            signal.signal(signal_name, lambda *_: request_stop())

    polling_task = asyncio.create_task(dispatcher.start_polling(bot))
    stop_task = asyncio.create_task(stop_event.wait())

    done, pending = await asyncio.wait(
        {polling_task, stop_task},
        return_when=asyncio.FIRST_COMPLETED,
    )
    if stop_task in done:
        await dispatcher.stop_polling()
    for task in pending:
        task.cancel()
    await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_bot())
