"""Deterministic merchant and item category classification."""

from __future__ import annotations

import re
from collections.abc import Iterable

CATEGORIES: tuple[str, ...] = (
    "groceries",
    "dining",
    "transport",
    "utilities",
    "entertainment",
    "health",
    "shopping",
    "travel",
    "other",
)

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "groceries": (
        "grocery",
        "supermarket",
        "market",
        "milk",
        "bread",
        "produce",
        "kroger",
        "aldi",
        "lidl",
        "tesco",
        "whole foods",
    ),
    "dining": (
        "restaurant",
        "cafe",
        "coffee",
        "pizza",
        "burger",
        "taco",
        "dinner",
        "lunch",
        "breakfast",
        "bar",
        "bistro",
        "bakery",
        "latte",
        "croissant",
        "espresso",
    ),
    "transport": (
        "uber",
        "lyft",
        "taxi",
        "metro",
        "bus",
        "train",
        "fuel",
        "petrol",
        "gas station",
        "parking",
        "toll",
        "transit",
    ),
    "utilities": (
        "electric",
        "electricity",
        "water bill",
        "gas bill",
        "internet",
        "broadband",
        "mobile",
        "phone bill",
        "utility",
        "heating",
    ),
    "entertainment": (
        "cinema",
        "movie",
        "theatre",
        "theater",
        "concert",
        "spotify",
        "netflix",
        "game",
        "gallery",
        "bowling",
    ),
    "health": (
        "pharmacy",
        "chemist",
        "clinic",
        "doctor",
        "dentist",
        "hospital",
        "medicine",
        "vitamin",
        "optical",
    ),
    "shopping": (
        "store",
        "shop",
        "mall",
        "clothing",
        "fashion",
        "electronics",
        "amazon",
        "bookstore",
        "hardware",
    ),
    "travel": ("hotel", "airbnb", "flight", "airline", "airport", "booking", "hostel", "train ticket"),
}

_ALIASES = {
    "food": "dining",
    "restaurant": "dining",
    "eating out": "dining",
    "grocery": "groceries",
    "supermarket": "groceries",
    "transportation": "transport",
    "utilities": "utilities",
    "utility": "utilities",
    "fun": "entertainment",
    "medical": "health",
    "retail": "shopping",
    "trip": "travel",
    "misc": "other",
}


def normalize_category(text: str) -> str | None:
    """Return a known category slug for user input, or None."""

    token = re.sub(r"\s+", " ", text.strip().lower().replace("_", " ").replace("-", " "))
    if token in CATEGORIES:
        return token
    return _ALIASES.get(token)


def classify(merchant: str, item_names: Iterable[str] = ()) -> str:
    """Classify a receipt using a stable keyword score.

    Ties are resolved by the order of CATEGORIES so results never depend on set
    iteration or hash randomization.
    """

    haystack = " ".join([merchant, *item_names]).lower()
    scores: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
    for category, keywords in CATEGORY_KEYWORDS.items():
        for keyword in keywords:
            if re.search(rf"\b{re.escape(keyword)}\b", haystack):
                scores[category] += 1
    best_category = "other"
    best_score = 0
    for category in CATEGORIES:
        if scores[category] > best_score:
            best_category = category
            best_score = scores[category]
    return best_category


def category_label(category: str) -> str:
    return category.replace("_", " ").title()
