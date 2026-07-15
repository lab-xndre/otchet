"""Report field choices based on the manual March report examples."""

from __future__ import annotations


RECEIPT_TYPES: tuple[str, ...] = ("физический", "электронный")

ARTICLE_OPTIONS: tuple[str, ...] = (
    "Питание организаторов",
    "Закуп для мероприятия",
    "Расходы кампуса",
)

TARGET_DIRECTIONS: tuple[str, ...] = (
    "Расходы кампуса",
    "События в кампусе",
)

_ARTICLE_DEFAULT_TARGET_DIRECTIONS: dict[str, str] = {
    "Питание организаторов": "Расходы кампуса",
    "Расходы кампуса": "Расходы кампуса",
}

_ARTICLES_REQUIRING_TARGET_DIRECTION = frozenset({"Закуп для мероприятия"})


def default_article(category: str) -> str | None:
    """Does not infer an article from an expense basis.

    The basis is free text. In particular, ``Питание`` must not be silently
    turned into ``Питание организаторов``.
    """

    normalized = " ".join(category.split()).strip()
    if normalized == "Питание":
        return None
    return normalized or None


def default_target_direction(article: str | None) -> str | None:
    """Returns a direction only when it follows from the chosen article."""

    normalized = " ".join((article or "").split()).strip()
    if not normalized:
        return None
    if article_requires_target_direction(normalized):
        return None
    return _ARTICLE_DEFAULT_TARGET_DIRECTIONS.get(normalized, "Расходы кампуса")


def article_requires_target_direction(article: str) -> bool:
    """Returns whether the article requires a separate direction choice."""

    normalized = " ".join(article.split()).strip()
    return normalized in _ARTICLES_REQUIRING_TARGET_DIRECTION
