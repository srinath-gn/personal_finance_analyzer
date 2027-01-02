"""
Rule-based transaction categorization for Personal Finance Analyzer.

Rules come from two JSON files:
- rules/default_categories.json : public, generic rules (committed to Git)
- private_categories.json       : optional personal merchants (never committed)

Decision order for each transaction:
1. Payees assigned in the desktop app (whole words), most specific first
2. Private rules (plain "contains" match), in file order
3. Public categories (keyword must start a word), top to bottom
4. Payment provider only (PayPal, SumUp, ...)  -> Other
5. Nothing matched                              -> Other

The private file can also add categories and change public ones, see
RuleSet._private_categories.

A rule only applies if the amount has the right sign:
income = positive, expense = negative, any = either.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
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
    loose_keyword: str = ""

    def matches(self, text, loose_text):
        # Looking for the plain keyword first is much faster than the pattern.
        if self.keyword in text and self.pattern.search(text):
            return True
        # Private rules also ignore punctuation differences, because PDF
        # text often turns spaces or umlauts into dots ('zettle..pinsa').
        return (
            self.loose_pattern is not None
            and self.loose_keyword in loose_text
            and self.loose_pattern.search(loose_text) is not None
        )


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


def _whole_word_pattern(phrase: str) -> re.Pattern:
    # 'm huber' matches 'zahlung m huber miete' but not 'tim huber'.
    return re.compile(r"(?<![a-z0-9äöüß])" + re.escape(phrase) + r"(?![a-z0-9äöüß])")


PARTS = " + "  # between words of a payment that are not next to each other


def payee_words(entry: dict) -> str:
    """
    The words that identify a payee of the private file, as its rule uses
    them. Words the user has picked can have several parts ('miete + berlin'),
    which must all appear, in any order.
    """
    text = normalize(entry.get("match"))
    parts = text.split(PARTS) if entry.get("chosen") is True else [text]
    return PARTS.join(part for part in map(loosen, parts) if part)


def _all_parts_pattern(parts: list[str]) -> re.Pattern:
    return re.compile("^" + "".join(f"(?=.*{_whole_word_pattern(part).pattern})" for part in parts))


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
        self._found = {}  # (description, sign of the amount) -> (rule or None, result)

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

        private_rules = []
        if private:
            categories, public_rules, former_names = cls._private_categories(
                private, categories, public_rules
            )
            private_rules = cls._payee_rules(private, categories, former_names)
            private_rules += cls._private_rules(private, categories, former_names)

        wrappers = _keywords(public.get("payment_wrappers", []), "Public rules, payment_wrappers")
        markers = _keywords(public.get("fixed_markers", []), "Public rules, fixed_markers")

        return cls(
            categories=categories,
            rules=private_rules + public_rules,
            payment_wrappers=[(w, _word_start_pattern(w)) for w in wrappers],
            fixed_markers=markers,
        )

    @staticmethod
    def _private_categories(private: dict, categories: dict[str, Category], public_rules: list[Rule]):
        """
        Apply the optional 'categories' list of the private file.

        Each entry is an object with a 'name' and optionally 'direction',
        'fixed' and 'neutral'. A new name adds a category. The name of a
        public category changes that category, and 'replaces' renames one:

            {"name": "Pets", "fixed": false}
            {"name": "Eating out", "replaces": "Dining"}

        Returns (categories, public rules, {former name: current name}).
        """
        entries = private.get("categories", [])
        if not isinstance(entries, list):
            raise RuleConfigError("Private rules: 'categories' must be a list")

        changed: dict[str, Category] = {}
        added: dict[str, Category] = {}
        for index, entry in enumerate(entries, start=1):
            where = f"Private rules, category #{index}"
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise RuleConfigError(f"{where}: must be an object with a 'name'")
            name = entry["name"].strip()
            if not name:
                raise RuleConfigError(f"{where}: empty name")
            if name == OTHER:
                raise RuleConfigError(f"{where}: 'Other' is reserved for unmatched items")

            former = entry.get("replaces", name if name in categories else None)
            if former is not None and former not in categories:
                raise RuleConfigError(f"{where}: 'replaces' names an unknown category '{former}'")
            if former in changed:
                raise RuleConfigError(f"{where}: category '{former}' is changed twice")

            base = categories.get(former) or Category(name, "expense", False, False)
            direction = entry.get("direction", base.direction)
            fixed = entry.get("fixed", base.fixed)
            neutral = entry.get("neutral", base.neutral)
            if direction not in DIRECTIONS:
                raise RuleConfigError(
                    f"{where} ('{name}'): direction must be one of {sorted(DIRECTIONS)}"
                )
            if not isinstance(fixed, bool) or not isinstance(neutral, bool):
                raise RuleConfigError(f"{where} ('{name}'): 'fixed' and 'neutral' must be true or false")

            category = Category(name, direction, fixed, neutral)
            if former is not None:
                changed[former] = category
            elif name in added:
                raise RuleConfigError(f"{where}: category name '{name}' used twice")
            else:
                added[name] = category

        result: dict[str, Category] = {}
        for category in [changed.get(n, c) for n, c in categories.items()] + list(added.values()):
            if category.name in result:
                raise RuleConfigError(f"Private rules: category name '{category.name}' used twice")
            result[category.name] = category

        rules = [
            replace(rule, category=changed.get(rule.category.name, rule.category))
            for rule in public_rules
        ]
        former_names = {old: new.name for old, new in changed.items() if old not in result}
        return result, rules, former_names

    @staticmethod
    def _payee_rules(private: dict, categories: dict[str, Category], former_names: dict) -> list[Rule]:
        """
        Rules from the optional 'payees' list, which the desktop app writes:

            {"name": "Hofladen Meier", "match": "hofladen meier",
             "category": "Groceries", "direction": "expense"}

        'match' must appear in the description as whole words, ignoring
        punctuation. Longer matches are tried first. Words the user has
        picked from a payment ("chosen": true) come before all others. They
        can have several parts, see payee_words.
        """
        entries = private.get("payees", [])
        if not isinstance(entries, list):
            raise RuleConfigError("Private rules: 'payees' must be a list")

        rules, chosen = [], set()
        for index, entry in enumerate(entries, start=1):
            where = f"Private rules, payee #{index}"
            if not isinstance(entry, dict):
                raise RuleConfigError(f"{where}: must be an object")
            phrase = payee_words(entry)
            if not phrase:
                raise RuleConfigError(f"{where}: 'match' is missing or empty")
            name = former_names.get(entry.get("category"), entry.get("category"))
            if name not in categories:
                raise RuleConfigError(f"{where} ('{phrase}'): unknown category '{name}'")
            direction = entry.get("direction", "any")
            if direction not in DIRECTIONS:
                raise RuleConfigError(
                    f"{where} ('{phrase}'): direction must be one of {sorted(DIRECTIONS)}"
                )
            if entry.get("chosen") is True:
                chosen.add((phrase, direction))
            parts = phrase.split(PARTS)
            pattern = _whole_word_pattern(phrase) if len(parts) == 1 else _all_parts_pattern(parts)
            rules.append(
                Rule(categories[name], direction, phrase, "private", pattern, pattern, max(parts, key=len))
            )

        # A rule for a payment provider ('klarna bank') comes after the shops.
        from payees import is_no_payee

        def order(rule):
            first = (rule.keyword, rule.direction) in chosen
            return not first, not first and is_no_payee(rule.keyword), -len(rule.keyword)

        return sorted(rules, key=order)

    @staticmethod
    def _private_rules(private: dict, categories: dict[str, Category], former_names: dict) -> list[Rule]:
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
            name = former_names.get(name, name)
            if name not in categories:
                raise RuleConfigError(
                    f"{where}: unknown category '{name}'. "
                    f"Use a name from the public rules file, or add it to "
                    f"'categories' in the private file."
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
                         _contains_pattern(loose) if loose else None, loose)
                )
        return rules

    def reuse_results(self, previous: "RuleSet") -> None:
        """
        Take over the results of `previous` that these rules cannot change:
        the rule that decided is still there, and no new rule matches. After
        one new rule, almost all payments keep their result.
        """
        old, new = set(previous.rules), set(self.rules)
        if (
            [rule for rule in previous.rules if rule in new] != [rule for rule in self.rules if rule in old]
            or previous.payment_wrappers != self.payment_wrappers
        ):
            return
        added = [rule for rule in self.rules if rule not in old]
        for (description, sign), (decided, result) in previous._found.items():
            if decided is not None and decided not in new:
                continue
            text = normalize(description)
            loose_text = loosen(text) if added else ""
            if not any(self._direction_ok(r.direction, sign) and r.matches(text, loose_text) for r in added):
                self._found[description, sign] = decided, result

    @staticmethod
    def _direction_ok(direction: str, amount: float) -> bool:
        if direction == "income":
            return amount > 0
        if direction == "expense":
            return amount < 0
        return True

    def classify(self, description, amount) -> CategoryResult:
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 0.0
        key = ("" if description is None else str(description), (amount > 0) - (amount < 0))
        if key not in self._found:
            self._found[key] = self._classify(*key)
        return self._found[key][1]

    def _classify(self, description, amount):
        """(the rule that decides or None, result)"""
        text = normalize(description)
        loose_text = loosen(text)
        for rule in self.rules:
            if not self._direction_ok(rule.direction, amount):
                continue
            if rule.matches(text, loose_text):
                category = rule.category
                return rule, CategoryResult(
                    category=category.name,
                    matched_by=rule.source,
                    matched_keyword=rule.keyword,
                    fixed=category.fixed,
                    neutral=category.neutral,
                )

        for wrapper, pattern in self.payment_wrappers:
            if pattern.search(text):
                return None, CategoryResult(OTHER, "payment_wrapper", wrapper, False, False)

        return None, CategoryResult(OTHER, "fallback", "", False, False)

    def expense_type(self, description, result: CategoryResult) -> str:
        if result.neutral:
            return NEUTRAL
        text = normalize(description)
        if result.fixed or any(marker in text for marker in self.fixed_markers):
            return FIXED
        return ADHOC
