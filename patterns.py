"""
Seasonal patterns and recurring charges for the Personal Finance Analyzer.

Reads every year-end review (OUTPUT_ROOT/"Annual YYYY"/annual_transactions.csv)
and, for years without one or with newer monthly reports, builds the same
full-year table from the monthly report folders. From that history it finds

- seasonal patterns: calendar months in which a category costs clearly more
  than in a usual month (e.g. Shopping in December, Travel in August);
- recurring charges: payments to the same payee for about the same amount at
  a regular interval (monthly, quarterly, half-yearly or yearly), and when
  each is next expected.

nudges.py turns both into friendly reminders shortly before they come up.

Usage:
    python patterns.py

Writes OUTPUT_ROOT/"Patterns". Nothing leaves the computer.
"""
import argparse
import os
import re
import shutil
import statistics
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from setup_check import require_setup

require_setup()

import pandas as pd
from matplotlib.figure import Figure

from categorizer import RuleConfigError, RuleSet, loosen, normalize
from annual_review import (
    MONTH_ABBREVIATIONS,
    collect_monthly_reports,
    eur,
    month_label,
    parse_report_folder_name,
    row_date,
    select_statements,
)
from finance_analyzer import (
    OUTPUT_ROOT,
    PRIVATE_RULES_FILE,
    PUBLIC_RULES_FILE,
    FinanceAnalyzer,
)

PATTERNS_FOLDER = "Patterns"
OUTPUT_FILES = [
    "patterns_summary.txt",
    "seasonal_by_month.csv",
    "recurring_charges.csv",
    "seasonal_patterns.png",
]

# A month counts as a seasonal peak for a category when its average spending
# is at least PEAK_RATIO times a usual month and PEAK_MIN_EXTRA euros more.
PEAK_RATIO = 1.5
PEAK_MIN_EXTRA = 75.0

# Recurring charges: amounts within this share of each other count as "the
# same amount" (a price rise of a few percent still matches).
AMOUNT_TOLERANCE = 0.15

# (name, months, allowed deviation in days per interval)
CADENCES = [
    ("monthly", 1, 7),
    ("quarterly", 3, 15),
    ("half-yearly", 6, 20),
    ("yearly", 12, 25),
]
DAYS_PER_MONTH = 365.25 / 12
MONTHS = {name: months for name, months, _ in CADENCES}
SLACK = {name: slack for name, _, slack in CADENCES}

# Words that describe the kind of payment rather than the payee. They are
# skipped when a payee name is taken from a transaction description.
PAYMENT_WORDS = {
    "sepa", "lastschrift", "basislastschrift", "basis", "firmenlastschrift",
    "erstlastschrift", "folgelastschrift", "wiederholungslastschrift",
    "einzug", "lastschrifteinzug", "überweisung", "ueberweisung", "echtzeit",
    "echtzeitüberweisung", "dauerauftrag", "gutschrift", "kartenzahlung",
    "kartenzahlung/-abrechnung", "zahlung", "von", "an", "bei", "für", "fuer",
    "auftraggeber", "empfänger", "empfaenger", "verwendungszweck",
    "kundenreferenz", "mandatsreferenz", "mandat", "gläubiger", "glaeubiger",
    "id", "rcur", "frst", "ooff", "debitk", "debitkarte", "visa", "debit",
    "girocard", "ec", "online", "rechnung", "beitrag", "abrechnung", "kd",
    "nr", "vom", "der", "die", "das", "und", "the", "gmbh", "ag", "se", "kg",
    "co", "ltd", "inc", "bv", "b", "v", "eur", "euro",
}
MONTH_WORDS = {
    "januar", "februar", "märz", "maerz", "april", "mai", "juni", "juli",
    "august", "september", "oktober", "november", "dezember", "january",
    "february", "march", "may", "june", "july", "october", "december",
}
MONTH_WORDS |= {m.lower() for m in MONTH_ABBREVIATIONS}

# Wording of payments that are collected or sent automatically. Charges that
# come only a few times a year must look like this (or be a fixed category),
# so that, say, a summer flight paid by card each August is not mistaken
# for a yearly subscription.
AUTOMATIC_PAYMENT_WORDS = ("lastschrift", "dauerauftrag", "einzug", "rcur")


@dataclass
class History:
    transactions: pd.DataFrame          # one row per transaction, see load_history
    covered: set                        # (year, month) pairs with data
    sources: list = field(default_factory=list)  # (year, how it was read)

    @property
    def expenses(self) -> pd.DataFrame:
        return self.transactions[self.transactions["Group"] == "Expenditure"]

    @property
    def last_month(self):
        return max(self.covered) if self.covered else None


@dataclass
class RecurringCharge:
    payee: str
    category: str
    cadence: str            # monthly, quarterly, half-yearly, yearly, or "yearly?"
    amount: float           # typical (median) amount, positive
    dates: list             # dates of the payments seen
    next_due: date | None

    @property
    def per_year(self) -> float:
        months = MONTHS.get(self.cadence, 12)
        return round(self.amount * 12 / months, 2)

    @property
    def last_paid(self) -> date:
        return self.dates[-1]


@dataclass
class SeasonalPeak:
    category: str
    month: int              # calendar month 1-12
    average: float          # average spending in that month
    usual: float            # spending in a usual month (median)
    years_seen: int         # years in which this month was a peak
    years_with_data: int    # years that have data for this month

    @property
    def ratio(self) -> float:
        return self.average / self.usual if self.usual > 0 else float("inf")


# ---------------------------------------------------------------------------
# Loading the history
# ---------------------------------------------------------------------------

def parse_month_label(label):
    """'Jan 2026' -> (2026, 1), or None."""
    parsed = parse_report_folder_name(str(label).strip())
    return (parsed[1], parsed[0]) if parsed else None


def annual_years(output_root):
    """{year: path of annual_transactions.csv} for every year-end review."""
    found = {}
    if not output_root.is_dir():
        return found
    for folder in output_root.iterdir():
        match = re.fullmatch(r"Annual (\d{4})", folder.name)
        csv = folder / "annual_transactions.csv"
        if match and folder.is_dir() and csv.exists():
            found[int(match.group(1))] = csv
    return found


def report_folder_months(output_root):
    """{year: {months}} of the monthly report folders."""
    months = {}
    if not output_root.is_dir():
        return months
    for folder in output_root.iterdir():
        parsed = parse_report_folder_name(folder.name) if folder.is_dir() else None
        if parsed:
            months.setdefault(parsed[1], set()).add(parsed[0])
    return months


def categorize(df, rules):
    """Categorize with the current rules, as the year-end review does."""
    analyzer = FinanceAnalyzer(df[["Date", "Description", "Amount"]].copy(), ".", rules)
    analyzer.categorize()
    return analyzer.df


def read_annual_csv(path, rules):
    df = pd.read_csv(path, encoding="utf-8-sig", dtype={"Date": str, "Description": str})
    df["Date"] = df["Date"].fillna("")
    df["Description"] = df["Description"].fillna("")
    periods = [parse_month_label(m) for m in df["Month"]]
    keep = [p is not None for p in periods]
    df, periods = df[keep].reset_index(drop=True), [p for p in periods if p]
    out = categorize(df, rules)
    out["Year"] = [y for y, _ in periods]
    out["Month_Number"] = [m for _, m in periods]
    return out


def build_year_from_reports(output_root, year, rules):
    """The year-end review's transactions table, built in memory."""
    sources, _ = collect_monthly_reports(output_root, year)
    if not sources:
        return None, set()
    data = select_statements(sources, rules, year)
    if data.transactions.empty:
        return None, set()
    df = data.transactions.copy()
    df["Year"] = year
    return df, {(year, m) for m in data.covered}


def load_history(output_root, rules):
    """
    All transactions of every year that has a year-end review or monthly
    reports, categorized with the current rules.

    A year-end review is used as it is, unless monthly report folders exist
    for months it does not include (for example the current year, or a
    review run before the year was over); then the year is rebuilt from the
    monthly reports the same way annual_review.py does it.
    """
    output_root = Path(output_root)
    annual = annual_years(output_root)
    folders = report_folder_months(output_root)
    frames, covered, sources = [], set(), []

    for year in sorted(set(annual) | set(folders)):
        df = None
        if year in annual:
            df = read_annual_csv(annual[year], rules)
            months = set(df["Month_Number"])
            if folders.get(year, set()) - months:
                df = None  # newer monthly reports exist: rebuild below
            else:
                year_covered = {(year, m) for m in months}
                how = f"Annual {year}"
        if df is None:
            df, year_covered = build_year_from_reports(output_root, year, rules)
            how = f"monthly reports {year}" + (
                " (newer than the year-end review)" if year in annual else ""
            )
        if df is None or df.empty:
            continue
        frames.append(df)
        covered |= year_covered
        sources.append((year, how))

    if not frames:
        return History(pd.DataFrame(), set(), [])

    tx = pd.concat(frames, ignore_index=True)
    dates, approx = [], []
    for text, year, month in zip(tx["Date"], tx["Year"], tx["Month_Number"]):
        d = row_date(text, int(month), int(year))
        if d is None or (d.year, d.month) != (int(year), int(month)):
            d = date(int(year), int(month), 15)
            approx.append(True)
        else:
            approx.append(False)
        dates.append(d)
    tx["Day"] = dates
    tx["Date_Is_Approximate"] = approx
    tx["Category"] = tx["Sub-Group"]
    tx["Year"] = tx["Year"].astype(int)
    tx["Month_Number"] = tx["Month_Number"].astype(int)
    tx["Payee"] = [
        payee_name(d, mb, kw)
        for d, mb, kw in zip(tx["Description"], tx["Matched_By"], tx["Matched_Keyword"])
    ]
    return History(tx, covered, sources)


# ---------------------------------------------------------------------------
# Seasonal patterns
# ---------------------------------------------------------------------------

def category_month_totals(history):
    """Spending per category and (year, month); covered months without spending are 0."""
    expenses = history.expenses
    if expenses.empty:
        return pd.DataFrame()
    table = expenses.pivot_table(
        index="Category",
        columns=["Year", "Month_Number"],
        values="Abs_Amount",
        aggfunc="sum",
        fill_value=0.0,
    )
    columns = pd.MultiIndex.from_tuples(sorted(history.covered), names=["Year", "Month_Number"])
    return table.reindex(columns=columns, fill_value=0.0)


def seasonal_table(history):
    """
    Average spending per category (rows) and calendar month (Jan..Dec),
    over the years with data for that month, plus 'Usual month' (median of
    all months with data) and 'Per year' (average yearly total).
    Months without data in any year are left empty.
    """
    totals = category_month_totals(history)
    if totals.empty:
        return pd.DataFrame()
    result = pd.DataFrame(index=totals.index)
    for month in range(1, 13):
        cols = [c for c in totals.columns if c[1] == month]
        result[MONTH_ABBREVIATIONS[month - 1]] = totals[cols].mean(axis=1) if cols else float("nan")
    result["Usual month"] = totals.median(axis=1)
    result["Per year"] = result[MONTH_ABBREVIATIONS].mean(axis=1) * 12
    result = result.sort_values("Per year", ascending=False).round(2)
    result.index.name = "Category"
    return result


def is_peak(value, usual):
    return value >= PEAK_RATIO * usual and value - usual >= PEAK_MIN_EXTRA


def seasonal_peaks(history):
    """Calendar months in which a category clearly costs more than usual."""
    totals = category_month_totals(history)
    table = seasonal_table(history)
    peaks = []
    for category in table.index:
        usual = table.at[category, "Usual month"]
        for month in range(1, 13):
            average = table.at[category, MONTH_ABBREVIATIONS[month - 1]]
            if pd.isna(average) or not is_peak(average, usual):
                continue
            values = [totals.at[category, c] for c in totals.columns if c[1] == month]
            seen = sum(1 for v in values if is_peak(v, usual))
            peaks.append(SeasonalPeak(category, month, round(average, 2), round(usual, 2), seen, len(values)))
    peaks.sort(key=lambda p: (p.month, -(p.average - p.usual)))
    return peaks


# ---------------------------------------------------------------------------
# Recurring charges
# ---------------------------------------------------------------------------

def payee_name(description, matched_by="", matched_keyword=""):
    """
    A short, stable name for who was paid: the first words of the
    description that are not payment wording, numbers or month names
    ('SEPA-Lastschrift von NETFLIX INTERNATIONAL B.V. ...' -> 'netflix
    international'). Falls back to the keyword that categorized it.
    """
    words = []
    for word in loosen(normalize(description)).split():
        if len(word) < 2 or any(ch.isdigit() for ch in word):
            continue
        if word in PAYMENT_WORDS or word in MONTH_WORDS:
            continue
        words.append(word)
        if len(words) == 3:
            break
    if words:
        return " ".join(words)
    keyword = str(matched_keyword or "")
    return keyword if keyword and keyword != "nan" else "unknown payee"


def amount_groups(amounts, tolerance=AMOUNT_TOLERANCE):
    """
    Indices grouped by similar amount: [[0, 2], [1]] for [10, 50, 10.5].
    In a group the largest amount is at most `tolerance` above the smallest.
    """
    order = sorted(range(len(amounts)), key=lambda i: amounts[i])
    groups = []
    for i in order:
        if groups and amounts[i] <= amounts[groups[-1][0]] * (1 + tolerance) + 0.005:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def add_months(day, months):
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    for d in (day.day, 30, 29, 28):
        try:
            return date(year, month, d)
        except ValueError:
            continue


def detect_cadence(dates):
    """'monthly', 'quarterly', 'half-yearly' or 'yearly' for regular dates, else None."""
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    if not gaps or min(gaps) < 20:
        return None
    for name, months, slack in CADENCES:
        step = months * DAYS_PER_MONTH
        ok, exact = True, 0
        for gap in gaps:
            multiple = round(gap / step)
            if multiple < 1 or abs(gap - multiple * step) > slack * multiple:
                ok = False
                break
            exact += multiple == 1
        # A missing month or two is fine (e.g. a gap in the reports), but most
        # gaps must be a single interval.
        if ok and exact * 2 >= len(gaps):
            return name
    return None


def months_covered_after(history, day):
    later = [(y, m) for (y, m) in history.covered if (y, m) > (day.year, day.month)]
    return len(later)


def expected_payments(first, last, months, history):
    """How many payments every `months` months from first to last, counting
    only months the data covers."""
    count, day = 0, first
    while day <= last + timedelta(days=10):
        if (day.year, day.month) in history.covered:
            count += 1
        day = add_months(day, months)
    return count


def looks_automatic(rows):
    """Fixed category or recurring marker, or a direct debit / standing order."""
    if (rows["Expense_Type"] == "Fixed / Recurring").any():
        return True
    text = " ".join(normalize(d) for d in rows["Description"])
    return any(word in text for word in AUTOMATIC_PAYMENT_WORDS)


def find_recurring(history):
    """
    Payments to the same payee, for about the same amount, at a regular
    interval. A fixed or recurring payment seen only once, with at least six
    later months of data and no repeat, is listed as 'yearly?'.
    """
    expenses = history.expenses
    charges = []
    if expenses.empty:
        return charges
    for payee, rows in expenses.groupby("Payee"):
        rows = rows.sort_values("Day")
        amounts = list(rows["Abs_Amount"])
        for group in amount_groups(amounts):
            picked = rows.iloc[sorted(group, key=lambda i: rows.iloc[i]["Day"])]
            # One payment per month at most: the same payee and amount twice in
            # a month is a purchase pattern, not a subscription.
            dates = sorted(set(picked["Day"]))
            amount = round(statistics.median(picked["Abs_Amount"]), 2)
            category = picked["Category"].mode().iat[0]
            if len(dates) >= 2:
                if len({(d.year, d.month) for d in dates}) < len(dates):
                    continue
                cadence = detect_cadence(dates)
                if cadence is None:
                    continue
                if cadence != "monthly" and not looks_automatic(picked):
                    continue
                if len(dates) < expected_payments(dates[0], dates[-1], MONTHS[cadence], history) * 0.75:
                    continue  # too many expected payments are missing
                months = MONTHS[cadence]
                next_due = add_months(dates[-1], months)
            else:
                if not looks_automatic(picked) or months_covered_after(history, dates[0]) < 6:
                    continue
                cadence = "yearly?"
                next_due = add_months(dates[0], 12)
            charges.append(RecurringCharge(payee.title(), category, cadence, amount, dates, next_due))
    charges.sort(key=lambda c: (-c.per_year, c.payee))
    return charges


def drop_stale(charges, history):
    """
    Leave out charges that seem to have stopped: a monthly one that missed
    two expected payments, or a less frequent one that missed one, in months
    the data covers.
    """
    last = history.last_month
    if last is None:
        return charges
    end = date(last[0], last[1], 1) + timedelta(days=31)
    end = end - timedelta(days=end.day)  # last day of the last month with data
    active = []
    for charge in charges:
        months, slack = MONTHS.get(charge.cadence, 12), SLACK.get(charge.cadence, 25)
        allowed = 2 if charge.cadence == "monthly" else 1
        missed, expected = 0, add_months(charge.last_paid, months)
        while expected + timedelta(days=slack) <= end:
            if (expected.year, expected.month) in history.covered:
                missed += 1
            expected = add_months(expected, months)
        if missed < allowed:
            active.append(charge)
    return active


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def describe_years(history):
    years = sorted({y for y, _ in history.covered})
    if not years:
        return "no data"
    return f"{years[0]}–{years[-1]}" if len(years) > 1 else str(years[0])


def build_summary_text(history, table, peaks, charges, generated_on):
    lines = [
        "Seasonal patterns and recurring charges",
        "=" * 39,
        f"Generated on {generated_on:%d.%m.%Y}",
        f"Data: {describe_years(history)}, {len(history.covered)} months",
    ]
    for year, how in history.sources:
        lines.append(f"  {year}: {how}")
    years_count = len({y for y, _ in history.covered})
    if years_count < 2:
        lines.append(
            "  With one year of data a 'pattern' may be a one-off. "
            "Patterns get more reliable with every year-end review."
        )

    lines += ["", "Seasonal patterns", "-" * 17]
    if not peaks:
        lines.append("No month stands out for any category.")
    for peak in peaks:
        times = (
            f"in {peak.years_seen} of {peak.years_with_data} years"
            if peak.years_with_data > 1 else "one year of data"
        )
        usual = f"{peak.ratio:.1f}× a usual month ({eur(peak.usual)})" if peak.usual > 0 else "usually nothing"
        lines.append(
            f"{MONTH_ABBREVIATIONS[peak.month - 1]}: {peak.category} {eur(peak.average)}, "
            f"{usual}; {times}"
        )

    if not table.empty:
        month_totals = table[MONTH_ABBREVIATIONS].sum(axis=0)
        month_totals = month_totals[table[MONTH_ABBREVIATIONS].notna().any(axis=0)]
        if not month_totals.empty:
            usual = month_totals.median()
            lines += ["", "Spending by calendar month (average)", "-" * 36]
            for name, value in month_totals.items():
                marker = "  (high)" if is_peak(value, usual) else ""
                lines.append(f"{name}: {eur(value)}{marker}")

    lines += ["", "Recurring charges", "-" * 17]
    if not charges:
        lines.append("None found.")
    else:
        lines.append(f"Together about {eur(sum(c.per_year for c in charges))} a year.")
        for charge in charges:
            due = f", next around {charge.next_due:%d.%m.%Y}" if charge.next_due else ""
            lines.append(
                f"{charge.payee} ({charge.category}): {eur(charge.amount)} {charge.cadence}, "
                f"{eur(charge.per_year)}/year; last {charge.last_paid:%d.%m.%Y}{due}"
            )
        if any(c.cadence == "yearly?" for c in charges):
            lines.append(
                "'yearly?' = a fixed payment seen once in the data; "
                "it may renew yearly or have been a one-off."
            )
    lines.append("")
    return "\n".join(lines)


def recurring_frame(charges):
    return pd.DataFrame(
        [
            {
                "Payee": c.payee,
                "Category": c.category,
                "Cadence": c.cadence,
                "Amount": c.amount,
                "Per_Year": c.per_year,
                "Times_Seen": len(c.dates),
                "Last_Paid": c.last_paid.strftime("%d.%m.%Y"),
                "Next_Expected": c.next_due.strftime("%d.%m.%Y") if c.next_due else "",
            }
            for c in charges
        ],
        columns=["Payee", "Category", "Cadence", "Amount", "Per_Year",
                 "Times_Seen", "Last_Paid", "Next_Expected"],
    )


# Sequential blue ramp, light to dark (near zero recedes toward white).
HEAT_RAMP = ["#ffffff", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]


def draw_seasonal_chart(table, chart_path, title, max_categories=12):
    from matplotlib.colors import LinearSegmentedColormap

    data = table[MONTH_ABBREVIATIONS].head(max_categories)
    rows = len(data)
    fig = Figure(figsize=(16, 2.2 + 0.62 * rows), constrained_layout=True)
    ax = fig.subplots()
    cmap = LinearSegmentedColormap.from_list("seq", HEAT_RAMP)
    cmap = cmap.with_extremes(bad="#efefef")
    values = data.to_numpy(dtype=float)
    # Shading shows how far a month is above the category's usual month, as
    # a share of the largest such excess in the chart. Steady costs such as
    # rent stay light; seasonal peaks stand out whatever the category's size.
    usual_values = table["Usual month"].head(max_categories).to_numpy(dtype=float)
    excess = (values - usual_values[:, None]).clip(min=0)
    largest = max(float(pd.Series(excess.ravel()).max(skipna=True) or 0), 1.0)
    shares = excess / largest
    ax.imshow(shares, cmap=cmap, vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(12), MONTH_ABBREVIATIONS, fontsize=14)
    ax.set_yticks(range(rows), data.index, fontsize=14)
    ax.tick_params(length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    # 2px surface gaps between cells
    ax.set_xticks([x - 0.5 for x in range(1, 12)], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, rows)], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="minor", length=0)

    usual = table["Usual month"].head(max_categories)
    for r, category in enumerate(data.index):
        for c in range(12):
            value = values[r, c]
            if pd.isna(value):
                ax.text(c, r, "–", ha="center", va="center", fontsize=12, color="#6b6b6b")
                continue
            if value < 1:
                continue
            high = is_peak(value, usual.iat[r])
            dark = shares[r, c] > 0.55
            ax.text(
                c, r, f"€{value:,.0f}", ha="center", va="center",
                fontsize=12, fontweight="bold" if high else "normal",
                color="white" if dark else "#1f1f1f",
            )
    ax.set_title(title, fontsize=22, fontweight="bold", loc="left", pad=34)
    ax.text(
        0, 1.01,
        "Darker = further above the category's usual month. "
        "Bold: clearly above it. –: no data.",
        transform=ax.transAxes, fontsize=13, color="#4a4a4a", va="bottom",
    )
    fig.savefig(chart_path, dpi=200)


def publish(staging_dir, target_dir):
    """Replace this tool's files in target_dir; other files there are kept."""
    target_dir.mkdir(parents=True, exist_ok=True)
    for name in OUTPUT_FILES:
        old = target_dir / name
        if old.exists():
            try:
                old.unlink()
            except PermissionError:
                raise PermissionError(
                    f"{old} is open in another program (e.g. Excel). Close it and run again."
                )
        if (staging_dir / name).exists():
            os.replace(staging_dir / name, old)


def run_patterns(output_root, rules, today=None):
    """Write OUTPUT_ROOT/Patterns. Returns (folder, history), folder None without data."""
    today = today or date.today()
    output_root = Path(output_root)
    history = load_history(output_root, rules)
    if history.transactions.empty:
        return None, history

    table = seasonal_table(history)
    peaks = seasonal_peaks(history)
    charges = drop_stale(find_recurring(history), history)

    target = output_root / PATTERNS_FOLDER
    staging = output_root / f".{PATTERNS_FOLDER}.tmp-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        (staging / "patterns_summary.txt").write_text(
            build_summary_text(history, table, peaks, charges, today), encoding="utf-8"
        )
        if not table.empty:
            table.to_csv(staging / "seasonal_by_month.csv", encoding="utf-8-sig")
            draw_seasonal_chart(
                table, staging / "seasonal_patterns.png",
                f"Average spending by month, {describe_years(history)}",
            )
        recurring_frame(charges).to_csv(
            staging / "recurring_charges.csv", index=False, encoding="utf-8-sig"
        )
        publish(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target, history


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Find seasonal spending patterns and recurring charges across all reports."
    )
    parser.parse_args(argv)

    try:
        rules = RuleSet.from_files(PUBLIC_RULES_FILE, PRIVATE_RULES_FILE)
    except RuleConfigError as error:
        print(f"ERROR: {error}")
        return 1

    try:
        target, history = run_patterns(OUTPUT_ROOT, rules)
    except OSError as error:
        print(f"ERROR: {error}")
        return 1
    if target is None:
        print(
            f"No reports found in {OUTPUT_ROOT}. Process some statements with "
            "finance_analyzer.py or run annual_review.py first."
        )
        return 1

    print((target / "patterns_summary.txt").read_text(encoding="utf-8"))
    print(f"Saved in:\n{target}")

    from nudges import build_nudges, format_nudges  # here to avoid an import cycle

    print(format_nudges(build_nudges(history, date.today())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
