"""
Measure what a user waits for: reading statements, and each page of the app
with five years of payments. All statements are made up.

    python packaging/measure_speed.py
"""
import contextlib
import io
import logging
import random
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import example_statements
from app import Api

PAYMENTS = 70  # per month
YEARS = 5
KINDS = "BAECKEREI BLUMEN APOTHEKE KIOSK PIZZERIA CAFE MARKT HOTEL HOFLADEN IMBISS".split()
NAMES = "MEIER SCHULZ NORD SUED LINDE ROMA STERN ADLER SONNE BERG".split()


def measure(label, action):
    start = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        result = action()
    print(f"{label:<44}{time.perf_counter() - start:6.2f} s", flush=True)
    if isinstance(result, dict) and "error" in result:
        raise SystemExit(result["error"])
    return result


def write_statements(folder):
    chance = random.Random(1)
    paths = []
    for month in range(1, 13):
        payments = [
            (date(example_statements.YEAR, month, 1 + i * 27 // PAYMENTS),
             f"{chance.choice(KINDS)} {chance.choice(NAMES)}", f"Karte {chance.randrange(10**9)}",
             -round(chance.uniform(3, 120), 2))
            for i in range(PAYMENTS)
        ]
        closing = 9000 + sum(p[3] for p in payments)
        paths.append(Path(folder) / f"{month:02d}.pdf")
        example_statements.write_pdf(paths[-1], example_statements._ing_pages(month, payments, 9000, closing))
    return paths


def add_earlier_years(store):
    """Copies of the statements for the years before."""
    for record in list(store.records.values()):
        for back in range(1, YEARS):
            year = record["year"] - back
            store.restore({
                **record, "id": f"{record['id']}-{year}", "name": f"{year}-{record['name']}", "year": year,
                "transactions": [[day[:6] + str(year), *rest] for day, *rest in record["transactions"]],
            })


def main():
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as folder:
        api = Api(Path(folder) / "data", Path(folder) / "private_categories.json")
        paths = write_statements(folder)
        results = measure(f"Read {len(paths)} statements", lambda: [api._add(path, True) for path in paths])
        assert all(r["status"] == "added" for r in results), results
        store = api._own.store
        add_earlier_years(store)
        print(f"{len(store.records)} statements, {sum(len(r['transactions']) for r in store.records.values())} payments")
        measure("Insights, first time", lambda: api.insights("Month", None))
        measure("Insights, another month", lambda: api.insights("Month", "2024-05"))
        measure("Insights, a year", lambda: api.insights("Year", "2024-05"))
        measure("Statements", api.statements)
        payees = measure("Payees", api.payees)["payees"]
        measure("Assign a category and show the result", lambda: (
            api.assign(next(p for p in payees if p["open"])["key"], "Groceries", None), api.payees())[0])


if __name__ == "__main__":
    main()
