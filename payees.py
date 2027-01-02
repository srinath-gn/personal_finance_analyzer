"""
Payee names from bank-statement descriptions.

A description mixes the kind of payment, the payee and the reference, for
example 'Lastschrift STADTWERKE MUSTERSTADT Strom Januar Mandat: M-123'.
This module finds the part that names the payee, so payments can be listed
and categorized per payee.

A payment provider (Klarna, SumUp, PayPal) or a city is not the payee. The
shop is printed next to them:
    SumUp.Cafe Beispiel//Muenchen/DE              -> Cafe Beispiel
    Klarna Bank AB (publ) Purchase at Klangwerk   -> Klangwerk
When a statement prints no shop at all, each reference is a payee of its
own, so one category never covers the payments to different shops.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from categorizer import loosen, normalize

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
WRITTEN_AS = {"com": "com", "dr": "Dr", "prof": "Prof", "st": "St"}

WORD = re.compile(r"[a-z0-9äöüß]+")

# Payment providers, with the words that belong to their own company name.
PROVIDERS = {
    "klarna": "Klarna", "paypal": "PayPal", "sumup": "SumUp", "zettle": "Zettle",
    "izettle": "Zettle", "ztl": "Zettle", "stripe": "Stripe", "adyen": "Adyen",
    "mollie": "Mollie", "payone": "Payone", "helopay": "HeloPay", "unzer": "Unzer",
    "concardis": "Concardis", "nexi": "Nexi", "gpay": "Google Pay", "sq": "Square",
    "transferwise": "Wise", "wise": "Wise",
}
# These send money on to a person or company, so what follows is a purpose.
TRANSFER_SERVICES = {"transferwise", "wise"}
PROVIDER_COMPANY = {"bank", "europe", "sa", "ab", "publ", "payments", "payment", "limited", "by", "pay"} | COMPANY_WORDS
PAYPAL_COMPANY = {"europe", "s", "a", "r", "l", "rl", "sa", "c", "sca", "et", "cie", "pp", "luxembourg"}
# Found between the provider and the shop, or instead of a shop.
REFERENCE_WORDS = set(
    """
    id mand mandats ref reference order bestellung bestellnr auftrag auftragsnr kd kdnr
    ihr ihre ihren your purchase at einkauf kauf bei payment pp www http https
    """.split()
)
# The shop follows these words, whatever else is printed.
SHOP_FOLLOWS = re.compile(r"\b(?:einkauf bei|purchase at|zahlung an|kauf bei)\s+")
# Account numbers, which some banks print between the payee and the purpose.
ACCOUNT = re.compile(r"\biban:?\s*[a-z]{2}\d{2}(?:\s?[a-z0-9]{4}){2,7}(?:\s?\d{1,3})?\b|\bbic:?\s*[a-z0-9]{8,11}\b")
CASH = re.compile(
    r"\b(?:bargeldauszahlung|bargeldabhebung|geldautomat|auszahlung gaa|(?:deutsche )?bank ga|ga nr)\b"
)
CASH_NAME = "Cash withdrawal"
# What follows is technical: mandates, card numbers, account numbers.
TECHNICAL_PART = re.compile(
    r"\b(?:gl(?:ä|ae)ubiger|creditor|mandat|mandatsref|mand-?id|mref|cred|kartennr|folgenr|verfalld)\b"
    # A creditor number is the same for every payment to that creditor.
    r"|\b[a-z]{2}\d{2}zzz[a-z0-9]+"
)
# Card payments: 'MERCHANT//CITY/COUNTRY', followed by date and card number.
CARD_PLACE = re.compile(r"//\s*([^/]*)/\s*[a-z]{2,3}\b")

PLACES = set(
    """
    aachen augsburg bamberg bayreuth berlin bielefeld bochum bonn braunschweig bremen chemnitz
    darmstadt dortmund dresden duisburg düsseldorf duesseldorf dusseldorf erfurt erlangen essen
    esslingen frankfurt freiburg fürth fuerth furth gelsenkirchen göttingen goettingen gottingen
    halle hamburg hannover heidelberg heilbronn ingolstadt karlsruhe kassel kiel koblenz köln
    koeln koln krefeld leipzig lübeck luebeck lubeck ludwigsburg ludwigshafen magdeburg mainz
    mannheim memmingen mönchengladbach moenchengladbach münchen muenchen munchen munich münster
    muenster munster nürnberg nuernberg nurnberg oldenburg osnabrück osnabrueck osnabruck
    paderborn passau potsdam regensburg rosenheim rostock saarbrücken saarbruecken saarbrucken
    stuttgart trier tübingen tuebingen tubingen ulm wiesbaden wolfsburg wuppertal würzburg
    wuerzburg wurzburg amsterdam dublin london luxembourg luxemburg paris stockholm wien zürich
    zuerich zurich germany deutschland deu
    """.split()
)


@dataclass(frozen=True)
class Payee:
    match: str  # lower-case words that occur in the description, for a rule
    name: str   # as shown to the user
    unclear: bool = False  # the statement prints no payee, only a provider or a city


UNNAMED = Payee("", "Payment without a name")


def _is_reference(word):
    return any(ch.isdigit() for ch in word)


def _is_stop(word):
    return (
        word in PAYMENT_WORDS or word in MONTH_WORDS or word in COMPANY_WORDS or _is_reference(word)
    )


def _first_name(tokens, skip=frozenset(), end_at=frozenset()):
    """
    The first run of words that can be a name, as a list of tokens. Words in
    `skip` cannot start the name, words in `end_at` are never part of it.
    """
    words = []
    for token in tokens:
        if _is_stop(token[0]) or token[0] in end_at or (not words and token[0] in skip):
            if words:
                break
            continue
        words.append(token)
        if len(words) == MAX_WORDS:
            break
    return words


def _only_places(words, places):
    return all(word in places or word in WEAK_WORDS for word, _, _ in words)


def _after_provider(tokens):
    """(position after the provider and its company name, provider) or (0, None)."""
    for index, (word, _, _) in enumerate(tokens):
        if word in PROVIDERS:
            company = PROVIDER_COMPANY | (PAYPAL_COMPANY if word == "paypal" else set())
            end = index + 1
            while end < len(tokens) and tokens[end][0] in company:
                end += 1
            return end, word
        if word in {"apple", "google"} and [t[0] for t in tokens[index + 1:index + 2]] == ["pay"]:
            return index + 2, word
        if not _is_stop(word):
            break
    return 0, None


def _references(lower, tokens):
    """Words that are the first part of a reference, such as RTE-166932055."""
    return {word for word, _, end in tokens[1:] if re.match(r"-\d", lower[end:])}


def _words(lower, end):
    """Words with their positions, without account numbers."""
    accounts = [m.span() for m in ACCOUNT.finditer(lower, 0, end)]
    return [
        (m.group(), m.start(), m.end())
        for m in WORD.finditer(lower, 0, end)
        if not any(start <= m.start() < stop for start, stop in accounts)
    ]


def _without_shop(text, lower, provider):
    """
    (words, name) of a payment that names a provider, but no shop. The words
    include the reference or the time, so they fit this payment only.
    """
    technical = TECHNICAL_PART.search(lower)
    limit = technical.start() if technical else len(lower)
    tokens = _words(lower, limit)
    first = next(i for i, t in enumerate(tokens) if t[0] == provider)
    past, _ = _after_provider(tokens)
    numbers = next((i for i in range(past, len(tokens)) if _is_reference(tokens[i][0])), None)
    label = PROVIDERS.get(provider, f"{provider.capitalize()} Pay")
    label = f"Unknown {'recipient' if provider in TRANSFER_SERVICES else 'shop'} via {label}"
    if numbers is None:
        return tokens[first:past], label
    last = numbers
    while last + 1 < len(tokens) and _is_reference(tokens[last + 1][0]) and last - numbers < 5:
        last += 1
    reference = text[tokens[numbers][1]:tokens[last][2]]
    # '24-01-2026T13:55:21' reads better as '24-01-2026 13:55'.
    reference = re.sub(r"(\d{4})\s?[Tt](\d\d:\d\d)(:\d\d)?", r"\1 \2", reference)
    # A rule has to repeat every word in between, account numbers included.
    between = WORD.finditer(lower, tokens[first][1], tokens[last][2])
    return [(m.group(), m.start(), m.end()) for m in between], f"{label}, {reference}"


def _find_payee(description, places):
    """
    (text, tokens that name the payee, name) for one description. `name` is
    only given when the statement prints no payee.
    """
    text = re.sub(r"\s+", " ", str(description or "")).strip()
    lower = text.lower()
    if len(lower) != len(text):  # rare letters change length in lower case
        text = lower

    cash = CASH.search(lower)
    if cash:
        return text, [(m.group(), m.start(), m.end()) for m in WORD.finditer(lower, *cash.span())], CASH_NAME

    # A card payment names the merchant in front of '//', the city behind it.
    card = CARD_PLACE.search(lower)
    end = card.start() if card else len(lower)
    tokens = _words(lower, end)
    past_provider, provider = _after_provider(tokens)

    shop = SHOP_FOLLOWS.search(lower, 0, end)
    if shop and (provider or "einkauf" in shop.group()):
        behind = [t for t in tokens if t[1] >= shop.end()]
        words = _first_name(behind, end_at=_references(lower, behind))
        if words:
            return text, words, None

    if provider in TRANSFER_SERVICES:
        return text, *_without_shop(text, lower, provider)
    if provider:
        technical = TECHNICAL_PART.search(lower)
        limit = technical.start() if technical else end
        rest = [t for t in tokens[past_provider:] if t[1] < limit]
        # Letters without a vowel are a reference, except short names (DM, H&M).
        skip = REFERENCE_WORDS | set(PROVIDERS) | PROVIDER_COMPANY | {
            word for word, _, _ in rest if len(word) > 4 and not re.search("[aeiouyäöü]", word)
        }
        words = _first_name(rest, skip, _references(lower, rest) | REFERENCE_WORDS)
        while len(words) > 1 and words[-1][0] in places:
            words.pop()
        if words and not _only_places(words, places):
            return text, words, None
        return text, *_without_shop(text, lower, provider)

    words = _first_name(tokens)
    if words and not (_only_places(words, places) and any(t[0] in places for t in words)):
        return text, words, None

    # Only a city or a number so far. Look at the words behind it, then at merchants
    # printed together with a number, such as '729EDEKA'.
    technical = TECHNICAL_PART.search(lower)
    limit = technical.start() if technical else end
    rest = [t for t in tokens if t[1] < limit]
    other = _first_name(rest, places | REFERENCE_WORDS)
    if other:
        return text, other, None
    numbered = [t for t in rest if re.fullmatch(r"\d+[a-zäöüß]{3,}", t[0])]
    if numbered:
        return text, numbered[:1], None
    if words or card:
        start = next((i for i, t in enumerate(rest) if t[0] not in PAYMENT_WORDS), len(rest))
        printed = rest[start:start + MAX_WORDS]
        return text, printed, _display(text, printed) if printed else None
    return text, [], None


def _printed_places(descriptions):
    """Cities as card payments print them: 'MERCHANT//CITY/COUNTRY'."""
    places = set()
    for description in descriptions:
        lower = str(description or "").lower()
        card = CARD_PLACE.search(lower)
        if card:
            city = card.group(1).strip()
            # Online shops print their address or name instead of a city.
            if WORD.fullmatch(city) and city.isalpha() and city not in lower[:card.start()]:
                places.add(city)
    return places


def is_no_payee(match):
    """True for the words of a rule that name only a provider or a city."""
    words = loosen(normalize(match)).split()
    tokens = [(word, 0, 0) for word in words]
    end, provider = _after_provider(tokens)
    return bool(words) and (
        end == len(words) if provider else all(word in PLACES for word in words)
    )


def _identifying_length(words, lower):
    """How many leading words identify the payee (weak words do not count, 'F.S.' counts once)."""
    strong, initials = 0, False
    for index, (word, _, end) in enumerate(words, start=1):
        initial = len(word) == 1 and lower[end:end + 1] == "."  # 'F.S. Kustermann'
        strong += word not in WEAK_WORDS and not (initial and initials)
        initials = initials or initial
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
        if word.lower() in PROVIDERS:
            return PROVIDERS[word.lower()]
        if word.lower() in WEAK_WORDS and match.start():
            return word.lower()
        # Short capitals are usually a proper name: DM, ING, BMW.
        return word.capitalize() if len(word) > 3 and (word.isupper() or word.islower()) else word

    printed = re.sub(r"^\d+(?=[^\W\d_]{3})", "", text[start:end])  # 729EDEKA
    return re.sub(r"[^\W\d_]+", tidy, printed)


def display_name(words):
    """Words picked from a description, written like the name of a payee."""
    text = re.sub(r"\s+", " ", str(words or "")).strip()
    found = [(m.group(), m.start(), m.end()) for m in WORD.finditer(text.lower())]
    return _display(text, found) if found and len(text.lower()) == len(text) else text


def name_payees(descriptions):
    """
    One Payee per description.

    The first two distinguishing words identify a payee. What follows is
    often a reference that differs from payment to payment, so it is left
    out: a rule for these words also fits the payments still to come.
    """
    descriptions = list(descriptions)
    places = PLACES | _printed_places(descriptions)
    result, names = [], {}
    for description in descriptions:
        text, words, unclear_name = _find_payee(description, places)
        if not words:
            result.append(UNNAMED)
            continue
        if unclear_name is None:
            words = words[:_identifying_length(words, text.lower())]
        match = " ".join(word for word, _, _ in words)
        # The first payment decides how the name is written.
        name = names.setdefault(match, unclear_name or _display(text, words))
        result.append(Payee(match, name, unclear_name not in (None, CASH_NAME)))
    return result
