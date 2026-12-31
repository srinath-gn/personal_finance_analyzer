"""
Made-up bank statements as real PDF files.

The desktop app offers them under 'Use example statements', and the tests
use them to run the whole way from PDF to insights. All names, amounts and
account details are invented.
"""
from __future__ import annotations

import calendar
import random
import zlib
from datetime import date
from pathlib import Path

YEAR = 2026
EXAMPLE_TODAY = date(YEAR, 12, 4)
SCAN_MONTH = 6          # this file holds only a picture
MISPRINTED_MONTH = 3    # its closing balance is off by MISPRINT
MISPRINT = 12.90

GERMAN_MONTHS = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

# (day, payee, reference, amount) of payments that come every month
MONTHLY = [
    (1, "HAUSVERWALTUNG LINDENHOF", "Miete Wohnung 12", -1180.00),
    (2, "STADTWERKE MUSTERSTADT", "Strom Abschlag", -63.00),
    (3, "TELEKOM DEUTSCHLAND GMBH", "Festnetz und Internet", -39.95),
    (4, "HUK-COBURG VERSICHERUNG", "Haftpflicht und Hausrat", -52.40),
    (6, "FAMILIENKASSE", "Kindergeld", 259.00),
    (10, "SPOTIFY AB", "Premium", -12.99),
    (12, "NETFLIX INTERNATIONAL BV", "Abo", -13.99),
    (28, "BEISPIEL GMBH", "Gehalt", 3180.00),
]

# (payee, reference, payments per month, lowest, highest amount)
VARIABLE = [
    ("EDEKA CENTER MUSTERSTADT", "Kartenzahlung", 5, 18, 58),
    ("LIDL SAGT DANKE", "Kartenzahlung", 4, 15, 42),
    ("BIOMARKT AM RING", "Kartenzahlung", 2, 14, 38),
    ("PIZZERIA ROMA", "Kartenzahlung", 2, 16, 44),
    ("DB VERTRIEB GMBH", "Fahrkarte", 2, 12, 56),
    ("HOFLADEN MEIER", "Kartenzahlung", 1, 14, 28),
    ("ZALANDO SE", "Bestellung", 1, 30, 120),
]

# month -> [(day, payee, reference, amount)]
SINGLE = {
    1: [(15, "STADTBIBLIOTHEK MUSTERSTADT", "Jahresbeitrag", -54.00)],
    2: [(11, "TIERARZT DR. VOSS", "Impfung", -84.50)],
    3: [(20, "BLUMEN ARNOLD", "Kartenzahlung", -32.00)],
    4: [(9, "BOOKING.COM", "Hotel Ostern", -412.00)],
    5: [(14, "IKEA DEUTSCHLAND", "Kartenzahlung", -389.00), (22, "LUFTHANSA", "Flug", -486.30)],
    7: [(8, "EIGENES KONTO TAGESGELD", "Sparen", -300.00), (21, "PAYPAL *KLANGWERK", "Einkauf", -74.97)],
    8: [(5, "FERIENHOF SEEBLICK", "Urlaub", -940.00), (19, "LINDEN APOTHEKE", "Kartenzahlung", -36.80)],
    9: [(17, "TIERARZT DR. VOSS", "Untersuchung", -79.00)],
    10: [(7, "BLUMEN ARNOLD", "Kartenzahlung", -28.00), (23, "M. HUBER", "Konzertkarten", -42.00)],
    11: [(6, "EIGENES KONTO TAGESGELD", "Sparen", -500.00), (18, "AMAZON PAYMENTS", "Bestellung", -96.45)],
}


def example_payments(month):
    """[(date, payee, reference, amount)] for one month, always the same."""
    chance = random.Random(YEAR * 100 + month)
    days = calendar.monthrange(YEAR, month)[1]
    payments = list(MONTHLY) + SINGLE.get(month, [])
    for payee, reference, count, low, high in VARIABLE:
        for _ in range(count):
            payments.append((chance.randint(1, days), payee, reference, -round(chance.uniform(low, high), 2)))
    return [
        (date(YEAR, month, day), payee, reference, amount)
        for day, payee, reference, amount in sorted(payments, key=lambda p: p[0])
    ]


def german(amount):
    """1.234,56 without a sign."""
    return f"{abs(amount):,.2f}".translate(str.maketrans(",.", ".,"))


# --- PDF writing -----------------------------------------------------------

PAGE_WIDTH, PAGE_HEIGHT = 595, 842
LEFT, RIGHT, TOP, BOTTOM = 56, 540, 790, 60
SIZE, LEADING = 9, 13
# Widths of the characters in amounts, in thousandths of the font size.
AMOUNT_WIDTHS = {",": 278, ".": 278, "-": 333}


def _text(x, y, text, size=SIZE):
    escaped = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return f"BT /F1 {size} Tf {x:.2f} {y:.2f} Td ({escaped}) Tj ET"


def _amount(y, text):
    width = sum(AMOUNT_WIDTHS.get(ch, 556) for ch in text) * SIZE / 1000
    return _text(RIGHT - width, y, text)


def write_pdf(path, pages):
    """Write a small PDF. `pages` holds the drawing commands of each page."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # the page tree, once the page numbers are known
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    kids = []
    for commands in pages:
        stream = zlib.compress("\n".join(commands).encode("cp1252"))
        objects.append(
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream"
        )
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>"
            ).encode()
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()

    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(data)
    data += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    data += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    data += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
    Path(path).write_bytes(data)


def _ing_pages(month, payments, opening, closing):
    head = [
        "ING-DiBa AG · 60628 Frankfurt am Main",
        "Girokonto Nummer 0000000000",
        f"Kontoauszug {GERMAN_MONTHS[month - 1]} {YEAR}",
        f"Alter Saldo {german(opening)} Euro",
        f"Neuer Saldo {german(closing)} Euro",
        "Beispiel, alle Angaben sind erfunden",
    ]
    rows = [[("Buchung Buchung / Verwendungszweck", "Betrag (EUR)")]]
    for day, payee, reference, amount in payments:
        kind = "Gutschrift" if amount > 0 else "Lastschrift"
        sign = "-" if amount < 0 else ""
        rows.append([
            (f"{day:%d.%m.%Y} {kind} {payee}", sign + german(amount)),
            (f"{day:%d.%m.%Y} {reference}", None),
        ])
    return _layout(head, rows, repeat=rows[0])


def _commerzbank_pages(month, payments, opening, closing):
    last = calendar.monthrange(YEAR, month)[1]
    before = date(YEAR, month, 1).toordinal() - 1
    head = [
        "COMMERZBANK",
        "Beispiel, alle Angaben sind erfunden",
        f"Kontoauszug vom {last:02d}.{month:02d}.{YEAR}",
        f"Alter Kontostand vom {date.fromordinal(before):%d.%m.%Y} {german(opening)}",
    ]
    title = [("Angaben zu den Umsätzen Valuta zu Ihren Lasten zu Ihren Gunsten", None)]
    rows, current = [title], None
    for day, payee, reference, amount in payments:
        block = []
        if day != current:
            block.append((f"Buchungsdatum: {day:%d.%m.%Y}", None))
            current = day
        block.append((f"{payee} {day:%d.%m}", german(amount) + ("-" if amount < 0 else "")))
        block.append((reference, None))
        rows.append(block)
    rows.append([(f"Neuer Kontostand vom {last:02d}.{month:02d}.{YEAR}", german(closing))])
    return _layout(head, rows, repeat=title)


def _layout(head, blocks, repeat):
    """Place the letterhead and the rows on as many pages as needed."""
    page, y = [_text(LEFT, TOP, head[0], 13)], TOP - 24
    for line in head[1:]:
        page.append(_text(LEFT, y, line))
        y -= LEADING
    y -= LEADING
    pages = []
    for block in blocks:
        if y - LEADING * len(block) < BOTTOM:
            pages.append(page)
            page, y = [], TOP
            for text, amount in repeat:
                page.append(_text(LEFT, y, text))
                if amount:
                    page.append(_amount(y, amount))
                y -= LEADING
        for text, amount in block:
            page.append(_text(LEFT, y, text))
            if amount:
                page.append(_amount(y, amount))
            y -= LEADING
    return pages + [page]


def write_examples(folder):
    """Create the example statements in `folder` and return their paths."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths, balance = [], 2400.00
    for month in range(1, 12):
        payments = example_payments(month)
        opening, balance = balance, round(balance + sum(p[3] for p in payments), 2)
        if month == SCAN_MONTH:
            path = folder / f"Scan_{GERMAN_MONTHS[month - 1]}.pdf"
            write_pdf(path, [["0.9 g 60 80 475 690 re f"]])
        else:
            path = folder / f"Kontoauszug_{YEAR}_{month:02d}.pdf"
            closing = balance + (MISPRINT if month == MISPRINTED_MONTH else 0)
            build = _commerzbank_pages if month < SCAN_MONTH else _ing_pages
            write_pdf(path, build(month, payments, opening, closing))
        paths.append(path)
    return paths
