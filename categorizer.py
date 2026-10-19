"""
Rule-based transaction categorization for Personal Finance Analyzer.

Rules come from two JSON files:
- rules/default_categories.json : public, generic rules (committed to Git)
- private_categories.json       : optional personal merchants (never committed)

Decision order for each transaction:
1. Private rules (plain "contains" match), in file order
2. Public categories (keyword must start a word), top to bottom
3. Payment provider only (PayPal, SumUp, ...)  -> Other
4. Nothing matched                              -> Other

A rule only applies if the amount has the right sign:
income = positive, expense = negative, any = either.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

DIRECTIONS = {"income", "expense", "any"}
REQUIRED_CATEGORY_FIELDS = {
    "name": str,
    "direction": str,
    "fixed": bool,
    "neutral": bool,
    "keywords": list,
}
OTHER = "Other"
FIXED = "Fixed / Recurring"
ADHOC = "One-Time / Adhoc"
NEUTRAL = "Neutral"


class RuleConfigError(ValueError):
    """Raised when a rules file is missing, unreadable or inconsistent."""


@dataclass(frozen=True)
class Category:
    name: str
    direction: str
    fixed: bool
    neutral: bool


@dataclass(frozen=True)
class Rule:
    category: Category
    direction: str
    keyword: str
    source: str
    pattern: re.Pattern
    loose_pattern: re.Pattern | None = None


@dataclass(frozen=True)
class CategoryResult:
    category: str
    matched_by: str
    matched_keyword: str
    fixed: bool
    neutral: bool


def normalize(text) -> str:
    """Lower-case and collapse whitespace so rules match reliably."""
    text = "" if text is None else str(text)
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    return re.sub(r"\s+", " ", text).strip().lower()

def loosen(text: str) -> str:
    """Replace punctuation with spaces: 'zettle..pinsa' -> 'zettle pinsa'."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9äöüß]+", " ", text)).strip()

def _word_start_pattern(keyword: str) -> re.Pattern:
    # Must not follow a letter: 'ard' matches 'ARD ZDF' but not 'Mastercard'.
    # Digits are allowed before it, so '729EDEKA...' still matches 'edeka'.
    return re.compile(r"(?<![a-zäöüß])" + re.escape(keyword))


def _contains_pattern(keyword: str) -> re.Pattern:
    return re.compile(re.escape(keyword))


def _read_json(path: Path, label: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError as error:
        raise RuleConfigError(f"{label} not found: {path}") from error
    except json.JSONDecodeError as error:
        raise RuleConfigError(
            f"{label} is not valid JSON ({path}, line {error.lineno}, "
            f"column {error.colno}): {error.msg}"
        ) from error

    if not isinstance(data, dict):
        raise RuleConfigError(f"{label} must contain a JSON object: {path}")
    return data


def _keywords(values, where: str) -> list[str]:
    if not isinstance(values, list):
        raise RuleConfigError(f"{where}: 'keywords' must be a list")
    result = []
    for value in values:
        if not isinstance(value, str):
            raise RuleConfigError(f"{where}: every keyword must be text, got {value!r}")
        keyword = normalize(value)
        if keyword:
            result.append(keyword)
    return result


class RuleSet:
    """Loaded and validated public + private rules."""

    def __init__(self, categories, rules, payment_wrappers, fixed_markers):
        self.categories = categories
        self.rules = rules
        self.payment_wrappers = payment_wrappers
        self.fixed_markers = fixed_markers

    @property
    def category_names(self) -> list[str]:
        return list(self.categories)

    @classmethod
    def from_files(cls, public_path, private_path=None) -> "RuleSet":
        public = _read_json(Path(public_path), "Public rules file")

        private = None
        if private_path is not None and Path(private_path).exists():
            private = _read_json(Path(private_path), "Private rules file")

        return cls.from_dicts(public, private)

    @classmethod
    def from_dicts(cls, public: dict, private: dict | None = None) -> "RuleSet":
        raw_categories = public.get("categories")
        if not isinstance(raw_categories, list) or not raw_categories:
            raise RuleConfigError("Public rules: 'categories' must be a non-empty list")

        categories: dict[str, Category] = {}
        public_rules: list[Rule] = []
        seen: dict[tuple[str, str], str] = {}

        for index, raw in enumerate(raw_categories, start=1):
            where = f"Public rules, category #{index}"
            if not isinstance(raw, dict):
                raise RuleConfigError(f"{where}: must be an object")

            for field, expected in REQUIRED_CATEGORY_FIELDS.items():
                if field not in raw:
                    raise RuleConfigError(f"{where}: missing field '{field}'")
                if not isinstance(raw[field], expected):
                    raise RuleConfigError(
                        f"{where}: '{field}' must be {expected.__name__}"
                    )

            name = raw["name"].strip()
            where = f"Public rules, category '{name}'"
            if not name:
                raise RuleConfigError(f"Public rules, category #{index}: empty name")
            if name in categories:
                raise RuleConfigError(f"{where}: category name used twice")
            if name == OTHER:
                raise RuleConfigError(f"{where}: 'Other' is reserved for unmatched items")
            if raw["direction"] not in DIRECTIONS:
                raise RuleConfigError(
                    f"{where}: direction must be one of {sorted(DIRECTIONS)}"
                )

            category = Category(name, raw["direction"], raw["fixed"], raw["neutral"])
            categories[name] = category

            for keyword in _keywords(raw["keywords"], where):
                key = (keyword, category.direction)
                if key in seen:
                    raise RuleConfigError(
                        f"{where}: keyword '{keyword}' is already used in "
                        f"'{seen[key]}' with the same direction"
                    )
                seen[key] = name
                public_rules.append(
                    Rule(category, category.direction, keyword, "public",
                         _word_start_pattern(keyword))
                )

        private_rules = cls._private_rules(private, categories) if private else []

        wrappers = _keywords(public.get("payment_wrappers", []), "Public rules, payment_wrappers")
        markers = _keywords(public.get("fixed_markers", []), "Public rules, fixed_markers")

        return cls(
            categories=categories,
            rules=private_rules + public_rules,
            payment_wrappers=[(w, _word_start_pattern(w)) for w in wrappers],
            fixed_markers=markers,
        )

    @staticmethod
    def _private_rules(private: dict, categories: dict[str, Category]) -> list[Rule]:
        entries = private.get("merchants", [])
        if not isinstance(entries, list):
            raise RuleConfigError("Private rules: 'merchants' must be a list")

        rules = []
        for index, entry in enumerate(entries, start=1):
            where = f"Private rules, entry #{index}"
            if not (isinstance(entry, list) and len(entry) == 3):
                raise RuleConfigError(
                    f"{where}: must be [category, direction, [keywords]]"
                )

            name, direction, keywords = entry
            if name not in categories:
                raise RuleConfigError(
                    f"{where}: unknown category '{name}'. "
                    f"Use a name from the public rules file."
                )
            if direction not in DIRECTIONS:
                raise RuleConfigError(
                    f"{where} ('{name}'): direction must be one of {sorted(DIRECTIONS)}"
                )

            category = categories[name]
            if (
                category.direction != "any"
                and direction != "any"
                and direction != category.direction
            ):
                raise RuleConfigError(
                    f"{where}: '{name}' is an {category.direction} category, "
                    f"but this entry says '{direction}'"
                )

            for keyword in _keywords(keywords, f"{where} ('{name}')"):
                loose = loosen(keyword)
                rules.append(
                    Rule(category, direction, keyword, "private",
                         _contains_pattern(keyword),
                         _contains_pattern(loose) if loose else None)
                )
        return rules

    @staticmethod
    def _direction_ok(direction: str, amount: float) -> bool:
        if direction == "income":
            return amount > 0
        if direction == "expense":
            return amount < 0
        return True

    def classify(self, description, amount) -> CategoryResult:
        text = normalize(description)
        loose_text = loosen(text)
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 0.0

        for rule in self.rules:
            if not self._direction_ok(rule.direction, amount):
                continue
            # Private rules also ignore punctuation differences, because PDF
            # text often turns spaces or umlauts into dots ('zettle..pinsa').
            if rule.pattern.search(text) or (
                rule.loose_pattern is not None and rule.loose_pattern.search(loose_text)
            ):
                category = rule.category
                return CategoryResult(
                    category=category.name,
                    matched_by=rule.source,
                    matched_keyword=rule.keyword,
                    fixed=category.fixed,
                    neutral=category.neutral,
                )

        for wrapper, pattern in self.payment_wrappers:
            if pattern.search(text):
                return CategoryResult(OTHER, "payment_wrapper", wrapper, False, False)

        return CategoryResult(OTHER, "fallback", "", False, False)

    def expense_type(self, description, result: CategoryResult) -> str:
        if result.neutral:
            return NEUTRAL
        text = normalize(description)
        if result.fixed or any(marker in text for marker in self.fixed_markers):
            return FIXED
        return ADHOC
