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
from datetime import date
from pathlib import Path
from unittest import mock

import app
import insights
from categorizer import RuleConfigError, RuleSet
from example_statements import EXAMPLE_TODAY, write_examples
from payees import UNNAMED, name_payees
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
        first, second = name_payees(["HOFLADEN MEIER Eier Januar", "HOFLADEN MEIER Kartoffeln"])
        self.assertEqual(first, second)

    def test_shop_behind_the_provider(self):
        self.assertEqual(self.name("PayPal Europe Ihr Einkauf bei Klangwerk Shop").match, "klangwerk shop")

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
        self.assertAlmostEqual(sum(spending("3M", months[i]) for i in (0, 3, 5, 8)), year, 2)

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
        self.assertEqual(view("3M", "2026-11"), ("October to December 2026", "2026-09", None))
        self.assertEqual(view("9M", "2026-11"), ("January to September 2026", None, None))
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
        self.assertEqual(workspace.statements(), {"rows": [], "missing": []})
        self.assertEqual(workspace.payees()["payees"], [])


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

    def test_assigning_again_replaces_the_first_choice(self):
        key = self.payee("Hofladen Meier")["key"]
        self.workspace.assign(key, "Dining")
        self.workspace.assign(key, "Groceries")
        self.assertEqual([p["category"] for p in self.saved_rules()["payees"]], ["Groceries"])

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
