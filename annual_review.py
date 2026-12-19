"""
Year-end review for the Personal Finance Analyzer.

Reads the monthly report folders that finance_analyzer.py already created,
re-categorizes every month with the current category rules, and writes an
annual summary to OUTPUT_ROOT/"Annual YYYY".

Usage:
    python annual_review.py 2026

Nothing leaves the computer; the review only reads local report folders.
"""
import argparse
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from categorizer import RuleConfigError, RuleSet
from finance_analyzer import (
    OUTPUT_ROOT,
    PRIVATE_RULES_FILE,
    PUBLIC_RULES_FILE,
    FinanceAnalyzer,
    draw_readable_donut_chart,
)

MONTH_ABBREVIATIONS = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]

# Matches the folder names created by finance_analyzer.py:
# "Aug 2026", "Aug 2026[1]", "Aug 2026[2]", ...
REPORT_FOLDER_PATTERN = re.compile(
    r"^(?P<month>[A-Z][a-z]{2}) (?P<year>\d{4})(?:\[(?P<copy>\d+)\])?$"
)

COMPLETION_MARKER = "processing_complete.txt"
RAW_CSV = "raw_transactions.csv"
FINAL_CSV = "final_report.csv"


@dataclass
class MonthlyReport:
    folder: Path
    month: int
    year: int
    completed_at: datetime
    source_csv: str = RAW_CSV
    legacy: bool = False

    @property
    def label(self) -> str:
        return f"{MONTH_ABBREVIATIONS[self.month - 1]} {self.year}"


def parse_report_folder_name(name):
    """Return (month number, year) for a monthly report folder name, else None."""
    match = REPORT_FOLDER_PATTERN.match(name)
    if not match or match.group("month") not in MONTH_ABBREVIATIONS:
        return None
    return MONTH_ABBREVIATIONS.index(match.group("month")) + 1, int(match.group("year"))


def read_completion_time(folder):
    """Read the timestamp from processing_complete.txt; fall back to its file time."""
    marker = Path(folder) / COMPLETION_MARKER
    text = marker.read_text(encoding="utf-8")
    match = re.search(r"Completed:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text)
    if match:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
    return datetime.fromtimestamp(marker.stat().st_mtime)


def find_transactions_csv(folder, allow_suffix=False):
    """
    Return the name of the transactions CSV to read, or None.

    raw_transactions.csv is preferred (v1.0 only wrote it with
    --save-raw-csv), then final_report.csv. For older folders, names with a
    suffix such as raw_transactions_Jan2026.csv are also accepted.
    """
    folder = Path(folder)
    for stem in ("raw_transactions", "final_report"):
        if (folder / f"{stem}.csv").exists():
            return f"{stem}.csv"
        if allow_suffix:
            matches = sorted(folder.glob(f"{stem}*.csv"))
            if matches:
                return matches[0].name
    return None


def inspect_report_folder(folder, month, year):
    """
    Return (MonthlyReport, None) for a usable folder, or (None, reason).

    Folders from v1.1.0 onward are complete when processing_complete.txt
    exists. Older folders have no marker; they count when they contain a
    transactions CSV, because v1.0 wrote its CSVs only after extraction
    finished. Their file names may carry a suffix, e.g. final_report_Jan2026.csv.
    """
    if (folder / COMPLETION_MARKER).exists():
        source_csv = find_transactions_csv(folder)
        if source_csv is None:
            return None, f"neither {RAW_CSV} nor {FINAL_CSV} was found"
        return MonthlyReport(folder, month, year, read_completion_time(folder), source_csv), None

    source_csv = find_transactions_csv(folder, allow_suffix=True)
    if source_csv is not None:
        completed_at = datetime.fromtimestamp((folder / source_csv).stat().st_mtime)
        return MonthlyReport(folder, month, year, completed_at, source_csv, legacy=True), None

    return None, (
        f"no {COMPLETION_MARKER} and no raw_transactions*.csv or final_report*.csv"
    )


def collect_monthly_reports(output_root, year):
    """
    Find one completed report folder per month of the given year.

    Returns (reports, skipped), where reports is sorted by month and skipped
    is a list of (folder name, reason) pairs. When a month was processed more
    than once, a folder with a completion marker is preferred, then the most
    recently completed one.
    """
    output_root = Path(output_root)
    candidates = {}
    skipped = []

    if not output_root.exists():
        return [], skipped

    for folder in sorted(output_root.iterdir()):
        if not folder.is_dir():
            continue
        parsed = parse_report_folder_name(folder.name)
        if parsed is None or parsed[1] != year:
            continue
        report, reason = inspect_report_folder(folder, parsed[0], year)
        if report is None:
            skipped.append((folder.name, reason))
            continue
        candidates.setdefault(report.month, []).append(report)

    reports = []
    for month in sorted(candidates):
        # A folder with a completion marker beats one without; then newest wins.
        versions = sorted(candidates[month], key=lambda r: (not r.legacy, r.completed_at))
        reports.append(versions[-1])
        for older in versions[:-1]:
            skipped.append(
                (older.folder.name, f"{versions[-1].folder.name} was used for {older.label}")
            )

    return reports, skipped


REQUIRED_COLUMNS = ["Date", "Description", "Amount"]


class ReportFileError(ValueError):
    """A report folder's transactions CSV cannot be used."""


def parse_amounts(values):
    """Read amounts written as numbers (-13.99) or in German format (-1.234,56)."""
    numeric = pd.to_numeric(values, errors="coerce")
    if numeric.isna().any():
        german = (
            values.astype(str)
            .str.replace("€", "", regex=False)
            .str.replace("EUR", "", regex=False)
            .str.replace(" ", "", regex=False)
            .str.replace(".", "", regex=False)
            .str.replace(",", ".", regex=False)
        )
        numeric = numeric.fillna(pd.to_numeric(german, errors="coerce"))
    if numeric.isna().any():
        bad = values[numeric.isna()].iloc[0]
        raise ReportFileError(f"amount {bad!r} could not be read as a number")
    return numeric


def read_transactions_csv(path):
    """
    Read Date, Description and Amount from a report CSV. Older files may be
    saved in the Windows encoding (cp1252) instead of UTF-8.
    """
    last_error = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            df = pd.read_csv(
                path,
                encoding=encoding,
                dtype={"Date": str, "Description": str},
                keep_default_na=False,
            )
            break
        except UnicodeDecodeError as error:
            last_error = error
    else:
        raise ReportFileError(f"{path.name} could not be decoded: {last_error}")

    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ReportFileError(
            f"{path.name} has no {', '.join(missing)} column "
            f"(found: {', '.join(map(str, df.columns))})"
        )

    df = df[REQUIRED_COLUMNS].copy()
    if not df.empty:
        df["Amount"] = parse_amounts(df["Amount"])
    return df


def load_year_transactions(reports, rules):
    """
    Re-categorize each month's transactions with the current rules and
    combine them into one table with Month and Source_Folder columns.

    Returns (transactions, used_reports, failed), where failed lists
    (folder name, reason) for folders whose CSV could not be read.
    """
    frames = []
    used = []
    failed = []
    for report in reports:
        try:
            df = read_transactions_csv(report.folder / report.source_csv)
        except (ReportFileError, pd.errors.ParserError, OSError) as error:
            failed.append((report.folder.name, str(error)))
            continue
        if df.empty:
            failed.append((report.folder.name, f"{report.source_csv} has no transactions"))
            continue

        analyzer = FinanceAnalyzer(df, report.folder, rules)
        analyzer.categorize()

        month_df = analyzer.df
        month_df.insert(0, "Month", report.label)
        month_df.insert(1, "Month_Number", report.month)
        month_df["Source_Folder"] = report.folder.name
        frames.append(month_df)
        used.append(report)

    if not frames:
        return pd.DataFrame(), used, failed
    return pd.concat(frames, ignore_index=True), used, failed


def build_monthly_totals(transactions):
    """Income, spending, net and savings rate per month (neutral rows excluded)."""
    rows = []
    for (month_number, month), month_df in transactions.groupby(
        ["Month_Number", "Month"], sort=True
    ):
        income = month_df.loc[month_df["Group"] == "Income", "Abs_Amount"].sum()
        spending = month_df.loc[month_df["Group"] == "Expenditure", "Abs_Amount"].sum()
        rows.append(
            {
                "Month": month,
                "Income": round(income, 2),
                "Spending": round(spending, 2),
                "Net": round(income - spending, 2),
                "Savings_Rate_Pct": savings_rate(income, spending),
            }
        )
    return pd.DataFrame(rows, columns=["Month", "Income", "Spending", "Net", "Savings_Rate_Pct"])


def build_category_by_month(transactions, month_labels):
    """Spending per category (rows) and month (columns), with a Total column."""
    expenses = transactions[transactions["Group"] == "Expenditure"]
    if expenses.empty:
        return pd.DataFrame()

    table = expenses.pivot_table(
        index="Sub-Group",
        columns="Month",
        values="Abs_Amount",
        aggfunc="sum",
        fill_value=0.0,
    )
    table = table.reindex(columns=month_labels, fill_value=0.0)
    table["Total"] = table.sum(axis=1)
    table = table.sort_values("Total", ascending=False).round(2)
    table.index.name = "Category"
    return table


def savings_rate(income, spending):
    if income <= 0:
        return None
    return round((income - spending) / income * 100, 1)


def missing_months(reports, year):
    found = {report.month for report in reports}
    return [f"{MONTH_ABBREVIATIONS[m - 1]} {year}" for m in range(1, 13) if m not in found]


def build_summary_text(year, transactions, monthly, category_table, reports, skipped):
    income = monthly["Income"].sum()
    spending = monthly["Spending"].sum()
    rate = savings_rate(income, spending)

    lines = [
        f"Year-end review {year}",
        "=" * 24,
        "",
        f"Months included: {len(reports)} of 12",
        f"Total income:    €{income:,.2f}",
        f"Total spending:  €{spending:,.2f}",
        f"Net:             €{income - spending:,.2f}",
        f"Savings rate:    {rate:.1f}%" if rate is not None else "Savings rate:    n/a (no income)",
    ]

    if len(monthly):
        lines.append(f"Average monthly spending: €{spending / len(monthly):,.2f}")

    if not category_table.empty:
        lines += ["", "Top spending categories:"]
        for category, total in category_table["Total"].head(5).items():
            share = total / spending * 100 if spending else 0
            lines.append(f"  {category}: €{total:,.2f} ({share:.1f}%)")

        if "Other" in category_table.index:
            other = category_table.loc["Other", "Total"]
            share = other / spending * 100 if spending else 0
            lines += [
                "",
                f"Uncategorized spending ('Other'): €{other:,.2f} ({share:.1f}% of spending).",
                "Adding private rules for recurring merchants makes this review more accurate.",
            ]

    gaps = missing_months(reports, year)
    if gaps:
        lines += ["", "WARNING: missing months (totals cover only the months above):"]
        lines += [f"  {month}" for month in gaps]

    legacy = [r for r in reports if r.legacy]
    if legacy:
        lines += ["", "Older reports without a completion marker (counted from their transactions CSV):"]
        lines += [f"  {r.folder.name} (from {r.source_csv})" for r in legacy]

    if skipped:
        lines += ["", "Report folders not used:"]
        lines += [f"  {name}: {reason}" for name, reason in skipped]

    lines += ["", "Categories use the current rules, so they can differ from older monthly reports."]
    return "\n".join(lines) + "\n"


def draw_annual_chart(year, transactions, monthly, chart_path):
    fig, axes = plt.subplots(1, 3, figsize=(27, 8), constrained_layout=True)
    fig.suptitle(f"Year-End Review {year}", fontsize=18, fontweight="bold")

    # Chart 1: income vs spending per month. All twelve months are shown so
    # that a missing month is visible as a gap rather than silently skipped.
    ax = axes[0]
    by_month = monthly.set_index("Month")
    labels = [f"{abbr} {year}" for abbr in MONTH_ABBREVIATIONS]
    income = [by_month["Income"].get(label, 0.0) for label in labels]
    spending = [by_month["Spending"].get(label, 0.0) for label in labels]
    positions = list(range(12))
    width = 0.4
    ax.bar([p - width / 2 for p in positions], income, width, label="Income", color="#2ca02c")
    ax.bar([p + width / 2 for p in positions], spending, width, label="Spending", color="#d62728")
    ax.set_xticks(positions)
    ax.set_xticklabels(MONTH_ABBREVIATIONS)
    for tick, label in zip(ax.get_xticklabels(), labels):
        if label not in by_month.index:
            tick.set_color("#b0b0b0")
    ax.set_ylabel("€")
    ax.set_title("Income vs. Spending by Month (grey = no report)", fontsize=11, pad=14)
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.06), ncol=2)
    ax.spines[["top", "right"]].set_visible(False)

    expenses = transactions[transactions["Group"] == "Expenditure"]

    # Chart 2: spending by category for the year
    category_sums = (
        expenses.groupby("Sub-Group")["Abs_Amount"].sum().sort_values(ascending=False)
    )
    draw_readable_donut_chart(
        axes[1],
        category_sums,
        f"Spending by Category (€{category_sums.sum():,.2f})",
        minimum_pct_label=3.0,
    )

    # Chart 3: fixed vs one-time costs for the year
    type_sums = (
        expenses.groupby("Expense_Type")["Abs_Amount"].sum().sort_values(ascending=False)
    )
    draw_readable_donut_chart(
        axes[2],
        type_sums,
        "Fixed vs. Adhoc Costs",
        colors=["#ff9999", "#66b3ff"],
        minimum_pct_label=0.0,
    )

    fig.savefig(chart_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def run_annual_review(year, output_root, rules):
    """
    Build the year-end review. Returns the review folder, or None when no
    completed monthly report exists for the year.
    """
    reports, skipped = collect_monthly_reports(output_root, year)
    if not reports:
        return None

    transactions, reports, failed = load_year_transactions(reports, rules)
    skipped = skipped + failed
    if transactions.empty:
        return None

    month_labels = [report.label for report in reports]
    monthly = build_monthly_totals(transactions)
    category_table = build_category_by_month(transactions, month_labels)

    review_dir = Path(output_root) / f"Annual {year}"
    review_dir.mkdir(parents=True, exist_ok=True)

    transactions.drop(columns=["Month_Number"]).to_csv(
        review_dir / "annual_transactions.csv", index=False, encoding="utf-8-sig"
    )
    monthly.to_csv(review_dir / "monthly_totals.csv", index=False, encoding="utf-8-sig")
    category_table.to_csv(review_dir / "category_by_month.csv", encoding="utf-8-sig")
    (review_dir / "annual_summary.txt").write_text(
        build_summary_text(year, transactions, monthly, category_table, reports, skipped),
        encoding="utf-8",
    )
    draw_annual_chart(year, transactions, monthly, review_dir / "annual_report.png")

    return review_dir


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a year-end review from monthly reports.")
    parser.add_argument("year", type=int, help="Calendar year to review, e.g. 2026")
    args = parser.parse_args(argv)

    try:
        rules = RuleSet.from_files(PUBLIC_RULES_FILE, PRIVATE_RULES_FILE)
    except RuleConfigError as error:
        print(f"ERROR: {error}\nNo review was created.")
        return 1

    review_dir = run_annual_review(args.year, OUTPUT_ROOT, rules)
    if review_dir is None:
        print(f"No completed monthly reports for {args.year} were found in {OUTPUT_ROOT}.")
        return 1

    print((review_dir / "annual_summary.txt").read_text(encoding="utf-8"))
    print(f"Year-end review saved in:\n{review_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
