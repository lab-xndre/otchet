"""Простая классификация расходов по тексту чека и истории категорий."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

DEFAULT_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Питание": ("магазин", "маркет", "продукты", "еда", "food", "кафе", "ресторан", "lunch", "coffee"),
    "Аренда кв": ("аренда", "rent", "квартира", "жилье", "коммунал"),
    "Логистика": ("такси", "yandex go", "bolt", "inDrive", "доставка", "логист"),
    "Расходы кампуса": ("кампус", "университет", "общежит", "office", "канцтовар"),
    "Закуп меро": ("меро", "event", "мероприят", "сцена", "аренда зала"),
    "Закуп мебели": ("мебель", "стул", "стол", "диван", "шкаф"),
    "Вода": ("вода", "water", "aqua", "аква"),
    "Доставка": ("delivery", "доставка", "courier", "курьер"),
    "Мероприятие": ("мероприят", "event", "конференц", "форум", "саммит"),
    "Прочее": (),
}


@dataclass(frozen=True)
class ClassificationResult:
    """Результат подбора категории."""

    category: str
    score: float
    matched_terms: tuple[str, ...] = ()


def _normalize(text: str) -> str:
    """Приводит текст к удобному виду для сравнения."""

    lowered = text.lower().replace("ё", "е")
    return re.sub(r"\s+", " ", lowered).strip()


def _tokenize(text: str) -> set[str]:
    """Разбивает текст на набор токенов."""

    return {token for token in re.findall(r"[a-zа-я0-9]+", _normalize(text)) if len(token) > 1}


def _keyword_score(text: str, category: str, keywords: Sequence[str]) -> tuple[float, tuple[str, ...]]:
    """Считает балл категории по совпавшим ключевым словам."""

    normalized = _normalize(text)
    tokens = _tokenize(text)
    matched: list[str] = []
    score = 0.0
    for keyword in keywords:
        keyword_norm = _normalize(keyword)
        if keyword_norm in normalized:
            matched.append(keyword)
            score += 2.0
        elif any(part in tokens for part in _tokenize(keyword)):
            matched.append(keyword)
            score += 1.0
    if category.lower() in normalized:
        score += 0.5
    return score, tuple(matched)


def _candidate_categories(
    known_categories: Iterable[str] | None,
    fallback_category: str = "Прочее",
) -> list[str]:
    """Собирает список категорий для оценки."""

    categories = list(dict.fromkeys(known_categories or ()))
    if fallback_category not in categories:
        categories.append(fallback_category)
    if not categories:
        categories = list(DEFAULT_CATEGORY_KEYWORDS)
    return categories


def classify_category(
    text: str,
    known_categories: Iterable[str] | None = None,
    category_usage: dict[str, int] | None = None,
    default_category: str = "Прочее",
) -> ClassificationResult:
    """Подбирает категорию по OCR-тексту и, при наличии, по истории пользователя."""

    categories = _candidate_categories(known_categories, fallback_category=default_category)
    usage = category_usage or {}
    best = ClassificationResult(category=default_category, score=0.0, matched_terms=())

    for category in categories:
        keywords = DEFAULT_CATEGORY_KEYWORDS.get(category, (category,))
        score, matched = _keyword_score(text, category, keywords)
        score += min(usage.get(category, 0), 20) * 0.02
        if score > best.score or (score == best.score and usage.get(category, 0) > usage.get(best.category, 0)):
            best = ClassificationResult(category=category, score=score, matched_terms=matched)

    if best.score <= 0.0 and default_category in categories:
        return ClassificationResult(category=default_category, score=0.0, matched_terms=())
    return best


async def guess_category(
    connection: Any,
    user_id: int,
    merchant: str | None,
    raw_text: str,
) -> tuple[str, float]:
    """Подбирает категорию по OCR-тексту и истории использования категорий."""

    cursor = await connection.execute(
        """
        SELECT c.name, c.usage_count
        FROM categories c
        WHERE c.user_id = ?
        ORDER BY c.usage_count DESC, c.name COLLATE NOCASE ASC
        """,
        (user_id,),
    )
    rows = await cursor.fetchall()
    categories = [str(row["name"]) for row in rows]
    usage = {str(row["name"]): int(row["usage_count"] or 0) for row in rows}
    text = "\n".join(part for part in (merchant, raw_text) if part)
    result = classify_category(text, known_categories=categories, category_usage=usage)
    confidence = min(1.0, result.score / 3.0) if result.score else 0.0
    return result.category, confidence
