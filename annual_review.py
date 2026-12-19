"""
Year-end review for the Personal Finance Analyzer.

Reads the monthly report folders that finance_analyzer.py already created,
and optionally a folder of statement PDFs, re-categorizes every month with
the current category rules, and writes an annual summary to
OUTPUT_ROOT/"Annual YYYY".

Usage:
    python annual_review.py 2026
    python annual_review.py 2025 --pdfs "C:\\path\\to\\statements"

Nothing leaves the computer; the review only reads local files.
"""
import argparse
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from categorizer import RuleConfigError, RuleSet
from finance_analyzer import (
    OUTPUT_ROOT,
    PRIVATE_RULES_FILE,
    PUBLIC_RULES_FILE,
    ENGLISH_MONTHS,
    GERMAN_MONTHS,
    FinanceAnalyzer,
    GermanBankParser,
    draw_readable_donut_chart,
    extract_statement_folder_name,
    get_pdf_header_text,
)

MONTH_ABBREVIATIONS = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]

# Month names accepted in report folder names. finance_analyzer.py creates
# "Aug 2026"; folders made by hand for older versions may use German or full
# names ("Mär 2025", "Dezember 2025"), no space ("Jan2025") or "2025-01".
MONTH_NAMES = {name.lower(): number for number, name in enumerate(MONTH_ABBREVIATIONS, 1)}
MONTH_NAMES.update({**GERMAN_MONTHS, **ENGLISH_MONTHS})
MONTH_NAMES.update({"mär": 3, "mrz": 3, "mae": 3, "mai": 5, "okt": 10, "dez": 12, "sept": 9})

FOLDER_NAME_PATTERNS = [
    re.compile(r"^(?P<month>[^\W\d_]+)[ _-]?(?P<year>\d{4})(?:\s*\[\d+\])?$"),
    re.compile(r"^(?P<year>\d{4})[ _-](?P<month>\d{1,2})(?:\s*\[\d+\])?$"),
]

COMPLETION_MARKER = "processing_complete.txt"
RAW_CSV = "raw_transactions.csv"
FINAL_CSV = "final_report.csv"
REQUIRED_COLUMNS = ["Date", "Description", "Amount"]

# A statement is named after its end date, so statements named in the first
# months of the next year can still hold transactions dated in this year
# (e.g. a statement for 15.12.-14.01. is filed as "Jan").
SPILLOVER_MONTHS = 3

OUTPUT_FILES = [
    "annual_transactions.csv",
    "monthly_totals.csv",
    "category_by_month.csv",
    "annual_summary.txt",
    "annual_report.png",
]

# How a month's data was found, from most to least trustworthy.
KIND_COMPLETE = "complete"  # report folder with processing_complete.txt
KIND_CSV = "csv"            # older report folder with a transactions CSV only
KIND_PDF = "pdf"            # statement PDF, read with the monthly parser
KIND_RANK = {KIND_COMPLETE: 2, KIND_CSV: 1, KIND_PDF: 0}


@dataclass
class MonthlyReport:
    name: str               # folder or PDF name shown in the summary
    source: Path            # file the transactions are read from
    month: int
    year: int
    completed_at: datetime
    kind: str = KIND_COMPLETE
    data: pd.DataFrame | None = field(default=None, repr=False)  # parsed PDF, if read early
    display: str | None = None  # set when several statements were combined

    @property
    def label(self) -> str:
        return month_label(self.month, self.year)

    @property
    def folder(self) -> Path:
        return self.source.parent

    @property
    def source_csv(self) -> str:
        return self.source.name

    @property
    def legacy(self) -> bool:
        return self.kind != KIND_COMPLETE


class ReportFileError(ValueError):
    """A report folder's transactions file cannot be used."""


class ReviewLockedError(OSError):
    """An existing review file could not be replaced, e.g. it is open in Excel."""


def eur(amount):
    """Format an amount as €1,234.56 or -€13.99."""
    sign = "-" if amount < 0 else ""
    return f"{sign}€{abs(amount):,.2f}"


def month_label(month, year):
    return f"{MONTH_ABBREVIATIONS[month - 1]} {year}"


def parse_report_folder_name(name):
    """Return (month number, year) for a monthly report folder name, else None."""
    for pattern in FOLDER_NAME_PATTERNS:
        match = pattern.match(name.strip())
        if not match:
            continue
        token = match.group("month").lower()
        month = int(token) if token.isdigit() else MONTH_NAMES.get(token)
        if month and 1 <= month <= 12:
            return month, int(match.group("year"))
    return None


def read_completion_time(folder):
    """Read the timestamp from processing_complete.txt; fall back to its file time."""
    marker = Path(folder) / COMPLETION_MARKER
    text = marker.read_text(encoding="utf-8")
    match = re.search(r"Completed:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text)
    if match:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
    return datetime.fromtimestamp(marker.stat().st_mtime)


def modified_time(path):
    return datetime.fromtimestamp(Path(path).stat().st_mtime)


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


def is_statement_pdf(path):
    """Same filter as the inbox: .pdf in any case, no temporary/lock files."""
    path = Path(path)
    return (
        path.is_file()
        and path.suffix.lower() == ".pdf"
        and not path.name.startswith(("~", "."))
    )


ROW_DATE_PATTERN = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{4})?")
HEADER_RANGE_PATTERN = re.compile(
    r"(\d{1,2})\s*\.\s*(\d{1,2})\s*\.\s*(\d{4})\s+bis\s+(\d{1,2})\s*\.\s*(\d{1,2})\s*\.\s*(\d{4})",
    flags=re.IGNORECASE,
)


def row_period(date_text, statement_month, statement_year):
    """
    (month, year) a transaction belongs to.

    Uses the transaction's own date when it has a valid month. A date
    without a year (e.g. "20.12.") gets the statement's year, or the year
    before when its month is after the statement's end month. Rows with no
    usable date fall back to the statement's month.
    """
    match = ROW_DATE_PATTERN.match(str(date_text or ""))
    if match:
        month = int(match.group(2))
        if 1 <= month <= 12:
            if match.group(3):
                return month, int(match.group(3))
            year = statement_year if month <= statement_month else statement_year - 1
            return month, year
    return statement_month, statement_year


def statement_date_range(pdf):
    """(start, end) dates from 'DD.MM.YYYY bis DD.MM.YYYY' in the PDF header, or None."""
    try:
        header = re.sub(r"\s+", " ", get_pdf_header_text(pdf))
    except Exception:
        return None
    match = HEADER_RANGE_PATTERN.search(header)
    if not match:
        return None
    try:
        values = [int(v) for v in match.groups()]
        start = date(values[2], values[1], values[0])
        end = date(values[5], values[4], values[3])
    except ValueError:
        return None
    return (start, end) if start <= end else None


def statement_period(pdf):
    """(month, year) from the PDF header or file name, or None if unreadable."""
    try:
        period = extract_statement_folder_name(pdf)
    except Exception:  # damaged or unreadable PDF
        return None
    return parse_report_folder_name(period) if period else None


def pdfs_for_month(folder, month, year):
    """
    Choose the statement PDF(s) in a report folder that belong to its month.

    Returns (pdfs, reason). A PDF counts when its statement period (header,
    else file name) is the folder's month. A single PDF whose period cannot
    be read is used, as before. Several matching PDFs are resolved later.
    """
    pdfs = sorted(p for p in Path(folder).iterdir() if is_statement_pdf(p))
    if not pdfs:
        return [], None

    periods = {pdf: statement_period(pdf) for pdf in pdfs}
    matching = [pdf for pdf, period in periods.items() if period == (month, year)]
    if matching:
        return matching, None
    if len(pdfs) == 1 and periods[pdfs[0]] is None:
        return pdfs, None

    found = ", ".join(
        f"{pdf.name} ({month_label(*periods[pdf]) if periods[pdf] else 'period unreadable'})"
        for pdf in pdfs
    )
    return [], f"no PDF for {month_label(month, year)}: {found}"


def inspect_report_folder(folder, month, year):
    """
    Return (reports, reason) for one report folder.

    Folders from v1.1.0 onward are complete when processing_complete.txt
    exists. Older folders have no marker; they count when they contain a
    transactions CSV, because v1.0 wrote its CSVs only after extraction
    finished. Their file names may carry a suffix, e.g. final_report_Jan2026.csv.
    Without any CSV, the statement PDF(s) for the folder's month are used.
    """
    if (folder / COMPLETION_MARKER).exists():
        source_csv = find_transactions_csv(folder)
        if source_csv is not None:
            return [MonthlyReport(
                folder.name, folder / source_csv, month, year, read_completion_time(folder)
            )], None

    source_csv = find_transactions_csv(folder, allow_suffix=True)
    if source_csv is not None:
        return [MonthlyReport(
            folder.name, folder / source_csv, month, year,
            modified_time(folder / source_csv), KIND_CSV,
        )], None

    pdfs, reason = pdfs_for_month(folder, month, year)
    if pdfs:
        return [
            MonthlyReport(folder.name, pdf, month, year, modified_time(pdf), KIND_PDF)
            for pdf in pdfs
        ], None

    return [], reason or "no raw_transactions*.csv, final_report*.csv or statement PDF"


def collect_statement_pdfs(pdf_folder, wanted):
    """
    Find statement PDFs in a folder and its subfolders whose (month, year)
    satisfies wanted(month, year).

    The month comes from the statement period in the PDF header, or from a
    file name like DB_Bank_Stmt_Apr2024.pdf, as in the monthly workflow.
    Returns (reports, skipped).
    """
    reports, skipped = [], []
    pdf_folder = Path(pdf_folder)
    for pdf in sorted(p for p in pdf_folder.rglob("*") if is_statement_pdf(p)):
        name = str(pdf.relative_to(pdf_folder))
        period = statement_period(pdf)
        if period is None:
            skipped.append((name, "no statement period in the header or file name"))
            continue
        if not wanted(*period):
            continue
        reports.append(MonthlyReport(name, pdf, period[0], period[1], modified_time(pdf), KIND_PDF))
    return reports, skipped


def same_transactions(first, second):
    columns = REQUIRED_COLUMNS
    a = first[columns].reset_index(drop=True)
    b = second[columns].reset_index(drop=True)
    return a.shape == b.shape and a.astype(str).equals(b.astype(str))


def resolve_pdf_candidates(candidates):
    """
    Pick one statement among several PDFs for the same month.

    Each PDF is parsed. Copies of the same statement (same transactions,
    e.g. statement.pdf and statement[1].pdf) count as one; PDFs that yield
    no transactions are dropped. If different statements remain, the month
    is ambiguous and none is used, so nothing is double-counted or guessed.

    Returns (chosen or None, skipped).
    """
    skipped = []
    readable = []
    for report in candidates:
        try:
            report.data = read_statement_pdf(report.source)
        except Exception as error:
            skipped.append((report.name, f"{report.source.name} could not be read: {error}"))
            continue
        if report.data.empty:
            skipped.append((report.name, f"{report.source.name} has no transactions"))
            continue
        readable.append(report)

    if not readable:
        return None, skipped

    # Prefer an original name over a numbered copy (statement[1].pdf), then
    # the report folder's own copy, then the newest file.
    readable.sort(
        key=lambda r: (
            not re.search(r"\[\d+\]\.pdf$", r.source.name, flags=re.IGNORECASE),
            r.source.name.lower().startswith("source_statement"),
            r.completed_at,
        ),
        reverse=True,
    )
    # Copies of one statement (same transactions) count once.
    distinct = []
    for report in readable:
        original = next((d for d in distinct if same_transactions(d.data, report.data)), None)
        if original is None:
            distinct.append(report)
        else:
            skipped.append((_describe(report), f"same transactions as {_describe(original)}"))

    if len(distinct) == 1:
        return distinct[0], skipped

    # Different statements: combine them only if their periods are known
    # and do not overlap (e.g. 01.-15. and 16.-31.), otherwise do not guess.
    ranges = [statement_date_range(r.source) for r in distinct]
    if all(ranges):
        ordered = sorted(zip(ranges, distinct), key=lambda pair: pair[0][0])
        if all(ordered[i][0][1] < ordered[i + 1][0][0] for i in range(len(ordered) - 1)):
            parts = [report for _, report in ordered]
            combined = MonthlyReport(
                parts[0].name, parts[0].source, parts[0].month, parts[0].year,
                max(r.completed_at for r in parts), KIND_PDF,
                data=pd.concat([r.data for r in parts], ignore_index=True),
                display=" + ".join(
                    f"{_describe(r)} ({start:%d.%m.}-{end:%d.%m.%Y})"
                    for (start, end), r in ordered
                ),
            )
            return combined, skipped

    names = ", ".join(_describe(r) for r in distinct)
    reason = (
        f"{len(distinct)} different statements for {distinct[0].label} with overlapping "
        f"or unreadable periods ({names}); keep only the right one"
    )
    for report in distinct:
        skipped.append((_describe(report), reason))
    return None, skipped


def _describe(report):
    if report.display:
        return report.display
    if report.kind != KIND_PDF or report.name == report.source.name:
        return report.name
    return f"{report.name}/{report.source.name}"


def has_report_files(folder):
    try:
        return any(
            p.is_file() and p.suffix.lower() in (".csv", ".pdf") for p in Path(folder).iterdir()
        )
    except OSError:
        return False


def collect_monthly_reports(output_root, year, pdf_folder=None):
    """
    Find one source per statement month for the review of `year`.

    Statements named in the first SPILLOVER_MONTHS months of the next year
    are collected too, because they can hold transactions from this year;
    load_year_transactions keeps only the rows dated in `year`.

    Returns (reports, skipped), where reports is sorted by year and month and
    skipped is a list of (name, reason) pairs for this year's sources. When a
    month has several sources, a report folder with a completion marker is
    preferred, then an older report folder with a CSV, then a statement PDF;
    among equal folders, the most recent wins. Several PDFs for one month are
    compared by content and combined when their periods do not overlap.
    """
    output_root = Path(output_root)
    candidates = {}
    skipped = []

    def wanted(month, statement_year):
        return statement_year == year or (
            statement_year == year + 1 and month <= SPILLOVER_MONTHS
        )

    def note(statement_year, name, reason):
        if statement_year == year:
            skipped.append((name, reason))

    if pdf_folder is not None:
        pdf_reports, pdf_skipped = collect_statement_pdfs(pdf_folder, wanted)
        skipped += pdf_skipped
        for report in pdf_reports:
            candidates.setdefault((report.year, report.month), []).append(report)

    folders = sorted(output_root.iterdir()) if output_root.is_dir() else []
    for folder in folders:
        if not folder.is_dir():
            continue
        parsed = parse_report_folder_name(folder.name)
        if parsed is None:
            if (
                str(year) in folder.name
                and not folder.name.startswith(("Annual", "."))
                and has_report_files(folder)
            ):
                skipped.append((
                    folder.name,
                    "folder name is not recognized as a month; rename it like "
                    f"'Feb {year}' to include it",
                ))
            continue
        month, folder_year = parsed
        if not wanted(month, folder_year):
            continue
        reports, reason = inspect_report_folder(folder, month, folder_year)
        if not reports:
            note(folder_year, folder.name, reason)
            continue
        for report in reports:
            candidates.setdefault((report.year, report.month), []).append(report)

    chosen_reports = []
    for key in sorted(candidates):
        statement_year = key[0]
        best_rank = max(KIND_RANK[r.kind] for r in candidates[key])
        best = [r for r in candidates[key] if KIND_RANK[r.kind] == best_rank]
        others = [r for r in candidates[key] if KIND_RANK[r.kind] != best_rank]

        if best_rank == KIND_RANK[KIND_PDF] and len(best) > 1:
            chosen, pdf_skipped = resolve_pdf_candidates(best)
            if statement_year == year:
                skipped += pdf_skipped
            if chosen is None:
                continue
        else:
            best.sort(key=lambda r: r.completed_at)
            chosen = best[-1]
            others += best[:-1]

        chosen_reports.append(chosen)
        for other in others:
            note(statement_year, _describe(other), f"{_describe(chosen)} was used for {chosen.label}")

    return chosen_reports, skipped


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


def read_statement_pdf(path):
    """Extract transactions from a statement PDF with the monthly parser."""
    df = GermanBankParser(path).extract_data()
    if df.empty:
        return pd.DataFrame(columns=REQUIRED_COLUMNS)
    return df[REQUIRED_COLUMNS].copy()


@dataclass
class YearData:
    transactions: pd.DataFrame
    used: list            # reports that contributed rows to the year
    failed: list          # (name, reason) for sources that could not be read
    covered: set          # month numbers covered by this year's data
    outside_rows: int     # rows in this year's statements dated in another year


def load_year_transactions(reports, rules, year):
    """
    Re-categorize each statement's transactions with the current rules, give
    every row the month of its own date (see row_period), and keep the rows
    dated in `year`.
    """
    frames, used, failed = [], [], []
    covered = set()
    outside_rows = 0
    for report in reports:
        try:
            if report.data is not None:
                df = report.data.copy()
            elif report.kind == KIND_PDF:
                df = read_statement_pdf(report.source)
            else:
                df = read_transactions_csv(report.source)
        except (ReportFileError, pd.errors.ParserError, OSError) as error:
            if report.year == year:
                failed.append((report.name, str(error)))
            continue
        except Exception as error:  # pdfplumber errors on damaged PDFs
            if report.year == year:
                failed.append((report.name, f"{report.source.name} could not be read: {error}"))
            continue
        if df.empty:
            if report.year == year:
                failed.append((report.name, f"{report.source.name} has no transactions"))
            continue

        periods = [row_period(d, report.month, report.year) for d in df["Date"]]
        in_year = [period_year == year for _, period_year in periods]
        if report.year == year:
            outside_rows += len(in_year) - sum(in_year)
            covered.add(report.month)
        if not any(in_year):
            if report.year == year:
                used.append(report)
            continue

        analyzer = FinanceAnalyzer(df, report.folder, rules)
        analyzer.categorize()

        month_df = analyzer.df
        month_numbers = [month for month, _ in periods]
        month_df.insert(0, "Month", [month_label(m, year) for m in month_numbers])
        month_df.insert(1, "Month_Number", month_numbers)
        month_df["Source_Folder"] = _describe(report)
        month_df = month_df[in_year]
        covered.update(month_df["Month_Number"])
        frames.append(month_df)
        used.append(report)

    transactions = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return YearData(transactions, used, failed, covered, outside_rows)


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


def missing_months(covered, year):
    return [month_label(m, year) for m in range(1, 13) if m not in covered]


def build_summary_text(year, monthly, category_table, data, skipped, generated_at=None):
    reports = data.used
    income = monthly["Income"].sum()
    spending = monthly["Spending"].sum()
    rate = savings_rate(income, spending)

    lines = [
        f"Year-end review {year}",
        "=" * 24,
        "",
        f"Generated on {(generated_at or datetime.now()):%Y-%m-%d %H:%M}",
        "",
        f"Months included: {len(data.covered)} of 12",
        f"Total income:    {eur(income)}",
        f"Total spending:  {eur(spending)}",
        f"Net:             {eur(income - spending)}",
        f"Savings rate:    {rate:.1f}%" if rate is not None else "Savings rate:    n/a (no income)",
    ]

    if len(monthly):
        lines.append(f"Average monthly spending: {eur(spending / len(monthly))}")

    if not category_table.empty:
        lines += ["", "Top spending categories:"]
        for category, total in category_table["Total"].head(5).items():
            share = total / spending * 100 if spending else 0
            lines.append(f"  {category}: {eur(total)} ({share:.1f}%)")

        if "Other" in category_table.index:
            other = category_table.loc["Other", "Total"]
            share = other / spending * 100 if spending else 0
            lines += [
                "",
                f"Uncategorized spending ('Other'): {eur(other)} ({share:.1f}% of spending).",
                "Adding private rules for recurring merchants makes this review more accurate.",
            ]

    gaps = missing_months(data.covered, year)
    if gaps:
        lines += ["", "WARNING: missing months (totals cover only the months above):"]
        lines += [f"  {month}" for month in gaps]

    from_csv = [r for r in reports if r.kind == KIND_CSV]
    if from_csv:
        lines += ["", "Older reports without a completion marker (counted from their transactions CSV):"]
        lines += [f"  {r.name} (from {r.source.name})" for r in from_csv]

    from_pdf = [r for r in reports if r.kind == KIND_PDF]
    if from_pdf:
        lines += ["", "Months read directly from the statement PDF:"]
        lines += [f"  {r.label}: {_describe(r)}" for r in from_pdf]

    next_year = [r for r in reports if r.year != year]
    if next_year:
        lines += ["", f"Transactions dated {year} taken from statements filed in {year + 1}:"]
        lines += [f"  {_describe(r)}" for r in next_year]

    if data.outside_rows:
        lines += [
            "",
            f"{data.outside_rows} transaction(s) in {year} statements are dated in another "
            "year and were left out; they belong to that year's review.",
        ]

    if skipped:
        lines += ["", "Report folders and files not used:"]
        lines += [f"  {name}: {reason}" for name, reason in skipped]

    lines += [
        "",
        "Categories use the current rules, so they can differ from older monthly reports.",
        "Each transaction counts in the month of its own date; edge days can differ "
        "slightly from the monthly reports.",
    ]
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


def publish_review(staging_dir, review_dir):
    """
    Replace the review files in review_dir with those in staging_dir.

    Existing review files are first moved aside. If one cannot be moved,
    typically because it is open in Excel on Windows, everything is put back
    and ReviewLockedError is raised, so the old review stays complete.
    Files in review_dir that the review does not create are left alone.
    """
    review_dir.mkdir(parents=True, exist_ok=True)
    previous = staging_dir / "_previous"
    previous.mkdir()
    moved = []
    try:
        for name in OUTPUT_FILES:
            target = review_dir / name
            if target.exists():
                os.replace(target, previous / name)
                moved.append(name)
    except PermissionError:
        locked = review_dir / name
        for moved_name in moved:
            os.replace(previous / moved_name, review_dir / moved_name)
        raise ReviewLockedError(
            f"{locked} is open in another program (e.g. Excel). "
            "Close it and run the review again. The previous review was left unchanged."
        )
    for name in OUTPUT_FILES:
        if (staging_dir / name).exists():
            os.replace(staging_dir / name, review_dir / name)


def run_annual_review(year, output_root, rules, pdf_folder=None):
    """
    Build the year-end review. Returns the review folder, or None when no
    usable monthly report or statement exists for the year.
    """
    reports, skipped = collect_monthly_reports(output_root, year, pdf_folder)
    if not reports:
        return None

    data = load_year_transactions(reports, rules, year)
    skipped = skipped + data.failed
    transactions = data.transactions
    if transactions.empty:
        return None

    monthly = build_monthly_totals(transactions)
    category_table = build_category_by_month(transactions, list(monthly["Month"]))

    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    review_dir = output_root / f"Annual {year}"
    staging_dir = output_root / f".Annual {year}.tmp-{os.getpid()}"
    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir()
    try:
        transactions.drop(columns=["Month_Number"]).to_csv(
            staging_dir / "annual_transactions.csv", index=False, encoding="utf-8-sig"
        )
        monthly.to_csv(staging_dir / "monthly_totals.csv", index=False, encoding="utf-8-sig")
        if not category_table.empty:
            category_table.to_csv(staging_dir / "category_by_month.csv", encoding="utf-8-sig")
        (staging_dir / "annual_summary.txt").write_text(
            build_summary_text(year, monthly, category_table, data, skipped),
            encoding="utf-8",
        )
        draw_annual_chart(year, transactions, monthly, staging_dir / "annual_report.png")
        publish_review(staging_dir, review_dir)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    return review_dir


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a year-end review from monthly reports.")
    parser.add_argument("year", type=int, help="Calendar year to review, e.g. 2026")
    parser.add_argument(
        "--pdfs",
        type=Path,
        metavar="FOLDER",
        help="Also read statement PDFs from this folder for months without a report",
    )
    args = parser.parse_args(argv)

    if args.pdfs is not None and not args.pdfs.is_dir():
        print(f"ERROR: PDF folder not found: {args.pdfs}")
        return 1

    try:
        rules = RuleSet.from_files(PUBLIC_RULES_FILE, PRIVATE_RULES_FILE)
    except RuleConfigError as error:
        print(f"ERROR: {error}\nNo review was created.")
        return 1

    output_root = Path(OUTPUT_ROOT)
    if output_root.exists() and not output_root.is_dir():
        print(
            f"ERROR: OUTPUT_ROOT is not a folder: {output_root}\n"
            "Check OUTPUT_ROOT in config.py."
        )
        return 1

    review_dir = output_root / f"Annual {args.year}"
    existed = (review_dir / "annual_summary.txt").exists()

    try:
        result = run_annual_review(args.year, output_root, rules, args.pdfs)
    except ReviewLockedError as error:
        print(f"ERROR: {error}")
        return 1
    except OSError as error:
        print(f"ERROR: {error}\nCheck OUTPUT_ROOT in config.py and the folder permissions.")
        return 1

    if result is None:
        where = f"{output_root}" + (f" or {args.pdfs}" if args.pdfs else "")
        print(f"No usable monthly reports or statements for {args.year} were found in {where}.")
        if existed:
            print(f"The earlier review in {review_dir} was left unchanged.")
        return 1

    print((review_dir / "annual_summary.txt").read_text(encoding="utf-8"))
    if existed:
        print(f"Replaced the existing year-end review in:\n{review_dir}")
    else:
        print(f"Year-end review saved in:\n{review_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
