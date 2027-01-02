"""
Bank detection and statement parsers for German bank-statement PDFs.

Each supported bank family prints its own layout. This module reads the
first page, decides which bank the statement is from, and hands the PDF to
the matching parser. Every parser returns the same table:

    Date (DD.MM.YYYY) | Description | Amount (negative = money out)

plus the opening and closing balance when the statement prints them, so the
transactions can be checked against the bank's own totals.

Supported layouts:
    deutsche_bank  Deutsche Bank, and Postbank since its 2023 move to
                   Deutsche Bank's systems ("Buchung / Valuta", +/- amounts)
    postbank       Postbank until its 2023 move ("Buchung/Wert | Vorgang/
                   Buchungsinformation | Soll | Haben", signed amounts).
                   Built from published descriptions of the layout only.
    commerzbank    Commerzbank ("Buchungsdatum:" blocks, "zu Ihren Lasten /
                   zu Ihren Gunsten" columns, trailing minus for debits)
    ing            ING ("Buchung / Verwendungszweck / Betrag (EUR)",
                   full dates, signed amounts)
    volksbank      Volks- und Raiffeisenbanken and other banks on the
                   Atruvia system ("Bu-Tag / Wert / Vorgang", S/H markers)
    sparkasse      Sparkasse ("Buchung / Wert / Vorgang / Verwendungszweck /
                   Betrag (EUR)", full dates, '-' for debits, '+' after
                   credits). Built from a synthetic test statement only.
    dkb            DKB, layout used until 2023 ("Bu.Tag / Wert / Belastung /
                   Gutschrift" columns)
"""

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO

import pdfplumber
from pdfminer.pdffont import TrueTypeFont
import pandas as pd


SUPPORTED_BANKS = {
    "deutsche_bank": "Deutsche Bank / Postbank",
    "postbank": "Postbank (until 2023)",
    "sparkasse": "Sparkasse",
    "commerzbank": "Commerzbank",
    "ing": "ING",
    "volksbank": "Volksbank / Raiffeisenbank",
    "dkb": "DKB",
}

# A German amount: 1.234,56 with an optional sign before it.
AMOUNT_CORE = r"\d{1,3}(?:\.\d{3})*,\d{2}"
SIGNED_AMOUNT = rf"[+-]?\s?{AMOUNT_CORE}"

# --- Low-level helpers -----------------------------------------------------


def parse_german_amount(value):
    """
    Turn a German amount into a float.

    Accepts '1.234,56', '+ 1.234,56', '-150,00', '45,30-' (trailing minus),
    and '1.050,00 S' / '56,38 H' (Soll = money out, Haben = money in).
    Returns None when the text holds no amount.
    """
    if value is None:
        return None

    text = str(value).replace("EUR", "").replace("€", "").strip()
    match = re.search(
        rf"([+-]?)\s?({AMOUNT_CORE})\s?([+-]?)\s?([SH]?)(?![A-Za-z])",
        text,
    )

    if not match:
        return None

    lead, number, trail, marker = match.groups()
    amount = float(number.replace(".", "").replace(",", "."))

    if lead == "-" or trail == "-" or marker == "S":
        amount = -amount

    return amount


@dataclass
class Word:
    text: str
    x0: float
    x1: float


@dataclass
class Line:
    """One printed line of a page, with the position of each word."""

    words: list = field(default_factory=list)

    @property
    def text(self):
        return " ".join(word.text for word in self.words)

    @classmethod
    def from_text(cls, text, start=0.0, char_width=5.0):
        """Build a line from plain text (used by the tests)."""
        words = []
        position = start

        for token in text.split(" "):
            if token:
                words.append(
                    Word(token, position, position + len(token) * char_width)
                )
            position += (len(token) + 1) * char_width

        return cls(words)


def lines_from_page(page, y_tolerance=3):
    """Group a pdfplumber page's words into lines, top to bottom."""
    return _lines_from_tidy(without_false_spaces(page), y_tolerance)


def _lines_from_tidy(page, y_tolerance=3):
    return lines_from_words(page.extract_words(x_tolerance=2, y_tolerance=y_tolerance), y_tolerance)


def lines_from_words(words, y_tolerance=3):
    words.sort(key=lambda word: (round(word["top"]), word["x0"]))

    lines = []
    current = []
    current_top = None

    for word in words:
        if current_top is None or abs(word["top"] - current_top) <= y_tolerance:
            current.append(word)
            if current_top is None:
                current_top = word["top"]
        else:
            lines.append(current)
            current = [word]
            current_top = word["top"]

    if current:
        lines.append(current)

    return [
        close_line_gaps(
            Line(
                [
                    Word(word["text"], word["x0"], word["x1"])
                    for word in sorted(line, key=lambda w: w["x0"])
                ]
            )
        )
        for line in lines
    ]


# --- Words and numbers that fall apart ---------------------------------------

# Some statements move certain pairs of characters closer together, above all
# '11'. The text behind the page can then hold a gap that nobody sees:
# '- 20,1 1', 'vom 3 1.08.2024', 'Ka rtenzahlung'. An amount with a gap is not
# recognised, so its payment would be missing.

def without_false_spaces(page):
    """The page without spaces between characters that touch each other."""
    false, chars = set(), page.chars
    for index in range(1, len(chars) - 1):
        before, space, after = chars[index - 1:index + 2]
        if space["text"].isspace() and abs(before["top"] - after["top"]) < 1:
            if -0.5 * after["size"] < after["x0"] - before["x1"] < 0.1 * after["size"]:
                false.add(id(space))
    return page.filter(lambda item: id(item) not in false) if false else page


_LAYOUT_WORDS = (
    "kartenzahlung", "bargeldauszahlung", "sepa", "lastschrift", "lastschrifteinzug", "überweisung",
    "echtzeitüberweisung", "dauerauftrag", "gutschrift", "verwendungszweck", "kundenreferenz",
    "kontoauszug", "buchung", "valuta", "saldo",
)
_DATE = r"\d ?\d ?\. ?\d ?\d ?\."
_GAPS = [
    # The decimals at the end of a line: '20,1 1', with or without a sign behind.
    re.compile(r"(?<=\d) ?, ?\d ?\d(?= ?[+-]?(?: ?[SH])?$)"),
    # The dates at the beginning of a payment, and the period in the header.
    re.compile(rf"^{_DATE}(?= {_DATE}|(?: ?\d){{4}}\b)"),
    re.compile(rf"(?<=^\d\d\.\d\d\. ){_DATE}"),
    re.compile(rf"\b(?<=vom |bis |per ){_DATE}(?: ?\d){{4}}\b", re.IGNORECASE),
    re.compile(
        r"(?<!\w)(?:" + "|".join(" ?".join(word) for word in sorted(_LAYOUT_WORDS, key=len, reverse=True)) + r")(?!\w)",
        re.IGNORECASE,
    ),
]
# '- 1 1 1,09': only next to a 1, as other gaps may separate two numbers.
_SIGNED_END = re.compile(r"[+-] ?(\d[\d. ]*,\d\d)$")


def close_gaps(text):
    """
    Close gaps inside amounts, dates and the words of the form.

    >>> close_gaps("0 1.1 1. 01.1 1. SE PA Lastschrift - 1 1,1 1")
    '01.11. 01.11. SEPA Lastschrift - 11,11'
    """
    for pattern in _GAPS:
        text = pattern.sub(lambda match: match.group().replace(" ", ""), text)
    signed = _SIGNED_END.search(text)
    if signed:
        closed = re.sub(r"(?<=1) (?=\d)|(?<=\d) (?=1)", "", signed.group(1))
        if re.fullmatch(AMOUNT_CORE, closed):
            text = text[:signed.start(1)] + closed
    return text


def page_text(page):
    """The text of a pdfplumber page, with the gaps closed."""
    return _text_of_tidy(without_false_spaces(page))


def _text_of_tidy(page):
    text = page.extract_text(x_tolerance=2) or ""
    return "\n".join(close_gaps(line) for line in text.split("\n"))


def close_line_gaps(line):
    """close_gaps for a line with positions: joins the words concerned."""
    text = line.text
    closed = close_gaps(text)
    if closed == text:
        return line
    words, position = [], 0
    for word in line.words:
        if words and closed[position:position + 1] == " ":
            position += 1
        elif words:
            words[-1] = Word(words[-1].text + word.text, words[-1].x0, word.x1)
            position += len(word.text)
            continue
        words.append(word)
        position += len(word.text)
    return Line(words)


# --- Wrong character codes ---------------------------------------------------

# Deutsche Bank statements until July 2023 look right, but the text stored for
# copying and searching is wrong: '01.07.2023' is stored as '0NK0TK2023' and
# 'Valuta' as 'saluta'. The bank's software took the number of a character for
# the position of a glyph in the standard Macintosh glyph order, where position
# 46 (the number of '.') is 'K'. Only some characters of a font are affected.
_MAC_GLYPHS = {
    **{number: chr(number + 29) for number in range(3, 98)},
    **{98 + i: ch for i, ch in enumerate("ÄÅÇÉÑÖÜáàâäãåçéèêëíìîïñóòôöõúùûü")},
}


def wrong_code(character):
    """What the faulty statements store instead of a character."""
    return _MAC_GLYPHS.get(ord(character))


def repair_character_map(stored, true_maps=()):
    """
    The corrected {code: character} map of a font, or None if it is fine.

    The true character follows from the code itself, which is the character's
    number or its glyph position (29 lower), or from the font file. It is used
    only when every stored character is either right or wrong in the known way.
    """
    guesses = [{code: chr(code + shift) for code in stored if 32 < code + shift < 127} for shift in (0, 29)]
    guesses += [{code: ch for code, ch in guess.items() if code in stored and "!" <= ch <= "~"} for guess in true_maps]

    for guess in guesses:
        right = sum(stored[code] == ch for code, ch in guess.items())
        wrong = sum(stored[code] == wrong_code(ch) for code, ch in guess.items())
        if wrong and len(guess) >= 0.6 * len(stored) and right + wrong >= 0.95 * len(guess):
            return {**stored, **guess}
    return None


def _repair_font(font):
    character_map = getattr(getattr(font, "unicode_map", None), "cid2unichr", None)
    if not character_map or getattr(font, "codes_checked", False):
        return font
    font.codes_checked = True
    true_maps = []
    if isinstance(getattr(font, "cid2unicode", None), dict):
        true_maps.append(font.cid2unicode)
    if getattr(font, "fontfile", None) is not None:
        try:
            embedded = TrueTypeFont("", BytesIO(font.fontfile.get_data())).create_unicode_map()
            true_maps.append(embedded.cid2unichr)
        except Exception:  # a font file without its own character table
            pass
    font.stored_codes = dict(character_map)
    repaired = repair_character_map(font.stored_codes, true_maps)
    if repaired:
        character_map.update(repaired)
    return font


def open_pdf(filepath):
    """pdfplumber.open, with the character codes of the fonts repaired."""
    pdf = pdfplumber.open(filepath)
    get_font = pdf.rsrcmgr.get_font
    pdf.rsrcmgr.get_font = lambda *args: _repair_font(get_font(*args))
    return pdf


def describe_fonts(filepath, max_pages=2):
    """The character codes of the fonts, for the report on an unread PDF."""
    fonts = {}
    with pdfplumber.open(filepath) as pdf:
        get_font = pdf.rsrcmgr.get_font

        def remember(objid, spec):
            font = _repair_font(get_font(objid, spec))
            fonts[id(font)] = font
            return font

        pdf.rsrcmgr.get_font = remember
        for page in pdf.pages[:max_pages]:
            page.chars  # reads the page and loads its fonts
    result = []
    for font in fonts.values():
        stored = getattr(font, "stored_codes", {})
        codes = " ".join(f"{code}:{ch}" for code, ch in sorted(stored.items())[:130])
        result.append(f"{type(font).__name__}, {len(stored)} codes: {codes}")
    return result


# A monthly statement is a few pages and well under a megabyte. The limits
# keep a huge or malformed PDF from hanging a run or filling the memory.
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100


class PdfLimitError(ValueError):
    """Raised when a PDF is too large to be a bank statement."""


def pdf_limit_problem(filepath, max_bytes=MAX_PDF_BYTES, max_pages=MAX_PDF_PAGES):
    """Return why a PDF is too large to process, or None when it is fine."""
    from pathlib import Path

    size = Path(filepath).stat().st_size
    if size > max_bytes:
        return (
            f"The PDF is {size / 1024 / 1024:.1f} MB; statements larger than "
            f"{max_bytes // 1024 // 1024} MB are not processed."
        )

    with open_pdf(filepath) as pdf:
        pages = len(pdf.pages)
    if pages > max_pages:
        return (
            f"The PDF has {pages} pages; statements with more than "
            f"{max_pages} pages are not processed."
        )

    return None


def read_pdf_lines(filepath):
    """Return a list of pages, each a list of Line objects."""
    problem = pdf_limit_problem(filepath)
    if problem:
        raise PdfLimitError(problem)

    return [[Line(list(line.words)) for line in lines] for lines, _ in _read_pages(filepath)]


def read_page_texts(filepath, max_pages=None):
    """The text of each page, as pdfplumber puts it together."""
    key = _file_key(filepath)
    if key != _last_read[0] and max_pages:
        with open_pdf(filepath) as pdf:
            return [page_text(page) for page in pdf.pages[:max_pages]]
    return [text for _, text in _read_pages(filepath)][:max_pages]


# The last PDF read, as (key, pages). Reading the characters of a page takes
# most of the time, and one statement is looked at several times: for its
# period, its payments and its balances.
_last_read = (None, None)


def _file_key(filepath):
    with open(filepath, "rb") as file:
        return hashlib.sha256(file.read()).digest()


def _read_pages(filepath):
    """[(lines, text)] of every page."""
    global _last_read
    key = _file_key(filepath)
    last_key, pages = _last_read
    if key != last_key:
        pages = []
        with open_pdf(filepath) as pdf:
            for page in pdf.pages:
                tidy = without_false_spaces(page)
                pages.append((_lines_from_tidy(tidy), _text_of_tidy(tidy)))
                page.close()  # frees the characters of the page
        _last_read = (key, pages)
    return pages


def read_pdf_lines_again(filepath, max_pages=MAX_PDF_PAGES):
    """
    Like read_pdf_lines, with PDFium, the PDF library of the Chrome browser.

    For PDFs whose text pdfplumber cannot read or takes apart wrongly.
    """
    import pypdfium2

    document = pypdfium2.PdfDocument(str(filepath))
    try:
        if len(document) > max_pages:
            raise PdfLimitError(f"The PDF has {len(document)} pages.")
        return [lines_from_words(_pdfium_words(page)) for page in document]
    finally:
        document.close()


def _pdfium_words(page):
    """The words of a page with the positions pdfplumber would give."""
    textpage = page.get_textpage()
    rotation = page.get_rotation()
    words, current, space = [], None, False

    for index in range(textpage.count_chars()):
        letter = textpage.get_text_range(index, 1)
        if not letter.strip() or ord(letter[0]) < 32:
            space = True
            continue
        left, bottom, right, top = textpage.get_charbox(index, loose=True)
        # A turned page keeps its text upright only when it is shown.
        if rotation == 90:
            left, right, top = bottom, top, left
        elif rotation == 180:
            left, right, top = -right, -left, bottom
        elif rotation == 270:
            left, right, top = -top, -bottom, -right
        else:
            top = -top
        size = abs(right - left)
        # A space counts only when it can be seen (see without_false_spaces).
        widest = 0.1 * size if space else 2
        space = False
        if current and abs(top - current["top"]) <= 3 and -size <= left - current["x1"] <= widest:
            current["text"] += letter
            current["x1"] = right
        else:
            current = {"text": letter, "x0": left, "x1": right, "top": top}
            words.append(current)
    return words


def normalize(text):
    text = (
        text.replace("\u00A0", " ")
        .replace("\u2007", " ")
        .replace("\u202F", " ")
    )
    return re.sub(r"\s+", " ", text).strip()


# --- Bank detection --------------------------------------------------------

# Checked in order. The first family with a matching marker wins.
# BIC prefixes are the most reliable markers; names cover statements that
# print the BIC only on later pages.
BANK_MARKERS = [
    ("dkb", [r"\bBYLADEM1001\b", r"deutsche kreditbank", r"\bDKB\b"]),
    ("ing", [r"\bINGDDEFF", r"ING-DiBa", r"\bwww\.ing\.de\b"]),
    ("commerzbank", [r"\bCOBADE", r"\bcommerzbank\b"]),
    ("sparkasse", [r"\bsparkasse\b", r"sparkassen-finanzgruppe"]),
    (
        "volksbank",
        [
            r"\bGENODE",
            r"volksbank",
            r"raiffeisenbank",
            r"\bVR[ -]?Bank\b",
            # Bounded, so long crafted text cannot make the search slow.
            r"\bBu-Tag\b.{0,200}?\bWert\b",
        ],
    ),
    ("deutsche_bank", [r"\bDEUTDE", r"deutsche bank", r"\bpostbank\b"]),
]

# Markers trusted in the page footer. The footer area can still hold the
# last transactions of the page, where payees and references often name
# other banks ('Ueberweisung an DKB Visa'), so only BICs and legal names
# that are unlikely in a payment reference count there.
FOOTER_MARKERS = [
    ("dkb", [r"\bBYLADEM1001\b", r"deutsche kreditbank ag"]),
    ("ing", [r"\bINGDDEFF", r"ING-DiBa AG"]),
    ("commerzbank", [r"\bCOBADE", r"commerzbank ag"]),
    ("sparkasse", [r"sparkassen-finanzgruppe"]),
    ("volksbank", [r"\bGENODE"]),
    ("deutsche_bank", [r"\bDEUTDE", r"deutsche bank ag", r"postbank ag"]),
]


def detect_bank(text, markers=None):
    """
    Return the bank family key for a statement's text, or None.

    `text` should be the first page (or first pages) of the statement.
    """
    if not text:
        return None

    flat = normalize(text)

    for bank, patterns in markers or BANK_MARKERS:
        for pattern in patterns:
            if re.search(pattern, flat, flags=re.IGNORECASE):
                return bank

    return None


# --- Balances --------------------------------------------------------------

OPENING_KEYWORDS = ("alter saldo", "alter kontostand")
CLOSING_KEYWORDS = ("neuer saldo", "neuer kontostand")


def _balance_amount(text):
    """Return the first amount on a line, respecting signs and S/H markers."""
    matches = list(
        re.finditer(rf"([+-]?\s?{AMOUNT_CORE}\s?-?)(\s?[SH]\b)?", text)
    )

    if not matches:
        return None

    # The first amount after the label is the balance; later amounts on the
    # same line belong to other columns (e.g. 'Summe Belastungen').
    return parse_german_amount(matches[0].group(0))


def find_balance(lines, keywords, look_ahead=2, last=False):
    """
    Find the balance printed after a keyword such as 'Neuer Saldo'.

    The amount is taken from the same line or from one of the next
    `look_ahead` lines (Postbank prints it under the label).
    """
    found = None

    for index, line in enumerate(lines):
        lower = line.text.lower()

        if not any(keyword in lower for keyword in keywords):
            continue

        # Text after the keyword on the same line.
        keyword = next(k for k in keywords if k in lower)
        after = line.text[lower.index(keyword) + len(keyword):]
        amount = _balance_amount(after)

        step = 1
        while amount is None and step <= look_ahead and index + step < len(lines):
            amount = _balance_amount(lines[index + step].text)
            step += 1

        if amount is not None:
            found = amount
            if not last:
                return found

    return found


# --- Statement result ------------------------------------------------------


@dataclass
class ParsedStatement:
    bank: str
    transactions: list
    opening_balance: float = None
    closing_balance: float = None

    def to_dataframe(self):
        return pd.DataFrame(
            self.transactions, columns=["Date", "Description", "Amount"]
        ) if self.transactions else pd.DataFrame()


def check_balances(df, opening, closing, tolerance=0.005):
    """
    Compare the transactions with the statement's own balances.

    Returns (status, message). status is "ok", "mismatch" or "unavailable".
    """
    if opening is None or closing is None:
        return (
            "unavailable",
            "The statement's opening and closing balance could not be read, "
            "so the transactions were not checked against them.",
        )

    total = float(df["Amount"].sum()) if not df.empty else 0.0
    expected = closing - opening
    difference = round(expected - total, 2)

    if abs(difference) <= tolerance:
        return (
            "ok",
            f"Transactions match the statement balances "
            f"({opening:,.2f} -> {closing:,.2f}).",
        )

    return (
        "mismatch",
        f"Transactions add up to {total:,.2f}, but the balance changed by "
        f"{expected:,.2f} ({opening:,.2f} -> {closing:,.2f}). "
        f"Difference: {difference:,.2f}. Some lines may have been missed or misread.",
    )


# --- Shared helpers for parsers -------------------------------------------


def infer_year(day_month, end_date):
    """
    Add a year to a 'DD.MM.' date using the statement's end date.

    A month later than the end month belongs to the previous year
    (a statement ending in January can hold December bookings).
    """
    match = re.match(r"(\d{2})\.(\d{2})\.?", day_month)

    if not match or end_date is None:
        return day_month.rstrip(".")

    day, month = match.groups()
    year = end_date.year

    if int(month) > end_date.month:
        year -= 1

    return f"{day}.{month}.{year}"


def statement_end_date(text):
    """
    The last day the statement covers, from its header, or None.

    Understands 'vom 01.08.2026 bis 31.08.2026', 'Kontoauszug vom
    31.08.2026', 'erstellt am 30.08.2007' and 'neuer Kontostand vom ...'.
    """
    flat = normalize(text)
    date_pattern = r"(\d{1,2})\.(\d{1,2})\.(\d{4})"

    candidates = [
        rf"{date_pattern}\s*bis\s*{date_pattern}",
        rf"neuer\s+kontostand\s+vom\s+{date_pattern}",
        rf"kontoauszug\s+vom\s+{date_pattern}",
        rf"erstellt\s+am\s+{date_pattern}",
        rf"datum\s+{date_pattern}",
    ]

    for pattern in candidates:
        match = re.search(pattern, flat, flags=re.IGNORECASE)

        if match:
            groups = match.groups()[-3:]
            try:
                return date(int(groups[2]), int(groups[1]), int(groups[0]))
            except ValueError:
                continue

    return None


def clean_description(text):
    for word in (
        "Verwendungszweck/ Kundenreferenz",
        "Verwendungszweck",
        "Kundenreferenz",
        "Mandatsreferenz",
        "Gläubiger-ID",
    ):
        text = text.replace(word, " ")

    return re.sub(r"\s+", " ", text).strip(" /")


def _finish(bank, transactions, all_lines, opening=None, closing=None):
    if opening is None:
        opening = find_balance(all_lines, OPENING_KEYWORDS)
    if closing is None:
        closing = find_balance(all_lines, CLOSING_KEYWORDS, last=True)

    for transaction in transactions:
        transaction["Description"] = clean_description(transaction["Description"])

    return ParsedStatement(bank, transactions, opening, closing)


def _flatten(pages):
    return [line for page in pages for line in page]


# --- Commerzbank -----------------------------------------------------------

COMMERZBANK_TX = re.compile(
    rf"^(?P<desc>.*?)\s+(?P<valuta>\d{{2}}\.\d{{2}})\.?\s+(?P<amount>{AMOUNT_CORE}-?)$"
)


def parse_commerzbank(pages, header_text=""):
    """
    Commerzbank: transactions are grouped under 'Buchungsdatum: DD.MM.YYYY'.
    Each transaction line ends with the value date and the amount; debits
    sit in the 'zu Ihren Lasten' column and carry a trailing minus.
    """
    transactions = []
    booking_date = ""

    for page in pages:
        active = False
        debit_right = credit_right = None

        for line in page:
            text = normalize(line.text)
            lower = text.lower()

            if "angaben zu den umsätzen" in lower or "angaben zu den umsatzen" in lower:
                active = True
                for word in line.words:
                    if word.text.lower().startswith("lasten"):
                        debit_right = word.x1
                    if word.text.lower().startswith("gunsten"):
                        credit_right = word.x1
                continue

            if not active:
                continue

            if lower.startswith(("neuer kontostand", "folgeseite")) or "einlagensicherung" in lower:
                active = False
                continue

            booking = re.match(r"^buchungsdatum:?\s*(\d{2}\.\d{2}\.\d{4})", lower)
            if booking:
                booking_date = booking.group(1)
                continue

            match = COMMERZBANK_TX.match(text)
            if match:
                amount = parse_german_amount(match.group("amount"))

                # Without a trailing minus, fall back on the column position.
                if (
                    not match.group("amount").endswith("-")
                    and debit_right is not None
                    and credit_right is not None
                ):
                    amount_x = line.words[-1].x1
                    to_debit = abs(amount_x - debit_right)
                    to_credit = abs(amount_x - credit_right)
                    if to_debit < to_credit and to_debit <= 40:
                        amount = -abs(amount)

                transactions.append(
                    {
                        "Date": booking_date,
                        "Description": match.group("desc"),
                        "Amount": amount,
                    }
                )
            elif transactions:
                transactions[-1]["Description"] += " " + text

    return _finish("commerzbank", transactions, _flatten(pages))


# --- ING -------------------------------------------------------------------

ING_TX = re.compile(
    rf"^(?P<date>\d{{2}}\.\d{{2}}\.\d{{4}})\s+(?P<desc>.*?)\s+(?P<amount>-?{AMOUNT_CORE})$"
)
ING_VALUTA = re.compile(r"^(\d{2}\.\d{2}\.\d{4})\b\s*(?P<rest>.*)$")
ING_STOP = (
    "neuer saldo",
    "alter saldo",
    "abschluss für konto",
    "kunden-information",
    "ing-diba",
    "seite ",
    "datum ",
)


def parse_ing(pages, header_text=""):
    """
    ING: the table header reads 'Buchung | Buchung / Verwendungszweck |
    Betrag (EUR)'. A transaction starts with the booking date and ends with
    a signed amount; the next line starts with the value date and carries
    the purpose. Further lines (Mandat, Referenz) belong to it as well.
    """
    transactions = []

    for page in pages:
        active = False

        for line in page:
            text = normalize(line.text)
            lower = text.lower()

            if lower.startswith("buchung") and "betrag" in lower:
                active = True
                continue

            if not active:
                continue

            if lower == "valuta":
                continue

            match = ING_TX.match(text)
            if match:
                transactions.append(
                    {
                        "Date": match.group("date"),
                        "Description": match.group("desc"),
                        "Amount": parse_german_amount(match.group("amount")),
                    }
                )
                continue

            if lower.startswith(ING_STOP):
                active = False
                continue

            # Internal document codes printed between blocks.
            if re.fullmatch(r"[A-Z]_[A-Z0-9]+", text):
                continue

            if transactions:
                valuta = ING_VALUTA.match(text)
                rest = valuta.group("rest") if valuta else text
                if rest:
                    transactions[-1]["Description"] += " " + rest

    return _finish("ing", transactions, _flatten(pages))


# --- Volksbank / Raiffeisenbank (Atruvia) ----------------------------------

VOLKSBANK_TX = re.compile(
    rf"^(?P<booking>\d{{2}}\.\d{{2}}\.)\s+(?P<valuta>\d{{2}}\.\d{{2}}\.)\s+"
    rf"(?P<desc>.*?)\s+(?P<amount>{AMOUNT_CORE})\s?(?P<marker>[SH+-])$"
)
VOLKSBANK_STOP = (
    "neuer kontostand",
    "übertrag auf",
    "ubertrag auf",
    "zu übertrag",
)


def parse_volksbank(pages, header_text=""):
    """
    Volks- und Raiffeisenbanken (Atruvia system, also GLS, Sparda and PSD
    banks on it): columns 'Bu-Tag | Wert | Vorgang', amounts end in S (Soll,
    money out) or H (Haben, money in). Dates have no year, so the year comes
    from the statement period.
    """
    end_date = statement_end_date(header_text)
    transactions = []

    for page in pages:
        active = False

        for line in page:
            text = normalize(line.text)
            lower = text.lower()

            if "bu-tag" in lower or ("wert" in lower and "vorgang" in lower):
                active = True
                continue

            if not active:
                continue

            if lower.startswith(VOLKSBANK_STOP) or lower.startswith("alter kontostand"):
                if not lower.startswith("alter kontostand"):
                    active = False
                continue

            match = VOLKSBANK_TX.match(text)
            if match:
                marker = match.group("marker")
                amount = parse_german_amount(match.group("amount"))
                if marker in ("S", "-"):
                    amount = -amount

                transactions.append(
                    {
                        "Date": infer_year(match.group("booking"), end_date),
                        "Description": match.group("desc"),
                        "Amount": amount,
                    }
                )
            elif transactions and "übertrag" not in lower:
                transactions[-1]["Description"] += " " + text

    return _finish("volksbank", transactions, _flatten(pages))


# --- DKB (layout until 2023) -----------------------------------------------

DKB_TX = re.compile(
    rf"^(?P<booking>\d{{2}}\.\d{{2}}\.)\s+(?P<valuta>\d{{2}}\.\d{{2}}\.)\s+"
    rf"(?P<desc>.*?)\s+(?P<amount>{AMOUNT_CORE})$"
)


def parse_dkb(pages, header_text=""):
    """
    DKB (layout used until 2023): columns 'Bu.Tag | Wert | Wir haben für Sie
    gebucht | Belastung in EUR | Gutschrift in EUR'. Amounts carry no sign,
    so the column decides: under 'Belastung' is money out.
    """
    end_date = statement_end_date(header_text)
    transactions = []

    for page in pages:
        active = False
        credit_x0 = None

        for line in page:
            text = normalize(line.text)
            lower = text.lower()

            if lower.startswith("bu.tag") or ("belastung" in lower and "gutschrift" in lower):
                active = True
                for word in line.words:
                    if word.text.lower().startswith("gutschrift"):
                        credit_x0 = word.x0
                continue

            if not active:
                continue

            if lower.startswith(("alter kontostand", "neuer kontostand", "übertrag")):
                active = False
                continue

            match = DKB_TX.match(text)
            if match:
                amount = parse_german_amount(match.group("amount"))
                amount_word = line.words[-1]

                is_credit = credit_x0 is not None and amount_word.x1 > credit_x0
                if not is_credit:
                    amount = -amount

                transactions.append(
                    {
                        "Date": infer_year(match.group("booking"), end_date),
                        "Description": match.group("desc"),
                        "Amount": amount,
                    }
                )
            elif transactions:
                transactions[-1]["Description"] += " " + text

    return _finish("dkb", transactions, _flatten(pages))


# --- Sparkasse ---------------------------------------------------------------

SPARKASSE_TX = re.compile(
    rf"^(?P<booking>\d{{2}}\.\d{{2}}\.\d{{4}})\s+(?P<valuta>\d{{2}}\.\d{{2}}\.\d{{4}})\s+"
    rf"(?P<desc>.*?)\s+(?P<amount>-?\s?{AMOUNT_CORE})(?:\s?(?P<plus>\+))?$"
)
SPARKASSE_SKIP = ("alter kontostand", "neuer kontostand")
SPARKASSE_STOP = (
    "zwischensaldo",
    "übertrag auf",
    "musterdokument",
    "seite ",
    "hinweise zum kontoauszug",
)


def parse_sparkasse(pages, header_text=""):
    """
    Sparkasse: columns 'Buchung | Wert | Vorgang / Verwendungszweck |
    Betrag (EUR)'. A transaction line starts with booking and value date
    (DD.MM.YYYY) and ends with the amount: '-890,00' for money out,
    '1.200,00 +' for money in. The opening and closing balance are printed
    as rows of the same table and are skipped. Page breaks print
    'Zwischensaldo / Übertrag auf Blatt N' and 'Übertrag von Blatt N'.
    """
    transactions = []

    for page in pages:
        active = False

        for line in page:
            text = normalize(line.text)
            lower = text.lower()

            if lower.startswith("buchung") and "betrag" in lower:
                active = True
                continue

            if not active:
                continue

            if lower.startswith(SPARKASSE_STOP) or " seite " in f" {lower} " and " von " in lower:
                active = False
                continue

            if lower.startswith("übertrag von"):
                continue

            match = SPARKASSE_TX.match(text)
            if match:
                description = match.group("desc")
                if description.lower().startswith(SPARKASSE_SKIP):
                    # Balance rows printed inside the table.
                    active = not description.lower().startswith("neuer kontostand")
                    continue

                transactions.append(
                    {
                        "Date": match.group("booking"),
                        "Description": description,
                        "Amount": parse_german_amount(match.group("amount")),
                    }
                )
            elif transactions:
                transactions[-1]["Description"] += " " + text

    return _finish("sparkasse", transactions, _flatten(pages))


# --- Postbank (layout until 2023) and unknown layouts ------------------------

POSTBANK_TABLE = re.compile(r"^buchung\s*/?\s*wert\s*vorgang\s*/\s*buchungsinformation", re.IGNORECASE)
POSTBANK_TX = re.compile(
    rf"^(?P<booking>\d{{2}}\.\d{{2}}\.)\s*[/ ]\s*\d{{2}}\.\d{{2}}\.\s*"
    rf"(?P<desc>.*?)\s*(?P<amount>[+-]?\s?{AMOUNT_CORE})$"
)
# The totals under the table, and the lines at the foot of a page.
POSTBANK_STOP = re.compile(
    r"^(kontonummer\s+blz|summe\s+zahlungs|dispositionskredit\s+zins|kontokorrentkredit\s+summe"
    r"|eingeräumte\s+kontoüberziehung|zinssatz\s+für|(anlagen?\s+)?neuer\s+kontostand"
    r"|auszug\s+(jahr\s+)?seite|seite\s+\d|bic\s*\(swift\)"
    r"|postbank\b.*(niederlassung|\bag\b)|wichtige\s+hinweise)",
    re.IGNORECASE,
)


def is_old_postbank(pages):
    return any(POSTBANK_TABLE.match(normalize(line.text)) for page in pages for line in page)


def _balance_below(lines, label, last=False):
    """
    The balance printed on or under the line with `label`. That line also
    holds other columns ('10,40 %  1  EUR + 512,30'), so the amount after
    'EUR' counts, otherwise the last one that is no percentage.
    """
    found = None
    for index, line in enumerate(lines):
        text = normalize(line.text)
        if label not in text.lower():
            continue
        candidates = [text[text.lower().index(label) + len(label):]]
        candidates += [normalize(l.text) for l in lines[index + 1:index + 3]]
        for candidate in candidates:
            if POSTBANK_TX.match(candidate):
                break
            amounts = re.findall(rf"EUR\s*([+-]?\s?{AMOUNT_CORE})", candidate) or re.findall(
                rf"([+-]?\s?{AMOUNT_CORE})(?!\s*%|\d)", candidate
            )
            if amounts:
                found = parse_german_amount(amounts[-1])
                break
        if found is not None and not last:
            return found
    return found


def parse_postbank(pages, header_text=""):
    """
    Postbank until its 2023 move: '02.03./02.03. Gutschrift + 980,00', then
    the payee and the purpose on the lines below. When an amount has no
    sign, its column decides: under 'Soll' is money out.
    """
    end_date = statement_end_date(header_text)
    transactions = []
    started = False

    for page in pages:
        active = False
        debit_x1 = credit_x1 = None

        for line in page:
            text = normalize(line.text)
            if POSTBANK_TABLE.match(text):
                started = active = True
                for word in line.words:
                    if word.text.lower() == "soll":
                        debit_x1 = word.x1
                    elif word.text.lower() == "haben":
                        credit_x1 = word.x1
                continue

            match = POSTBANK_TX.match(text) if started else None
            if match:
                active = True
                printed = match.group("amount")
                amount = parse_german_amount(printed)
                if printed[0] not in "+-" and debit_x1 is not None and credit_x1 is not None:
                    right = line.words[-1].x1
                    if abs(right - debit_x1) < abs(right - credit_x1):
                        amount = -amount
                transactions.append(
                    {
                        "Date": infer_year(match.group("booking"), end_date),
                        "Description": match.group("desc"),
                        "Amount": amount,
                    }
                )
            elif POSTBANK_STOP.match(text):
                active = False
            elif active and transactions:
                transactions[-1]["Description"] += " " + text

    lines = _flatten(pages)
    return _finish(
        "postbank", transactions, lines,
        _balance_below(lines, "alter kontostand"),
        _balance_below(lines, "neuer kontostand", last=True),
    )


GENERAL_TX = re.compile(
    rf"^(?P<date>\d{{2}}\.\d{{2}}\.(?:\d{{4}}|\d{{2}}(?=\s))?)\s*(?:[/ ]\s*\d{{2}}\.\d{{2}}\.(?:\d{{4}}|\d{{2}}(?=\s))?)?\s*"
    rf"(?P<desc>.*?)\s*(?P<amount>[+-]?\s?{AMOUNT_CORE}\s?[+-]?\s?[SH]?)$"
)
BALANCE_LINE = re.compile(r"\b(saldo|kontostand)\b", re.IGNORECASE)


def read_unknown_layout(pages):
    """
    Read lines of the form 'date (date) text amount' in any layout.

    Returns a ParsedStatement only when the payments add up to the printed
    balances. Otherwise None: a guess must not look like a correct result.
    """
    header_text = "\n".join(line.text for line in pages[0]) if pages else ""
    end_date = statement_end_date(header_text)
    transactions = []
    for line in _flatten(pages):
        text = normalize(line.text)
        match = GENERAL_TX.match(text)
        if match and not BALANCE_LINE.search(match.group("desc")):
            day = match.group("date")
            if len(day) == 8:
                day = f"{day[:6]}20{day[6:]}"
            transactions.append(
                {
                    "Date": day if len(day) == 10 else infer_year(day, end_date),
                    "Description": match.group("desc"),
                    "Amount": parse_german_amount(match.group("amount")),
                }
            )
        elif transactions and not BALANCE_LINE.search(text) and len(transactions[-1]["Description"]) < 300:
            transactions[-1]["Description"] += " " + text

    if not transactions:
        return None
    parsed = _finish("unknown", transactions, _flatten(pages))
    status, _ = check_balances(parsed.to_dataframe(), parsed.opening_balance, parsed.closing_balance)
    return parsed if status == "ok" else None


PARSERS = {
    "postbank": parse_postbank,
    "sparkasse": parse_sparkasse,
    "commerzbank": parse_commerzbank,
    "ing": parse_ing,
    "volksbank": parse_volksbank,
    "dkb": parse_dkb,
}


def parse_pages(bank, pages):
    """Run the parser for `bank` on already-extracted page lines."""
    header_text = "\n".join(line.text for line in pages[0]) if pages else ""
    return PARSERS[bank](pages, header_text)


def balances_from_pages(pages):
    """Opening and closing balance for layouts without their own parser."""
    lines = _flatten(pages)
    return (
        find_balance(lines, OPENING_KEYWORDS),
        find_balance(lines, CLOSING_KEYWORDS, last=True),
    )


TABLE_START = re.compile(
    r"^(\d{2}\.\d{2}\.|buchung|bu-tag|bu\.tag|angaben zu den ums)",
    flags=re.IGNORECASE,
)

TRANSACTION_LIKE = re.compile(rf"^\d{{2}}\.\d{{2}}\.|{AMOUNT_CORE}")


def letterhead_parts(pages, footer_lines=8):
    """
    The first page's letterhead (lines above the transaction table) and
    footer (its last lines, without lines that look like transactions).
    """
    if not pages:
        return "", ""

    first = pages[0]
    header = []

    for line in first:
        if TABLE_START.match(normalize(line.text)):
            break
        header.append(line.text)

    footer = [
        line.text
        for line in first[len(header):][-footer_lines:]
        if not TRANSACTION_LIKE.search(normalize(line.text))
    ]
    return "\n".join(header), "\n".join(footer)


def letterhead_text(pages, footer_lines=8):
    """The first page's letterhead and footer, without the transactions."""
    header, footer = letterhead_parts(pages, footer_lines)
    return "\n".join(part for part in (header, footer) if part)


# 'DE' and 20 digits, printed in groups of any size.
GERMAN_IBAN = re.compile(r"\bDE(?:\s?\d){20}", re.IGNORECASE)
ACCOUNT_NUMBER = re.compile(
    r"konto\s?-?\s?(?:nummer|nr\.?)\s*:?\s*(\d{4,10}(?: \d{2}(?![\d.]))?)(?!\d)", re.IGNORECASE
)


def find_account(pages):
    """
    The IBAN of the account a statement belongs to, else its account number,
    else None. Only the letterhead counts: payments name other accounts.
    """
    header, _ = letterhead_parts(pages)
    iban = GERMAN_IBAN.search(header)
    if iban:
        return re.sub(r"\s", "", iban.group()).upper()
    number = ACCOUNT_NUMBER.search(header)
    return re.sub(r"\s", "", number.group(1)).zfill(10)[-10:] if number else None


def detect_statement_bank(pages):
    """
    The bank family of a statement, or None.

    Payee names and references in transactions can mention other banks, so
    the letterhead above the transaction table decides. Only when it names
    no bank is the page footer used, and there only BICs and legal names.
    """
    header, footer = letterhead_parts(pages)
    return detect_bank(header) or detect_bank(footer, FOOTER_MARKERS)
