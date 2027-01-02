"""
The desktop app's statements and settings on this computer.

Each added statement is kept as one small JSON file with the payments read
from it. The PDF itself is neither copied nor changed. Everything lives in
one folder per user (see default_data_folder), and nothing is sent anywhere.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

import bank_parsers
from annual_review import (
    KIND_PDF,
    REQUIRED_COLUMNS,
    MonthlyReport,
    month_days,
    months_spanned,
    normalize_period,
    statement_date_range,
    statement_period,
)
from finance_analyzer import GermanBankParser
from version import __version__

APP_NAME = "Finance Analyzer"
FORMAT_VERSION = 1
# Raised when PDFs are read better. A statement read by an older version can
# then be added again and is replaced.
READER_VERSION = 3


class StatementError(ValueError):
    """A PDF that cannot be used, with a short label and an explanation."""

    def __init__(self, label, explanation):
        super().__init__(explanation)
        self.label = label


class DuplicateStatement(StatementError):
    """The same file has been added before."""


def default_data_folder():
    """The usual place for app data of the current user on each system."""
    override = os.environ.get("FINANCE_ANALYZER_DATA")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / APP_NAME


def write_json(path, data):
    """Write a JSON file so that a crash never leaves half a file behind."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def is_password_error(error):
    while error is not None:
        if "Password" in type(error).__name__ or any(
            "Password" in type(argument).__name__ for argument in error.args
        ):
            return True
        error = error.__cause__ or error.__context__
    return False


# Printed words that say something about the layout, and nothing about the user.
LAYOUT_WORDS = set(
    """
    kontoauszug vom bis kontoinhaber auszug jahr seite von iban bic swift alter neuer saldo per
    kontostand buchung valuta wert vorgang buchungsinformation soll haben betrag eur datum umsatz
    text belastung gutschrift bu-tag bu.tag sepa lastschrift lastschrifteinzug überweisung an
    kartenzahlung bargeldauszahlung gaa dauerauftrag verwendungszweck kundenreferenz übertrag
    deutsche bank postbank ag commerzbank sparkasse ing dkb volksbank filiale filialnummer
    kontonummer summe zahlungseingänge zahlungsausgänge januar februar märz april mai juni juli
    august september oktober november dezember
    """.split()
)


def mask(line):
    """'Kartenzahlung Max 12,50' -> 'Kartenzahlung Xxx 00,00'."""
    def hidden(match):
        word = match.group()
        if word.lower().rstrip(":") in LAYOUT_WORDS:
            return word
        word = re.sub(r"\d", "0", word)
        return re.sub(r"[^\W\d_]", lambda m: "X" if m.group().isupper() else "x", word)

    return re.sub(r"[^\s/]+", hidden, line)


# A sign and digits at the end of a line that are not a complete amount.
UNUSUAL_AMOUNT = re.compile(
    rf"(?:^|\s)[+-]\s?(?!{bank_parsers.AMOUNT_CORE}$)\d[\d.,\s]*$|\d,\s?\d?\s?\d?$(?<!,\d\d)"
)


def masked_layout(path, reason):
    """
    A description of a PDF that was not read correctly, for a bug report. Names,
    numbers and amounts are replaced; only words of the layout stay.
    """
    parts = [f"Finance Analyzer {__version__}", f"Reason: {reason}"]
    readers = (("Reader 1", bank_parsers.read_pdf_lines), ("Reader 2", bank_parsers.read_pdf_lines_again))
    for name, read in readers:
        try:
            pages = read(path)
        except Exception as error:
            parts.append(f"{name}: {type(error).__name__}")
            continue
        lines = [[line.text for line in page] for page in pages]
        parts.append(f"{name}: {len(pages)} pages, {[sum(map(len, page)) for page in lines[:12]]} characters")
        for number, page in enumerate(lines[:2], start=1):
            parts.append(f"Page {number}")
            parts += [f"  {mask(line)[:160]}" for line in page[:45 if number == 1 else 20]]
        unusual = [line for page in lines for line in page if UNUSUAL_AMOUNT.search(line)]
        if unusual:
            parts.append(f"Lines with an unusual amount: {len(unusual)}")
            parts += [f"  {mask(line)[:160]}" for line in unusual[:20]]
    try:
        fonts = bank_parsers.describe_fonts(path)
    except Exception as error:
        fonts = [type(error).__name__]
    parts += ["Fonts (which characters occur, not where)"] + [f"  {font}" for font in fonts]
    return "\n".join(parts)


def account_of(path, lines):
    """The account of a statement, looked for with both PDF libraries."""
    account = bank_parsers.find_account(lines)
    if account is None:
        try:
            account = bank_parsers.find_account(bank_parsers.read_pdf_lines_again(path))
        except Exception:
            logging.info("No account was found with the second PDF library.", exc_info=True)
    return account


def read_statement(path):
    """
    Read one statement PDF and return its record, a dict ready for JSON.

    Raises StatementError with a reason the user can act on.
    """
    path = Path(path)
    name = path.name
    try:
        problem = bank_parsers.pdf_limit_problem(path)
        lines = None if problem else bank_parsers.read_pdf_lines(path)
    except OSError as error:
        raise StatementError("Could not be opened", f"{name} could not be opened. {error.strerror or ''}".strip()) from error
    except Exception as error:
        if is_password_error(error):
            raise StatementError(
                "Password required",
                f"{name} is protected with a password. Please add a copy without a password.",
            ) from error
        logging.info("PDF could not be read", exc_info=True)
        problem, lines = None, []

    if not problem and not any(line.text.strip() for page in lines for line in page):
        # Another PDF library can sometimes read what the first one cannot.
        try:
            again = bank_parsers.read_pdf_lines_again(path)
        except Exception as error:
            if not lines:
                raise StatementError(
                    "Could not be read",
                    f"{name} is damaged or is not a PDF. Please download it again from your bank.",
                ) from error
        else:
            lines = again

    if problem:
        raise StatementError("Too large", problem)
    if not any(line.text.strip() for page in lines for line in page):
        raise StatementError(
            "Scan, no text inside",
            f"{name} is a scanned document and could not be read. "
            "Please add the original PDF from your bank's mailbox.",
        )

    month_year = statement_period(path)
    if month_year is None:
        logging.info("No date found on the first page of a PDF.")
        raise StatementError(
            "No statement period",
            f"No statement period was found in {name}. It may not be a bank statement.",
        )

    parser = GermanBankParser(path)
    transactions = parser.extract_data()
    if transactions.empty:
        raise StatementError(
            "No payments found",
            f"No payments were found in {name}. The bank or its PDF layout may not be supported yet.",
        )

    period = statement_date_range(path)
    if period:
        period = normalize_period(*period)

    difference = None
    if parser.balance_status == "mismatch":
        difference = round(
            parser.closing_balance - parser.opening_balance - float(transactions["Amount"].sum()), 2
        )

    return {
        "format": FORMAT_VERSION,
        "reader": READER_VERSION,
        "id": hashlib.sha256(path.read_bytes()).hexdigest()[:24],
        "name": name,
        "path": None,
        "bank": bank_parsers.SUPPORTED_BANKS[parser.bank],
        "account": account_of(path, lines),
        "month": month_year[0],
        "year": month_year[1],
        "period": [day.isoformat() for day in period] if period else None,
        "added": datetime.now().isoformat(timespec="seconds"),
        "balance": parser.balance_status,
        "opening": parser.opening_balance,
        "closing": parser.closing_balance,
        "difference": difference,
        "report": masked_layout(path, "Balance does not match") if difference is not None else None,
        "transactions": [
            [str(row.Date), str(row.Description), round(float(row.Amount), 2)]
            for row in transactions[REQUIRED_COLUMNS].itertuples(index=False)
        ],
    }


def settle_period(record):
    """
    Check the period from the header against the dates of the payments.

    A header that is read incompletely gives the wrong month: from '31.08.2024
    bis 30.09.2024' only the first date, which makes it a second August
    statement. The payments show the month it is really for.
    """
    days = []
    for text, _, _ in record["transactions"]:
        try:
            days.append(datetime.strptime(text, "%d.%m.%Y").date())
        except ValueError:
            continue  # a date without a year depends on the period itself
    if len(days) * 2 < len(record["transactions"]) or not days:
        return record
    (year, month), count = Counter((day.year, day.month) for day in days).most_common(1)[0]
    if count * 2 <= len(days):
        return record  # a quarter or a year

    first, last = month_days(month, year)
    if record["period"]:
        start, end = (date.fromisoformat(day) for day in record["period"])
        if sum(start <= day <= end for day in days) * 2 < len(days):
            start, end = first, last
        elif (start.day, months_spanned(start, end)) == (1, 2) and end >= first > start:
            # '3 1.08.' read as '1.08.': nothing was paid in August but on the 31st.
            if not any(day < first - timedelta(days=3) for day in days):
                start = first
        period = [start.isoformat(), end.isoformat()]
        if period == record["period"]:
            return record
        return {**record, "period": period, "month": end.month, "year": end.year}
    if (record["year"], record["month"]) == (year, month):
        return record
    return {**record, "month": month, "year": year}


def balances_connect(first, second):
    """Whether one statement continues the other or shares a balance with it."""
    def same(a, b):
        return bool(a) and b is not None and abs(a - b) < 0.005  # 0.00 says nothing

    return (
        same(first["closing"], second["opening"]) or same(second["closing"], first["opening"])
        or same(first["opening"], second["opening"]) or same(first["closing"], second["closing"])
    )


def group_accounts(records):
    """
    {statement id: account}. An account is its IBAN, or the bank and account
    number when no IBAN is printed.

    Statements without either, for example those stored by version 2.0,
    are taken as one account per bank. It is the same as a known account of
    that bank when their balances connect.
    """
    ibans = {r["account"] for r in records if len(r.get("account") or "") == 22}
    accounts, unknown = {}, {}
    for record in records:
        account = record.get("account")
        if not account:
            unknown.setdefault(record["bank"], []).append(record)
            continue
        if account not in ibans:
            # The same account can print its IBAN on other statements.
            same = {r["account"] for r in records
                    if r["bank"] == record["bank"] and r.get("account") in ibans and r["account"].endswith(account)}
            account = same.pop() if len(same) == 1 else f"{record['bank']} {account}"
        accounts[record["id"]] = account

    for bank, group in unknown.items():
        connected = {
            accounts[other["id"]] for other in records
            if other["bank"] == bank and other["id"] in accounts
            and any(balances_connect(other, record) for record in group)
        }
        account = connected.pop() if len(connected) == 1 else bank
        accounts.update({record["id"]: account for record in group})
    return accounts


def account_labels(records, accounts):
    """{account: name to show}, for example 'ING ··5432'. Never the whole IBAN."""
    banks = {}
    for record in sorted(records, key=lambda r: (r["year"], r["month"])):
        banks[accounts[record["id"]]] = record["bank"]  # the latest name of the bank

    def label(account, digits):
        number = account.split(" ")[-1]
        return f"{banks[account]} ··{number[-digits:]}" if number[-4:].isdigit() else banks[account]

    short = {account: label(account, 4) for account in banks}
    names = list(short.values())
    return {a: name if names.count(name) == 1 else label(a, 10) for a, name in short.items()}


class StatementStore:
    """The statements and settings in one data folder."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.statement_folder = self.folder / "statements"
        self.settings_file = self.folder / "settings.json"
        self.records = {}
        self.unreadable = []
        self.revision = 0
        self._lock = threading.RLock()
        self._load()

    def _load(self):
        files = sorted(self.statement_folder.glob("*.json")) if self.statement_folder.is_dir() else []
        for file in files:
            try:
                record = settle_period(json.loads(file.read_text(encoding="utf-8")))
                if record["format"] > FORMAT_VERSION:
                    raise ValueError("written by a newer version of the app")
                self._report(record)  # checks that every needed field is there
                self.records[record["id"]] = record
            except (OSError, ValueError, KeyError, TypeError) as error:
                logging.warning("Stored statement %s was skipped: %s", file.name, error)
                self.unreadable.append(file.name)

    def add(self, path, remember_path=True):
        """Read a PDF, store its payments and return the record."""
        path = Path(path)
        try:
            known = self.records.get(hashlib.sha256(path.read_bytes()).hexdigest()[:24])
        except OSError:
            known = None  # read_statement explains why it cannot be opened
        if known and known.get("reader", 1) >= READER_VERSION:
            raise DuplicateStatement(
                "Already added", f"{path.name} has been added before as {known['name']}."
            )

        record = settle_period(read_statement(path))
        if remember_path:
            record["path"] = str(path.resolve())
        elif known:
            record["path"] = known["path"]
        with self._lock:
            self._save(record)
        return record

    def _save(self, record):
        write_json(self.statement_folder / f"{record['id']}.json", record)
        self.records[record["id"]] = record
        self.revision += 1

    def restore(self, record):
        with self._lock:
            self._save(record)

    def remove(self, statement_id):
        """Forget a statement and return its record. The PDF is not touched."""
        with self._lock:
            record = self.records[statement_id]
            (self.statement_folder / f"{statement_id}.json").unlink(missing_ok=True)
            del self.records[statement_id]
            self.revision += 1
        return record

    def remove_all(self):
        for statement_id in list(self.records):
            self.remove(statement_id)

    def reports(self):
        """
        {statement id: MonthlyReport} for annual_review.select_statements,
        which changes the reports it gets, so they are built anew each time.
        Files with the same name get a number, so messages stay clear.
        """
        with self._lock:
            records = sorted(self.records.values(), key=lambda r: (r["added"], r["id"]))
        reports, seen = {}, {}
        for record in records:
            report = self._report(record)
            seen[report.name] = seen.get(report.name, 0) + 1
            if seen[report.name] > 1:
                report.name = f"{report.name} ({seen[report.name]})"
                report.source = Path(report.name)
            reports[record["id"]] = report
        return reports

    @staticmethod
    def _report(record):
        period = record["period"]
        return MonthlyReport(
            name=Path(record["name"]).name,
            source=Path(Path(record["name"]).name),
            month=record["month"],
            year=record["year"],
            completed_at=datetime.fromisoformat(record["added"]),
            kind=KIND_PDF,
            data=pd.DataFrame(record["transactions"], columns=REQUIRED_COLUMNS),
            period=tuple(date.fromisoformat(day) for day in period) if period else None,
            period_known=True,
        )

    def settings(self):
        try:
            data = json.loads(self.settings_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_setting(self, key, value):
        write_json(self.settings_file, {**self.settings(), key: value})
