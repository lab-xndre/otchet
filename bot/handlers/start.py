"""Базовые команды Telegram-бота: /start, /help, /register и /login."""

from __future__ import annotations

import logging
import math
import re
from contextlib import asynccontextmanager
from typing import AsyncIterator

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.keyboards import cancel_keyboard, start_keyboard
from bot.states import LoginState, RegisterState
from config import get_settings
from database.db import connect
from database.queries import create_user, get_user_by_telegram_id, verify_pin

router = Router()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def open_database() -> AsyncIterator:
    """Открывает соединение с SQLite на время одного сообщения."""

    settings = get_settings()
    connection = await connect(settings.database_path)
    try:
        yield connection
    finally:
        await connection.close()


def _format_currency(value: float) -> str:
    """Форматирует сумму для вывода пользователю."""

    return f"{value:,.0f}".replace(",", " ")


def _normalize_budget(raw_value: str) -> float | None:
    """Преобразует пользовательский текст в число бюджета."""

    cleaned = raw_value.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        budget = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(budget) or budget <= 0:
        return None
    return round(budget, 2)


def _normalize_full_name(raw_value: str) -> str:
    """Приводит имя пользователя к аккуратному виду."""

    return re.sub(r"\s+", " ", raw_value.strip())


def _normalize_pin(raw_value: str) -> str | None:
    """Оставляет только шестизначный PIN без лишних символов."""

    candidate = raw_value.strip()
    if re.fullmatch(r"\d{6}", candidate):
        return candidate
    return None


def _help_text() -> str:
    """Собирает справку по командам бота."""

    return (
        "Команды Автоотчётов:\n"
        "/start — открыть главное меню\n"
        "/register — создать профиль и получить PIN\n"
        "/login PIN — войти по PIN\n"
        "/new_report DD.MM — начать новый отчёт\n"
        "/add — добавить расход вручную\n"
        "/status — текущий отчёт\n"
        "/list — список расходов\n"
        "/list 2 — следующая страница списка\n"
        "/edit номер — изменить запись\n"
        "/delete номер — удалить запись\n"
        "/categories — суммы по категориям\n"
        "/budget сумма — изменить бюджет\n"
        "/export word — Word отчёт\n"
        "/export excel — Excel отчёт\n"
        "/export both — оба файла\n"
        "/close_report — закрыть текущий отчёт\n"
        "/history — закрытые отчёты\n"
        "/admin — команды владельца, только для администратора\n"
        "/whoami — показать мой Telegram ID\n"
        "/help — показать эту справку"
    )


async def _get_user(message: Message):
    """Возвращает профиль пользователя по Telegram ID."""

    if message.from_user is None:
        return None

    async with open_database() as connection:
        return await get_user_by_telegram_id(connection, str(message.from_user.id))


async def _touch_user_last_active(user_id: int) -> None:
    """Обновляет время последней активности пользователя."""

    async with open_database() as connection:
        await connection.execute(
            "UPDATE users SET last_active = CURRENT_TIMESTAMP WHERE id = ?",
            (user_id,),
        )
        await connection.commit()


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    """Показывает приветствие и основную клавиатуру."""

    user = await _get_user(message)
    if user is None:
        await message.answer(
            "Привет! Я помогу создать профиль и подготовить основу для автоотчётов.\n"
            "Начни с регистрации или входа.",
            reply_markup=start_keyboard(),
        )
        return

    await message.answer(
        f"С возвращением, {user.full_name}.\n"
        "Профиль уже привязан к этому Telegram-аккаунту.",
        reply_markup=start_keyboard(),
    )


@router.message(Command("help"))
async def handle_help(message: Message) -> None:
    """Отправляет краткую справку по текущему слою бота."""

    await message.answer(_help_text(), reply_markup=start_keyboard())


@router.message(Command("whoami"))
async def handle_whoami(message: Message) -> None:
    """Показывает Telegram ID пользователя для настройки админ-доступа."""

    if message.from_user is None:
        await message.answer("Не удалось определить Telegram ID.")
        return
    await message.answer(f"Ваш Telegram ID: {message.from_user.id}")


@router.message(Command("register"))
@router.message(F.text == "Зарегистрироваться")
async def handle_register(message: Message, state: FSMContext) -> None:
    """Запускает сценарий регистрации нового пользователя."""

    await state.clear()
    user = await _get_user(message)
    if user is not None:
        await message.answer(
            "Профиль уже есть. Если нужно просто войти, используй /login.",
            reply_markup=start_keyboard(),
        )
        return

    await state.set_state(RegisterState.waiting_full_name)
    await message.answer(
        "Напиши имя и фамилию, как их показывать в отчётах.",
        reply_markup=cancel_keyboard(),
    )


@router.message(RegisterState.waiting_full_name)
async def capture_registration_name(message: Message, state: FSMContext) -> None:
    """Сохраняет имя пользователя и запрашивает месячный бюджет."""

    if not message.text:
        await message.answer("Нужно отправить текстом имя и фамилию.")
        return

    full_name = _normalize_full_name(message.text)
    if len(full_name) < 2:
        await message.answer("Имя слишком короткое. Попробуй ещё раз.")
        return

    await state.update_data(full_name=full_name)
    await state.set_state(RegisterState.waiting_budget)
    await message.answer(
        "Теперь пришли месячный бюджет одной суммой в тенге.",
        reply_markup=cancel_keyboard(),
    )


@router.message(RegisterState.waiting_budget)
async def capture_registration_budget(message: Message, state: FSMContext) -> None:
    """Создаёт профиль после ввода бюджета и выдаёт PIN."""

    if not message.text:
        await message.answer("Бюджет нужно отправить текстом, например: 150000")
        return

    budget = _normalize_budget(message.text)
    if budget is None:
        await message.answer("Не смог разобрать сумму. Отправь число больше нуля.")
        return

    data = await state.get_data()
    full_name = data.get("full_name")
    if not full_name:
        await state.clear()
        await message.answer("Не нашёл имя пользователя. Начни заново через /register.")
        return

    if message.from_user is None:
        await state.clear()
        await message.answer("Не удалось определить Telegram ID.")
        return

    async with open_database() as connection:
        user_id, pin = await create_user(
            connection=connection,
            telegram_id=str(message.from_user.id),
            full_name=str(full_name),
            monthly_budget=budget,
        )

    await state.clear()
    await message.answer(
        "Готово. Профиль создан.\n"
        f"Месячный бюджет: {_format_currency(budget)} тг\n"
        f"Ваш PIN: {pin}\n"
        "Сохраните его: он нужен для входа с другого устройства.",
        reply_markup=start_keyboard(),
    )
    logger.info("Пользователь %s зарегистрирован как user_id=%s", message.from_user.id, user_id)


@router.message(Command("login"))
@router.message(F.text == "Войти")
async def handle_login(message: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    """Запускает сценарий входа по PIN."""

    await state.clear()
    user = await _get_user(message)
    if user is None:
        await message.answer(
            "Сначала нужно зарегистрироваться через /register.",
            reply_markup=start_keyboard(),
        )
        return

    pin_argument = (command.args or "").strip() if command and command.args else ""
    if pin_argument:
        await _process_login_pin(message=message, state=state, pin=pin_argument)
        return

    await state.set_state(LoginState.waiting_pin)
    await message.answer(
        "Отправь 6-значный PIN для входа.",
        reply_markup=cancel_keyboard(),
    )


@router.message(LoginState.waiting_pin)
async def capture_login_pin(message: Message, state: FSMContext) -> None:
    """Проверяет PIN, введённый в пошаговом сценарии входа."""

    if not message.text:
        await message.answer("PIN должен быть текстом из 6 цифр.")
        return

    await _process_login_pin(message=message, state=state, pin=message.text)


@router.message(F.text.casefold() == "отмена")
async def cancel_current_flow(message: Message, state: FSMContext) -> None:
    """Сбрасывает активный пошаговый сценарий и возвращает главное меню."""

    current_state = await state.get_state()
    if current_state is None:
        await message.answer("Главное меню.", reply_markup=start_keyboard())
        return

    await state.clear()
    await message.answer("Действие отменено.", reply_markup=start_keyboard())


async def _process_login_pin(message: Message, state: FSMContext, pin: str) -> None:
    """Проверяет PIN и завершает вход пользователя."""

    normalized_pin = _normalize_pin(pin)
    if normalized_pin is None:
        await message.answer("PIN должен состоять ровно из 6 цифр.")
        return

    user = await _get_user(message)
    if user is None:
        await state.clear()
        await message.answer(
            "Профиль не найден. Сначала зарегистрируйся через /register.",
            reply_markup=start_keyboard(),
        )
        return

    if not verify_pin(normalized_pin, user.pin_hash):
        await message.answer("PIN не подошёл. Попробуй ещё раз.")
        return

    await _touch_user_last_active(user.id)
    await state.clear()
    await message.answer(
        f"Вход подтверждён, {user.full_name}.",
        reply_markup=start_keyboard(),
    )
