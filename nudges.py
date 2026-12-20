"""
Friendly reminders shortly before a spend comes up.

From the history that patterns.py reads (year-end reviews and monthly
reports), nudges.py lists for the next few weeks:

- renewals: quarterly, half-yearly and yearly charges that are due again,
  so you can cancel or compare before they renew;
- seasonal heads-ups: categories that cost clearly more than usual in the
  coming month, so you can plan for it.

Usage:
    python nudges.py              # next 30 days
    python nudges.py --days 45

finance_analyzer.py prints the same list after each monthly report.
Nothing leaves the computer.
"""
import argparse
import sys
from dataclasses import dataclass
from datetime import date, timedelta

from setup_check import require_setup

require_setup()

from annual_review import MONTH_ABBREVIATIONS, eur
from categorizer import RuleConfigError, RuleSet
from finance_analyzer import OUTPUT_ROOT, PRIVATE_RULES_FILE, PUBLIC_RULES_FILE, _config
from patterns import MONTHS, add_months, drop_stale, find_recurring, load_history, seasonal_peaks

DEFAULT_DAYS = 30

# Payments you cannot really avoid or shop around for get no nudge.
# Override with NUDGE_SKIP_CATEGORIES in config.py.
DEFAULT_SKIP_CATEGORIES = {
    "Housing",
    "Mandatory Fees",
    "Government, Legal & Taxes",
    "Childcare & Schooling",
    "Healthcare",
}
SKIP_CATEGORIES = set(getattr(_config, "NUDGE_SKIP_CATEGORIES", DEFAULT_SKIP_CATEGORIES))

# For these a nudge suggests comparing prices rather than cancelling.
COMPARE_CATEGORIES = {"Insurance", "Utilities & Telecom"}

FULL_MONTHS = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]


@dataclass
class Nudge:
    when: date
    kind: str      # "renewal" or "seasonal"
    text: str


def upcoming_due(charge, today):
    """The charge's next expected date on or after a few days ago."""
    months = MONTHS.get(charge.cadence, 12)
    due = charge.next_due
    while due is not None and due < today - timedelta(days=3):
        due = add_months(due, months)
    return due


def renewal_text(charge, due):
    if charge.cadence == "yearly?":
        text = (
            f"Around {due:%d.%m.}: last year on {charge.last_paid:%d.%m.%Y} you paid "
            f"{eur(charge.amount)} to {charge.payee} ({charge.category}). "
            "If it renews yearly, it is due again soon."
        )
    else:
        text = (
            f"Around {due:%d.%m.}: {charge.payee} ({charge.category}) usually takes "
            f"{eur(charge.amount)} {charge.cadence} (last on {charge.last_paid:%d.%m.%Y})."
        )
    if charge.category in COMPARE_CATEGORIES:
        return text + " A good moment to compare prices before it renews."
    return text + " Still using it? If not, cancel before it renews."


def seasonal_text(peak):
    month = FULL_MONTHS[peak.month - 1]
    usual = (
        f"about {peak.ratio:.1f}× a usual month ({eur(peak.usual)})"
        if peak.usual > 0 else "when a usual month has almost nothing"
    )
    if peak.years_with_data > 1:
        lead = (
            f"In {month}, {peak.category} has cost {eur(peak.average)} on average, {usual}; "
            f"it was high in {peak.years_seen} of {peak.years_with_data} years."
        )
    else:
        lead = f"Last {month} you spent {eur(peak.average)} on {peak.category}, {usual}."
    return lead + " Setting yourself a limit now makes it easier to stick to."


def coming_months(today, days):
    """Calendar months a heads-up is useful for: the next month once it starts
    within the window, and the current one during its first week."""
    months = []
    if today.day <= 7:
        months.append((today.year, today.month))
    first = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    end = today + timedelta(days=days)
    while first <= end:
        months.append((first.year, first.month))
        first = date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return months


def build_nudges(history, today, days=DEFAULT_DAYS, skip=None):
    skip = SKIP_CATEGORIES if skip is None else set(skip)
    if history.transactions.empty:
        return []
    nudges = []
    end = today + timedelta(days=days)

    renewals = []
    for charge in drop_stale(find_recurring(history), history):
        if charge.cadence == "monthly":
            continue
        due = upcoming_due(charge, today)
        if due is None:
            continue
        renewals.append((charge, due))
        if due <= end and charge.category not in skip:
            nudges.append(Nudge(due, "renewal", renewal_text(charge, due)))

    peaks = seasonal_peaks(history)
    for year, month in coming_months(today, days):
        for peak in peaks:
            if peak.month != month or peak.category in skip:
                continue
            # A peak that is just a renewal (nudged about on its own) needs no
            # second reminder.
            explained = sum(
                c.amount for c, due in renewals
                if c.category == peak.category and (due.year, due.month) == (year, month)
            )
            if explained and explained >= 0.5 * (peak.average - peak.usual):
                continue
            nudges.append(Nudge(date(year, month, 1), "seasonal", seasonal_text(peak)))

    nudges.sort(key=lambda n: (n.when, n.kind))
    return nudges


def format_nudges(nudges, days=DEFAULT_DAYS):
    if not nudges:
        return f"Nothing to watch out for in the next {days} days."
    lines = [f"Coming up in the next {days} days", "-" * 32]
    for nudge in nudges:
        lines.append(f"• {nudge.text}")
    return "\n".join(lines)


def nudges_for_today(output_root=OUTPUT_ROOT, days=DEFAULT_DAYS, today=None, rules=None):
    rules = rules or RuleSet.from_files(PUBLIC_RULES_FILE, PRIVATE_RULES_FILE)
    history = load_history(output_root, rules)
    return build_nudges(history, today or date.today(), days)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Show reminders for spending coming up soon.")
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS,
        help=f"How many days ahead to look (default {DEFAULT_DAYS})",
    )
    args = parser.parse_args(argv)
    if args.days < 1:
        print("ERROR: --days must be 1 or more.")
        return 1
    try:
        nudges = nudges_for_today(days=args.days)
    except RuleConfigError as error:
        print(f"ERROR: {error}")
        return 1
    print(format_nudges(nudges, args.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
