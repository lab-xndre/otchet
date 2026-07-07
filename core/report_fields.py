"""Report field defaults based on the manual March report examples."""

from __future__ import annotations


RECEIPT_TYPES: tuple[str, ...] = ("физический", "электронный")


REPORT_FIELD_DEFAULTS: dict[str, tuple[str, str]] = {
    "Питание": ("Питание организаторов", "Расходы кампуса"),
    "Еда для активистов": ("Питание активистов", "Расходы кампуса"),
    "Еда для организаторов": ("Питание организаторов", "Расходы кампуса"),
    "Расходы кампуса": ("Расходы кампуса", "Расходы кампуса"),
    "Расходы кампусы": ("Расходы кампуса", "Расходы кампуса"),
    "Закуп меро": ("Закуп для мероприятия", "События в кампусе"),
    "Закуп на мероприятие": ("Закуп для мероприятия", "События в кампусе"),
    "Мероприятие": ("Закуп для мероприятия", "События в кампусе"),
    "Закуп мебели": ("Закуп мебели", "Расходы кампуса"),
    "Логистика": ("Логистика", "Расходы кампуса"),
    "Вода": ("Вода", "Расходы кампуса"),
    "Доставка": ("Доставка", "Расходы кампуса"),
    "Аренда кв": ("Аренда кв", "Расходы кампуса"),
    "Прочее": ("Прочее", "Расходы кампуса"),
}


def default_article(category: str) -> str:
    """Returns the Excel 'Статья' value for an expense basis."""

    normalized = " ".join(category.split()).strip()
    return REPORT_FIELD_DEFAULTS.get(normalized, (normalized or "Прочее", "Расходы кампуса"))[0]


def default_target_direction(category: str) -> str:
    """Returns the Excel 'Целевое направление' value for an expense basis."""

    normalized = " ".join(category.split()).strip()
    return REPORT_FIELD_DEFAULTS.get(normalized, (normalized or "Прочее", "Расходы кампуса"))[1]
