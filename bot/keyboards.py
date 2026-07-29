"""Клавиатуры Telegram-бота."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from core.report_fields import ARTICLE_OPTIONS, RECEIPT_TYPES, TARGET_DIRECTIONS


DEFAULT_CATEGORIES = (
    "Питание",
    "Еда для активистов",
    "Еда для организаторов",
    "Аренда кв",
    "Логистика",
    "Расходы кампуса",
    "Закуп меро",
    "Закуп на мероприятие",
    "Закуп мебели",
    "Вода",
    "Доставка",
    "Мероприятие",
    "Прочее",
)


def start_keyboard() -> ReplyKeyboardMarkup:
    """Возвращает стартовую клавиатуру с входом, регистрацией и справкой."""

    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Зарегистрироваться"), KeyboardButton(text="Войти")],
            [KeyboardButton(text="/help")],
        ],
        resize_keyboard=True,
    )


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Возвращает основное меню для зарегистрированного пользователя."""

    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Отправить чек"), KeyboardButton(text="Выдать отчет")],
            [KeyboardButton(text="/status"), KeyboardButton(text="/categories")],
            [KeyboardButton(text="/help")],
        ],
        resize_keyboard=True,
    )


def cancel_keyboard() -> ReplyKeyboardMarkup:
    """Возвращает клавиатуру с кнопкой отмены для пошаговых сценариев."""

    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Отмена")]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def receipt_confirmation_keyboard() -> InlineKeyboardMarkup:
    """Возвращает inline-кнопки для подтверждения распознанного чека."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Верно", callback_data="receipt:confirm"),
                InlineKeyboardButton(text="✏️ Изменить дату", callback_data="receipt:edit_date"),
            ],
            [
                InlineKeyboardButton(text="💰 Изменить сумму", callback_data="receipt:edit_amount"),
                InlineKeyboardButton(text="📂 Основание", callback_data="receipt:edit_basis"),
            ],
            [
                InlineKeyboardButton(text="🗂 Статья", callback_data="receipt:edit_article"),
                InlineKeyboardButton(text="🎯 Направление", callback_data="receipt:edit_target_direction"),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="receipt:cancel")],
        ]
    )


def category_keyboard(prefix: str = "category") -> InlineKeyboardMarkup:
    """Возвращает inline-кнопки со стандартными категориями."""

    rows = []
    for index in range(0, len(DEFAULT_CATEGORIES), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=name,
                    callback_data=f"{prefix}:{name}",
                )
                for name in DEFAULT_CATEGORIES[index : index + 2]
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def receipt_type_keyboard(prefix: str = "receipt_type") -> InlineKeyboardMarkup:
    """Возвращает inline-кнопки выбора типа чека для Excel-отчета."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=receipt_type.capitalize(),
                    callback_data=f"{prefix}:{receipt_type}",
                )
                for receipt_type in RECEIPT_TYPES
            ]
        ]
    )


def processing_mode_keyboard(prefix: str = "processing_mode") -> InlineKeyboardMarkup:
    """Choose whether the incoming image may be cropped."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🧾 Уже отсканирован / электронный — без обрезки",
                    callback_data=f"{prefix}:pre_scanned",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📷 Обычное фото с фоном — найти края",
                    callback_data=f"{prefix}:auto_crop",
                )
            ],
        ]
    )


def image_review_keyboard(prefix: str = "image_review") -> InlineKeyboardMarkup:
    """Controls for a lossless rebuild of the processed receipt preview."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Изображение верное", callback_data=f"{prefix}:accept")],
            [
                InlineKeyboardButton(
                    text="↻ Сбросить: 90° вправо",
                    callback_data=f"{prefix}:reset",
                )
            ],
            [
                InlineKeyboardButton(text="↻ Вправо", callback_data=f"{prefix}:right"),
                InlineKeyboardButton(text="↺ Влево", callback_data=f"{prefix}:left"),
                InlineKeyboardButton(text="↕ 180°", callback_data=f"{prefix}:180"),
            ],
            [InlineKeyboardButton(text="🧾 Оригинал без обрезки", callback_data=f"{prefix}:no_crop")],
            [InlineKeyboardButton(text="❌ Отменить чек", callback_data=f"{prefix}:cancel")],
        ]
    )


def article_keyboard(prefix: str = "receipt_article") -> InlineKeyboardMarkup:
    """Returns buttons for the report article selected by the user."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=article, callback_data=f"{prefix}:{article}")
            ]
            for article in ARTICLE_OPTIONS
        ]
        + [
            [
                InlineKeyboardButton(
                    text="Ввести свою статью",
                    callback_data=f"{prefix}:custom",
                )
            ]
        ]
    )


def target_direction_keyboard(
    prefix: str = "receipt_target_direction",
    options: tuple[str, ...] = TARGET_DIRECTIONS,
) -> InlineKeyboardMarkup:
    """Returns buttons for a target direction when the selected article needs one."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=direction, callback_data=f"{prefix}:{direction}")
            ]
            for direction in options
        ]
        + [
            [
                InlineKeyboardButton(
                    text="Ввести своё направление",
                    callback_data=f"{prefix}:custom",
                )
            ]
        ]
    )


def confirm_delete_keyboard(expense_id: int) -> InlineKeyboardMarkup:
    """Возвращает кнопки подтверждения удаления расхода."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Удалить", callback_data=f"delete:yes:{expense_id}"),
                InlineKeyboardButton(text="Отмена", callback_data="delete:no"),
            ]
        ]
    )


def edit_field_keyboard(expense_id: int) -> InlineKeyboardMarkup:
    """Возвращает кнопки выбора поля для редактирования расхода."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Дата", callback_data=f"edit:field:{expense_id}:date"),
                InlineKeyboardButton(text="Сумма", callback_data=f"edit:field:{expense_id}:amount"),
            ],
            [
                InlineKeyboardButton(text="Категория", callback_data=f"edit:field:{expense_id}:category"),
                InlineKeyboardButton(text="Отмена", callback_data="edit:cancel"),
            ],
        ]
    )


def report_exists_keyboard(period_start: str) -> InlineKeyboardMarkup:
    """Возвращает кнопки выбора при существующем активном отчёте."""

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Продолжить текущий", callback_data="report:continue"),
                InlineKeyboardButton(text="Создать новый", callback_data=f"report:create:{period_start}"),
            ]
        ]
    )
