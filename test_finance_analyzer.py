import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import pandas as pd

import annual_review
from annual_review import (
    ReviewLockedError,
    collect_monthly_reports,
    eur,
    row_period,
    parse_report_folder_name,
    run_annual_review,
)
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


def write_fake_report(output_root, folder_name, rows, completed_at="2026-06-01 10:00:00", complete=True):
    """Create a made-up monthly report folder like finance_analyzer.py does."""
    folder = Path(output_root) / folder_name
    folder.mkdir(parents=True)
    pd.DataFrame(rows, columns=["Date", "Description", "Amount"]).to_csv(
        folder / "raw_transactions.csv", index=False, encoding="utf-8-sig"
    )
    if complete:
        (folder / "processing_complete.txt").write_text(
            f"Completed: {completed_at}\nOriginal PDF: example.pdf\n", encoding="utf-8"
        )
    return folder


def write_legacy_report(output_root, folder_name, rows, with_chart=True):
    """A made-up v1.0-style folder: final_report.csv (+ chart), no marker, no raw CSV."""
    folder = Path(output_root) / folder_name
    folder.mkdir(parents=True)
    df = pd.DataFrame(rows, columns=["Date", "Description", "Amount"])
    df["Sub-Group"] = "Old Category"
    df.to_csv(folder / "final_report.csv", index=False)
    if with_chart:
        (folder / "financial_report.png").write_bytes(b"fake png")
    return folder


# No date: these rows count in the month of the statement they appear in.
# Tests of date handling use explicit dates.
SALARY = ("", "Gehalt Beispiel GmbH", 3000.0)
NETFLIX = ("", "Netflix.com", -13.99)
OWN_TRANSFER = ("", "Umbuchung eigenes Konto", -500.0)


class TestAnnualReview(RulesTestCase):
    def test_parse_report_folder_name(self):
        self.assertEqual(parse_report_folder_name("Aug 2026"), (8, 2026))
        self.assertEqual(parse_report_folder_name("Aug 2026[2]"), (8, 2026))
        self.assertIsNone(parse_report_folder_name("Annual 2026"))
        self.assertIsNone(parse_report_folder_name("Foo 2026"))

    def test_hand_made_folder_names_are_recognized(self):
        self.assertEqual(parse_report_folder_name("Mär 2025"), (3, 2025))
        self.assertEqual(parse_report_folder_name("Dezember 2025"), (12, 2025))
        self.assertEqual(parse_report_folder_name("October 2024"), (10, 2024))
        self.assertEqual(parse_report_folder_name("Jan2025"), (1, 2025))
        self.assertEqual(parse_report_folder_name("okt_2024"), (10, 2024))
        self.assertEqual(parse_report_folder_name("2025-03"), (3, 2025))
        self.assertEqual(parse_report_folder_name("Mai 2025[1]"), (5, 2025))
        self.assertIsNone(parse_report_folder_name("2025-13"))
        self.assertIsNone(parse_report_folder_name("Statements 2025"))

    def test_newest_duplicate_used_and_incomplete_skipped(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Feb 2026", [SALARY], completed_at="2026-03-01 09:00:00")
            write_fake_report(root, "Feb 2026[1]", [SALARY], completed_at="2026-03-05 09:00:00")
            (Path(root) / "Mar 2026").mkdir()  # run stopped before any CSV was written
            write_fake_report(root, "Dec 2025", [SALARY])

            reports, skipped = collect_monthly_reports(root, 2026)

        self.assertEqual([r.folder.name for r in reports], ["Feb 2026[1]"])
        skipped_names = dict(skipped)
        self.assertIn("Feb 2026", skipped_names)
        self.assertIn("Mar 2026", skipped_names)
        self.assertNotIn("Dec 2025", skipped_names)

    def test_review_totals_exclude_neutral_and_flag_missing_months(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2026", [SALARY, NETFLIX, OWN_TRANSFER])
            write_fake_report(root, "Feb 2026", [SALARY, NETFLIX])

            review_dir = run_annual_review(2026, root, self.rules)

            self.assertEqual(review_dir.name, "Annual 2026")
            for name in (
                "annual_transactions.csv",
                "monthly_totals.csv",
                "category_by_month.csv",
                "annual_summary.txt",
                "annual_report.png",
            ):
                self.assertTrue((review_dir / name).exists(), name)

            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            categories = pd.read_csv(
                review_dir / "category_by_month.csv", encoding="utf-8-sig", index_col="Category"
            )
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(list(monthly["Month"]), ["Jan 2026", "Feb 2026"])
        self.assertEqual(list(monthly["Spending"]), [13.99, 13.99])
        self.assertAlmostEqual(categories.loc["Subscriptions", "Total"], 27.98)
        self.assertNotIn("Transfers", categories.index)
        self.assertIn("Months included: 2 of 12", summary)
        self.assertIn("Mar 2026", summary)

    def test_uses_current_rules_not_saved_categories(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2026", [("10.01.2026", "Pinsa Beispiel", -12.5)])
            no_private = RuleSet.from_dicts(load_public())
            review_dir = run_annual_review(2026, root, no_private)
            before = pd.read_csv(review_dir / "annual_transactions.csv", encoding="utf-8-sig")
            review_dir = run_annual_review(2026, root, self.rules)
            after = pd.read_csv(review_dir / "annual_transactions.csv", encoding="utf-8-sig")

        self.assertEqual(before.loc[0, "Sub-Group"], "Other")
        self.assertEqual(after.loc[0, "Sub-Group"], "Dining")

    def test_legacy_v1_folder_without_marker_is_used(self):
        with tempfile.TemporaryDirectory() as root:
            write_legacy_report(root, "Jan 2026", [SALARY, NETFLIX])
            empty = Path(root) / "Feb 2026"
            empty.mkdir()
            (empty / "notes.txt").write_text("not a report", encoding="utf-8")
            write_fake_report(root, "Mar 2026", [SALARY, NETFLIX])

            reports, skipped = collect_monthly_reports(root, 2026)
            review_dir = run_annual_review(2026, root, self.rules)
            transactions = pd.read_csv(review_dir / "annual_transactions.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual([r.folder.name for r in reports], ["Jan 2026", "Mar 2026"])
        self.assertTrue(reports[0].legacy)
        self.assertEqual(reports[0].source_csv, "final_report.csv")
        self.assertIn("Feb 2026", dict(skipped))
        self.assertNotIn("Old Category", set(transactions["Sub-Group"]))
        self.assertIn("Subscriptions", set(transactions["Sub-Group"]))
        self.assertIn("Jan 2026 [older report", summary)

    def test_legacy_folder_with_suffixed_file_names_is_used(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "Jan 2026"
            folder.mkdir()
            rows = pd.DataFrame([SALARY, NETFLIX], columns=["Date", "Description", "Amount"])
            rows.to_csv(folder / "raw_transactions_Jan2026.csv", index=False)
            rows.assign(**{"Sub-Group": "Old"}).to_csv(folder / "final_report_Jan2026.csv", index=False)

            reports, skipped = collect_monthly_reports(root, 2026)

        self.assertEqual(skipped, [])
        self.assertEqual(reports[0].source_csv, "raw_transactions_Jan2026.csv")
        self.assertTrue(reports[0].legacy)

    def test_marker_folder_beats_newer_folder_without_marker(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Oct 2026", [SALARY], completed_at="2026-11-01 09:00:00")
            # e.g. a later run that failed after writing raw_transactions.csv
            write_fake_report(root, "Oct 2026[1]", [SALARY], complete=False)

            reports, skipped = collect_monthly_reports(root, 2026)

        self.assertEqual([r.folder.name for r in reports], ["Oct 2026"])
        self.assertIn("Oct 2026[1]", dict(skipped))

    def test_unreadable_folder_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY, NETFLIX])
            bad = Path(root) / "Feb 2025"
            bad.mkdir()
            (bad / "raw_transactions.csv").write_text("Datum,Text,Betrag\n01.02.2025,X,1\n", encoding="utf-8")

            review_dir = run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertIn("Months included: 1 of 12", summary)
        self.assertIn("Feb 2025: raw_transactions.csv has no Date, Description, Amount column", summary)
        self.assertIn("  Feb 2025\n", summary)  # listed as missing

    def test_cp1252_file_and_german_amounts_are_read(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "Mar 2024"
            folder.mkdir()
            (folder / "raw_transactions.csv").write_bytes(
                "Date,Description,Amount\n"
                "01.03.2024,Gehalt Beispiel GmbH,\"3.000,00\"\n"
                "02.03.2024,Bäckerei Müller,\"-4,50\"\n".encode("cp1252")
            )
            review_dir = run_annual_review(2024, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            transactions = pd.read_csv(review_dir / "annual_transactions.csv", encoding="utf-8-sig")

        self.assertEqual(monthly.loc[0, "Income"], 3000.0)
        self.assertEqual(monthly.loc[0, "Spending"], 4.5)
        self.assertIn("Bäckerei Müller", set(transactions["Description"]))

    # --- Statement PDFs only (the parser is mocked; no real PDFs are used) ---

    @staticmethod
    def fake_parser(rows_by_file):
        """A stand-in for GermanBankParser that returns made-up rows per file name."""
        class FakeParser:
            def __init__(self, path):
                self.path = Path(path)

            def extract_data(self):
                rows = rows_by_file.get(self.path.name, [])
                return pd.DataFrame(rows, columns=["Date", "Description", "Amount"])
        return FakeParser

    def test_report_folder_with_only_a_pdf_is_read_from_the_pdf(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "Apr 2025"
            folder.mkdir()
            (folder / "Kontoauszug_April.pdf").write_bytes(b"%PDF fake")
            parser = self.fake_parser({"Kontoauszug_April.pdf": [SALARY, NETFLIX]})

            with mock.patch("annual_review.GermanBankParser", parser):
                review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(list(monthly["Month"]), ["Apr 2025"])
        self.assertEqual(monthly.loc[0, "Spending"], 13.99)
        self.assertIn("Apr 2025/Kontoauszug_April.pdf [PDF, 01.04.2025–30.04.2025", summary)

    def test_pdf_folder_gives_review_without_any_report_folders(self):
        periods = {"stmt_a.pdf": "Jan 2024", "stmt_b.pdf": "Feb 2024", "other.pdf": "Jan 2023", "scan.pdf": None}
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as pdfs:
            for name in periods:
                (Path(pdfs) / name).write_bytes(b"%PDF fake")
            parser = self.fake_parser({"stmt_a.pdf": [SALARY, NETFLIX], "stmt_b.pdf": [SALARY]})

            with mock.patch("annual_review.GermanBankParser", parser), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: periods[Path(p).name]
            ):
                review_dir = run_annual_review(2024, Path(root) / "output", self.rules, pdfs)
            transactions = pd.read_csv(review_dir / "annual_transactions.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(sorted(set(transactions["Month"])), ["Feb 2024", "Jan 2024"])
        self.assertEqual(set(transactions["Source_Folder"]), {"stmt_a.pdf", "stmt_b.pdf"})
        self.assertIn("scan.pdf: no statement period in the header or file name", summary)
        self.assertNotIn("other.pdf", summary)

    def test_report_folder_wins_over_pdf_for_the_same_month(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as pdfs:
            write_fake_report(root, "Jan 2024", [SALARY])
            (Path(pdfs) / "jan.pdf").write_bytes(b"%PDF fake")
            with mock.patch("annual_review.extract_statement_folder_name", lambda p: "Jan 2024"), \
                    mock.patch("annual_review.GermanBankParser", self.fake_parser({"jan.pdf": [SALARY]})):
                review_dir = run_annual_review(2024, root, self.rules, pdfs)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertIn("Jan 2024 [report, 01.01.2024–31.01.2024", summary)
        self.assertIn("jan.pdf: same transactions as Jan 2024", summary)

    def test_pdf_without_transactions_is_listed_not_fatal(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY])
            folder = Path(root) / "Feb 2025"
            folder.mkdir()
            (folder / "source_statement.pdf").write_bytes(b"%PDF fake")

            with mock.patch("annual_review.GermanBankParser", self.fake_parser({})):
                review_dir = run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertIn("Months included: 1 of 12", summary)
        self.assertIn("source_statement.pdf has no transactions", summary)

    # --- Several PDFs for one month ---

    def make_pdfs(self, folder, names):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_bytes(b"%PDF fake")
        return folder

    def test_pdfs_in_a_folder_count_for_their_own_month(self):
        periods = {"may.pdf": "May 2025", "june.pdf": "Jun 2025", "letter.pdf": None}
        with tempfile.TemporaryDirectory() as root:
            self.make_pdfs(Path(root) / "May 2025", periods)
            parser = self.fake_parser({"may.pdf": [SALARY], "june.pdf": [SALARY, NETFLIX]})
            with mock.patch("annual_review.GermanBankParser", parser), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: periods[Path(p).name]
            ):
                review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(list(monthly["Month"]), ["May 2025", "Jun 2025"])
        self.assertEqual(list(monthly["Spending"]), [0.0, 13.99])
        self.assertIn("May 2025/letter.pdf: letter.pdf has no transactions", summary)



    def test_copies_of_the_same_statement_count_once(self):
        names = ["source_statement.pdf", "source_statement[1].pdf"]
        with tempfile.TemporaryDirectory() as root:
            self.make_pdfs(Path(root) / "Jun 2025", names)
            parser = self.fake_parser({name: [SALARY, NETFLIX] for name in names})
            with mock.patch("annual_review.GermanBankParser", parser), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: "Jun 2025"
            ):
                review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(monthly.loc[0, "Spending"], 13.99)  # not doubled
        self.assertIn("same transactions as Jun 2025/source_statement.pdf", summary)

    def test_different_statements_for_the_same_period_are_flagged(self):
        periods = {"a.pdf": "Jul 2025", "b.pdf": "Jul 2025"}
        with tempfile.TemporaryDirectory() as root:
            self.make_pdfs(Path(root) / "Jul 2025", periods)
            parser = self.fake_parser({"a.pdf": [SALARY], "b.pdf": [SALARY, NETFLIX]})
            with mock.patch("annual_review.GermanBankParser", parser), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: periods[Path(p).name]
            ):
                review_dir = run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertIn("Months included: 1 of 12", summary)
        self.assertIn("Check: statements disagree", summary)
        self.assertIn("Check which is right.", summary)

    def test_pdf_folder_searches_subfolders_and_ignores_temp_files(self):
        periods = {"jan.PDF": "Jan 2024", "feb.pdf": "Feb 2024", "~$lock.pdf": "Mar 2024"}
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as pdfs:
            self.make_pdfs(Path(pdfs), ["jan.PDF", "~$lock.pdf"])
            self.make_pdfs(Path(pdfs) / "2024", ["feb.pdf"])
            with mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: periods[Path(p).name]
            ):
                sources, skipped = collect_monthly_reports(Path(root) / "output", 2024, pdfs)

        self.assertEqual(sorted(r.name for r in sources), sorted([str(Path("2024") / "feb.pdf"), "jan.PDF"]))
        self.assertEqual(skipped, [])

    # --- Rerunning, locked files, dates, polish ---

    def test_rerun_replaces_review_files_and_keeps_other_files(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY, NETFLIX])
            review_dir = run_annual_review(2025, root, self.rules)
            (review_dir / "my_notes.txt").write_text("mine", encoding="utf-8")
            write_fake_report(root, "Feb 2025", [SALARY])
            run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")
            notes = (review_dir / "my_notes.txt").read_text(encoding="utf-8")
            leftovers = [p.name for p in Path(root).iterdir() if p.name.startswith(".")]

        self.assertIn("Months included: 2 of 12", summary)
        self.assertIn("Generated on ", summary)
        self.assertEqual(notes, "mine")
        self.assertEqual(leftovers, [])

    def test_locked_review_file_leaves_previous_review_intact(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY, NETFLIX])
            review_dir = run_annual_review(2025, root, self.rules)
            before = {p.name: p.read_bytes() for p in review_dir.iterdir()}
            write_fake_report(root, "Feb 2025", [SALARY])

            real_replace = os.replace

            def replace(src, dst):
                if Path(src) == review_dir / "monthly_totals.csv":
                    raise PermissionError("in use")  # what Windows does while Excel has it open
                return real_replace(src, dst)

            with mock.patch("annual_review.os.replace", replace):
                with self.assertRaises(ReviewLockedError) as caught:
                    run_annual_review(2025, root, self.rules)
            after = {p.name: p.read_bytes() for p in review_dir.iterdir()}
            leftovers = [p.name for p in Path(root).iterdir() if p.name.startswith(".")]

        self.assertIn("monthly_totals.csv is open in another program", str(caught.exception))
        self.assertEqual(after, before)
        self.assertEqual(leftovers, [])

    def test_main_reports_output_root_that_is_a_file(self):
        with tempfile.TemporaryDirectory() as root:
            not_a_folder = Path(root) / "output"
            not_a_folder.write_text("", encoding="utf-8")
            with mock.patch("annual_review.OUTPUT_ROOT", not_a_folder), mock.patch("builtins.print"):
                self.assertEqual(annual_review.main(["2025"]), 1)

    def test_main_says_when_old_review_is_left_unchanged(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY])
            with mock.patch("annual_review.OUTPUT_ROOT", Path(root)), mock.patch("builtins.print") as printed:
                annual_review.main(["2025"])
                annual_review.main(["2025"])
                output = " ".join(str(c.args[0]) for c in printed.call_args_list)
                self.assertIn("Replaced the existing year-end review", output)
                import shutil
                shutil.rmtree(Path(root) / "Jan 2025")
                self.assertEqual(annual_review.main(["2025"]), 1)
                output = " ".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertIn("was left unchanged", output)

    def test_non_overlapping_statements_for_one_month_are_combined(self):
        from datetime import date
        ranges = {"first.pdf": (date(2025, 7, 1), date(2025, 7, 15)),
                  "second.pdf": (date(2025, 7, 16), date(2025, 7, 31))}
        with tempfile.TemporaryDirectory() as root:
            self.make_pdfs(Path(root) / "Jul 2025", ranges)
            parser = self.fake_parser({"first.pdf": [("03.07.2025", "Gehalt Beispiel GmbH", 3000.0)],
                                       "second.pdf": [("20.07.2025", "Netflix.com", -13.99)]})
            with mock.patch("annual_review.GermanBankParser", parser), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: "Jul 2025"
            ), mock.patch("annual_review.statement_date_range", lambda p: ranges[Path(p).name]):
                review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual((monthly.loc[0, "Income"], monthly.loc[0, "Spending"]), (3000.0, 13.99))
        self.assertIn("Jul 2025/first.pdf [PDF, 01.07.2025–15.07.2025]: Jul 2025", summary)
        self.assertIn("Jul 2025/second.pdf [PDF, 16.07.2025–31.07.2025]: Jul 2025", summary)
        self.assertNotIn("partly covered", summary)

    def test_overlapping_shorter_statement_is_not_double_counted(self):
        from datetime import date
        ranges = {"a.pdf": (date(2025, 7, 1), date(2025, 7, 31)),
                  "b.pdf": (date(2025, 7, 15), date(2025, 7, 31))}
        rows = {"a.pdf": [("20.07.2025", "Netflix.com", -13.99)],
                "b.pdf": [("20.07.2025", "Netflix.com", -13.99)]}
        with tempfile.TemporaryDirectory() as root:
            self.make_pdfs(Path(root) / "Jul 2025", ranges)
            with mock.patch("annual_review.GermanBankParser", self.fake_parser(rows)), mock.patch(
                "annual_review.extract_statement_folder_name", lambda p: "Jul 2025"
            ), mock.patch("annual_review.statement_date_range", lambda p: ranges[Path(p).name]):
                review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(monthly.loc[0, "Spending"], 13.99)
        self.assertIn("Jul 2025/b.pdf: same transactions as Jul 2025/a.pdf", summary)

    def test_unrecognized_folder_names_are_explained(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY])
            write_fake_report(root, "Feb 2025 - Copy", [SALARY])
            write_fake_report(root, "Old 2024 stuff", [SALARY])
            (Path(root) / "Notes 2025").mkdir()
            reports, skipped = collect_monthly_reports(root, 2025)

        reasons = dict(skipped)
        self.assertIn("rename it like 'Feb 2025'", reasons["Feb 2025 - Copy"])
        self.assertNotIn("Old 2024 stuff", reasons)
        self.assertNotIn("Notes 2025", reasons)

    def test_row_period(self):
        self.assertEqual(row_period("05.02.2025", 3, 2025), (2, 2025))
        self.assertEqual(row_period("20.12.", 1, 2026), (12, 2025))
        self.assertEqual(row_period("10.01.", 1, 2026), (1, 2026))
        self.assertEqual(row_period("", 4, 2025), (4, 2025))
        self.assertEqual(row_period("99.99.2025", 4, 2025), (4, 2025))

    def test_quarterly_statement_is_split_by_transaction_date(self):
        rows = [("05.01.2025", "Netflix.com", -13.99), ("05.02.2025", "Netflix.com", -13.99),
                ("05.03.2025", "Netflix.com", -13.99)]
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Mar 2025", rows)
            review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")

        self.assertEqual(list(monthly["Month"]), ["Jan 2025", "Feb 2025", "Mar 2025"])
        self.assertIn("Months included: 3 of 12", summary)

    def test_next_year_statements_are_only_used_when_their_header_starts_in_the_year(self):
        from datetime import date
        rows = [("20.12.", "Netflix.com", -13.99), ("10.01.", "Netflix.com", -20.0)]
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Nov 2025", [SALARY])
            write_fake_report(root, "Jan 2026", rows)  # no header: covers Jan 2026 only
            write_fake_report(root, "Feb 2026", [SALARY])
            real_read = annual_review.read_transactions_csv
            opened = []

            def read(path):
                opened.append(Path(path).parent.name)
                return real_read(path)

            with mock.patch("annual_review.read_transactions_csv", read):
                review_2025 = run_annual_review(2025, root, self.rules)
            monthly_2025 = pd.read_csv(review_2025 / "monthly_totals.csv", encoding="utf-8-sig")
            review_2026 = run_annual_review(2026, root, self.rules)
            summary_2026 = (review_2026 / "annual_summary.txt").read_text(encoding="utf-8")

            # A half-year statement filed in 2026 whose header starts in 2025 is used.
            half = [self.spend("05.12.2025", 7.0), self.spend("05.01.2026", 9.0)]
            _, summary_half = self.run_with_statements(
                root, {"Jun 2026/half.pdf": (date(2025, 7, 1), date(2026, 6, 30), half)}, 2025
            )

        self.assertEqual(opened, ["Nov 2025"])  # 2026 folders are not opened for 2025
        self.assertEqual(list(monthly_2025["Month"]), ["Nov 2025"])
        self.assertIn("1 transaction(s) in 2026 statements are dated in another year", summary_2026)
        self.assertIn("Jun 2026/half.pdf [PDF, 01.07.2025–30.06.2026]: Jul–Dec 2025", summary_half)

    def test_negative_amounts_and_empty_category_table(self):
        self.assertEqual(eur(-13.99), "-€13.99")
        self.assertEqual(eur(1234.5), "€1,234.50")
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [NETFLIX])
            review_dir = run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")
            self.assertIn("Net:             -€13.99", summary)

            import shutil
            shutil.rmtree(Path(root) / "Jan 2025")
            write_fake_report(root, "Jan 2025", [SALARY])  # now no spending at all
            run_annual_review(2025, root, self.rules)
            self.assertFalse((review_dir / "category_by_month.csv").exists())

    # --- Longest statement first (annual > half-year > quarter > month) ---

    def run_with_statements(self, root, statements, year, folders=()):
        """
        statements: {relative pdf path: (start, end, rows)} placed under root.
        folders: report folders to create first, as (name, rows).
        """
        from datetime import date
        for name, rows in folders:
            write_fake_report(root, name, rows)
        ranges, data = {}, {}
        for rel, (start, end, rows) in statements.items():
            path = Path(root) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"%PDF fake")
            ranges[path.name] = (start, end)
            data[path.name] = rows
        with mock.patch("annual_review.GermanBankParser", self.fake_parser(data)), mock.patch(
            "annual_review.extract_statement_folder_name",
            lambda p: f"{ranges[Path(p).name][1]:%b %Y}",
        ), mock.patch(
            "annual_review.statement_date_range",
            lambda p: ranges.get(Path(p).name),
        ):
            pdf_folder = Path(root) / "statements"
            review_dir = run_annual_review(
                year, root, self.rules, pdf_folder if pdf_folder.is_dir() else None
            )
        monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")
        summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")
        return monthly.set_index("Month"), summary

    @staticmethod
    def spend(day, amount, text="Netflix.com"):
        return (day, text, -amount)

    def test_annual_statement_beats_quarterly_and_monthly(self):
        from datetime import date
        rows = [self.spend(f"05.{m:02d}.2025", 10.0 * m) for m in range(1, 13)]
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {
                    "Dec 2025/annual.pdf": (date(2025, 1, 1), date(2025, 12, 31), rows),
                    "Dec 2025/q4.pdf": (date(2025, 10, 1), date(2025, 12, 31), rows[9:]),
                },
                2025,
                folders=[("Nov 2025", [self.spend("05.11.2025", 110.0)])],
            )

        self.assertEqual(len(monthly), 12)
        self.assertEqual(monthly.loc["Nov 2025", "Spending"], 110.0)  # once, not twice
        self.assertEqual(monthly["Spending"].sum(), sum(10.0 * m for m in range(1, 13)))
        self.assertIn("Dec 2025/annual.pdf [PDF, 01.01.2025–31.12.2025]: Jan–Dec 2025", summary)
        self.assertIn("Dec 2025/q4.pdf: period already covered by Dec 2025/annual.pdf", summary)
        self.assertIn("Nov 2025: period already covered by Dec 2025/annual.pdf", summary)

    def test_mixed_half_year_quarter_and_monthly_statements_cover_the_year_once(self):
        from datetime import date
        h1 = [self.spend(f"05.{m:02d}.2025", 1.0) for m in range(1, 7)]
        q3 = [self.spend(f"05.{m:02d}.2025", 2.0) for m in range(7, 10)]
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {
                    "statements/h1.pdf": (date(2025, 1, 1), date(2025, 6, 30), h1),
                    "statements/q3.pdf": (date(2025, 7, 1), date(2025, 9, 30), q3),
                },
                2025,
                folders=[("Jan 2025", [self.spend("05.01.2025", 1.0)])]
                + [(f"{m} 2025", [self.spend(f"05.{n}.2025", 3.0)]) for m, n in
                   (("Oct", "10"), ("Nov", "11"), ("Dec", "12"))],
            )

        self.assertEqual(len(monthly), 12)
        self.assertEqual(list(monthly["Spending"]), [1.0] * 6 + [2.0] * 3 + [3.0] * 3)
        self.assertIn(f"Jan 2025: period already covered by {Path('h1.pdf')}", summary)

    def test_lone_quarterly_statement_does_not_double_count_its_months(self):
        from datetime import date
        q4 = [self.spend("05.10.2024", 10.0), self.spend("05.11.2024", 20.0), self.spend("05.12.2024", 30.0)]
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {"Dec 2024/quarterly.pdf": (date(2024, 10, 1), date(2024, 12, 31), q4)},
                2024,
                folders=[("Oct 2024", [q4[0]]), ("Nov 2024", [q4[1]])],
            )

        self.assertEqual(list(monthly["Spending"]), [10.0, 20.0, 30.0])
        self.assertNotIn("Check: statements disagree", summary)

    def test_longer_statement_is_cross_checked_against_monthly(self):
        from datetime import date
        q1 = [self.spend("05.01.2025", 10.0), self.spend("05.02.2025", 20.0), self.spend("05.03.2025", 30.0)]
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {"Mar 2025/q1.pdf": (date(2025, 1, 1), date(2025, 3, 31), q1)},
                2025,
                folders=[("Feb 2025", [self.spend("05.02.2025", 25.0)])],
            )

        self.assertEqual(monthly.loc["Feb 2025", "Spending"], 20.0)  # the quarterly wins
        self.assertIn("Feb 2025: Mar 2025/q1.pdf (used) totals -€20.00, but Feb 2025 totals -€25.00", summary)

    def test_statement_crossing_the_year_supplies_only_this_years_part(self):
        from datetime import date
        half = [self.spend(f"05.{m:02d}.2025", 5.0) for m in range(7, 13)] + \
               [self.spend(f"05.{m:02d}.2026", 7.0) for m in range(1, 7)]
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {"Jun 2026/half.pdf": (date(2025, 7, 1), date(2026, 6, 30), half)},
                2025,
                folders=[("Aug 2025", [self.spend("05.08.2025", 99.0)])],
            )

        self.assertEqual(list(monthly.index), [f"{m} 2025" for m in ("Jul", "Aug", "Sep", "Oct", "Nov", "Dec")])
        self.assertEqual(set(monthly["Spending"]), {5.0})
        self.assertIn("Jun 2026/half.pdf [PDF, 01.07.2025–30.06.2026]: Jul–Dec 2025", summary)

    def test_stray_early_booking_does_not_take_over_the_previous_month(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Dec 2025", [self.spend("10.12.2025", 50.0)])
            write_fake_report(root, "Jan 2026", [self.spend("31.12.2025", 4.0), self.spend("10.01.2026", 8.0)])
            review_dir = run_annual_review(2025, root, self.rules)
            monthly = pd.read_csv(review_dir / "monthly_totals.csv", encoding="utf-8-sig")

        self.assertEqual(list(monthly["Spending"]), [50.0])

    def test_header_period_starting_on_previous_closing_day_is_one_month(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as root:
            monthly, summary = self.run_with_statements(
                root,
                {
                    "statements/oct.pdf": (date(2024, 9, 30), date(2024, 10, 31), [self.spend("15.10.2024", 10.0)]),
                    "statements/nov.pdf": (date(2024, 10, 31), date(2024, 11, 30),
                                           [self.spend("01.11.2024", 20.0), self.spend("30.11.2024", 5.0)]),
                    "statements/dec.pdf": (date(2024, 11, 30), date(2024, 12, 31), [self.spend("01.12.2024", 30.0)]),
                    "statements/q4.pdf": (date(2024, 9, 30), date(2024, 12, 31), []),
                },
                2024,
            )

        self.assertEqual(list(monthly["Spending"]), [10.0, 25.0, 30.0])
        self.assertIn("nov.pdf [PDF, 01.11.2024–30.11.2024]: Nov 2024", summary)
        self.assertIn("dec.pdf [PDF, 01.12.2024–31.12.2024]: Dec 2024", summary)
        self.assertNotIn("Sep 2024: 1 of", summary)
        self.assertNotIn("partly covered", summary)

    def test_neutral_transactions_are_summarized_and_listed(self):
        with tempfile.TemporaryDirectory() as root:
            write_fake_report(root, "Jan 2025", [SALARY, NETFLIX, OWN_TRANSFER,
                                                 ("", "Mietkaution Wohnung Beispielstr.", -1500.0)])
            review_dir = run_annual_review(2025, root, self.rules)
            summary = (review_dir / "annual_summary.txt").read_text(encoding="utf-8")
            neutral = pd.read_csv(review_dir / "neutral_transactions.csv", encoding="utf-8-sig")

            write_fake_report(root, "Jan 2024", [SALARY])
            review_2024 = run_annual_review(2024, root, self.rules)
            has_neutral_2024 = (review_2024 / "neutral_transactions.csv").exists()

        self.assertIn("2 transaction(s): in €0.00, out €2,000.00, net -€2,000.00", summary)
        self.assertIn("Deposits: 1 transaction(s), net -€1,500.00", summary)
        self.assertIn("Transfers: 1 transaction(s), net -€500.00", summary)
        self.assertIn("(matched 'mietkaution', public rule)", summary)
        self.assertEqual(sorted(neutral["Sub-Group"]), ["Deposits", "Transfers"])
        self.assertIn("Matched_Keyword", neutral.columns)
        self.assertFalse(has_neutral_2024)
        self.assertIn("Total spending:  €13.99", summary)  # still excluded from totals

    def test_no_reports_returns_none(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(run_annual_review(2026, root, self.rules))



# --- Bank detection and per-bank parsers (made-up data only) ---------------

from bank_parsers import (  # noqa: E402
    Line,
    Word,
    check_balances,
    detect_bank,
    infer_year,
    letterhead_text,
    parse_german_amount,
    parse_pages,
)
from datetime import date  # noqa: E402


def page(*texts):
    return [Line.from_text(text) for text in texts]


class TestBankDetection(unittest.TestCase):
    def test_banks_are_recognised_from_name_or_bic(self):
        cases = {
            "Deutsche Bank AG, Filiale Musterstadt": "deutsche_bank",
            "Postbank Filiale Braunschweig": "deutsche_bank",
            "COMMERZBANK Kontoauszug vom 31.08.2026": "commerzbank",
            "ING-DiBa AG · 60628 Frankfurt am Main": "ing",
            "Volksbank Musterstadt eG": "volksbank",
            "Raiffeisenbank Beispieltal eG": "volksbank",
            "BIC GENODEF1XXX": "volksbank",
            "Deutsche Kreditbank, Taubenstr. 7-9, 10117 Berlin": "dkb",
            "Musterbank Kontoauszug": None,
        }
        for text, bank in cases.items():
            with self.subTest(text=text):
                self.assertEqual(detect_bank(text), bank)

    def test_payee_names_in_transactions_do_not_change_the_bank(self):
        pages = [
            page(
                "Volksbank Musterstadt eG",
                "Kontoauszug Nr. 1/2027",
                "Bu-Tag Wert Vorgang",
                "02.01. 02.01. Überweisung ING-DiBa Commerzbank 10,00 S",
            )
            + page(*["Fußzeile"] * 8)
        ]
        self.assertEqual(detect_bank(letterhead_text(pages)), "volksbank")


class TestAmounts(unittest.TestCase):
    def test_all_sign_styles(self):
        self.assertEqual(parse_german_amount("+ 1.050,00"), 1050.0)
        self.assertEqual(parse_german_amount("-150,00"), -150.0)
        self.assertEqual(parse_german_amount("45,30-"), -45.30)
        self.assertEqual(parse_german_amount("1.050,00 S"), -1050.0)
        self.assertEqual(parse_german_amount("56,38 H"), 56.38)
        self.assertIsNone(parse_german_amount("Seite 1 von 2"))

    def test_year_is_inferred_across_new_year(self):
        end = date(2027, 1, 31)
        self.assertEqual(infer_year("30.12.", end), "30.12.2026")
        self.assertEqual(infer_year("02.01.", end), "02.01.2027")

    def test_balance_check(self):
        df = pd.DataFrame({"Amount": [100.0, -40.0]})
        self.assertEqual(check_balances(df, 10.0, 70.0)[0], "ok")
        self.assertEqual(check_balances(df, 10.0, 80.0)[0], "mismatch")
        self.assertEqual(check_balances(df, None, 80.0)[0], "unavailable")


class TestBankParsers(unittest.TestCase):
    def assertRows(self, parsed, expected):
        rows = [(t["Date"], t["Amount"]) for t in parsed.transactions]
        self.assertEqual(rows, expected)

    def test_commerzbank(self):
        pages = [
            page(
                "COMMERZBANK",
                "Kontoauszug vom 31.08.2026",
                "Alter Kontostand vom 31.07.2026 2.000,00",
                "Angaben zu den Umsätzen Valuta zu Ihren Lasten zu Ihren Gunsten",
                "Buchungsdatum: 03.08.2026",
                "REWE MARKT GMBH 03.08 45,30-",
                "Kartenzahlung",
                "Buchungsdatum: 04.08.2026",
                "ARBEITGEBER GMBH 04.08 3.100,00",
                "Gehalt August 2026",
                "Neuer Kontostand vom 31.08.2026 5.054,70",
            )
        ]
        parsed = parse_pages("commerzbank", pages)
        self.assertRows(parsed, [("03.08.2026", -45.30), ("04.08.2026", 3100.0)])
        self.assertEqual(parsed.transactions[0]["Description"], "REWE MARKT GMBH Kartenzahlung")
        self.assertEqual((parsed.opening_balance, parsed.closing_balance), (2000.0, 5054.70))

    def test_ing(self):
        pages = [
            page(
                "ING-DiBa AG",
                "Girokonto Nummer 0123456789",
                "Kontoauszug Januar 2027",
                "Alter Saldo 500,00 Euro",
                "Neuer Saldo 2.410,01 Euro",
                "Buchung Buchung / Verwendungszweck Betrag (EUR)",
                "Valuta",
                "02.01.2027 Lastschrift STADTWERKE MUSTERSTADT -89,99",
                "02.01.2027 Strom Januar",
                "Mandat: M-123",
                "15.01.2027 Gehalt/Rente ARBEITGEBER GMBH 2.000,00",
                "15.01.2027 Gehalt Januar",
                "Seite 1 von 1",
            )
        ]
        parsed = parse_pages("ing", pages)
        self.assertRows(parsed, [("02.01.2027", -89.99), ("15.01.2027", 2000.0)])
        self.assertEqual(
            parsed.transactions[0]["Description"],
            "Lastschrift STADTWERKE MUSTERSTADT Strom Januar Mandat: M-123",
        )
        self.assertEqual((parsed.opening_balance, parsed.closing_balance), (500.0, 2410.01))

    def test_volksbank_soll_haben_and_page_break(self):
        pages = [
            page(
                "Volksbank Musterstadt eG",
                "Kontoauszug Nr. 1/2027 erstellt am 31.01.2027",
                "Bu-Tag Wert Vorgang",
                "alter Kontostand vom 31.12.2026 1.500,00 H",
                "30.12. 30.12. Basislastschrift 45,00 S",
                "STADTWERKE MUSTERSTADT",
                "Übertrag auf Blatt 2 1.455,00 H",
                "Volksbank Musterstadt eG · Sitz Musterstadt",
            ),
            page(
                "Bu-Tag Wert Vorgang",
                "Übertrag von Blatt 1 1.455,00 H",
                "02.01. 02.01. Lohn/Gehalt 2.800,00 H",
                "ARBEITGEBER GMBH",
                "neuer Kontostand vom 31.01.2027 4.255,00 H",
            ),
        ]
        parsed = parse_pages("volksbank", pages)
        self.assertRows(parsed, [("30.12.2026", -45.0), ("02.01.2027", 2800.0)])
        self.assertEqual(
            parsed.transactions[0]["Description"], "Basislastschrift STADTWERKE MUSTERSTADT"
        )
        self.assertEqual((parsed.opening_balance, parsed.closing_balance), (1500.0, 4255.0))

    def test_dkb_columns_decide_the_sign(self):
        header = Line(
            [Word("Bu.Tag", 50, 80), Word("Wert", 90, 110), Word("Vorgang", 120, 160),
             Word("Belastung", 380, 420), Word("in", 422, 430), Word("EUR", 432, 450),
             Word("Gutschrift", 470, 510), Word("in", 512, 520), Word("EUR", 522, 540)]
        )

        def tx(text, amount, x1):
            line = Line.from_text(text, start=50)
            line.words.append(Word(amount, x1 - 30, x1))
            return line

        pages = [
            page(
                "Deutsche Kreditbank, Taubenstr. 7-9, 10117 Berlin",
                "Kontoauszug Nummer 001 / 2027 vom 02.12.2026 bis 02.01.2027",
            )
            + [
                header,
                tx("28.12. 28.12. Dauerauftrag", "700,00", 445),
                Line.from_text("Vermieter Beispiel"),
                tx("02.01. 02.01. Zahlungseingang", "50,00", 535),
                Line.from_text("ALTER KONTOSTAND 1.000,00 H EUR"),
                Line.from_text("NEUER KONTOSTAND 350,00 H EUR"),
            ]
        ]
        parsed = parse_pages("dkb", pages)
        self.assertRows(parsed, [("28.12.2026", -700.0), ("02.01.2027", 50.0)])
        self.assertEqual((parsed.opening_balance, parsed.closing_balance), (1000.0, 350.0))


class TestSparkasseParser(unittest.TestCase):
    def test_sparkasse_signs_balance_rows_and_page_break(self):
        pages = [
            page(
                "Sparkasse Musterstadt Kontoauszug Nr. 11/2026",
                "Zeitraum: 01.11.2026 bis 30.11.2026",
                "Buchung Wert Vorgang / Verwendungszweck Betrag (EUR)",
                "01.11.2026 01.11.2026 Alter Kontostand vom 31.10.2026 145,20 +",
                "02.11.2026 02.11.2026 DAUERAUFTRAG -890,00",
                "Vermieter Beispiel",
                "Miete November",
                "Zwischensaldo / Übertrag auf Blatt 2 -744,80",
                "Seite 1 von 2",
            ),
            page(
                "Buchung Wert Vorgang / Verwendungszweck Betrag (EUR)",
                "Übertrag von Blatt 1 -744,80",
                "27.11.2026 27.11.2026 LOHN / GEHALT 3.120,45 +",
                "Beispiel GmbH",
                "30.11.2026 30.11.2026 Neuer Kontostand am 30.11.2026 2.375,65 +",
                "Alter Kontostand (31.10.2026): 145,20 EUR Summe Gutschriften (Haben): + 3.120,45 EUR",
                "Neuer Kontostand (30.11.2026): 2.375,65 EUR Summe Belastungen (Soll): -890,00 EUR",
            ),
        ]
        self.assertEqual(detect_bank(letterhead_text(pages)), "sparkasse")
        parsed = parse_pages("sparkasse", pages)
        rows = [(t["Date"], t["Amount"]) for t in parsed.transactions]
        self.assertEqual(rows, [("02.11.2026", -890.0), ("27.11.2026", 3120.45)])
        self.assertEqual(
            parsed.transactions[0]["Description"], "DAUERAUFTRAG Vermieter Beispiel Miete November"
        )
        self.assertEqual((parsed.opening_balance, parsed.closing_balance), (145.20, 2375.65))


class TestStatementPeriodOtherBanks(unittest.TestCase):
    def test_ing_month_name_header(self):
        self.assertEqual(
            extract_statement_folder_name_from_text(
                "01.12.2026 Lastschrift ... Kontoauszug Januar 2027 Datum 01.02.2027"
            ),
            "Jan 2027",
        )

    def test_closing_balance_date_names_the_month(self):
        self.assertEqual(
            extract_statement_folder_name_from_text(
                "alter Kontostand vom 31.12.2026 ... neuer Kontostand vom 31.01.2027"
            ),
            "Jan 2027",
        )


if __name__ == "__main__":
    unittest.main()


# --- Security fixes ----------------------------------------------------------

from bank_parsers import (  # noqa: E402
    PdfLimitError,
    detect_statement_bank,
    pdf_limit_problem,
    read_pdf_lines,
)
from finance_analyzer import read_report_text, spreadsheet_safe  # noqa: E402
from setup_check import outdated_pdfminer_problem  # noqa: E402


class TestBankDetectionIgnoresTransactions(unittest.TestCase):
    def test_bank_named_in_last_transactions_of_page_one(self):
        # A full first page: its last lines are transactions, not a footer.
        lines = ["Deutsche Bank", "Kontoauszug vom 01.08.2026 bis 31.08.2026",
                 "Buchung Valuta Vorgang Soll Haben"]
        lines += [f"0{day}.08. 0{day}.08. SEPA Lastschrift REWE -10,00" for day in range(1, 8)]
        lines += ["08.08. 08.08. Überweisung an DKB Visa Ausgleich -500,00",
                  "Verwendungszweck Kreditkarte DKB ING-DiBa", "Seite 1 von 2"]
        self.assertEqual(detect_statement_bank([page(*lines)]), "deutsche_bank")

    def test_footer_counts_only_for_bics_and_legal_names(self):
        table = ["Kontoauszug", "Buchung Valuta Vorgang", "01.08. 01.08. Miete -800,00"]
        self.assertEqual(
            detect_statement_bank([page(*table, "Kreditkarte DKB", "BIC COBADEFFXXX")]),
            "commerzbank",
        )
        self.assertIsNone(detect_statement_bank([page(*table, "Kreditkarte DKB")]))

    def test_long_crafted_text_is_checked_quickly(self):
        import time

        start = time.perf_counter()
        detect_bank("Bu-Tag " * 20000)
        self.assertLess(time.perf_counter() - start, 1.0)


class TestSpreadsheetSafeReports(unittest.TestCase):
    def test_formula_text_is_neutralised_and_read_back(self):
        df = pd.DataFrame({
            "Date": ["03.08.2026", "04.08.2026"],
            "Description": ['=HYPERLINK("https://example.invalid","x")', "REWE MARKT"],
            "Amount": [-45.30, -12.00],
        })
        safe = spreadsheet_safe(df)
        self.assertEqual(safe["Description"][0], "'" + df["Description"][0])
        self.assertEqual(safe["Description"][1], "REWE MARKT")
        self.assertEqual(list(safe["Amount"]), [-45.30, -12.00])
        self.assertEqual(df["Description"][0][0], "=")  # original unchanged
        self.assertEqual(read_report_text(safe["Description"][0]), df["Description"][0])
        self.assertEqual(read_report_text("'Apostrophe kept"), "'Apostrophe kept")

    def test_annual_review_reads_neutralised_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "raw_transactions.csv"
            spreadsheet_safe(pd.DataFrame({
                "Date": ["03.08.2026"], "Description": ["+Bonus Gutschrift"], "Amount": [5.0],
            })).to_csv(path, index=False, encoding="utf-8-sig")
            df = annual_review.read_transactions_csv(path)
        self.assertEqual(df["Description"][0], "+Bonus Gutschrift")


class TestPdfLimits(unittest.TestCase):
    def test_oversized_file_is_refused_before_parsing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "big.pdf"
            path.write_bytes(b"%PDF-1.4\n" + b"0" * 2048)
            problem = pdf_limit_problem(path, max_bytes=1024)
            self.assertIn("not processed", problem)
            with mock.patch("bank_parsers.MAX_PDF_BYTES", 1024), \
                 mock.patch("bank_parsers.pdf_limit_problem",
                            lambda p: pdf_limit_problem(p, max_bytes=1024)):
                with self.assertRaises(PdfLimitError):
                    read_pdf_lines(path)


class TestSetupCheckPdfminer(unittest.TestCase):
    def test_old_pdfminer_is_reported(self):
        self.assertIsNotNone(outdated_pdfminer_problem("20251107"))
        self.assertIsNone(outdated_pdfminer_problem("20251230"))
        self.assertIsNone(outdated_pdfminer_problem("20260107"))


class TestConsoleLogging(unittest.TestCase):
    """The console shows plain warnings once; the log file keeps everything."""

    def test_console_shows_only_new_warnings_and_file_keeps_all(self):
        import io
        import logging
        import sys

        import finance_analyzer

        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        stderr = io.StringIO()
        try:
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(sys, "stderr", stderr):
                log_file = finance_analyzer.setup_logging(Path(tmp))
                logging.info("routine progress")
                logging.warning("check this")
                logging.error("already printed", extra=finance_analyzer.SHOWN_ON_SCREEN)
                try:
                    raise ValueError("boom")
                except ValueError:
                    logging.exception("failed")
                for handler in root.handlers:
                    handler.flush()
                    handler.close()
                log_text = Path(log_file).read_text(encoding="utf-8")
        finally:
            root.handlers[:] = saved_handlers
            root.setLevel(saved_level)

        console = stderr.getvalue()
        self.assertEqual(
            console.splitlines(), ["WARNING: check this", "ERROR: failed"]
        )
        self.assertNotIn("Traceback", console)
        for text in ("routine progress", "check this", "already printed", "Traceback"):
            self.assertIn(text, log_text)
