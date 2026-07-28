"""Narrow tests for the receipt field dialog after OCR."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from bot.handlers.receipts import (
    _amount_needs_confirmation,
    _continue_after_article,
    _discard_receipt_files,
    _new_receipt_attempt_id,
    _uncropped_decision_keyboard,
    article_callback,
    custom_article_text,
    custom_target_direction_text,
    receipt_expense_basis,
    target_direction_callback,
    uncropped_receipt_callback,
)
from bot.keyboards import article_keyboard, target_direction_keyboard
from bot.states import ReceiptState
from core.report_fields import (
    ARTICLE_OPTIONS,
    TARGET_DIRECTIONS,
    article_requires_target_direction,
    default_article,
    default_target_direction,
)


class _State:
    def __init__(self, draft: dict) -> None:
        self.data = {"draft": draft}
        self.current_state = None

    async def get_data(self) -> dict:
        return self.data

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def set_state(self, value) -> None:
        self.current_state = value

    async def clear(self) -> None:
        self.data = {}
        self.current_state = None


class _Message:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.answers: list[tuple[str, object | None]] = []

    async def answer(self, text: str, reply_markup=None) -> None:
        self.answers.append((text, reply_markup))

    async def edit_text(self, text: str, reply_markup=None) -> None:
        self.answers.append((text, reply_markup))


class _Callback:
    def __init__(self, data: str, message: _Message | None = None) -> None:
        self.data = data
        self.message = message
        self.callback_answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.callback_answers.append((text, show_alert))


def _run(coroutine) -> None:
    asyncio.run(coroutine)


def test_food_basis_is_not_converted_to_organizers_article() -> None:
    """The free-text basis must never decide who the food was for."""

    assert default_article("Питание") is None

    state = _State(
        {
            "category": None,
            "article": "Питание организаторов",
            "target_direction": "Расходы кампуса",
            "manually_edited": False,
        }
    )
    message = _Message("Питание")

    _run(receipt_expense_basis(message, state))

    assert state.data["draft"]["category"] == "Питание"
    assert state.data["draft"]["article"] is None
    assert state.data["draft"]["target_direction"] is None
    assert state.current_state == ReceiptState.waiting_article
    assert message.answers[-1][0] == "Выберите статью для отчета."


def test_every_article_requires_an_explicit_direction() -> None:
    """No article silently chooses a target direction."""

    state = _State(
        {
            "expense_date": "2026-03-17",
            "amount": 2950,
            "receipt_type": "электронный",
            "category": "вода",
            "article": "Расходы кампуса",
            "target_direction": None,
        }
    )
    message = _Message()

    _run(_continue_after_article(message, state))

    assert state.data["draft"]["target_direction"] is None
    assert state.current_state == ReceiptState.waiting_target_direction
    assert message.answers[-1][0] == "Выберите целевое направление."


def test_report_field_choices_match_the_bot_requirements() -> None:
    assert ARTICLE_OPTIONS == (
        "Событие сборы активистов",
        "Расходы кампуса",
        "Логистика",
    )
    assert TARGET_DIRECTIONS == ("События в кампусе", "Расходы")
    assert article_requires_target_direction("Логистика")
    assert default_target_direction("Логистика") is None


def test_article_and_direction_keyboards_include_custom_buttons() -> None:
    article_buttons = [row[0] for row in article_keyboard().inline_keyboard]
    direction_buttons = [row[0] for row in target_direction_keyboard().inline_keyboard]

    assert [button.text for button in article_buttons] == [
        *ARTICLE_OPTIONS,
        "Ввести свою статью",
    ]
    assert article_buttons[-1].callback_data == "receipt_article:custom"
    assert [button.text for button in direction_buttons] == [
        *TARGET_DIRECTIONS,
        "Ввести своё направление",
    ]
    assert direction_buttons[-1].callback_data == "receipt_target_direction:custom"


def test_custom_article_is_saved_before_direction_choice() -> None:
    state = _State({"article": None, "target_direction": None})
    prompt = _Message()
    callback = _Callback("receipt_article:custom", prompt)

    _run(article_callback(callback, state))

    assert state.current_state == ReceiptState.waiting_custom_article
    assert prompt.answers[-1][0] == "Введите свою статью."

    custom_value = _Message("  Поддержка волонтёров  ")
    _run(custom_article_text(custom_value, state))

    assert state.data["draft"]["article"] == "Поддержка волонтёров"
    assert state.current_state == ReceiptState.waiting_target_direction


def test_custom_target_direction_is_saved_in_confirmation() -> None:
    state = _State(
        {
            "expense_date": "2026-03-17",
            "amount": 2950,
            "receipt_type": "электронный",
            "category": "вода",
            "article": "Логистика",
            "target_direction": None,
        }
    )
    prompt = _Message()
    callback = _Callback("receipt_target_direction:custom", prompt)

    _run(target_direction_callback(callback, state))

    assert state.current_state == ReceiptState.waiting_custom_target_direction
    assert prompt.answers[-1][0] == "Введите своё целевое направление."

    custom_value = _Message("  Выездное событие  ")
    _run(custom_target_direction_text(custom_value, state))

    assert state.data["draft"]["target_direction"] == "Выездное событие"
    assert state.current_state == ReceiptState.waiting_confirm
    assert "Целевое направление: Выездное событие" in custom_value.answers[-1][0]


def test_amount_is_asked_only_when_ocr_is_missing_or_uncertain() -> None:
    """A single high-confidence amount proceeds without another amount question."""

    assert not _amount_needs_confirmation([2950.0], 0.95)
    assert _amount_needs_confirmation([], 0.95)
    assert _amount_needs_confirmation([2950.0], 0.5)
    assert _amount_needs_confirmation([1000.0, 2950.0], 0.95)
    assert not _amount_needs_confirmation([5110.0], 0.5, total_confident=True)


def test_uncropped_photo_requires_explicit_physical_or_electronic_decision() -> None:
    keyboard = _uncropped_decision_keyboard()

    assert [row[0].callback_data for row in keyboard.inline_keyboard] == [
        "uncropped:retake",
        "uncropped:electronic",
        "uncropped:cancel",
    ]


def test_every_receipt_attempt_uses_a_unique_path_stem() -> None:
    first = _new_receipt_attempt_id("telegram-file")
    second = _new_receipt_attempt_id("telegram-file")

    assert first.startswith("telegram-file_")
    assert second.startswith("telegram-file_")
    assert first != second


def test_uncropped_electronic_choice_continues_without_guessing() -> None:
    state = _State(
        {
            "receipt_type": None,
            "amount_uncertain": False,
        }
    )
    state.data.update(pending_uncropped=True, amount_options=[5110.0])
    message = _Message()
    callback = _Callback("uncropped:electronic", message)

    _run(uncropped_receipt_callback(callback, state))

    assert state.data["draft"]["receipt_type"] == "электронный"
    assert state.data["pending_uncropped"] is False
    assert state.current_state == ReceiptState.waiting_expense_basis
    assert message.answers[-1][0] == "На что потрачено? Укажите основание, например: вода, еда или Wi-Fi."


def test_discard_receipt_files_removes_rejected_photo(tmp_path) -> None:
    original = tmp_path / "original.jpg"
    processed = tmp_path / "processed.jpg"
    original.write_bytes(b"original")
    processed.write_bytes(b"processed")

    _discard_receipt_files(original, processed)

    assert not original.exists()
    assert not processed.exists()


def test_discard_receipt_files_is_best_effort_when_unlink_fails(tmp_path) -> None:
    blocked = tmp_path / "blocked.jpg"
    blocked.write_bytes(b"data")

    with patch("pathlib.Path.unlink", side_effect=PermissionError):
        _discard_receipt_files(blocked)

    assert blocked.exists()
