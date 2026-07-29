"""FSM-состояния для многошаговых сценариев бота."""

from aiogram.fsm.state import State, StatesGroup


class RegisterState(StatesGroup):
    """Состояния регистрации нового пользователя."""

    waiting_full_name = State()
    waiting_budget = State()


class LoginState(StatesGroup):
    """Состояния авторизации по PIN-коду."""

    waiting_pin = State()


class ReportState(StatesGroup):
    """Состояния создания и редактирования отчётов."""

    waiting_period_start = State()
    waiting_manual_date = State()
    waiting_manual_amount = State()
    waiting_manual_category = State()


class ReceiptState(StatesGroup):
    """Состояния подтверждения данных, найденных на чеке."""

    waiting_confirm = State()
    waiting_processing_mode = State()
    waiting_receipt_photo = State()
    waiting_image_review = State()
    waiting_uncropped_decision = State()
    waiting_receipt_type = State()
    waiting_expense_basis = State()
    waiting_article = State()
    waiting_custom_article = State()
    waiting_target_direction = State()
    waiting_custom_target_direction = State()
    waiting_date_edit = State()
    waiting_amount_edit = State()


class EditExpenseState(StatesGroup):
    """Состояния редактирования существующей записи расхода."""

    waiting_expense_number = State()
    waiting_field = State()
    waiting_new_value = State()
