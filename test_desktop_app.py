"""
Tests for the desktop app without its window: reading statements, the
figures, payees and categories. All statements are made up.
"""
import base64
import contextlib
import io
import json
import logging
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd
from pdfminer.pdftypes import PDFStream

import app
import bank_parsers
import example_statements
import insights
import statement_store
from annual_review import statement_date_range
from categorizer import RuleConfigError, RuleSet, loosen, normalize
from example_statements import EXAMPLE_TODAY, write_examples
from payees import UNNAMED, is_no_payee, name_payees
from statement_store import DuplicateStatement, StatementError, StatementStore
from workspace import ChangeError, Workspace

PROJECT = Path(__file__).resolve().parent
PUBLIC_RULES = PROJECT / "rules" / "default_categories.json"


def quiet(function, *args, **kwargs):
    """The statement parser prints its progress and logs differences."""
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return function(*args, **kwargs)
    finally:
        logging.disable(logging.NOTSET)


class PayeeNameTests(unittest.TestCase):
    def name(self, description):
        return name_payees([description])[0]

    def test_kind_of_payment_and_references_are_left_out(self):
        self.assertEqual(self.name("Lastschrift STADTWERKE MUSTERSTADT Strom Januar").match, "stadtwerke musterstadt")
        self.assertEqual(self.name("Überweisung M. Huber Rechnung 4711").name, "M. Huber")
        self.assertEqual(self.name("Kartenzahlung TIERARZT DR. VOSS 12.03").name, "Tierarzt Dr. Voss")

    def test_a_new_reference_does_not_make_a_new_payee(self):
        for text in ("SEPA Lastschrifteinzug von F.S. Kustermann GmbH Rechnung", "Kartenzahlung F.S. KUSTERMANN//MUENCHEN/DE"):
            self.assertEqual(self.name(text).name, "F.S. Kustermann")
        self.assertEqual(self.name("Kartenzahlung H&M//MUENCHEN/DE").name, "H&M")
        first, second = name_payees(["HOFLADEN MEIER Eier Januar", "HOFLADEN MEIER Kartoffeln"])
        self.assertEqual(first, second)

    def test_shop_behind_the_provider(self):
        self.assertEqual(self.name("PayPal Europe Ihr Einkauf bei Klangwerk Shop").match, "klangwerk shop")

    def test_merchant_instead_of_the_payment_provider(self):
        for text, name in {
            "SEPA Lastschrifteinzug von Klarna Bank AB / Purchase at Klangwerk RTE-1234567 "
            "Gläubiger-ID SE00ZZZ000 Mand-ID AB12": "Klangwerk",
            "Lastschrift KLARNA BANK AB (PUBL) Zahlung an Hofladen GmbH & Co KG. Rechnung 1": "Hofladen",
            "Kartenzahlung / SumUp.Cafe Beispiel//Muenchen/DE 24-01-2026 T13:55:21": "Cafe Beispiel",
            "Kartenzahlung SUMUP *BLUMEN ARNOLD MUNCHEN": "Blumen Arnold",
            "Kartenzahlung / Zettle..Pinsa Beispiel//Muenchen/DE": "Pinsa Beispiel",
            "PayPal (Europe) S.a r.l. et Cie, S.C.A. / 104 PP.50.PP. KLANGWERK, 104 PAYPAL": "Klangwerk",
        }.items():
            payee = self.name(text)
            self.assertEqual((payee.name, payee.unclear), (name, False), text)

    def test_a_city_is_not_a_payee(self):
        self.assertEqual(self.name("Kartenzahlung / 729HOFLADEN//MUNCHEN/DE 23-01-2026").name, "Hofladen")
        self.assertEqual(self.name("Kartenzahlung MUNCHEN 4711 BLUMEN ARNOLD").name, "Blumen Arnold")
        self.assertEqual(self.name("Lastschrift STADTWERKE MÜNCHEN Strom").name, "Stadtwerke München")
        # A city that is not in the list, known from other card payments.
        names = name_payees(["Kartenzahlung Kuh Bar//Musterstadt/DE", "Kartenzahlung MUSTERSTADT 12 KIOSK"])
        self.assertEqual([p.name for p in names], ["Kuh Bar", "Kiosk"])

    def test_payments_without_a_printed_shop_stay_separate(self):
        texts = [
            "Lastschrift Klarna Bank AB (publ) / 8412345678 Gläubiger-ID SE00ZZZ000",
            "Lastschrift Klarna Bank AB (publ) / 8499999999 SE00ZZZ000",
            "Kartenzahlung / SumUp//Muenchen/DE 24-01-2026T13:55:21 Kartennr. 1",
        ]
        payees = name_payees(texts)
        self.assertEqual(payees[0].name, "Unknown shop via Klarna, 8412345678")
        self.assertEqual(len({p.match for p in payees}), 3)
        for text, payee in zip(texts, payees):
            self.assertTrue(payee.unclear)
            self.assertIn(f" {payee.match} ", f" {loosen(normalize(text))} ")

    def test_transfer_service(self):
        text = "SEPA Überweisung an TransferWise Europe SA IBAN BE00 0000 0000 0000 BIC TRWIBEB1XXX P1234567 Miete"
        payee = self.name(text)
        self.assertEqual((payee.name, payee.unclear), ("Unknown recipient via Wise, P1234567", True))
        self.assertIn(f" {payee.match} ", f" {loosen(normalize(text))} ")

    def test_shop_behind_an_account_number(self):
        text = "Überweisung an Klarna Bank AB IBAN SE00 0000 0000 0000 0000 0000 BIC NDEASESSXXX KLANGWERK 1234"
        self.assertEqual(self.name(text).name, "Klangwerk")

    def test_cash_is_not_a_payment_to_the_bank(self):
        for text in ("Bargeldauszahlung GAA Deutsche Bank//MUENCHEN/DE 01-07-2023",
                     "Deutsche Bank GA NR00001234 BLZ00000000 0 01.07/12.00UHR MUENCHEN"):
            self.assertEqual((self.name(text).name, self.name(text).unclear), ("Cash withdrawal", False))
            rules = RuleSet.from_files(PUBLIC_RULES)
            self.assertEqual(rules.classify(text, -50).category, "ATM Withdrawal")

    def test_rules_that_name_no_payee(self):
        for match in ("klarna bank", "munchen", "sumup", "paypal europe"):
            self.assertTrue(is_no_payee(match), match)
        for match in ("stadtwerke münchen", "klarna bank ab publ 8412345678", "klangwerk"):
            self.assertFalse(is_no_payee(match), match)

    def test_no_name(self):
        self.assertEqual(self.name("Lastschrift 123456"), UNNAMED)
        self.assertEqual(self.name(""), UNNAMED)


class PrivateRulesTests(unittest.TestCase):
    PUBLIC = json.loads(PUBLIC_RULES.read_text(encoding="utf-8"))

    def rules(self, **private):
        return RuleSet.from_dicts(self.PUBLIC, {"version": 1, "merchants": [], **private})

    def category(self, rules, text, amount=-10):
        return rules.classify(text, amount).category

    def test_payee_matches_whole_words_only(self):
        rules = self.rules(payees=[{"name": "M. Huber", "match": "m huber", "category": "Dining"}])
        self.assertEqual(self.category(rules, "Überweisung M. Huber"), "Dining")
        self.assertEqual(self.category(rules, "Überweisung Tim Huber"), "Other")

    def test_payee_wins_over_public_rule_and_keeps_to_its_direction(self):
        rules = self.rules(payees=[{"match": "edeka", "category": "Dining", "direction": "expense"}])
        self.assertEqual(self.category(rules, "EDEKA CENTER"), "Dining")
        self.assertNotEqual(self.category(rules, "EDEKA CENTER", 10), "Dining")

    def test_new_and_renamed_categories(self):
        rules = self.rules(
            categories=[{"name": "Pets"}, {"name": "Food", "replaces": "Groceries"}],
            payees=[{"match": "tierarzt voss", "category": "Pets"}],
            merchants=[["Groceries", "any", ["hofladen"]]],
        )
        self.assertEqual(self.category(rules, "TIERARZT VOSS"), "Pets")
        self.assertEqual(self.category(rules, "EDEKA CENTER"), "Food")
        self.assertEqual(self.category(rules, "HOFLADEN MEIER"), "Food")
        self.assertNotIn("Groceries", rules.categories)

    def test_invalid_entries_are_explained(self):
        for private in (
            {"categories": [{"name": ""}]},
            {"categories": [{"name": "Other"}]},
            {"categories": [{"name": "Pets"}, {"name": "Pets"}]},
            {"categories": [{"name": "Food", "replaces": "Nothing"}]},
            {"categories": [{"name": "Dining", "replaces": "Groceries"}]},
            {"payees": [{"match": "", "category": "Dining"}]},
            {"payees": [{"match": "a", "category": "Nothing"}]},
        ):
            with self.subTest(private), self.assertRaises(RuleConfigError):
                self.rules(**private)


def table_page(*rows):
    """One PDF page from (text, amount) rows, amounts right-aligned."""
    page, y = [], 790
    for text, amount in rows:
        page.append(example_statements._text(50, y, text))
        if amount:
            page.append(example_statements._amount(y, amount))
        y -= 15
    return page


class OlderLayoutTests(unittest.TestCase):
    """Layouts used before Deutsche Bank and Postbank shared one in 2023."""

    def read(self, *pages):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "statement.pdf"
            example_statements.write_pdf(path, list(pages))
            return quiet(statement_store.read_statement, path)

    def test_postbank(self):
        header = ("Auszug Jahr Seite von IBAN Alter Kontostand", None)
        table = ("Buchung/Wert Vorgang/Buchungsinformation Soll Haben", None)
        record = self.read(
            table_page(
                ("Kontoauszug: Postbank Giro plus vom 31.12.2022 bis 31.01.2023", None),
                header, ("001 2023 1 2 DE00 0000 0000 0000 0000 00", "EUR + 1.000,00"), table,
                ("30.12./02.01. Gutschrift", "+ 980,00"), ("Arbeitgeber Beispiel", None),
                ("03.01./03.01. Kartenzahlung", "- 20,50"), ("SumUp.Cafe Beispiel//Muenchen/DE", None),
            ),
            table_page(
                header, ("001 2023 2 2 DE00 0000 0000 0000 0000 00", "EUR + 1.000,00"), table,
                ("04.01./04.01. SEPA Lastschrift", "- 59,50"), ("Stadtwerke Musterstadt", None),
                ("Kontonummer BLZ Summe Zahlungseingänge", None), ("000 000 000 370 110 00", "EUR + 980,00"),
                ("Zinssatz für geduldete Überziehung Anlage Neuer Kontostand", None),
                ("10,40 % 1", "EUR + 1.900,00"),
            ),
        )
        self.assertEqual(record["bank"], "Postbank (until 2023)")
        self.assertEqual((record["year"], record["month"], record["balance"]), (2023, 1, "ok"))
        self.assertEqual(record["transactions"], [
            ["30.12.2022", "Gutschrift Arbeitgeber Beispiel", 980.0],
            ["03.01.2023", "Kartenzahlung SumUp.Cafe Beispiel//Muenchen/DE", -20.5],
            ["04.01.2023", "SEPA Lastschrift Stadtwerke Musterstadt", -59.5],
        ])

    def test_deutsche_bank_with_the_bic_in_the_page_header(self):
        header = ("Auszug Seite IBAN BIC (SWIFT) Alter Saldo per 30.09.2021", None)
        table = ("Buchung Valuta Vorgang Soll Haben", None)
        record = self.read(
            table_page(
                ("Deutsche Bank", None), ("Kontoauszug vom 30.09.2021 bis 29.10.2021", None),
                header, ("1 1/2 DE00 0000 0000 0000 0000 00 DEUTDEDBXXX", "EUR + 100,00"), table,
                ("21.10. 21.10. Übertrag (Überweisung) von", "+ 1.000,00"), ("2021 2021 M. Beispiel", None),
                ("22.10. 22.10. Kartenzahlung", "- 10,00"), ("2021 2021 HOFLADEN//Musterstadt/DE", None),
            ),
            table_page(
                ("Auszug Seite IBAN BIC (SWIFT)", None), ("1 2/2 DE00 0000 0000 0000 0000 00 DEUTDEDBXXX", None),
                table, ("25.10. 25.10. Kartenzahlung", "- 5,00"), ("2021 2021 KIOSK//Musterstadt/DE", None),
                ("Neuer Saldo", "EUR + 1.085,00"),
            ),
        )
        self.assertEqual(record["balance"], "ok")
        self.assertEqual([row[2] for row in record["transactions"]], [1000.0, -10.0, -5.0])

    def unknown(self, closing):
        return self.read(table_page(
            ("Beispielbank", None), ("Kontoauszug vom 01.03.2022 bis 31.03.2022", None),
            ("Alter Kontostand", "100,00"), ("Datum Text Betrag", None),
            ("02.03.2022 Kiosk Beispiel", "10,00-"), ("05.03.2022 Gutschrift", "50,00+"),
            ("Neuer Kontostand", closing),
        ))

    def test_unknown_layout_counts_only_when_the_balances_match(self):
        self.assertEqual([row[2] for row in self.unknown("140,00")["transactions"]], [-10.0, 50.0])
        with self.assertRaises(StatementError) as caught:
            self.unknown("141,00")
        self.assertEqual(caught.exception.label, "No payments found")


class UnreadPdfTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "statement.pdf"

    def test_second_library_takes_over(self):
        payments = [(date(2026, 7, 5), "KIOSK", "Kartenzahlung", -10.0), (date(2026, 7, 9), "HOFLADEN", "Kartenzahlung", -5.0)]
        example_statements.write_pdf(self.path, example_statements._ing_pages(7, payments, 100, 85))
        unreadable = [[bank_parsers.Line.from_text("(cid:12)(cid:7) (cid:3)")]]
        with mock.patch.object(bank_parsers, "read_pdf_lines", return_value=unreadable):
            record = quiet(statement_store.read_statement, self.path)
        self.assertEqual((record["bank"], record["balance"], len(record["transactions"])), ("ING", "ok", 2))

    def test_wrong_character_codes_are_repaired(self):
        """The fault of Deutsche Bank statements until July 2023, rebuilt."""
        example_statements.write_pdf(self.path, [table_page(
            ("Deutsche Bank AG", None), ("Kontoauszug vom 01.07.2023 bis 31.07.2023", None),
            ("Auszug Seite von IBAN Alter Saldo per 30.06.2023", None),
            ("7 1 10 DE00 0000 0000 0000 0000 00", "EUR + 1.000,00"),
            ("Buchung Valuta Vorgang Soll Haben", None),
            ("03.07. 03.07. SEPA Lastschrifteinzug von", "- 45,67"), ("2023 2023 HOFLADEN Meier", None),
            ("Verwendungszweck/ Kundenreferenz", None), ("RCUR Wiederholungslastschrift", None),
            ("18.07. 19.07. Kartenzahlung", "- 2,98"), ("2023 2023 KIOSK//Musterstadt/DE", None),
            ("Neuer Saldo", "EUR + 951,35"),
        )])
        right = set("ABCINabcdefgikmnoprstuvwxyzÜä023")
        stored = {
            code: chr(code) if chr(code) in right else bank_parsers.wrong_code(chr(code)) for code in range(33, 123)
        }
        entries = "\n".join(f"<{code:02X}> <{ord(ch):04X}>" for code, ch in stored.items())
        cmap = (
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "1 begincodespacerange <00> <FF> endcodespacerange\n"
            f"{len(stored)} beginbfchar\n{entries}\nendbfchar\nendcmap end end"
        ).encode()

        real_open = bank_parsers.pdfplumber.open

        def open_with_fault(path):
            pdf = real_open(path)
            get_font = pdf.rsrcmgr.get_font

            def faulty(objid, spec):
                stream = PDFStream({}, cmap)
                return get_font(objid, {**spec, "ToUnicode": stream})

            pdf.rsrcmgr.get_font = faulty
            return pdf

        with mock.patch.object(bank_parsers.pdfplumber, "open", open_with_fault):
            with real_open(self.path) as plain, open_with_fault(self.path) as faulty:
                self.assertIn("Kontoauszug vom 01.07.2023", plain.pages[0].extract_text())
                self.assertIn("hontoauszug vom 0NK0TK2023 bis 3NK0TK2023", faulty.pages[0].extract_text())
                self.assertIn("oCro tiederÜoäungsäastscÜrift", faulty.pages[0].extract_text())
            record = quiet(statement_store.read_statement, self.path)
            self.assertIn("46:K", statement_store.masked_layout(self.path, "Test"))
        self.assertEqual((record["year"], record["month"], record["balance"]), (2023, 7, "ok"))
        self.assertEqual([row[0::2] for row in record["transactions"]], [["03.07.2023", -45.67], ["18.07.2023", -2.98]])
        self.assertIn("HOFLADEN Meier", record["transactions"][0][1])

    def gapped(self, gap, *rows):
        """A page on which '11', '31', 'SEPA' and 'Kartenzahlung' fall apart, as TJ text."""
        page, y = [], 790
        for text, amount in rows:
            for x, part in ((56, text), (440, amount)):
                for whole in ("11", "31", "SEPA", "Kartenzahlung"):
                    part = (part or "").replace(whole, f"{whole[:-1]}) {gap} ({whole[-1]}")
                page.append(f"BT /F1 9 Tf {x} {y} Td [({part})] TJ ET")
            y -= 13
        example_statements.write_pdf(self.path, [page])
        return quiet(statement_store.read_statement, self.path)

    def test_numbers_and_words_that_fall_apart(self):
        # A real gap, and a space that the next character is moved back over.
        for gap in ("-250", "( ) 300"):
            with self.subTest(gap=gap):
                september = self.gapped(
                    gap, ("Deutsche Bank AG", None), ("Kontoauszug vom 31.08.2024 bis 30.09.2024", None),
                    ("Auszug Seite von IBAN Alter Saldo per 31.08.2024", None),
                    ("9 1 10 DE00 0000 0000 0000 0000 00", "EUR + 1.000,00"),
                    ("Buchung Valuta Vorgang Soll Haben", None),
                    ("11.09. 11.09. SEPA Lastschrifteinzug von", "- 20,11"), ("2024 2024 HOFLADEN Meier", None),
                    ("18.09. 19.09. Kartenzahlung", "- 111,09"), ("2024 2024 KIOSK//Musterstadt/DE", None),
                    ("Neuer Saldo", "EUR + 868,80"),
                )
                self.assertEqual(september["period"], ["2024-09-01", "2024-09-30"])
                self.assertEqual((september["balance"], september["report"]), ("ok", None))
                self.assertEqual(
                    [row[0::2] for row in september["transactions"]], [["11.09.2024", -20.11], ["18.09.2024", -111.09]]
                )
                texts = [row[1] for row in september["transactions"]]
                self.assertIn("SEPA Lastschrifteinzug von HOFLADEN Meier", texts[0])
                self.assertIn("Kartenzahlung KIOSK", texts[1])

    def test_month_that_begins_on_the_last_day_of_the_month_before(self):
        """August 2024 ended on a Saturday: its statement ends on 30.08."""
        def rows(*payments):
            return [[f"{day}.2024", f"Kartenzahlung {name}", amount] for day, name, amount in payments]

        august = rows(("05.08", "KIOSK", -5.0), ("20.08", "KIOSK", -6.0))
        september = rows(("31.08", "BAHN", -9.0), ("05.09", "KIOSK", -7.0), ("20.09", "KIOSK", -8.0))
        base = {"format": 1, "path": None, "bank": "Deutsche Bank", "year": 2024, "balance": "ok",
                "opening": 0, "closing": 0, "difference": None}
        periods = {
            "read correctly": (9, ["2024-09-01", "2024-09-30"]),
            "only the first date read": (8, None),
            "'3 1.08.' read as '1.08.'": (9, ["2024-08-01", "2024-09-30"]),
        }
        for name, (month, period) in periods.items():
            for known in (["2024-08-01", "2024-08-30"], None):
                with self.subTest(name, august=known):
                    folder = self.path.parent / f"{month}{period}{known}"
                    # As an earlier version of the app has stored them.
                    for id_, m, p, payments in (("aug", 8, known, august), ("sep", month, period, september)):
                        statement_store.write_json(folder / "statements" / f"{id_}.json", {
                            **base, "id": id_, "name": f"{id_}.pdf", "month": m, "period": p,
                            "added": f"2026-12-30T10:00:0{m}", "transactions": payments})
                    ledger = insights.build_ledger(StatementStore(folder), RuleSet.from_files(PUBLIC_RULES))
                    self.assertEqual((set(ledger.used), ledger.not_used), ({"aug", "sep"}, {}))
                    self.assertEqual(ledger.partial, [])
                    self.assertEqual(ledger.transactions["Amount"].sum(), -35.0)

    def test_month_that_ends_on_a_weekend_is_complete(self):
        for end, expected in (("2024-08-30", []), ("2024-08-29", [((2024, 8), "Deutsche Bank", 29, 31)])):
            with self.subTest(end):
                store = StatementStore(self.path.parent / end)
                for month, period, day in ((8, ["2024-08-01", end], "20.08.2024"), (9, ["2024-09-01", "2024-09-30"], "01.09.2024")):
                    store.restore({"format": 1, "id": f"m{month}", "name": f"{month}.pdf", "path": None, "bank": "Deutsche Bank",
                                   "month": month, "year": 2024, "period": period, "added": "2026-12-30T10:00:00", "balance": "ok",
                                   "opening": 0, "closing": 0, "difference": None, "transactions": [[day, "KIOSK", -5.0]]})
                ledger = insights.build_ledger(store, RuleSet.from_files(PUBLIC_RULES))
                self.assertEqual((ledger.partial, ledger.not_used), (expected, {}))

    def test_period_in_the_header(self):
        for header in ("vom 31.12.2023 bis 31.01.2024", "vom 3 1.12.2023 b is 3 1.0 1.2024", "vom31.12.2023bis31.01.2024",
                       "vom 31.12.2023 Kontoinhaber 31.01.2024"):
            with self.subTest(header), mock.patch("annual_review.get_pdf_header_text", return_value=f"Kontoauszug {header}\nAuszug 1"):
                self.assertEqual(statement_date_range("x.pdf"), (date(2023, 12, 31), date(2024, 1, 31)))

    def test_each_pdf_is_read_once(self):
        paths = write_examples(self.path.parent / "pdf")[:2]
        with mock.patch.object(bank_parsers, "without_false_spaces", wraps=bank_parsers.without_false_spaces) as read:
            records = [quiet(statement_store.read_statement, path) for path in paths]
        with bank_parsers.open_pdf(paths[0]) as first, bank_parsers.open_pdf(paths[1]) as second:
            self.assertEqual(read.call_count, len(first.pages) + len(second.pages))
        self.assertEqual([record["month"] for record in records], [1, 2])
        # A file that has changed under the same name is read again.
        paths[0].write_bytes(paths[1].read_bytes())
        self.assertEqual(quiet(statement_store.read_statement, paths[0])["month"], 2)

    def test_gaps_that_separate_two_numbers_stay(self):
        for text in ("Rechnung 12 5,00", "Haus 5 - 12 5,00", "Nr 1 5,00 S", "2024 2024 REWE", "Filiale 3 1.234,56"):
            line = bank_parsers.Line.from_text(text)
            self.assertEqual((bank_parsers.close_gaps(text), bank_parsers.close_line_gaps(line).text), (text, text))
        line = bank_parsers.close_line_gaps(bank_parsers.Line.from_text("0 1.1 1. 01.1 1. SE PA - 1 1 1,0 9"))
        self.assertEqual(line.text, "01.11. 01.11. SEPA - 111,09")

    def test_statement_read_by_an_older_version_is_replaced(self):
        path = write_examples(self.path.parent / "pdf")[2]
        store = StatementStore(self.path.parent / "data")
        record = quiet(store.add, path)
        self.assertIn("Reason: Balance does not match", record["report"])
        with self.assertRaises(DuplicateStatement):
            quiet(store.add, path)
        store.restore({**{k: v for k, v in record.items() if k != "reader"}, "transactions": record["transactions"][:2]})
        self.assertEqual(quiet(store.add, path)["transactions"], record["transactions"])
        self.assertEqual(len(store.records), 1)

    def test_glyph_positions_as_codes_and_fonts_without_the_fault(self):
        text = "Kontoauszug vom 01.07.2023 Valuta"
        stored = {ord(ch) - 29: bank_parsers.wrong_code(ch) if ch in "K.17V" else ch for ch in text if ch != " "}
        repaired = bank_parsers.repair_character_map(stored)
        self.assertEqual("".join(repaired[ord(ch) - 29] for ch in text if ch != " "), text.replace(" ", ""))
        self.assertIsNone(bank_parsers.repair_character_map({ord(ch): ch for ch in "Kontoauszug"}))
        # Codes in the order of first use say nothing about the character.
        self.assertIsNone(bank_parsers.repair_character_map(dict(enumerate("hontausz0NKT23", start=1))))

    def test_both_libraries_see_the_same_text(self):
        for path in write_examples(self.path.parent)[:2]:
            first, second = bank_parsers.read_pdf_lines(path), bank_parsers.read_pdf_lines_again(path)
            self.assertEqual([[l.text for l in p] for p in first], [[l.text for l in p] for p in second])

    def test_description_of_a_pdf_hides_names_and_numbers(self):
        example_statements.write_pdf(self.path, [table_page(
            ("Kontoauszug vom 01.07.2023 bis 31.07.2023", None), ("Kontoinhaber: Erika Beispiel", None),
            ("03.07. 03.07. Kartenzahlung", "- 12,34"),
        )])
        text = statement_store.masked_layout(self.path, "No payments found")
        self.assertIn("Kontoauszug vom 00.00.0000 bis 00.00.0000", text)
        self.assertIn("Kontoinhaber: Xxxxx Xxxxxxxx", text)
        self.assertIn("00.00. 00.00. Kartenzahlung - 00,00", text)


class ExampleCase(unittest.TestCase):
    """Reads the example statements once for all tests of a class."""

    @classmethod
    def setUpClass(cls):
        shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(shared.cleanup)
        folder = Path(shared.name)
        cls.pdfs = write_examples(folder / "pdf")
        store = StatementStore(folder / "data")
        cls.errors = []
        for path in cls.pdfs:
            try:
                quiet(store.add, path)
            except StatementError as error:
                cls.errors.append(error)
        cls.records = store.records

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.workspace = Workspace(self.folder / "data", PUBLIC_RULES, today=lambda: EXAMPLE_TODAY)
        for record in self.records.values():
            self.workspace.store.restore(record)

    def payee(self, name):
        return next(p for p in self.workspace.payees()["payees"] if p["name"] == name)

    def saved_rules(self):
        return json.loads(self.workspace.private_rules_file.read_text(encoding="utf-8"))


class StatementTests(ExampleCase):
    def test_scan_and_balance_difference(self):
        self.assertEqual([error.label for error in self.errors], ["Scan, no text inside"])
        self.assertEqual(len(self.records), 10)
        states = {r["month"]: (r["balance"], r["difference"]) for r in self.records.values()}
        self.assertEqual(states.pop(3), ("mismatch", 12.9))
        self.assertEqual(set(states.values()), {("ok", None)})

    def test_statements_are_there_after_a_restart(self):
        again = StatementStore(self.folder / "data")
        self.assertEqual(again.records, self.workspace.store.records)
        self.assertEqual(again.unreadable, [])

    def test_damaged_file_is_reported_and_kept(self):
        broken = self.folder / "data" / "statements" / "broken.json"
        broken.write_text("{", encoding="utf-8")
        with self.assertLogs(level="WARNING"):
            again = StatementStore(self.folder / "data")
        self.assertEqual((len(again.records), again.unreadable), (10, ["broken.json"]))
        self.assertTrue(broken.exists())

    def test_same_file_twice(self):
        with self.assertRaises(DuplicateStatement):
            quiet(self.workspace.store.add, self.pdfs[0])

    def test_same_month_from_two_files_is_counted_once(self):
        before = self.workspace.view("Year", None)["spending"]
        first = next(iter(self.records.values()))
        self.workspace.store.restore(
            {**first, "id": "copy", "name": "copy.pdf", "added": "2027-01-01T00:00:00"}
        )
        self.assertEqual(self.workspace.view("Year", None)["spending"], before)
        rows = self.workspace.statements()["rows"]
        self.assertEqual(sum(bool(row["not_used"]) for row in rows), 1)

    def test_not_a_pdf(self):
        path = self.folder / "wrong.pdf"
        path.write_text("no PDF")
        with self.assertRaises(StatementError) as caught:
            quiet(self.workspace.store.add, path)
        self.assertEqual(caught.exception.label, "Could not be read")


class InsightTests(ExampleCase):
    def test_month_figures_equal_the_payments(self):
        view = self.workspace.view("Month", "2026-11")
        record = next(r for r in self.records.values() if r["month"] == 11)
        amounts = [a for _, text, a in record["transactions"] if "EIGENES KONTO" not in text]
        spending = -sum(a for a in amounts if a < 0)
        self.assertEqual(view["income"], insights.eur(sum(a for a in amounts if a > 0)))
        self.assertEqual(view["spending"], insights.eur(spending))
        self.assertEqual(view["title"], f"Savings in November: {insights.whole_eur(sum(amounts))}")
        self.assertAlmostEqual(sum(c["sum"] for c in view["categories"]), spending, 2)
        self.assertEqual(sum(part["percent"] for part in view["parts"]), 100)

    def test_months_add_up_to_the_year(self):
        def spending(span, month):
            return sum(part["sum"] for part in self.workspace.view(span, month)["parts"][:2])

        year = spending("Year", None)
        months = [f"2026-{m:02d}" for m in range(1, 12) if m != 6]
        self.assertAlmostEqual(sum(spending("Month", m) for m in months), year, 2)
        self.assertAlmostEqual(sum(spending("Quarter", months[i]) for i in (0, 3, 5, 8)), year, 2)

    def test_type_of_a_category(self):
        types = {c["name"]: c["type"] for c in self.workspace.view("Month", "2026-11")["categories"]}
        self.assertEqual((types["Housing"], types["Groceries"], types["No category"]), ("fixed", "flexible", None))

    def test_year_tiles_and_alerts(self):
        view = self.workspace.view("Year", None)
        states = [tile["state"] for tile in view["tiles"]]
        self.assertEqual(states, ["covered"] * 5 + ["missing"] + ["covered"] * 5 + ["not_due"])
        self.assertEqual([alert["kind"] for alert in view["alerts"]], ["missing", "balance", "payees"])
        self.assertIn("June is not included", view["subtitle"])

    def test_periods_and_arrows(self):
        def view(span, month):
            found = self.workspace.view(span, month)
            return found["label"], found["previous"], found["next"]

        self.assertEqual(view("Month", None), ("November 2026", "2026-10", None))
        self.assertEqual(view("Month", "2026-05"), ("May 2026", "2026-04", "2026-06"))
        self.assertEqual(view("Quarter", "2026-11"), ("Q4 2026, October to December", "2026-09", None))
        self.assertEqual(view("Quarter", "2026-05"), ("Q2 2026, April to June", "2026-03", "2026-09"))
        self.assertEqual(view("Year", "2026-02"), ("2026", None, None))
        self.assertFalse(self.workspace.view("Month", "2026-06")["has_data"])

    def test_arrows_cross_the_year(self):
        november = next(r for r in self.records.values() if r["month"] == 11)
        payments = [[day.replace("2026", "2025"), text, a] for day, text, a in november["transactions"]]
        self.workspace.store.restore({**november, "id": "old", "year": 2025, "transactions": payments})
        self.assertEqual(self.workspace.view("Month", "2026-01")["previous"], "2025-12")
        self.assertEqual(self.workspace.view("Year", "2026-01")["previous"], "2025-11")
        self.assertEqual(self.workspace.statements()["missing"][0]["month"], "2025-12")

    def test_spending_above_income(self):
        record = {**next(iter(self.records.values())), "transactions": [["05.01.2026", "HOFLADEN MEIER", -50.0]]}
        workspace = Workspace(self.folder / "other", PUBLIC_RULES, today=lambda: date(2026, 2, 5))
        workspace.store.restore(record)
        view = workspace.view("Month", None)
        self.assertEqual(view["title"], "Spending above income in January: €50")
        self.assertEqual([part["percent"] for part in view["parts"]], [None, None, None])

    def test_nothing_added_yet(self):
        workspace = Workspace(self.folder / "empty", PUBLIC_RULES)
        self.assertIsNone(workspace.view("Year", None))
        self.assertEqual(workspace.statements(), {"rows": [], "missing": [], "accounts": [], "without_account": []})
        self.assertEqual(workspace.payees()["payees"], [])


GIRO, SAVINGS, SECOND = "DE00100000000000001111", "DE00200000000000002222", "DE00100000000000003333"


class AccountTests(unittest.TestCase):
    """Statements of several accounts. All payments are made up."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.workspace = Workspace(self.folder / "data", PUBLIC_RULES, today=lambda: date(2026, 4, 3))

    def add(self, name, month, payments, account=GIRO, bank="ING", opening=None, closing=None, **more):
        last = (date(2026, month + 1, 1) - timedelta(days=1)).day
        record = {
            "format": 1, "reader": statement_store.READER_VERSION, "id": name, "name": f"{name}.pdf", "path": None,
            "bank": bank, "account": account, "month": month, "year": 2026,
            "period": [f"2026-{month:02d}-01", f"2026-{month:02d}-{last}"], "added": "2026-04-01T00:00:00",
            "balance": "ok", "opening": opening, "closing": closing, "difference": None, "report": None,
            "transactions": [[f"{day:02d}.{month:02d}.2026", text, amount] for day, text, amount in payments], **more,
        }
        if account == "not stored":
            del record["account"]
        self.workspace.store.restore(record)
        return record

    def figures(self, month="2026-03", span="Month"):
        view = self.workspace.view(span, month)
        return view["income"], insights.eur(sum(category["sum"] for category in view["categories"]))

    def missing(self):
        return [(m["month"], m["account"]) for m in self.workspace.statements()["missing"]]

    def test_account_in_the_letterhead(self):
        def account(*texts):
            return bank_parsers.find_account([[bank_parsers.Line.from_text(text) for text in texts]])

        row = "02.03. 02.03. Überweisung IBAN DE11 1111 1111 1111 1111 11 - 5,00"
        self.assertEqual(account("Auszug Seite von IBAN Alter Saldo", "3 1 2 DE00 1000 0000 0000 0011 11 EUR + 13,16", row), GIRO)
        self.assertEqual(account("Kontonummer 0000001111 / IBAN DE00100000000000001111", row), GIRO)
        self.assertEqual(account("USt-IdNr. DE123456789", "Extra-Konto Nummer 0000001111"), "0000001111")
        self.assertEqual(account("Konto-Nr.: 1111 00"), "0000111100")
        self.assertIsNone(account("Kontoauszug Nummer 011 / 2026 vom 01.03.2026", row))

    def test_two_accounts_read_from_pdfs(self):
        payments = {GIRO: [(date(2026, 11, 3), "EDEKA", "Einkauf", -20.0)], SAVINGS: [(date(2026, 11, 4), "LIDL", "Einkauf", -5.0)]}
        for iban, rows in payments.items():
            pages = example_statements._ing_pages(11, rows, 100, 100 + rows[0][3])
            pages = [[text.replace("Girokonto Nummer 0000000000", f"IBAN {iban}") for text in page] for page in pages]
            example_statements.write_pdf(self.folder / f"{iban}.pdf", pages)
            record = quiet(self.workspace.store.add, self.folder / f"{iban}.pdf")
            self.assertEqual((record["account"], record["balance"]), (iban, "ok"))
        self.assertEqual(self.figures("2026-11"), ("€0.00", "€25.00"))

    def test_same_month_of_two_accounts_is_added_together(self):
        self.add("a", 3, [(1, "GEHALT BEISPIEL GMBH", 3000.0), (5, "EDEKA", -100.0)])
        self.assertEqual(self.workspace.view("Month", None)["accounts"], [])
        self.add("b", 3, [(6, "LIDL", -40.0)], account=SAVINGS)
        self.add("c", 3, [(7, "ALDI", -2.0)], account=SECOND)
        self.assertEqual(self.figures(), ("€3,000.00", "€142.00"))
        self.assertEqual(self.workspace.view("Month", None)["accounts"], ["ING ··1111", "ING ··2222", "ING ··3333"])
        self.assertFalse(any(row["not_used"] for row in self.workspace.statements()["rows"]))

    def test_one_account_is_still_counted_once(self):
        payments = [(5, "EDEKA", -100.0)]
        self.add("a", 3, payments)
        self.add("copy", 3, payments)
        self.add("number only", 3, payments, account="0000001111")
        self.assertEqual(self.figures(), ("€0.00", "€100.00"))
        self.assertEqual(self.workspace.statements()["accounts"], [])

    def test_transfer_to_the_own_iban_is_not_spending(self):
        self.add("a", 3, [(5, "EDEKA", -100.0), (30, f"Überweisung an M. Muster IBAN {SAVINGS[:4]} {SAVINGS[4:]}", -500.0)])
        self.assertEqual(self.figures(), ("€0.00", "€600.00"))
        self.add("b", 3, [(31, "Gutschrift M. Muster", 500.0)], account=SAVINGS)
        self.assertEqual(self.figures(), ("€0.00", "€100.00"))
        self.assertIn("1 transfer between own accounts and deposits, €500.00", self.workspace.view("Month", None)["neutral"])
        transfers = next(c for c in self.workspace.payees()["categories"] if c["name"] == "Transfers")
        self.assertEqual(transfers["amount"], "€500.00")

    def test_transfer_that_arrives_in_the_next_month(self):
        self.add("a", 2, [(27, "Dauerauftrag Max Mustermann Miete", -400.0)])
        self.add("b", 3, [(2, "Gutschrift Max Mustermann Miete", 400.0), (3, "HAUSVERWALTUNG LINDENHOF", -380.0)], account=SAVINGS)
        self.assertEqual(self.figures("2026-02"), ("€0.00", "€0.00"))
        self.assertEqual(self.figures("2026-03"), ("€0.00", "€380.00"))

    def test_one_side_is_called_a_transfer(self):
        self.add("a", 3, [(5, "Umbuchung Sparen", -300.0)])
        self.add("b", 3, [(5, "Gutschrift Muster", 300.0)], account=SAVINGS)
        self.assertEqual(self.figures(), ("€0.00", "€0.00"))

    def test_the_same_amount_alone_is_no_transfer(self):
        self.add("a", 3, [(5, "Kartenzahlung EDEKA", -50.0), (6, "Überweisung Erika Huber", -70.0),
                          (7, "Kartenzahlung Hofladen Meier", -20.0), (8, "Überweisung Max Mustermann", -90.0)])
        self.add("b", 3, [(6, "Gutschrift Tim Voss", 50.0), (7, "Gutschrift Anna Weber", 70.0),
                          (8, "Gutschrift Hofladen Meier", 20.0), (20, "Gutschrift Max Mustermann", 90.0)], account=SAVINGS)
        self.assertEqual(self.figures(), ("€230.00", "€230.00"))

    def test_transfer_with_a_third_account_is_not_paired(self):
        self.add("a", 3, [(5, f"Überweisung Max Mustermann IBAN {SECOND}", -90.0)])
        self.add("b", 3, [(6, "Gutschrift Max Mustermann", 90.0)], account=SAVINGS)
        self.add("c", 3, [(6, "EDEKA", -1.0)], account=SECOND)
        self.assertEqual(self.figures(), ("€90.00", "€1.00"))

    def test_a_chosen_category_wins_and_a_renamed_one_is_used(self):
        self.add("a", 3, [(5, "Überweisung Max Mustermann", -90.0)])
        self.add("b", 3, [(6, "Gutschrift Max Mustermann", 90.0)], account=SAVINGS)
        self.workspace.rename_category("Transfers", "Between my accounts")
        self.assertEqual({p["category"] for p in self.workspace.payees()["payees"]}, {"Between my accounts"})
        self.workspace.assign("expense|max mustermann", "Dining")
        self.assertEqual(self.figures(), ("€0.00", "€90.00"))
        quick = self.workspace.ledger.transactions
        fresh = Workspace(self.folder / "data", PUBLIC_RULES, today=self.workspace.today)
        pd.testing.assert_frame_equal(quick, fresh.ledger.transactions)

    def test_words_picked_for_a_payee_win_over_a_transfer(self):
        self.add("a", 3, [(5, "Überweisung Max Mustermann Haushalt", -90.0), (9, "Überweisung Max Mustermann Urlaub", -60.0)])
        self.add("b", 3, [(6, "Gutschrift Max Mustermann Haushalt", 90.0), (9, "Gutschrift Max Mustermann Urlaub", 60.0)], account=SAVINGS)
        self.assertEqual(self.figures(), ("€0.00", "€0.00"))
        self.workspace.assign_words("expense|max mustermann", ["Urlaub"], "Holidays", "Dining")
        self.assertEqual(self.figures(), ("€0.00", "€60.00"))
        self.workspace.undo()
        self.assertEqual(self.figures(), ("€0.00", "€0.00"))

    def test_missing_statement_of_one_account(self):
        for month in (1, 2, 3):
            self.add(f"a{month}", month, [(5, "EDEKA", -1.0)])
        self.add("b1", 1, [(5, "LIDL", -1.0)], account=SAVINGS, opening=10.0, closing=9.0)
        self.assertEqual(self.missing(), [("2026-02", "ING ··2222"), ("2026-03", "ING ··2222")])
        self.add("b3", 3, [(5, "LIDL", -1.0)], account=SAVINGS, opening=5.0, closing=4.0)
        self.assertEqual(self.missing(), [("2026-02", "ING ··2222")])
        alert = self.workspace.view("Month", "2026-02")["alerts"][0]
        self.assertEqual((alert["title"], alert["name"]), ("Missing statement: February, ING ··2222", "February"))
        # The balance did not change in February, so there was no statement.
        self.add("b3", 3, [(5, "LIDL", -1.0)], account=SAVINGS, opening=9.0, closing=8.0)
        self.assertEqual(self.missing(), [])

    def test_closed_account_is_not_missed(self):
        self.workspace.today = lambda: date(2026, 9, 3)
        for month in range(1, 9):
            self.add(f"a{month}", month, [(5, "EDEKA", -1.0)])
        self.add("b", 4, [(5, "LIDL", -1.0)], account=SAVINGS)
        self.assertEqual(self.missing(), [])

    def test_statements_stored_without_their_account(self):
        self.add("old1", 1, [(5, "EDEKA", -1.0)], account="not stored", opening=10.0, closing=9.0)
        self.add("old2", 2, [(5, "EDEKA", -2.0)], account="not stored", opening=9.0, closing=7.0)
        self.assertEqual(self.workspace.statements()["without_account"], [])
        # The balance connects: the same account.
        self.add("new", 3, [(5, "EDEKA", -3.0)], opening=7.0, closing=4.0)
        self.assertEqual(self.workspace.statements()["accounts"], [])
        # It does not connect: another account, counted as well.
        self.add("other", 2, [(5, "LIDL", -40.0)], account=SECOND, opening=500.0, closing=460.0)
        self.assertEqual(self.figures("2026-02"), ("€0.00", "€42.00"))
        self.assertEqual(self.workspace.statements()["without_account"], ["Jan 2026", "Feb 2026"])

    def test_iban_is_not_sent_to_the_page(self):
        self.add("a", 3, [(5, "EDEKA", -1.0)])
        self.add("b", 3, [(5, "LIDL", -1.0)], account=SAVINGS)
        pages = [self.workspace.statements(), self.workspace.view("Year", None), self.workspace.statement_detail("a")]
        self.assertNotIn(GIRO, json.dumps(pages))


class CategoryChangeTests(ExampleCase):
    def test_assign_applies_to_all_months_and_can_be_undone(self):
        payee = self.payee("Hofladen Meier")
        self.assertTrue(payee["open"])
        self.workspace.assign(payee["key"], "Groceries")
        self.assertEqual(self.payee("Hofladen Meier")["category"], "Groceries")
        self.assertEqual(self.payee("Hofladen Meier")["count"], 10)
        self.workspace.undo()
        self.assertTrue(self.payee("Hofladen Meier")["open"])
        self.assertFalse(self.workspace.private_rules_file.exists())
        with self.assertRaises(ChangeError):
            self.workspace.undo()

    def test_quick_recalculation_equals_a_complete_one(self):
        workspace = self.workspace
        hofladen, edeka = self.payee("Hofladen Meier")["key"], self.payee("Edeka Center")["key"]
        merchants = {"version": 1, "merchants": [["Dining", "expense", ["lidl"]], ["Shopping", "any", ["edeka"]]]}
        rules_file = workspace.private_rules_file
        for name, change in {
            "assign": lambda: workspace.assign(hofladen, "Groceries"),
            "assign again": lambda: workspace.assign(hofladen, "Dining"),
            "replace a standard rule": lambda: workspace.assign(edeka, "Shopping"),
            "new category": lambda: workspace.assign(hofladen, "Farm shop", "flexible"),
            "type": lambda: workspace.set_category_type("Farm shop", "fixed"),
            "type of a standard category": lambda: workspace.set_category_type("Groceries", "neutral"),
            "rename": lambda: workspace.rename_category("Groceries", "Food"),
            "undo": workspace.undo,
            "unassign": lambda: workspace.unassign(edeka),
            "delete": lambda: workspace.delete_category("Farm shop"),
            "file changed by hand": lambda: rules_file.write_text(json.dumps(merchants), encoding="utf-8"),
            "order changed by hand": lambda: rules_file.write_text(json.dumps(
                {**merchants, "merchants": [["Shopping", "any", ["center"]], *merchants["merchants"][::-1]]}), encoding="utf-8"),
            "remove a statement": lambda: workspace.remove_statement(next(iter(workspace.store.records))),
        }.items():
            with self.subTest(name):
                workspace.payees()
                change()
                quick = workspace.ledger
                fresh = Workspace(self.folder / "data", PUBLIC_RULES, today=lambda: EXAMPLE_TODAY)
                pd.testing.assert_frame_equal(quick.transactions, fresh.ledger.transactions)
                self.assertEqual(workspace.payees(), fresh.payees())
                self.assertEqual(workspace.view("Year", None), fresh.view("Year", None))

    def test_words_picked_by_the_user_split_a_payee(self):
        """One name in three kinds of payments, which need three categories."""
        record = json.loads(json.dumps(next(iter(self.workspace.store.records.values()))))
        month = f"{record['month']:02d}.{record['year']}"
        record.update(id="one-name", transactions=[
            [f"01.{month}", "Dauerauftrag Alex Beispiel Miete Wohnung Nr. 12", -950.0],
            [f"02.{month}", "Überweisung Alex Beispiel Sparplan Depot 4711", -200.0],
            [f"03.{month}", "Überweisung ALEX BEISPIEL Sparplan-Depot 4712", -250.0],
            [f"04.{month}", "Überweisung Alex Beispiel Ausgleich Urlaub", -80.0],
            [f"05.{month}", "Gutschrift Alex Beispiel Sparplan Depot", 20.0],
            [f"06.{month}", "Kartenzahlung Lidl sagt Danke Depot", -30.0],
        ])
        workspace = self.workspace
        workspace.store.remove_all()
        workspace.store.restore(record)
        key = "expense|alex beispiel"
        self.assertEqual(self.payee("Alex Beispiel")["count"], 4)

        found = workspace.find_payments(key, ["Sparplan-Depot"])
        self.assertEqual((found["count"], found["name"], found["others"]), (2, "Sparplan-Depot", []))
        self.assertEqual(workspace.find_payments(key, ["Depot"])["others"], [{"name": "Lidl", "count": 1}])
        self.assertFalse(workspace.private_rules_file.exists())

        # An assigned name must not win against the picked words, which are shorter.
        workspace.assign(key, "Shopping")
        self.assertEqual(workspace.assign_words(key, ["Miete"], "Rent", "Housing")["key"], "expense|miete")
        workspace.assign_words(key, ["sparplan depot"], "", "Savings plan", "neutral")
        self.assertEqual(
            {(p["name"], p["direction"]): (p["category"], p["count"], p["chosen"]) for p in workspace.payees()["payees"]},
            {
                ("Rent", "expense"): ("Housing", 1, True),
                ("Sparplan Depot", "expense"): ("Savings plan", 2, True),
                ("Alex Beispiel", "expense"): ("Shopping", 1, False),
                ("Alex Beispiel", "income"): ("Refunds & Reimbursements", 1, False),
                ("Lidl", "expense"): ("Groceries", 1, False),
            },
        )

        workspace.assign("expense|miete", "Utilities & Telecom")  # the words stay picked
        self.assertTrue(self.payee("Rent")["chosen"])
        workspace.assign_words("expense|miete", ["Miete Wohnung"], "Flat", "Housing")  # other words replace them
        self.assertEqual(
            [p["match"] for p in self.saved_rules()["payees"]], ["alex beispiel", "sparplan depot", "miete wohnung"]
        )
        workspace.undo()
        self.assertEqual(self.payee("Rent")["category"], "Utilities & Telecom")
        workspace.unassign("expense|miete")
        self.assertEqual(self.payee("Alex Beispiel")["count"], 2)

        for words, name in (([], ""), (["  // "], ""), (["Ausgleich"], "x" * 61)):
            with self.assertRaises(ChangeError):
                workspace.assign_words(key, words, name, "Housing")
        with self.assertRaises(ChangeError):
            workspace.assign_words(key, ["not printed anywhere"], "", "Housing")

    def test_picked_words_need_not_be_next_to_each_other(self):
        record = json.loads(json.dumps(next(iter(self.workspace.store.records.values()))))
        month = f"{record['month']:02d}.{record['year']}"
        record.update(id="parts", transactions=[
            [f"01.{month}", "Dauerauftrag Alex Beispiel Miete 4711 Garage Nord", -60.0],
            [f"02.{month}", "Dauerauftrag Alex Beispiel Garage / Miete 4712", -65.0],
            [f"03.{month}", "Dauerauftrag Alex Beispiel Miete Wohnung", -900.0],
            [f"04.{month}", "Dauerauftrag Alex Beispiel Garagentor Miete", -5.0],
        ])
        self.workspace.store.remove_all()
        self.workspace.store.restore(record)
        key = "expense|alex beispiel"
        found = self.workspace.find_payments(key, ["Miete", "Garage"])
        self.assertEqual((found["count"], found["name"]), (2, "Miete Garage"))
        new = self.workspace.assign_words(key, ["Miete", "Garage"], "Garage", "Housing")["key"]
        self.assertEqual(new, "expense|miete + garage")
        self.assertEqual((self.payee("Garage")["count"], self.payee("Alex Beispiel")["count"]), (2, 2))
        self.assertEqual(len(self.workspace.payee_payments(new)["payments"]), 2)
        fresh = Workspace(self.folder / "data", PUBLIC_RULES, today=lambda: EXAMPLE_TODAY)
        self.assertEqual(self.workspace.payees(), fresh.payees())
        self.workspace.assign(new, "Shopping")
        self.assertEqual([p["match"] for p in self.saved_rules()["payees"]], ["miete + garage"])
        self.workspace.unassign(new)
        self.assertEqual(self.payee("Alex Beispiel")["count"], 4)

    def test_assigning_again_replaces_the_first_choice(self):
        key = self.payee("Hofladen Meier")["key"]
        self.workspace.assign(key, "Dining")
        self.workspace.assign(key, "Groceries")
        self.assertEqual([p["category"] for p in self.saved_rules()["payees"]], ["Groceries"])

    def test_a_wrong_category_can_be_removed_later(self):
        first, second = self.payee("Hofladen Meier"), self.payee("Edeka Center")
        self.workspace.assign(first["key"], "Dining")
        self.workspace.assign(second["key"], "Dining")
        self.assertTrue(self.payee("Hofladen Meier")["assigned"])
        self.workspace.unassign(first["key"])
        self.assertTrue(self.payee("Hofladen Meier")["open"])
        self.workspace.unassign(second["key"])
        self.assertEqual(self.payee("Edeka Center")["category"], "Groceries")
        with self.assertRaises(ChangeError):
            self.workspace.unassign(second["key"])

    def test_a_category_for_a_whole_provider_is_shown_as_such(self):
        record = json.loads(json.dumps(next(iter(self.workspace.store.records.values()))))
        record.update(id="klarna", transactions=[
            [f"0{day}.{record['month']:02d}.{record['year']}", f"Lastschrift Klarna Bank AB / Purchase at {shop}", -10.0]
            for day, shop in enumerate(("Klangwerk", "Blumenhaus"), start=1)
        ])
        self.workspace.store.remove_all()
        self.workspace.store.restore(record)
        self.workspace.private_rules_file.parent.mkdir(parents=True, exist_ok=True)
        self.workspace.private_rules_file.write_text(json.dumps({"version": 1, "merchants": [], "payees": [
            {"name": "Klarna Bank", "match": "klarna bank", "category": "Shopping", "direction": "expense"},
        ]}), encoding="utf-8")
        payee, other = self.workspace.payees()["payees"]
        self.assertEqual((payee["name"], other["name"]), ("Blumenhaus", "Klangwerk"))
        self.assertEqual((payee["broad"], payee["category"]), ("klarna bank", "Shopping"))
        # One shop can differ from the earlier choice, which can also be removed.
        self.workspace.assign(payee["key"], "Dining")
        self.assertEqual(self.payee("Blumenhaus")["category"], "Dining")
        self.assertEqual(self.payee("Klangwerk")["category"], "Shopping")
        self.workspace.unassign(other["key"])
        self.assertTrue(self.payee("Klangwerk")["open"])
        self.assertEqual(self.payee("Blumenhaus")["category"], "Dining")

    def test_single_payments_of_a_payee(self):
        payee = self.payee("Hofladen Meier")
        payments = self.workspace.payee_payments(payee["key"])["payments"]
        self.assertEqual(len(payments), payee["count"])
        self.assertEqual(payments[0]["date"][3:], "11.2026")
        self.assertIn("HOFLADEN MEIER", payments[0]["text"])

    def test_every_payee_can_be_assigned(self):
        for payee in self.workspace.payees()["payees"]:
            with self.subTest(payee["name"]):
                self.workspace.assign(payee["key"], "Salary" if payee["direction"] == "income" else "Donations")
        found = {p["category"] for p in self.workspace.payees()["payees"]}
        self.assertEqual(found, {"Salary", "Donations"})

    def test_own_account_is_not_spending(self):
        before = self.workspace.view("Year", None)["parts"][1]["sum"]
        payee = self.payee("M. Huber")
        self.workspace.assign(payee["key"], self.workspace.payees()["own_account"])
        after = self.workspace.view("Year", None)["parts"][1]["sum"]
        self.assertAlmostEqual(before - after, payee["sum"], 2)

    def test_new_category_from_start_to_end(self):
        self.workspace.assign(self.payee("Tierarzt Dr. Voss")["key"], "  Pets ", "flexible")
        self.assertEqual(self.payee("Tierarzt Dr. Voss")["category"], "Pets")
        self.workspace.rename_category("Pets", "Our dog")
        self.assertEqual(self.payee("Tierarzt Dr. Voss")["category"], "Our dog")
        self.workspace.set_category_type("Our dog", "fixed")
        self.assertTrue(self.workspace.rules.categories["Our dog"].fixed)
        self.assertIn("no longer", self.workspace.delete_category("Our dog"))
        self.assertTrue(self.payee("Tierarzt Dr. Voss")["open"])

    def test_standard_category_can_be_renamed_but_not_deleted(self):
        self.workspace.rename_category("Transfers", "My accounts")
        self.assertEqual(self.payee("Eigenes Konto")["category"], "My accounts")
        self.assertEqual(self.workspace.payees()["own_account"], "My accounts")
        with self.assertRaises(ChangeError):
            self.workspace.delete_category("My accounts")
        self.workspace.rename_category("My accounts", "Transfers")
        self.assertIn("Transfers", self.workspace.rules.categories)

    def test_names_that_are_not_possible(self):
        self.workspace.rename_category("Dining", "Eating out")
        for name in ("", "   ", "groceries", "Other", "No category", "dining", "x" * 41):
            with self.subTest(name), self.assertRaises(ChangeError):
                self.workspace.create_category(name, "flexible")

    def test_type_must_fit_the_direction(self):
        with self.assertRaises(ChangeError):
            self.workspace.set_category_type("Salary", "fixed")
        with self.assertRaises(ChangeError):
            self.workspace.set_category_type("Dining", "income")

    def test_file_edited_by_hand_keeps_its_entries(self):
        file = self.workspace.private_rules_file
        text = json.dumps({"_note": "mine", "version": 1, "merchants": [["Dining", "any", ["blumen arnold"]]]})
        file.write_text(text, encoding="utf-8")
        self.workspace.assign(self.payee("Hofladen Meier")["key"], "Groceries")
        saved = self.saved_rules()
        self.assertEqual((saved["_note"], saved["merchants"]), ("mine", [["Dining", "any", ["blumen arnold"]]]))
        backup = file.with_name("private_categories.backup.json")
        self.assertEqual(backup.read_text(encoding="utf-8"), text)
        self.assertEqual(self.payee("Blumen Arnold")["category"], "Dining")

    def test_invalid_file_is_reported_and_never_overwritten(self):
        file = self.workspace.private_rules_file
        file.write_text("{ not json", encoding="utf-8")
        self.assertIsNotNone(self.workspace.view("Year", None))
        self.assertTrue(self.workspace.rules_error)
        with self.assertRaises(ChangeError):
            self.workspace.assign(self.payee("Hofladen Meier")["key"], "Groceries")
        self.assertEqual(file.read_text(encoding="utf-8"), "{ not json")

    def test_removed_statement_comes_back(self):
        statement = self.workspace.statements()["rows"][0]
        self.workspace.remove_statement(statement["id"])
        self.assertEqual(len(self.workspace.statements()["rows"]), 9)
        self.workspace.undo()
        self.assertEqual(self.workspace.statements()["rows"][0], statement)


class ApiTests(ExampleCase):
    def setUp(self):
        super().setUp()
        self.api = app.Api(self.folder / "app", self.folder / "app" / "private_categories.json")

    def add_dropped(self, name, content):
        return quiet(self.api.add_data, name, base64.b64encode(content).decode())

    def test_dropped_file(self):
        content = self.pdfs[0].read_bytes()
        result = self.add_dropped("../../Januar.pdf", content)
        self.assertEqual((result["status"], result["name"]), ("added", "Januar.pdf"))
        self.assertFalse(self.api.statement_detail(result["id"])["can_open"])
        self.assertEqual(self.add_dropped("again.pdf", content)["status"], "duplicate")
        self.assertEqual(self.add_dropped("bad.pdf", b"x")["label"], "Could not be read")
        self.assertEqual(self.api.add_data("big.pdf", "A" * (app.MAX_PDF_BYTES * 2))["label"], "Too large")
        self.assertEqual(self.api.add_data("odd.pdf", "?")["status"], "failed")

    def test_chosen_file_can_be_opened_again(self):
        token = self.api._remember([self.pdfs[0]])["files"][0]["token"]
        added = quiet(self.api.add_file, token)
        with mock.patch("app.open_with_system") as opened:
            self.assertEqual(self.api.open_statement(added["id"]), {})
        opened.assert_called_once_with(str(self.pdfs[0].resolve()))
        self.assertIn("error", self.api.add_file(token))

    def test_example_stays_apart(self):
        files = self.api.start_examples()["files"]
        quiet(self.api.add_file, files[0]["token"])
        state = self.api.get_state()
        self.assertEqual((state["statements"], state["example"]), (1, True))
        example_folder = Path(self.api._example_folder.name)
        self.api.leave_examples()
        self.assertFalse(example_folder.exists())
        state = self.api.get_state()
        self.assertEqual((state["statements"], state["example"]), (0, False))

    def test_errors_become_messages(self):
        self.assertIn("error", self.api.statement_detail("../../etc"))
        self.assertIn("error", self.api.assign("expense|nobody", "Dining"))
        self.api._current = self.workspace
        with self.assertLogs(level="ERROR"):
            self.assertIn("error", self.api.insights("Decade", None))

    def test_theme_is_kept(self):
        self.api.set_theme("Navy")
        self.api.set_theme("Unknown")
        again = app.Api(self.folder / "app", self.folder / "rules.json")
        self.assertEqual(again.get_state()["theme"], "Navy")
        # The first scheme was called "Brand" before.
        self.api._own.store.save_setting("theme", "Brand")
        self.assertEqual(self.api.get_state()["theme"], "Lavender")

    def test_answers_can_be_sent_to_the_page(self):
        self.api._current = self.workspace
        answers = [
            self.api.get_state(), self.api.statements(), self.api.payees(),
            self.api.insights("Year", None), self.api.statement_detail(next(iter(self.records))),
        ]
        json.dumps(answers)
        self.assertFalse([a for a in answers if "error" in a])

    def test_page_loads_nothing_from_the_internet(self):
        for file in ("index.html", "app.css", "app.js"):
            text = (PROJECT / "app_ui" / file).read_text(encoding="utf-8")
            self.assertNotRegex(text.replace("http://www.w3.org/2000/svg", ""), r"https?://", file)


if __name__ == "__main__":
    unittest.main()
