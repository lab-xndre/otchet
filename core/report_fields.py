"""Report field choices based on the manual March report examples."""

from __future__ import annotations


RECEIPT_TYPES: tuple[str, ...] = ("физический", "электронный")

ARTICLE_OPTIONS: tuple[str, ...] = (
    "Событие сборы активистов",
    "Расходы кампуса",
    "Логистика",
)

TARGET_DIRECTIONS: tuple[str, ...] = (
    "События в кампусе",
    "Расходы",
)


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
    """Never guesses a target direction from an article."""

    return None


def article_requires_target_direction(article: str) -> bool:
    """Every selected article requires an explicit target direction."""

    normalized = " ".join(article.split()).strip()
    return bool(normalized)
