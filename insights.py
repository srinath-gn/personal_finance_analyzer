"""
The figures behind the desktop app: the payments of all statements, and the
month, quarter and year views calculated from them.

The method is that of the year-end review: each day of an account is taken
from exactly one statement, own-account transfers are neutral, and categories
always use the current rules. The accounts are added together.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import product

import pandas as pd

from annual_review import eur, month_label, select_statements
from categorizer import FIXED, OTHER
from finance_analyzer import FinanceAnalyzer
from own_transfers import mark_own_transfers
from payees import CASH_NAME, is_no_payee, name_payees
from statement_store import account_labels, balances_connect, group_accounts

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
SPANS = {"Month": 1, "Quarter": 3, "Year": 12}
NO_CATEGORY = "No category"
COLOURED_CATEGORIES = 5
MONTHS_UNTIL_CLOSED = 3


def whole_eur(amount):
    """€1,234 without cents, as used in headings."""
    rounded = round(abs(amount))
    return f"-€{rounded:,}" if amount < 0 and rounded else f"€{rounded:,}"


def percent(part, total):
    return round(part / total * 100) if total > 0 else None


def join_names(names):
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def month_key(month):
    return f"{month[0]}-{month[1]:02d}"


def parse_month_key(key):
    year, month = key.split("-")
    return int(year), int(month)


def next_month(month):
    year, number = month
    return (year + 1, 1) if number == 12 else (year, number + 1)


def month_range(first, last):
    months = []
    while first <= last:
        months.append(first)
        first = next_month(first)
    return months


# --- All payments ----------------------------------------------------------


@dataclass
class Ledger:
    """The payments of all statements, categorized with one set of rules."""

    transactions: pd.DataFrame   # one row per payment, each payment once
    covered: set                 # (year, month) with at least one covered day
    used: dict                   # statement id -> [(year, month), ...] it supplied
    not_used: dict               # statement id -> reason
    partial: list                # [((year, month), account, covered days, days in month)]
    checks: list                 # [((year, month), message)] statements that disagree
    names: list = field(default_factory=list)  # the Payee of each payment, before any rule
    payees: list | None = None   # payee_list, once it has been asked for
    accounts: list = field(default_factory=list)  # one AccountMonths for each account

    @property
    def years(self):
        return sorted({year for year, _ in self.covered})

    @property
    def span_of_months(self):
        """Every month from the first to the last covered one, gaps included."""
        return month_range(min(self.covered), max(self.covered)) if self.covered else []

    def missing(self, today):
        """
        Months without a statement, from the first covered month to the last
        finished one. The current month is not due yet.
        """
        if not self.covered:
            return []
        last_finished = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        return [m for m in month_range(min(self.covered), last_finished) if m not in self.covered]

    @property
    def labels(self):
        """{statement id: name of its account}, empty when there is only one account."""
        if len(self.accounts) < 2:
            return {}
        return {statement_id: a.label for a in self.accounts for statement_id in a.statements}

    def missing_accounts(self, today):
        """[(month, account)] for months that only some of the accounts cover."""
        if len(self.accounts) < 2:
            return []
        last_finished = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        found = [
            (month, account.label) for account in self.accounts
            for month in account.gaps + account.overdue(last_finished)
            if month in self.covered
        ]
        return sorted(found)


@dataclass
class AccountMonths:
    """The months for which one account has statements."""

    label: str
    statements: list   # their ids
    gaps: list         # months between two statements whose balances do not connect
    last: tuple        # the last month with a statement
    length: int        # months in its longest statement

    def overdue(self, last_finished):
        """
        The months after the last statement, once the next one is due. An
        account without statements for longer is taken as closed.
        """
        months = month_range(next_month(self.last), last_finished)
        return months if self.length <= len(months) <= self.length + MONTHS_UNTIL_CLOSED - 1 else []


def account_months(label, records, used):
    """AccountMonths of the statements of one account; None when none is used."""
    spans = sorted(
        (min(used[r["id"]]), max(used[r["id"]]), r["id"]) for r in records if used.get(r["id"])
    )
    if not spans:
        return None
    by_id = {r["id"]: r for r in records}
    gaps = []
    last, latest = spans[0][1], by_id[spans[0][2]]
    for first, end, statement_id in spans[1:]:
        between = month_range(next_month(last), first)[:-1]
        # Banks send no statement for a month without payments.
        if between and not balances_connect(latest, by_id[statement_id]):
            gaps += between
        if end >= last:
            last, latest = end, by_id[statement_id]
    length = max(len(month_range(first, end)) for first, end, _ in spans)
    return AccountMonths(label, [r["id"] for r in records], gaps, last, length)


def statement_years(reports):
    years = set()
    for report in reports.values():
        if report.period:
            years.update(range(report.period[0].year, report.period[1].year + 1))
        else:
            # Without a printed period a January statement can hold rows of
            # the previous December.
            years.update({report.year, report.year - 1} if report.month == 1 else {report.year})
    return sorted(years)


def build_ledger(store, rules, payee_names=None, own_account="Transfers"):
    """
    Combine the stored statements. `payee_names` maps the matched words of a
    payee the user has assigned to the name shown for it, and `own_account`
    is the category for transfers between own accounts.
    """
    frames, covered, used, not_used, partial, checks = [], set(), {}, {}, [], []
    records = list(store.records.values())
    accounts = group_accounts(records)
    labels = account_labels(records, accounts)

    for year, account in product(statement_years(store.reports()), sorted(labels)):
        reports = store.reports()
        id_of = {id(report): statement_id for statement_id, report in reports.items()}
        id_by_name = {report.name: statement_id for statement_id, report in reports.items()}
        mine = [report for statement_id, report in reports.items() if accounts[statement_id] == account]
        data = select_statements(mine, rules, year)

        for report, months in data.used:
            used.setdefault(id_of[id(report)], []).extend((year, m) for m in sorted(months))
        for name, reason in data.not_used + data.failed:
            not_used.setdefault(id_by_name[name], reason)
        covered.update((year, month) for month in data.covered)
        partial += [((year, month), labels[account], days, total) for month, days, total in data.partial]
        for month in range(1, 13):
            prefix = f"{month_label(month, year)}: "
            checks += [
                ((year, month), text[len(prefix):])
                for text in data.checks
                if text.startswith(prefix)
            ]
        if not data.transactions.empty:
            frames.append(data.transactions.assign(Year=year, Account=account))

    not_used = {key: reason for key, reason in not_used.items() if key not in used}
    transactions = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    names = []
    if not transactions.empty:
        transactions["Direction"] = [
            "income" if amount > 0 else "expense" for amount in transactions["Amount"]
        ]
        found = {}
        for _, group in transactions.groupby("Direction"):
            found.update(zip(group.index, name_payees(group["Description"])))
        names = [found[index] for index in transactions.index]
        mark_own_transfers(transactions, names, own_account)
        add_payees(transactions, names, payee_names or {})
    months = [
        account_months(labels[account], [r for r in records if accounts[r["id"]] == account], used)
        for account in sorted(labels)
    ]
    return Ledger(
        transactions, covered, used, not_used, partial, checks, names,
        accounts=[account for account in months if account],
    )


def with_rules(ledger, rules, payee_names=None, own_account="Transfers"):
    """
    The same payments with other rules. Which statement supplies a day and
    how a payee is called in it do not depend on the rules, so this is much
    faster than build_ledger.
    """
    transactions = ledger.transactions.copy()
    if not transactions.empty:
        FinanceAnalyzer(transactions, "", rules).categorize()
        mark_own_transfers(transactions, ledger.names, own_account)
        add_payees(transactions, ledger.names, payee_names or {})
    return replace(ledger, transactions=transactions, payees=None)


def add_payees(transactions, payees, payee_names):
    """
    Add the columns Payee, Match, Unclear, Assigned, Chosen and Broad.
    `payee_names` is {matched words: (name, whether the user picked the words)}.
    """
    names = [payee.name for payee in payees]
    matches = [payee.match for payee in payees]
    assigned, chosen, broad = set(), set(), {}

    # A payee the user has assigned keeps the name and words of that rule.
    for index, matched_by, keyword in zip(
        range(len(payees)), transactions["Matched_By"], transactions["Matched_Keyword"]
    ):
        if matched_by != "private" or keyword not in payee_names:
            continue
        # A rule for a payment provider, a city or the bank of a cash machine
        # gives the category, but does not hide who was paid.
        name, picked = payee_names[keyword]
        if not picked and keyword != matches[index] and (is_no_payee(keyword) or names[index] == CASH_NAME):
            broad[index] = keyword
        else:
            names[index], matches[index] = name, keyword
            assigned.add(index)
            if picked:
                chosen.add(index)

    transactions["Payee"] = names
    transactions["Match"] = matches
    transactions["Unclear"] = [payee.unclear for payee in payees]
    transactions["Assigned"] = [i in assigned for i in range(len(payees))]
    transactions["Chosen"] = [i in chosen for i in range(len(payees))]
    transactions["Broad"] = [broad.get(i, "") for i in range(len(payees))]


def label_category(name):
    return NO_CATEGORY if name == OTHER else name


# --- One period ------------------------------------------------------------


def period_of(span, month):
    """All months of the period of `span` that holds `month`."""
    length = SPANS[span]
    year, number = month
    start = (number - 1) // length * length + 1
    return [(year, m) for m in range(start, start + length)]


def neighbour(ledger, span, month, step):
    """
    A month in the previous (-1) or next (1) period, or None. The month
    chosen has a statement whenever that period has any.
    """
    current = period_of(span, month)
    months = ledger.span_of_months
    if step < 0:
        outside = [m for m in reversed(months) if m < current[0]]
    else:
        outside = [m for m in months if m > current[-1]]
    for candidate in outside:
        period = period_of(span, candidate)
        inside = [m for m in months if m in period]
        with_data = [m for m in inside if m in ledger.covered]
        return month_key((with_data or inside)[-1])
    return None


def totals(rows):
    if rows.empty:
        return {"income": 0.0, "fixed": 0.0, "flexible": 0.0, "spending": 0.0, "savings": 0.0}
    income = float(rows.loc[rows["Group"] == "Income", "Abs_Amount"].sum())
    spent = rows[rows["Group"] == "Expenditure"]
    fixed = float(spent.loc[spent["Expense_Type"] == FIXED, "Abs_Amount"].sum())
    spending = float(spent["Abs_Amount"].sum())
    return {
        "income": round(income, 2),
        "fixed": round(fixed, 2),
        "flexible": round(spending - fixed, 2),
        "spending": round(spending, 2),
        "savings": round(income - spending, 2),
    }


def rows_of(ledger, months):
    if ledger.transactions.empty:
        return ledger.transactions
    wanted = set(months)
    keep = [
        (year, month) in wanted
        for year, month in zip(ledger.transactions["Year"], ledger.transactions["Month_Number"])
    ]
    return ledger.transactions[keep]


def period_label(span, period):
    year, first = period[0]
    if span == "Month":
        return f"{MONTHS[first - 1]} {year}"
    if span == "Year":
        return str(year)
    return f"Q{(first + 2) // 3} {year}, {MONTHS[first - 1]} to {MONTHS[period[-1][1] - 1]}"


def month_names(months):
    return join_names(MONTHS[m - 1] for _, m in months)


def heading(span, period, figures, to_date):
    year, first = period[0]
    if span == "Month":
        when = f"in {MONTHS[first - 1]}"
    elif span == "Year":
        when = f"in {year}" + (" to date" if to_date else "")
    else:
        when = f"in Q{(first + 2) // 3} {year}"
    if figures["savings"] < 0:
        return f"Spending above income {when}: {whole_eur(-figures['savings'])}"
    return f"Savings {when}: {whole_eur(figures['savings'])}"


def subheading(ledger, span, period, figures, with_data, today):
    year = period[0][0]
    if span == "Month":
        same_year = [m for m in ledger.covered if m[0] == year]
        if len(same_year) < 2:
            return f"Income was {eur(figures['income'])} and spending was {eur(figures['spending'])}."
        average = totals(rows_of(ledger, same_year))["spending"] / len(same_year)
        difference = figures["spending"] - average
        if round(abs(difference)) == 0:
            return f"Spending was at the {year} monthly average of {whole_eur(average)}."
        side = "below" if difference < 0 else "above"
        return (
            f"Spending was {whole_eur(abs(difference))} {side} the {year} monthly average "
            f"of {whole_eur(average)}."
        )

    count = len(with_data)
    text = (
        f"Monthly average: {whole_eur(figures['spending'] / count)} spending and "
        f"{whole_eur(figures['savings'] / count)} savings."
    )
    without = [m for m in period if m not in ledger.covered and m < (today.year, today.month)]
    if without:
        verb = "is" if len(without) == 1 else "are"
        text += f" {month_names(without)} {verb} not included because no statement has been added."
    return text


def month_tile(ledger, month, today):
    tile = {"key": month_key(month), "name": MONTHS[month[1] - 1], "short": MONTHS[month[1] - 1][:3]}
    if month in ledger.covered:
        figures = totals(rows_of(ledger, [month]))
        if figures["income"] > 0:
            share = min(figures["spending"] / figures["income"] * 100, 100)
        else:
            share = 100 if figures["spending"] > 0 else 0
        return {**tile, "state": "covered", "note": whole_eur(figures["savings"]), "spent_share": round(share, 1)}
    if month < (today.year, today.month):
        return {**tile, "state": "missing", "note": "Add", "spent_share": 0}
    return {**tile, "state": "not_due", "note": "Not due", "spent_share": 0}


def colour_order(ledger, year):
    """
    The categories that get their own colour: the largest of the year, so a
    category keeps its colour in every period of that year.
    """
    spent = rows_of(ledger, [(year, m) for m in range(1, 13)])
    if spent.empty:
        return []
    spent = spent[(spent["Group"] == "Expenditure") & (spent["Sub-Group"] != OTHER)]
    sums = spent.groupby("Sub-Group")["Abs_Amount"].sum().sort_values(ascending=False)
    return [label_category(name) for name in sums.index[:COLOURED_CATEGORIES]]


def category_rows(rows, rules, colours):
    spent = rows[rows["Group"] == "Expenditure"]
    total = spent["Abs_Amount"].sum()
    result = []
    for category, group in spent.groupby("Sub-Group"):
        payees = []
        for (name, match), payments in group.groupby(["Payee", "Match"]):
            payees.append({
                "key": f"expense|{match}" if match else None,
                "name": name,
                "count": len(payments),
                "sum": round(float(payments["Abs_Amount"].sum()), 2),
            })
        payees.sort(key=lambda p: (-p["sum"], p["name"]))
        amount = float(group["Abs_Amount"].sum())
        name = label_category(category)
        settings = rules.categories.get(category)
        result.append({
            "name": name,
            "fixed": bool(settings and settings.fixed),
            "type": ("fixed" if settings.fixed else "flexible") if settings else None,
            "sum": round(amount, 2),
            "amount": eur(amount),
            "percent": percent(amount, total),
            "colour": colours.index(name) if name in colours else None,
            "payees": [{**p, "amount": eur(p["sum"])} for p in payees],
        })
    return sorted(result, key=lambda c: (-c["sum"], c["name"]))


def alerts(ledger, records, period, rows, today):
    """What needs the user's attention in this period."""
    found = []
    wanted = set(period)

    for month in ledger.missing(today):
        if month in wanted and len(period) > 1:
            name = MONTHS[month[1] - 1]
            found.append({
                "kind": "missing",
                "title": f"Missing statement: {name}",
                "text": f"{name} is not included in these figures. Please add the statement to complete the period.",
                "action": f"Add the {name} statement",
                "month": month_key(month),
                "name": name,
            })

    for month, account in ledger.missing_accounts(today):
        if month in wanted:
            name = MONTHS[month[1] - 1]
            found.append({
                "kind": "missing",
                "title": f"Missing statement: {name}, {account}",
                "text": f"The figures of {name} do not include this account. "
                        "If it had no payments in that month, nothing is missing.",
                "action": f"Add the {name} statement",
                "month": month_key(month),
                "name": name,
            })

    for statement_id, months in ledger.used.items():
        record = records.get(statement_id)
        if record and record["balance"] == "mismatch" and wanted & set(months):
            found.append({
                "kind": "balance",
                "title": f"{month_names(sorted(months)[:1])}: difference of {eur(abs(record['difference']))}",
                "text": f"The payments read from {record['name']} do not match its closing balance. "
                        "One line may have been read incorrectly.",
                "action": "Compare with the PDF",
                "statement": statement_id,
            })

    for month, account, days, total in sorted(ledger.partial):
        if month in wanted and month < (today.year, today.month):
            name = MONTHS[month[1] - 1]
            found.append({
                "kind": "partial",
                "title": f"Incomplete month: {name}" + (f", {account}" if ledger.labels else ""),
                "text": f"The statements cover {days} of {total} days.",
                "action": "Add statements",
                "month": month_key(month),
            })

    for month, message in ledger.checks:
        if month in wanted:
            found.append({
                "kind": "disagree",
                "title": f"{MONTHS[month[1] - 1]}: two statements differ",
                "text": message,
                "action": "View statements",
            })

    if not rows.empty:
        open_rows = rows[(rows["Sub-Group"] == OTHER) & (rows["Match"] != "")]
        count = len(open_rows.groupby(["Direction", "Match"]))
        if count:
            found.append({
                "kind": "payees",
                "title": f"Payees without a category: {count}",
                "text": "Each assignment applies to all months.",
                "action": "Assign categories",
            })
    return found


def build_view(ledger, records, rules, span, month, today):
    """Everything the insights page shows for one period."""
    if not ledger.covered:
        return None
    if month is None:
        month = max(ledger.covered)
    period = period_of(span, month)
    with_data = [m for m in period if m in ledger.covered]
    rows = rows_of(ledger, period)
    figures = totals(rows)
    year = period[0][0]

    view = {
        "span": span,
        "month": month_key(month),
        "label": period_label(span, period),
        "previous": neighbour(ledger, span, month, -1),
        "next": neighbour(ledger, span, month, 1),
        "has_data": bool(with_data),
        "tiles": [month_tile(ledger, m, today) for m in period] if span != "Month" else [],
        "alerts": alerts(ledger, records, period, rows, today),
        "categories": [],
    }
    if not with_data:
        name = period_label(span, period)
        view["title"] = f"No statement for {name}"
        view["subtitle"] = "Please add the statement to see the figures for this period."
        return view

    to_date = year == max(ledger.covered)[0] and max(ledger.covered)[1] < 12
    income = figures["income"]
    shares = [percent(figures["fixed"], income), percent(figures["flexible"], income)]
    # The three shares are shown next to each other, so they add up to 100.
    saved = 100 - shares[0] - shares[1] if income > 0 else None
    view.update({
        "title": heading(span, period, figures, to_date),
        "subtitle": subheading(ledger, span, period, figures, with_data, today),
        "income": eur(income),
        "parts": [
            {"name": "Fixed costs", "sum": figures["fixed"], "amount": whole_eur(figures["fixed"]), "percent": shares[0]},
            {"name": "Flexible spending", "sum": figures["flexible"], "amount": whole_eur(figures["flexible"]), "percent": shares[1]},
            {
                "name": "Savings" if figures["savings"] >= 0 else "Above income",
                "sum": max(figures["savings"], 0),
                "amount": whole_eur(abs(figures["savings"])),
                "percent": saved if figures["savings"] >= 0 else None,
            },
        ],
        "spending": eur(figures["spending"]) if span == "Month" else whole_eur(figures["spending"]),
        "categories": category_rows(rows, rules, colour_order(ledger, year)),
        "neutral": neutral_note(rows),
        "accounts": period_accounts(ledger, period),
    })
    return view


def period_accounts(ledger, period):
    """The accounts added together in this period; empty when there is only one."""
    labels, wanted = ledger.labels, set(period)
    return sorted({labels[i] for i, months in ledger.used.items() if labels and wanted & set(months)})


def neutral_note(rows):
    # A transfer that is seen on both accounts is one transfer.
    neutral = rows[(rows["Group"] == "Neutral") & ~rows["Second_Side"]]
    if neutral.empty:
        return ""
    count = len(neutral)
    amount = eur(float(neutral["Abs_Amount"].sum()))
    noun = "transfer" if count == 1 else "transfers"
    return f"Not included: {count} {noun} between own accounts and deposits, {amount} in total."


# --- Payees and categories -------------------------------------------------


def payee_list(ledger):
    """Every payee of all statements, largest total first."""
    if ledger.payees is None:
        ledger.payees = _payee_list(ledger)
    return ledger.payees


def _payee_list(ledger):
    if ledger.transactions.empty:
        return []
    result = []
    for (direction, match), rows in ledger.transactions.groupby(["Direction", "Match"]):
        if not match:
            continue
        categories = rows["Sub-Group"].value_counts()
        category = categories.index[0] if len(categories) == 1 else (
            OTHER if OTHER in categories.index else categories.index[0]
        )
        total = float(rows["Abs_Amount"].sum())
        result.append({
            "key": f"{direction}|{match}",
            "name": rows["Payee"].iloc[0],
            "direction": direction,
            "count": len(rows),
            "sum": round(total, 2),
            "amount": eur(total),
            "category": label_category(category),
            "open": category == OTHER,
            "assigned": bool(rows["Assigned"].iloc[0]),
            # The user has picked the words that identify the payments.
            "chosen": bool(rows["Chosen"].iloc[0]),
            # The statement prints no payee for this payment.
            "unclear": bool(rows["Unclear"].iloc[0]) and not rows["Chosen"].iloc[0] and not is_no_payee(match),
            # Words of an earlier choice for all payments of a provider or city.
            "broad": next((words for words in rows["Broad"] if words), ""),
        })
    return sorted(result, key=lambda p: (-p["sum"], p["name"]))


def payee_payments(ledger, payee_key):
    """The single payments of one payee, newest first."""
    direction, match = payee_key.split("|", 1)
    rows = ledger.transactions
    if rows.empty:
        return []
    return payment_rows(rows[(rows["Direction"] == direction) & (rows["Match"] == match)])


def payment_rows(rows):
    """Date, text and amount of single payments, newest first."""
    found = [
        ((year, month, str(day)[:2]), text, eur(amount))
        for year, month, day, text, amount in zip(
            rows["Year"], rows["Month_Number"], rows["Date"], rows["Description"], rows["Abs_Amount"]
        )
    ]
    found.sort(key=lambda row: row[0], reverse=True)
    return [
        {"date": f"{day}.{month:02d}.{year}", "text": text, "amount": amount}
        for (year, month, day), text, amount in found
    ]


def payments_with(ledger, rules, direction, words, payee_key):
    """
    The payments that a rule for these words would decide, and which of them
    now belong to another payee than `payee_key`.
    """
    rows = ledger.transactions
    rows = rows[rows["Direction"] == direction]
    results = [rules.classify(text, amount) for text, amount in zip(rows["Description"], rows["Amount"])]
    rows = rows[[r.matched_by == "private" and r.matched_keyword == words for r in results]]
    others = rows[rows["Match"] != payee_key.split("|", 1)[1]]
    return {
        "count": len(rows),
        "amount": eur(float(rows["Abs_Amount"].sum())),
        "payments": payment_rows(rows),
        "others": [
            {"name": name, "count": int(count)} for name, count in others["Payee"].value_counts().items()
        ],
    }


def category_type(category):
    if category.neutral:
        return "neutral"
    if category.direction == "income":
        return "income"
    return "fixed" if category.fixed else "flexible"


def category_list(ledger, rules, own_names):
    """Every category with its payees and its total in the latest year."""
    year = ledger.years[-1] if ledger.years else None
    rows = ledger.transactions
    result = []
    for category in rules.categories.values():
        payees, total = [], 0.0
        if not rows.empty:
            mine = rows[rows["Sub-Group"] == category.name]
            sums = mine.groupby(["Direction", "Match", "Payee"])["Abs_Amount"].sum()
            payees = [
                {"key": f"{direction}|{match}" if match else None, "name": name}
                for direction, match, name in sums.sort_values(ascending=False).index
            ]
            total = float(mine.loc[(mine["Year"] == year) & ~mine["Second_Side"], "Abs_Amount"].sum())
        result.append({
            "name": category.name,
            "type": category_type(category),
            "direction": category.direction,
            "own": category.name in own_names,
            "payees": payees,
            "amount": eur(total),
        })
    return {"year": year, "categories": result}
