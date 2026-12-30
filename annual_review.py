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
from datetime import date, datetime, timedelta
from pathlib import Path

from setup_check import require_setup

require_setup()

import pandas as pd
from dateutil.easter import easter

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
    read_report_text,
    spreadsheet_safe,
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

NEUTRAL_COLUMNS = [
    "Month", "Date", "Description", "Amount", "Sub-Group",
    "Matched_By", "Matched_Keyword", "Source_Folder",
]

OUTPUT_FILES = [
    "annual_transactions.csv",
    "monthly_totals.csv",
    "category_by_month.csv",
    "annual_summary.txt",
    "annual_report.png",
    "neutral_transactions.csv",
]

# How a month's data was found, from most to least trustworthy.
KIND_COMPLETE = "complete"  # report folder with processing_complete.txt
KIND_CSV = "csv"            # older report folder with a transactions CSV only
KIND_PDF = "pdf"            # statement PDF, read with the monthly parser
KIND_RANK = {KIND_COMPLETE: 2, KIND_CSV: 1, KIND_PDF: 0}


@dataclass(eq=False)
class MonthlyReport:
    name: str               # folder or PDF name shown in the summary
    source: Path            # file the transactions are read from
    month: int
    year: int
    completed_at: datetime
    kind: str = KIND_COMPLETE
    data: pd.DataFrame | None = field(default=None, repr=False)  # transactions, once read
    period: tuple | None = None   # (first day, last day) the statement covers
    from_header: bool = False     # period read from the PDF header
    period_known: bool = False    # period already set by the caller; no PDF is opened for it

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
# The digits may be apart ('3 1.08.2024'), as in bank_parsers.close_gaps.
_HEADER_DATE = r"(?<!\d)(\d\s?\d?)\s*\.\s*(\d\s?\d?)\s*\.\s*(\d\s?\d\s?\d\s?\d)(?!\d)"
HEADER_RANGE_PATTERNS = [
    re.compile(rf"{_HEADER_DATE}\s*b\s?i\s?s\s*{_HEADER_DATE}", re.IGNORECASE),
    re.compile(rf"vom\s*{_HEADER_DATE}\D{{0,20}}{_HEADER_DATE}", re.IGNORECASE),
]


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
    for pattern in HEADER_RANGE_PATTERNS:
        for match in pattern.finditer(header):
            try:
                values = [int(re.sub(r"\s", "", v)) for v in match.groups()]
                start = date(values[2], values[1], values[0])
                end = date(values[5], values[4], values[3])
            except ValueError:
                continue
            if start <= end:
                return start, end
    return None


def normalize_period(start, end):
    """
    The bank writes a statement's period from the previous statement's
    closing day, e.g. "30.11.2024 bis 31.12.2024" for December, while the
    transactions start on 01.12. A period starting on the last day of a
    month therefore starts on the next day.
    """
    if start < end and (start + timedelta(days=1)).day == 1:
        start += timedelta(days=1)
    return start, end


def months_spanned(start, end):
    return (end.year - start.year) * 12 + end.month - start.month + 1


def statement_period(pdf):
    """(month, year) from the PDF header or file name, or None if unreadable."""
    try:
        period = extract_statement_folder_name(pdf)
    except Exception:  # damaged or unreadable PDF
        return None
    return parse_report_folder_name(period) if period else None


def row_date(date_text, statement_month, statement_year):
    """Full date of a transaction (see row_period for the year rule), or None."""
    match = ROW_DATE_PATTERN.match(str(date_text or ""))
    if not match:
        return None
    month, year = row_period(date_text, statement_month, statement_year)
    try:
        return date(year, month, int(match.group(1)))
    except ValueError:
        return None


def month_days(month, year):
    start = date(year, month, 1)
    end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return start, end


def days_between(start, end):
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def is_booking_day(day):
    """False for weekends and holidays on which German banks book nothing."""
    good_friday = easter(day.year) - timedelta(days=2)
    return day.weekday() < 5 and (day.month, day.day) != (12, 31) and day not in (
        good_friday, good_friday + timedelta(days=3)
    )


def is_numbered_copy(path):
    return bool(re.search(r"\[\d+\]\.pdf$", Path(path).name, flags=re.IGNORECASE))


def _describe(report):
    if report.kind != KIND_PDF or report.name == report.source.name:
        return report.name
    return f"{report.name}/{report.source.name}"


def same_transactions(first, second):
    a = first[REQUIRED_COLUMNS].reset_index(drop=True)
    b = second[REQUIRED_COLUMNS].reset_index(drop=True)
    return a.shape == b.shape and a.astype(str).equals(b.astype(str))


def has_report_files(folder):
    try:
        return any(
            p.is_file() and p.suffix.lower() in (".csv", ".pdf") for p in Path(folder).iterdir()
        )
    except OSError:
        return False


def folder_sources(folder, month, year):
    """
    Return (sources, reason) for one report folder.

    A transactions CSV is used when present: from v1.1.0 onward the folder is
    complete when processing_complete.txt exists; older folders without the
    marker count when they contain a CSV (possibly with a suffix such as
    final_report_Jan2026.csv). source_statement*.pdf next to a CSV is the
    CSV's own statement and is only used for its period. Every other PDF in
    the folder is a statement of its own, whatever month it covers.
    """
    sources = []
    marker = (folder / COMPLETION_MARKER).exists()
    source_csv = find_transactions_csv(folder) if marker else None
    if source_csv is not None:
        sources.append(MonthlyReport(
            folder.name, folder / source_csv, month, year, read_completion_time(folder)
        ))
    else:
        source_csv = find_transactions_csv(folder, allow_suffix=True)
        if source_csv is not None:
            sources.append(MonthlyReport(
                folder.name, folder / source_csv, month, year,
                modified_time(folder / source_csv), KIND_CSV,
            ))

    pdfs = sorted(p for p in folder.iterdir() if is_statement_pdf(p))
    if sources:
        pdfs = [p for p in pdfs if not p.name.lower().startswith("source_statement")]
    for pdf in pdfs:
        period = statement_period(pdf) or (month, year)
        sources.append(MonthlyReport(folder.name, pdf, period[0], period[1], modified_time(pdf), KIND_PDF))

    if not sources:
        return [], "no raw_transactions*.csv, final_report*.csv or statement PDF"
    return sources, None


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


def collect_monthly_reports(output_root, year, pdf_folder=None):
    """
    Find every statement that may hold transactions of `year`.

    Statements are named after their end date, so statements filed in the
    next year (e.g. a half-year to June) are collected too; select_statements
    keeps only the days of `year`. Report folders for the same month (such as
    "Aug 2026" and "Aug 2026[1]") are reprocessings of one statement: the
    one with a completion marker, then the newest, is kept.

    Returns (sources, skipped), skipped being (name, reason) pairs.
    """
    output_root = Path(output_root)
    skipped = []
    sources = []

    def wanted(month, statement_year):
        return statement_year in (year, year + 1)

    if pdf_folder is not None:
        pdf_reports, pdf_skipped = collect_statement_pdfs(pdf_folder, wanted)
        sources += pdf_reports
        skipped += pdf_skipped

    report_folders = {}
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
        found, reason = folder_sources(folder, month, folder_year)
        if not found:
            if folder_year == year:
                skipped.append((folder.name, reason))
            continue
        for source in found:
            if source.kind == KIND_PDF:
                sources.append(source)
            else:
                report_folders.setdefault((folder_year, month), []).append(source)

    for (folder_year, _), versions in sorted(report_folders.items()):
        versions.sort(key=lambda r: (KIND_RANK[r.kind], r.completed_at))
        sources.append(versions[-1])
        for older in versions[:-1]:
            if folder_year == year:
                skipped.append((older.name, f"{versions[-1].name} was used for {older.label}"))

    return sources, skipped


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
        df["Description"] = df["Description"].map(read_report_text)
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
    used: list            # (statement, months it supplied) in selection order
    failed: list          # (name, reason) for statements that could not be read
    not_used: list        # (name, reason) for statements fully covered by others
    covered: set          # month numbers of `year` with at least one covered day
    partial: list         # (month, covered days, days in month) for header periods
    checks: list          # cross-check messages
    outside_rows: int     # rows in this year's statements dated in another year


def prepare_statement(source, year):
    """
    Read a statement and work out the period it covers.

    The period comes from 'DD.MM.YYYY bis DD.MM.YYYY' in the PDF header (for a
    report folder, from its source_statement.pdf). Without one, the statement
    is taken to cover its own month only; its transactions dated in other
    months can still fill months that no statement covers (see
    select_statements). This keeps a stray early booking from making a
    monthly statement look like a longer one. The desktop app stores the
    period with each statement and sets `period_known`. Returns False when the
    statement cannot hold transactions of `year`.
    """
    if source.period_known:
        period = source.period
    else:
        header_pdf = source.source
        if source.kind != KIND_PDF:
            header_pdf = source.folder / "source_statement.pdf"
        period = statement_date_range(header_pdf) if header_pdf.exists() else None
        if period:
            period = normalize_period(*period)
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    if period and (period[1] < year_start or period[0] > year_end):
        return False
    if period is None and source.year != year:
        # A next-year statement only matters when its header shows that it
        # starts in this year (e.g. 01.07.2024 bis 30.06.2025). Without a
        # readable header it covers its own month, so it is not opened.
        return False

    if source.data is None:
        if source.kind == KIND_PDF:
            source.data = read_statement_pdf(source.source)
        else:
            source.data = read_transactions_csv(source.source)

    source.from_header = period is not None
    if period is None:
        period = month_days(source.month, source.year)
    source.period = period
    return True


def describe_months(month_numbers, year):
    """'Jan–Mar 2025, Jun 2025' for {1, 2, 3, 6}."""
    parts, run = [], []
    for month in sorted(month_numbers):
        if run and month != run[-1] + 1:
            parts.append(run)
            run = []
        run.append(month)
    if run:
        parts.append(run)
    return ", ".join(
        month_label(r[0], year) if len(r) == 1
        else f"{MONTH_ABBREVIATIONS[r[0] - 1]}–{month_label(r[-1], year)}"
        for r in parts
    )


def select_statements(sources, rules, year):
    """
    Take every day of `year` from exactly one statement.

    Statements are taken longest period first, counted in calendar months
    (annual, then half-yearly, quarterly, monthly). A statement supplies only the days no
    longer statement has covered, so a monthly statement only fills gaps and
    nothing is counted twice. Among equally long statements, a finished
    report folder beats an older one and a PDF, and an original file beats
    a numbered copy; then the newest wins.
    """
    failed, not_used, checks = [], [], []
    ready = []
    for source in sources:
        try:
            if not prepare_statement(source, year):
                continue
        except (ReportFileError, pd.errors.ParserError, OSError) as error:
            if source.year == year:
                failed.append((_describe(source), str(error)))
            continue
        except Exception as error:  # pdfplumber errors on damaged PDFs
            if source.year == year:
                failed.append((_describe(source), f"{source.source.name} could not be read: {error}"))
            continue
        if source.data.empty:
            if source.year == year:
                failed.append((_describe(source), f"{source.source.name} has no transactions"))
            continue
        ready.append(source)

    ready.sort(
        key=lambda s: (
            months_spanned(*s.period),
            (s.period[1] - s.period[0]).days,
            KIND_RANK[s.kind],
            not is_numbered_copy(s.source),
            s.source.name.lower().startswith("source_statement"),
            s.completed_at,
        ),
        reverse=True,
    )

    covered_by = {}
    kept = {}       # statement -> list of booleans, one per row
    row_days = {}   # statement -> the days on which it has transactions
    deferred = []   # (statement, row index, day or None, (month, year)) outside its period

    # Pass 1: longest period first, each statement takes the days of its
    # period that no longer statement has taken.
    for source in ready:
        dates = [row_date(d, source.month, source.year) for d in source.data["Date"]]
        months = [row_period(d, source.month, source.year) for d in source.data["Date"]]
        row_days[source] = set(dates)
        start, end = source.period
        new_days = {d for d in days_between(start, end) if d not in covered_by}
        new_months = {(d.month, d.year) for d in new_days}
        flags = []
        for index, (day, month) in enumerate(zip(dates, months)):
            if day is not None and not (start <= day <= end):
                deferred.append((source, index, day, month))
                flags.append(False)
            elif day is not None:
                flags.append(day in new_days)
            else:
                flags.append(month in new_months)
        for d in new_days:
            covered_by[d] = source
        kept[source] = flags

    # Pass 2: transactions dated outside their statement's period only fill
    # months that no statement covers at all. The exception are the last days
    # before the period: when August ends on a weekend, its statement can end
    # on 30.08. and the next one, '31.08. bis 30.09.', holds the payments of
    # the 31st. They count unless the earlier statement has that day too.
    claimed = {}
    for source, index, day, month in deferred:
        if day is not None and 0 < (source.period[0] - day).days <= 3:
            earlier = covered_by.get(day)
            month_known = any(d in covered_by for d in days_between(*month_days(*month)))
            if month_known and (earlier in (None, source) or day not in row_days[earlier]):
                covered_by[day] = source
                kept[source][index] = True
                continue
        start, end = month_days(*month)
        owner = claimed.get(month)
        if owner is None and not any(d in covered_by for d in days_between(start, end)):
            claimed[month] = owner = source
        if owner is source:
            kept[source][index] = True
    for month, source in claimed.items():
        for d in days_between(*month_days(*month)):
            covered_by[d] = source

    used, frames = [], []
    outside_rows = 0
    for source in ready:
        flags = kept[source]
        months = [row_period(d, source.month, source.year) for d in source.data["Date"]]
        owns_days = any(owner is source for owner in covered_by.values())
        if not owns_days and not any(flags):
            period_days = days_between(*source.period)
            owners = {covered_by[d] for d in period_days if d in covered_by}
            if source.year == year or any(d.year == year for d in period_days):
                twin = next((o for o in owners if same_transactions(o.data, source.data)), None)
                if twin is not None:
                    reason = f"same transactions as {_describe(twin)}"
                else:
                    names = ", ".join(sorted(_describe(o) for o in owners))
                    reason = f"period already covered by {names}"
                not_used.append((_describe(source), reason))
            continue

        in_year = [k and y == year for k, (_, y) in zip(flags, months)]
        if source.year == year:
            outside_rows += sum(1 for k, (_, y) in zip(flags, months) if k and y != year)
        supplied = {d.month for d, owner in covered_by.items() if owner is source and d.year == year}
        if not any(in_year) and not supplied:
            continue

        df = source.data.copy()
        analyzer = FinanceAnalyzer(df, source.folder, rules)
        analyzer.categorize()
        month_df = analyzer.df
        month_numbers = [m for m, _ in months]
        month_df.insert(0, "Month", [month_label(m, year) for m in month_numbers])
        month_df.insert(1, "Month_Number", month_numbers)
        month_df["Source_Folder"] = _describe(source)
        month_df = month_df[in_year]
        frames.append(month_df)
        used.append((source, supplied | set(month_df["Month_Number"])))

    # Cross-check: a statement that lost months to a longer one should agree
    # with it on those months.
    chosen_rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    for source in ready:
        if any(source is s for s, _ in used) and all(
            covered_by.get(d) is source for d in days_between(*source.period) if d.year == year
        ):
            continue
        for month in range(1, 13):
            start, end = month_days(month, year)
            if not (source.period[0] <= start and end <= source.period[1]):
                continue
            owners = {covered_by.get(d) for d in days_between(start, end)}
            owners.discard(None)
            if len(owners) != 1 or source in owners:
                continue
            owner = owners.pop()
            mine = sum(
                a for d, a in zip(source.data["Date"], source.data["Amount"])
                if row_period(d, source.month, source.year) == (month, year)
            )
            theirs = 0.0
            if not chosen_rows.empty:
                theirs = chosen_rows.loc[
                    (chosen_rows["Month_Number"] == month)
                    & (chosen_rows["Source_Folder"] == _describe(owner)),
                    "Amount",
                ].sum()
            if abs(mine - theirs) > 0.005:
                checks.append(
                    f"{month_label(month, year)}: {_describe(owner)} (used) totals {eur(theirs)}, "
                    f"but {_describe(source)} totals {eur(mine)}. Check which is right."
                )

    covered = {d.month for d in covered_by if d.year == year}
    partial = []
    for month in sorted(covered):
        start, end = month_days(month, year)
        days = days_between(start, end)
        owned = [d for d in days if d in covered_by]
        # A statement ends on the last booking day: 30.08.2024 was a Friday,
        # and the bank books payments of the weekend on the next working day.
        last_booking = max(d for d in days if is_booking_day(d))
        missing = [d for d in days if d not in covered_by and d <= last_booking]
        if missing and all(covered_by[d].from_header for d in owned):
            partial.append((month, len(owned), len(days)))

    transactions = chosen_rows
    return YearData(transactions, used, failed, not_used, covered, partial, checks, outside_rows)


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

    neutral = data.transactions[data.transactions["Group"] == "Neutral"]
    if not neutral.empty:
        money_in = neutral.loc[neutral["Amount"] > 0, "Amount"].sum()
        money_out = -neutral.loc[neutral["Amount"] < 0, "Amount"].sum()
        lines += [
            "",
            "Neutral (excluded from totals; check that none of these is a real expense):",
            f"  {len(neutral)} transaction(s): in {eur(money_in)}, out {eur(money_out)}, "
            f"net {eur(money_in - money_out)}",
        ]
        for category, group in neutral.groupby("Sub-Group"):
            lines.append(
                f"  {category}: {len(group)} transaction(s), net {eur(group['Amount'].sum())}"
            )
        lines.append("  Largest:")
        largest = neutral.reindex(neutral["Amount"].abs().sort_values(ascending=False).index).head(5)
        for _, row in largest.iterrows():
            keyword = row["Matched_Keyword"] or "-"
            lines.append(
                f"    {row['Month']}  {eur(row['Amount'])}  {str(row['Description'])[:60]}"
                f"  (matched '{keyword}', {row['Matched_By']} rule)"
            )
        lines.append("  All neutral transactions are listed in neutral_transactions.csv.")

    if data.used:
        lines += ["", "Statements used (longest period first; each day taken from one statement):"]
        for source, months in data.used:
            start, end = source.period
            origin = "" if source.from_header else ", period from transaction dates"
            kind = {KIND_COMPLETE: "report", KIND_CSV: "older report", KIND_PDF: "PDF"}[source.kind]
            taken = describe_months(months, year) if months else "no transactions this year"
            lines.append(
                f"  {_describe(source)} [{kind}, {start:%d.%m.%Y}–{end:%d.%m.%Y}{origin}]: {taken}"
            )

    if data.partial:
        lines += ["", "Months only partly covered by statement periods:"]
        lines += [
            f"  {month_label(month, year)}: {owned} of {total} days" for month, owned, total in data.partial
        ]

    if data.checks:
        lines += ["", "Check: statements disagree"]
        lines += [f"  {message}" for message in data.checks]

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
    # Imported here, so the desktop app starts without matplotlib.
    from matplotlib.figure import Figure

    # A bare Figure draws straight to the PNG without pyplot or a GUI backend,
    # so no window toolkit (Tk on Windows) is needed or opened.
    fig = Figure(figsize=(27, 8), layout="constrained")
    axes = fig.subplots(1, 3)
    fig.suptitle(f"Year-End Review {year}", fontsize=26, fontweight="bold")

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
    ax.set_ylabel("€", fontsize=14)
    ax.tick_params(labelsize=14)
    ax.set_title("Income vs. Spending by Month (grey = no report)", fontsize=18, pad=14)
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.06), ncol=2, fontsize=14)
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
    sources, skipped = collect_monthly_reports(output_root, year, pdf_folder)
    if not sources:
        return None

    data = select_statements(sources, rules, year)
    skipped = skipped + data.failed + data.not_used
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
        spreadsheet_safe(transactions.drop(columns=["Month_Number"])).to_csv(
            staging_dir / "annual_transactions.csv", index=False, encoding="utf-8-sig"
        )
        monthly.to_csv(staging_dir / "monthly_totals.csv", index=False, encoding="utf-8-sig")
        neutral = transactions[transactions["Group"] == "Neutral"]
        if not neutral.empty:
            spreadsheet_safe(neutral[NEUTRAL_COLUMNS]).to_csv(
                staging_dir / "neutral_transactions.csv", index=False, encoding="utf-8-sig"
            )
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
