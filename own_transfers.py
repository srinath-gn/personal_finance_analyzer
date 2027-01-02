"""
Transfers between the user's own accounts.

Money moved from one own account to another is neither income nor spending,
but each of the two statements shows it like a payment. A payment counts as
such a transfer when

- it names the IBAN of another own account, or
- the same amount arrives on another own account within a few days, and one
  of the two is already a transfer by the category rules ('Umbuchung') or
  both name the same person, who sends money to themselves.

The same amount alone proves nothing: €50 for groceries on one account and
€50 from a friend on the other are two payments. A category the user has
chosen is never changed.
"""
from __future__ import annotations

import re
from datetime import date

from categorizer import NEUTRAL, OTHER, loosen, normalize

DAYS_BEFORE, DAYS_AFTER = 1, 5  # arrival against departure; Easter takes five days
# Shops and companies are paid like this, not the user's own account.
NOT_A_TRANSFER = re.compile(
    r"kartenzahlung|girocard|debitkarte|kreditkarte|mastercard|\bvisa\b|lastschrift|paypal"
    r"|\b(?:gmbh|kg|ohg|mbh|ug|ltd|inc|bv)\b"
)


def _day(year, month, text):
    match = re.match(r"\s*(\d{1,2})\.", str(text))
    try:
        return date(int(year), int(month), int(match.group(1))).toordinal() if match else None
    except ValueError:
        return None


def mark_own_transfers(transactions, payees, own_account):
    """
    Move transfers between the accounts in the column Account to the category
    `own_account`, and add the column Second_Side: the arrival of a transfer
    whose departure is there too, so that it can be counted once.
    """
    count = len(transactions)
    second_side = [False] * count
    accounts = transactions["Account"].tolist()
    if len(set(accounts)) > 1:
        found, arrivals = _find(transactions, payees, own_account, accounts)
        for column, value in {
            "Sub-Group": own_account, "Group": "Neutral", "Expense_Type": NEUTRAL,
            "Is_Neutral": True, "Matched_By": "own_account", "Matched_Keyword": "",
        }.items():
            values = transactions[column].tolist()
            for row in found:
                values[row] = value
            transactions[column] = values
        for row in arrivals:
            second_side[row] = True
    transactions["Second_Side"] = second_side


def _find(transactions, payees, own_account, accounts):
    """(rows to move to the category, rows that are the arrival of a transfer)"""
    chosen = [source == "private" for source in transactions["Matched_By"]]
    # 'Gutschrift' is printed for any money received and says nothing more.
    categories = [
        OTHER if keyword == "gutschrift" else category
        for category, keyword in zip(transactions["Sub-Group"], transactions["Matched_Keyword"])
    ]
    cents = [round(amount * 100) for amount in transactions["Amount"]]
    descriptions = transactions["Description"].tolist()
    days = [
        _day(*values) for values in zip(transactions["Year"], transactions["Month_Number"], transactions["Date"])
    ]

    ibans = {account.lower() for account in set(accounts) if re.fullmatch(r"DE\d{20}", account)}
    named = []  # the own account whose IBAN a payment names
    for account, description in zip(accounts, descriptions):
        text = re.sub(r"\s", "", str(description)).lower() if ibans else ""
        named.append(next((i.upper() for i in ibans if i != account.lower() and i in text), None))

    arrivals = {}
    for row, amount in enumerate(cents):
        if amount > 0 and days[row] is not None:
            arrivals.setdefault(amount, []).append(row)

    texts = {}

    def text_of(row):
        if row not in texts:
            texts[row] = normalize(descriptions[row])
        return texts[row]

    def names_person_of(row, other):
        words = payees[row].match.split()
        return (
            len(words) > 1 and not payees[row].unclear and not any(ch.isdigit() for ch in payees[row].match)
            and set(words) <= set(loosen(text_of(other)).split())
        )

    def evidence(out, into):
        """0 for the best evidence, None when the two do not belong together."""
        if named[out] == accounts[into] or named[into] == accounts[out]:
            return 0
        if named[out] or named[into]:
            return None  # a transfer with a third account
        if NOT_A_TRANSFER.search(text_of(out)) or NOT_A_TRANSFER.search(text_of(into)):
            return None
        kinds = {categories[out], categories[into]}
        if own_account in kinds and kinds <= {own_account, OTHER}:
            return 1
        if names_person_of(out, into) or names_person_of(into, out):
            return 2
        return None

    pairs = []
    for out, amount in enumerate(cents):
        if amount >= 0 or days[out] is None:
            continue
        for into in arrivals.get(-amount, []):
            later = days[into] - days[out]
            if accounts[into] != accounts[out] and -DAYS_BEFORE <= later <= DAYS_AFTER:
                rank = evidence(out, into)
                if rank is not None:
                    pairs.append((rank, abs(later), out, into))

    paired, second = set(), []
    for _, _, out, into in sorted(pairs):
        if out not in paired and into not in paired:
            paired |= {out, into}
            second.append(into)

    found = [
        row for row in range(len(cents)) if (row in paired or named[row]) and not chosen[row]
    ]
    return found, second
