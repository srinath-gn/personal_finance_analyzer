"""
Payee names from bank-statement descriptions.

A description mixes the kind of payment, the payee and the reference, for
example 'Lastschrift STADTWERKE MUSTERSTADT Strom Januar Mandat: M-123'.
This module finds the part that names the payee, so payments can be listed
and categorized per payee.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from categorizer import normalize

# Words that describe the kind of payment. They are skipped in front of the
# payee and end the name when they follow it.
PAYMENT_WORDS = set(
    """
    sepa lastschrift basislastschrift firmenlastschrift erstlastschrift
    folgelastschrift wiederholungslastschrift lastschrifteinzug einzug basis
    überweisung ueberweisung überweisungsgutschrift überweisungsauftrag
    onlineüberweisung echtzeitüberweisung echtzeit terminüberweisung
    dauerauftrag dauerauftragsbelastung dauerauftragsgutschrift gutschrift
    zahlungseingang zahlungsausgang kartenzahlung kartenumsatz abrechnung
    zahlung lohn gehalt rente gutschr eingang girocard debitkarte debitk
    debit credit kreditkarte visa mastercard maestro contactless kontaktlos
    ec pos online von an auftraggeber empfänger empfaenger zahlungsempfänger
    begünstigter verwendungszweck kundenreferenz mandatsreferenz mandat
    referenz gläubiger glaeubiger rcur frst ooff end to iban bic svwz eref
    mref kref cred abwa nr vom rechnung rechnungsnr kundennr sagt danke
    """.split()
)
COMPANY_WORDS = {"gmbh", "ag", "se", "kg", "ohg", "mbh", "co", "ltd", "inc", "bv", "sarl", "eg"}
MONTH_WORDS = set(
    """
    januar februar märz maerz april mai juni juli august september oktober
    november dezember january february march may june july october december
    """.split()
)
# Part of a name, but not enough to tell two payees apart.
WEAK_WORDS = {"dr", "med", "prof", "am", "im", "in", "zum", "zur", "der", "die", "das", "und", "the", "st", "de"}

NAME_WORDS = 2      # distinguishing words that identify a payee
MAX_WORDS = 6       # words looked at, weak ones included
WRITTEN_AS = {"paypal": "PayPal", "com": "com", "dr": "Dr", "prof": "Prof", "st": "St"}

WORD = re.compile(r"[a-z0-9äöüß]+")
# PayPal prints the shop at the end: '... Ihr Einkauf bei Klangwerk'.
SHOP_BEHIND_PROVIDER = re.compile(r"\beinkauf bei\s+")


@dataclass(frozen=True)
class Payee:
    match: str  # lower-case words that occur in the description, for a rule
    name: str   # as shown to the user


UNNAMED = Payee("", "Payment without a name")


def _words(description):
    """[(word, start, end)] of the payee part, in the order printed."""
    text = re.sub(r"\s+", " ", str(description or "")).strip()
    lower = text.lower()
    if len(lower) != len(text):  # rare letters change length in lower case
        text = lower

    start = 0
    shop = SHOP_BEHIND_PROVIDER.search(lower)
    if shop:
        start = shop.end()

    words = []
    for match in WORD.finditer(lower, start):
        word = match.group()
        stop = (
            word in PAYMENT_WORDS
            or word in MONTH_WORDS
            or word in COMPANY_WORDS
            or any(ch.isdigit() for ch in word)
        )
        if stop and words:
            break
        if not stop:
            words.append((word, match.start(), match.end()))
        if len(words) == MAX_WORDS:
            break
    return text, words


def _identifying_length(words):
    """How many leading words identify the payee (weak words do not count)."""
    strong = 0
    for index, (word, _, _) in enumerate(words, start=1):
        strong += word not in WEAK_WORDS
        if strong == NAME_WORDS:
            return index
    return len(words)


def _display(text, words):
    start, end = words[0][1], words[-1][2]
    while end < len(text) and text[end].isalpha():
        end += 1  # letters outside the word pattern, such as é

    def tidy(match):
        word = match.group()
        if word.lower() in WRITTEN_AS:
            return WRITTEN_AS[word.lower()]
        if word.lower() in WEAK_WORDS and match.start():
            return word.lower()
        # Short capitals are usually a proper name: DM, ING, BMW.
        return word.capitalize() if len(word) > 3 and (word.isupper() or word.islower()) else word

    return re.sub(r"[^\W\d_]+", tidy, text[start:end])


def name_payees(descriptions):
    """
    One Payee per description.

    The first two distinguishing words identify a payee. What follows is
    often a reference that differs from payment to payment, so it is left
    out: a rule for these words also fits the payments still to come.
    """
    result, names = [], {}
    for description in descriptions:
        text, words = _words(description)
        if not words:
            result.append(UNNAMED)
            continue
        words = words[:_identifying_length(words)]
        match = " ".join(word for word, _, _ in words)
        # The first payment decides how the name is written.
        name = names.setdefault(match, _display(text, words))
        result.append(Payee(match, name))
    return result


def names_only_provider(payee: Payee, payment_wrappers):
    """True when the name is a payment provider, not the shop behind it."""
    first = payee.match.split(" ")
    others = [w for w in first if w not in {"paypal", "europe", "klarna", "bank", "sumup", "zettle", "pay"}]
    return any(pattern.search(normalize(payee.match)) for _, pattern in payment_wrappers) and not others
