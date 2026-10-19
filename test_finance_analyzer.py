import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from categorizer import RuleConfigError, RuleSet
from finance_analyzer import (
    FinanceAnalyzer,
    GermanBankParser,
    extract_statement_folder_name_from_filename,
    extract_statement_folder_name_from_text,
    get_available_file_path,
)

PUBLIC_RULES = Path(__file__).resolve().parent / "rules" / "default_categories.json"

# Fictional private rules used only by the tests.
TEST_PRIVATE = {
    "merchants": [
        ["Rental Income", "income", ["max mustermann"]],
        ["Parking Income", "income", ["erika musterfrau"]],
        ["Housing", "expense", ["vermieter beispiel"]],
        ["Dining", "expense", ["cafe zur ecke", "pinsa beispiel"]],
        ["Transfers", "any", ["test user"]],
    ]
}


def load_public():
    with open(PUBLIC_RULES, encoding="utf-8") as handle:
        return json.load(handle)


class RulesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = RuleSet.from_dicts(load_public(), TEST_PRIVATE)

    def assertCategory(self, description, amount, expected):
        result = self.rules.classify(description, amount)
        self.assertEqual(result.category, expected, f"{description!r} -> {result}")
        return result


class TestGermanFloat(unittest.TestCase):
    def test_german_float_conversion(self):
        self.assertEqual(GermanBankParser.parse_german_float("120,00"), 120.0)
        self.assertEqual(GermanBankParser.parse_german_float("1.250,50"), 1250.50)
        self.assertEqual(GermanBankParser.parse_german_float("- 120,00"), -120.0)
        self.assertEqual(GermanBankParser.parse_german_float("+ 50,00"), 50.0)


class TestStatementPeriod(unittest.TestCase):
    def test_folder_name_from_bank_header(self):
        header = "31. August 2026\nKontoauszug vom 01.08.2026 bis 31.08.2026"
        self.assertEqual(extract_statement_folder_name_from_text(header), "Aug 2026")

    def test_folder_name_uses_end_date_across_year_boundary(self):
        header = "Kontoauszug vom 30.12.2023 bis 31.01.2024"
        self.assertEqual(extract_statement_folder_name_from_text(header), "Jan 2024")

    def test_folder_name_with_split_date_range(self):
        header = "Kontoauszug vom\n01.04.2023\nbis\n28.04.2023"
        self.assertEqual(extract_statement_folder_name_from_text(header), "Apr 2023")

    def test_invalid_header_returns_none(self):
        self.assertIsNone(extract_statement_folder_name_from_text("A talk about software"))

    def test_folder_name_from_historical_filename(self):
        self.assertEqual(
            extract_statement_folder_name_from_filename("DB_Bank_Stmt_Apr2023.pdf"),
            "Apr 2023",
        )

    def test_invalid_filename_returns_none(self):
        self.assertIsNone(extract_statement_folder_name_from_filename("Some Book.pdf"))


class TestFileHelpers(unittest.TestCase):
    def test_available_path_adds_number_when_file_exists(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            (folder / "statement.pdf").touch()
            (folder / "statement[1].pdf").touch()
            self.assertEqual(
                get_available_file_path(folder, "statement.pdf"),
                folder / "statement[2].pdf",
            )


class TestDirection(RulesTestCase):
    def test_rent_received_is_rental_income(self):
        self.assertCategory("SEPA Überweisung von Mieter / Miete Mai", 900.0, "Rental Income")

    def test_rent_paid_is_housing(self):
        self.assertCategory("SEPA Dauerauftrag an Vermieter / Miete Mai", -900.0, "Housing")

    def test_private_rental_income_by_name(self):
        r = self.assertCategory("SEPA Überweisung von Max Mustermann", 750.0, "Rental Income")
        self.assertEqual(r.matched_by, "private")

    def test_private_income_rule_ignores_outgoing_payment(self):
        result = self.rules.classify("SEPA Überweisung an Max Mustermann", -50.0)
        self.assertNotEqual(result.category, "Rental Income")

    def test_parking_income(self):
        self.assertCategory("SEPA Überweisung von Erika Musterfrau Stellplatz", 60.0, "Parking Income")

    def test_amazon_refund_is_not_shopping(self):
        result = self.rules.classify("SEPA Gutschrift von Amazon EU Erstattung", 25.0)
        self.assertEqual(result.category, "Refunds & Reimbursements")

    def test_amazon_purchase_is_shopping(self):
        self.assertCategory("SEPA Lastschrifteinzug von AMAZON EU S.A R.L.", -19.99, "Shopping")


class TestNeutral(RulesTestCase):
    def test_deposit_paid_and_returned_are_neutral(self):
        for amount in (-1500.0, 1500.0):
            r = self.assertCategory("Mietkaution Wohnung Beispielstr.", amount, "Deposits")
            self.assertTrue(r.neutral)

    def test_own_account_transfer_is_neutral(self):
        r = self.assertCategory("SEPA Überweisung an Test User / Umbuchung", -500.0, "Transfers")
        self.assertTrue(r.neutral)


class TestCategories(RulesTestCase):
    def test_rundfunk_is_mandatory_fee(self):
        self.assertCategory("SEPA Lastschrifteinzug von ARD ZDF Deutschlandradio Beitragsservice", -55.08, "Mandatory Fees")

    def test_school_is_fixed(self):
        r = self.assertCategory("SEPA Lastschrifteinzug von Beispiel Grundschule Hort", -120.0, "Childcare & Schooling")
        self.assertEqual(self.rules.expense_type("Hort Beitrag", r), "Fixed / Recurring")

    def test_udemy_is_one_time(self):
        r = self.assertCategory("Kartenzahlung / UDEMY ONLINE COURSES", -14.99, "Courses & Learning")
        self.assertEqual(self.rules.expense_type("UDEMY ONLINE COURSES", r), "One-Time / Adhoc")

    def test_volkshochschule_is_not_school(self):
        self.assertCategory("Muenchner Volkshochschule Kurs", -90.0, "Courses & Learning")

    def test_recurring_marker_makes_adhoc_category_fixed(self):
        r = self.rules.classify("Kartenzahlung / UDEMY", -10.0)
        self.assertEqual(self.rules.expense_type("UDEMY RCUR Wiederholungslastschrift", r), "Fixed / Recurring")

    def test_mastercard_does_not_match_ard(self):
        result = self.rules.classify("Mastercard Abrechnung", -50.0)
        self.assertNotEqual(result.category, "Mandatory Fees")

    def test_keyword_after_digits_still_matches(self):
        self.assertCategory("Kartenzahlung / 729EDEKAMWEISSENBURGERSTR", -12.0, "Groceries")

    def test_mediamarkt_is_shopping(self):
        self.assertCategory("Kartenzahlung / MediaMarkt Online", -99.0, "Shopping")

    def test_private_rule_wins_over_public(self):
        r = self.assertCategory("Kartenzahlung / Cafe zur Ecke", -4.5, "Dining")
        self.assertEqual(r.matched_by, "private")

    def test_private_rule_ignores_punctuation(self):
        self.assertCategory("Kartenzahlung / Zettle..Pinsa Beispiel//Muenchen/DE", -4.0, "Dining")

    def test_unknown_paypal_payment_is_other_via_wrapper(self):
        r = self.assertCategory("Kartenzahlung / PAYPAL *UNBEKANNTSHOP", -30.0, "Other")
        self.assertEqual(r.matched_by, "payment_wrapper")
        self.assertEqual(r.matched_keyword, "paypal")

    def test_paypal_with_known_merchant_uses_merchant(self):
        self.assertCategory("PayPal Europe / Zalando Bestellung", -49.0, "Shopping")

    def test_unknown_is_other_fallback(self):
        r = self.assertCategory("Kartenzahlung / XYZ 123", -5.0, "Other")
        self.assertEqual(r.matched_by, "fallback")


class TestRuleValidation(unittest.TestCase):
    def test_unknown_private_category_is_rejected(self):
        bad = {"merchants": [["School & Education", "expense", ["x"]]]}
        with self.assertRaisesRegex(RuleConfigError, "unknown category"):
            RuleSet.from_dicts(load_public(), bad)

    def test_wrong_private_direction_is_rejected(self):
        bad = {"merchants": [["Salary", "expense", ["x"]]]}
        with self.assertRaisesRegex(RuleConfigError, "income category"):
            RuleSet.from_dicts(load_public(), bad)

    def test_missing_field_is_rejected(self):
        public = load_public()
        del public["categories"][0]["neutral"]
        with self.assertRaisesRegex(RuleConfigError, "missing field 'neutral'"):
            RuleSet.from_dicts(public)

    def test_duplicate_keyword_same_direction_is_rejected(self):
        public = load_public()
        public["categories"][-1]["keywords"].append(public["categories"][-2]["keywords"][0])
        with self.assertRaisesRegex(RuleConfigError, "already used"):
            RuleSet.from_dicts(public)

    def test_invalid_json_file_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "broken.json"
            path.write_text('{"categories": [ }', encoding="utf-8")
            with self.assertRaisesRegex(RuleConfigError, "not valid JSON"):
                RuleSet.from_files(path)

    def test_missing_private_file_is_optional(self):
        rules = RuleSet.from_files(PUBLIC_RULES, Path("does_not_exist.json"))
        self.assertTrue(all(r.source == "public" for r in rules.rules))


class TestAnalyzer(RulesTestCase):
    def test_report_columns_and_groups(self):
        df = pd.DataFrame(
            [
                {"Date": "01.05.2026", "Description": "Gehalt Mai Beispiel GmbH", "Amount": 3000.0},
                {"Date": "02.05.2026", "Description": "Netflix.com", "Amount": -13.99},
                {"Date": "03.05.2026", "Description": "Umbuchung eigenes Konto", "Amount": -500.0},
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            analyzer = FinanceAnalyzer(df, temp_dir, self.rules)
            analyzer.categorize()
        out = analyzer.df
        for column in ("Sub-Group", "Expense_Type", "Group", "Is_Neutral", "Matched_By", "Matched_Keyword"):
            self.assertIn(column, out.columns)
        self.assertEqual(list(out["Group"]), ["Income", "Expenditure", "Neutral"])
        self.assertEqual(list(out["Sub-Group"]), ["Salary", "Subscriptions", "Transfers"])
        self.assertEqual(out.loc[2, "Expense_Type"], "Neutral")


if __name__ == "__main__":
    unittest.main()
