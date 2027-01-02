"""
One user's statements, category rules and settings, with the changes the
desktop app can make to them. Independent of the window, so it can be tested
without one.
"""
from __future__ import annotations

import json
import shutil
import threading
from datetime import date
from pathlib import Path

import insights
from categorizer import OTHER, PARTS, RuleConfigError, RuleSet, loosen, normalize, payee_words
from payees import display_name
from statement_store import StatementStore, write_json

OWN_ACCOUNT = "Transfers"  # standard category for money moved between own accounts
CATEGORY_TYPES = {
    "fixed": {"fixed": True, "neutral": False},
    "flexible": {"fixed": False, "neutral": False},
    "neutral": {"fixed": False, "neutral": True},
    "income": {"fixed": False, "neutral": False},
}
MAX_NAME_LENGTH = 40
MAX_PAYEE_LENGTH = 60


class ChangeError(ValueError):
    """A change that cannot be made, with a message for the user."""


class Workspace:
    def __init__(self, folder, public_rules_file, private_rules_file=None, today=date.today):
        self.store = StatementStore(folder)
        self.public_rules_file = Path(public_rules_file)
        self.private_rules_file = Path(private_rules_file or Path(folder) / "private_categories.json")
        self.today = today
        self.rules_error = None
        self._cache_key = None
        self._rules = None
        self._ledger = None
        self._ledger_revision = None  # of the statements in the ledger
        self._undo = None
        self._lock = threading.RLock()

    # --- Rules and calculated payments

    def _private(self):
        """The private rules file as a dict; empty when there is none yet."""
        try:
            data = json.loads(self.private_rules_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"_about": "Personal category rules. Never commit this file.", "version": 1, "merchants": []}
        except ValueError as error:
            raise ChangeError(f"The category file {self.private_rules_file} is not valid: {error}") from error
        if not isinstance(data, dict):
            raise ChangeError(f"The category file {self.private_rules_file} is not valid.")
        return data

    def _refresh(self):
        """Recalculate when a statement or a rule has changed."""
        try:
            stat = self.private_rules_file.stat()
            file_key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            file_key = None
        key = (self.store.revision, file_key)
        if key == self._cache_key:
            return

        self.rules_error = None
        previous = self._rules
        payee_names, own_account = {}, OWN_ACCOUNT
        try:
            self._rules = RuleSet.from_files(self.public_rules_file, self.private_rules_file)
            payee_names = {
                payee_words(p): (p.get("name") or p["match"], p.get("chosen") is True)
                for p in self._private().get("payees", [])
            }
            own_account = self._renamed().get(OWN_ACCOUNT, OWN_ACCOUNT)
        except (RuleConfigError, ChangeError) as error:
            # A typing error in a file edited by hand must not hide the
            # statements: continue with the public rules and say why.
            self._rules = RuleSet.from_files(self.public_rules_file)
            self.rules_error = str(error)
        if previous and self.store.records:
            self._rules.reuse_results(previous)
        if self._ledger_revision == self.store.revision:
            self._ledger = insights.with_rules(self._ledger, self._rules, payee_names, own_account)
        else:
            self._ledger = insights.build_ledger(self.store, self._rules, payee_names, own_account)
            self._ledger_revision = self.store.revision
        self._cache_key = key

    @property
    def rules(self):
        with self._lock:
            self._refresh()
            return self._rules

    @property
    def ledger(self):
        with self._lock:
            self._refresh()
            return self._ledger

    # --- Pages

    def view(self, span, month):
        with self._lock:
            return insights.build_view(
                self.ledger, self.store.records, self.rules, span,
                insights.parse_month_key(month) if month else None, self.today(),
            )

    def payees(self):
        with self._lock:
            try:
                own_account = self._renamed().get(OWN_ACCOUNT, OWN_ACCOUNT)
            except ChangeError:
                own_account = OWN_ACCOUNT
            return {
                "payees": insights.payee_list(self.ledger),
                "own_account": own_account,
                **insights.category_list(self.ledger, self.rules, self._own_categories()),
            }

    def payee_payments(self, payee_key):
        with self._lock:
            return {"payments": insights.payee_payments(self.ledger, payee_key)}

    def statements(self):
        """All statements in the order of their month, and what is missing."""
        with self._lock:
            ledger = self.ledger
            rows = [self._statement_row(record, ledger) for record in self.store.records.values()]
            rows.sort(key=lambda row: (row["sort"], row["name"]))
            missing = [(m, "") for m in ledger.missing(self.today())]
            return {
                "rows": rows,
                "missing": [
                    {"month": insights.month_key(m), "name": insights.MONTHS[m[1] - 1], "year": m[0], "account": account}
                    for m, account in sorted(missing + ledger.missing_accounts(self.today()))
                ],
                "accounts": [account.label for account in ledger.accounts] if ledger.labels else [],
                "without_account": self._without_account(ledger, rows),
            }

    def _without_account(self, ledger, rows):
        """
        The months of statements stored before the app read the account, when
        it matters: another account is known, or a statement was left out.
        """
        old = [row for row in rows if "account" not in self.store.records[row["id"]]]
        if not ledger.labels and not any(row["not_used"] for row in old):
            return []
        return [row["label"] for row in old]

    def _statement_row(self, record, ledger):
        months = sorted(ledger.used.get(record["id"], []))
        shown = months or [(record["year"], record["month"])]
        first, last = shown[0], shown[-1]
        label = f"{insights.MONTHS[first[1] - 1][:3]} {first[0]}"
        if last != first:
            label = f"{insights.MONTHS[first[1] - 1][:3]} to {insights.MONTHS[last[1] - 1][:3]} {last[0]}"
        return {
            "id": record["id"],
            "name": record["name"],
            "bank": ledger.labels.get(record["id"], record["bank"]),
            "label": label,
            "sort": insights.month_key(first),
            "count": len(record["transactions"]),
            "balance": record["balance"],
            "difference": insights.eur(abs(record["difference"])) if record["difference"] else "",
            "not_used": ledger.not_used.get(record["id"], ""),
            "no_account": record.get("account", "") is None,  # none is printed
        }

    def statement_detail(self, statement_id):
        record = self.store.records[statement_id]
        eur = insights.eur
        total = sum(amount for _, _, amount in record["transactions"])
        return {
            "id": statement_id,
            "name": record["name"],
            "bank": self.ledger.labels.get(statement_id, record["bank"]),
            "balance": record["balance"],
            "opening": eur(record["opening"]) if record["opening"] is not None else None,
            "closing": eur(record["closing"]) if record["closing"] is not None else None,
            "total": eur(total),
            "difference": eur(abs(record["difference"])) if record["difference"] else None,
            "report": record.get("report"),
            "can_open": bool(record["path"]) and Path(record["path"]).is_file(),
            "payments": [
                {"date": day, "text": text, "amount": eur(amount)}
                for day, text, amount in record["transactions"]
            ],
        }

    # --- Changes. Each one can be undone until the next change.

    def _own_categories(self):
        """Names of the categories that exist only in the private file."""
        try:
            private = self._private()
            public = RuleSet.from_files(self.public_rules_file).categories
        except (ChangeError, RuleConfigError):
            return set()
        return {
            entry["name"].strip()
            for entry in private.get("categories", [])
            if isinstance(entry, dict) and "replaces" not in entry and entry.get("name", "").strip() not in public
        }

    def _renamed(self):
        """{first name: current name} of renamed standard categories."""
        return {
            entry["replaces"]: entry["name"].strip()
            for entry in self._private().get("categories", [])
            if isinstance(entry, dict) and "replaces" in entry and entry["replaces"] != entry["name"].strip()
        }

    def _save_rules(self, data):
        """Check the changed rules, keep a copy of the old file, and save."""
        before = self.private_rules_file.read_bytes() if self.private_rules_file.exists() else None
        try:
            RuleSet.from_dicts(json.loads(self.public_rules_file.read_text(encoding="utf-8")), data)
        except RuleConfigError as error:
            raise ChangeError(f"The category file could not be changed. {error}") from error
        backup = self.private_rules_file.with_name(self.private_rules_file.stem + ".backup.json")
        if before is not None:
            shutil.copy2(self.private_rules_file, backup)
        write_json(self.private_rules_file, data)
        # Two quick changes can share a file time, so always recalculate.
        self._cache_key = None

        def restore():
            if before is None:
                self.private_rules_file.unlink(missing_ok=True)
            else:
                self.private_rules_file.write_bytes(before)
            self._cache_key = None

        self._undo = restore

    @property
    def can_undo(self):
        return self._undo is not None

    def undo(self):
        with self._lock:
            if self._undo is None:
                raise ChangeError("There is no change to undo.")
            action, self._undo = self._undo, None
            action()

    def assign(self, payee_key, category, new_type=None):
        """
        Assign a payee to a category for all past and future payments. With
        `new_type`, the category is created first.
        """
        with self._lock:
            payee = self._payee(payee_key)
            data = self._private()
            if new_type is not None:
                category = self._add_category(data, category, new_type)
            else:
                self._require(category)
            self._assign(data, payee, category)
            self._save_assigned(data, payee, category)
        return self._assigned_message(payee, category, new_type)

    def _save_assigned(self, data, payee, category):
        """Save, and take it back when the payee did not get the category."""
        self._save_rules(data)
        changed = next((p for p in insights.payee_list(self.ledger) if p["key"] == payee["key"]), None)
        if changed is None or changed["category"] != category:
            self.undo()
            raise ChangeError(f"{payee['name']} could not be assigned to “{category}”.")

    @staticmethod
    def _assigned_message(payee, category, new_type):
        if new_type is not None:
            return f"“{category}” has been created. {payee['name']} has been assigned to it."
        return f"{payee['name']} has been assigned to “{category}”."

    def _with_words(self, data, payee, words, name, category):
        """
        Identify payments by `words`, which the user has picked from one of
        them, instead of by the payee the app has found. `words` is a list;
        words next to each other are one item. Returns the new payee.
        """
        match = PARTS.join(dict.fromkeys(part for part in (loosen(normalize(w)) for w in words) if part))
        if not match:
            raise ChangeError("Please select at least one word.")
        if payee["chosen"]:  # the new words replace the ones picked before
            data["payees"] = self._without(data, payee)
        name = " ".join(str(name or "").split()) or display_name(" ".join(words))[:MAX_PAYEE_LENGTH].strip()
        if len(name) > MAX_PAYEE_LENGTH:
            raise ChangeError(f"Please use at most {MAX_PAYEE_LENGTH} characters for the name.")
        new = {"key": f"{payee['direction']}|{match}", "name": name, "chosen": True}
        self._assign(data, new, category)
        return new

    def find_payments(self, payee_key, words):
        """What the words would identify, before anything is saved."""
        with self._lock:
            payee = self._payee(payee_key)
            data = self._private()
            # The category does not matter for which payments are found.
            new = self._with_words(data, payee, words, "", next(iter(self.rules.categories)))
            try:
                rules = RuleSet.from_dicts(json.loads(self.public_rules_file.read_text(encoding="utf-8")), data)
            except RuleConfigError as error:
                raise ChangeError(f"The category file is not valid. {error}") from error
            rules.reuse_results(self.rules)
            direction, match = new["key"].split("|", 1)
            return {
                "name": new["name"],
                **insights.payments_with(self.ledger, rules, direction, match, payee_key),
            }

    def assign_words(self, payee_key, words, name, category, new_type=None):
        """Assign all payments with these words to a category, under this name."""
        with self._lock:
            payee = self._payee(payee_key)
            data = self._private()
            if new_type is not None:
                category = self._add_category(data, category, new_type)
            else:
                self._require(category)
            new = self._with_words(data, payee, words, name, category)
            self._save_assigned(data, new, category)
        return {"message": self._assigned_message(new, category, new_type), "key": new["key"]}

    def unassign(self, payee_key):
        """Take back the user's choice; the standard rules apply again."""
        with self._lock:
            payee = self._payee(payee_key)
            data = self._private()
            if payee["broad"]:
                payee = {**payee, "key": f"{payee['direction']}|{payee['broad']}", "name": f"all “{payee['broad']}” payments"}
            kept = self._without(data, payee)
            if len(kept) == len(data.get("payees", [])):
                raise ChangeError(f"You have not assigned a category to {payee['name']}.")
            data["payees"] = kept
            self._save_rules(data)
        if payee["chosen"]:
            return f"Your words and category for {payee['name']} have been removed."
        return f"Your category for {payee['name']} has been removed."

    def _payee(self, payee_key):
        for payee in insights.payee_list(self.ledger):
            if payee["key"] == payee_key:
                return payee
        raise ChangeError("This payee is no longer in your statements.")

    @staticmethod
    def _without(data, payee):
        """The assigned payees in the private file, without this one."""
        direction, match = payee["key"].split("|", 1)
        return [
            p for p in data.get("payees", [])
            if not (payee_words(p) == match and p.get("direction", "any") in (direction, "any"))
        ]

    def _assign(self, data, payee, category):
        direction, match = payee["key"].split("|", 1)
        kept = self._without(data, payee)
        entry = {"name": payee["name"], "match": match, "category": category, "direction": direction}
        kept.append({**entry, "chosen": True} if payee["chosen"] else entry)
        data["payees"] = kept

    def _require(self, name):
        if name not in self.rules.categories:
            raise ChangeError(f"The category “{name}” does not exist.")
        return self.rules.categories[name]

    def _check_name(self, name, instead_of=None):
        name = " ".join(str(name or "").split())
        if not name:
            raise ChangeError("Please enter a name for the category.")
        if len(name) > MAX_NAME_LENGTH:
            raise ChangeError(f"Please use at most {MAX_NAME_LENGTH} characters.")
        taken = {n.lower() for n in self.rules.categories if n != instead_of}
        # A renamed standard category still owns its first name.
        taken |= {
            first.lower() for first, current in self._renamed().items() if current != instead_of
        }
        if name.lower() in taken | {OTHER.lower(), insights.NO_CATEGORY.lower()}:
            raise ChangeError(f"A category named “{name}” already exists.")
        return name

    def _add_category(self, data, name, kind):
        name = self._check_name(name)
        if kind not in CATEGORY_TYPES:
            raise ChangeError("Please choose a type for the category.")
        direction = {"income": "income", "neutral": "any"}.get(kind, "expense")
        data.setdefault("categories", []).append(
            {"name": name, "direction": direction, **CATEGORY_TYPES[kind]}
        )
        return name

    def create_category(self, name, kind):
        with self._lock:
            data = self._private()
            name = self._add_category(data, name, kind)
            self._save_rules(data)
        return f"“{name}” has been created."

    def _category_entry(self, data, name):
        """The private entry for a category, added when it is a public one."""
        for entry in data.setdefault("categories", []):
            if entry.get("name", "").strip() == name:
                return entry
        entry = {"name": name, "replaces": name}
        data["categories"].append(entry)
        return entry

    def rename_category(self, name, new_name):
        with self._lock:
            self._require(name)
            new_name = self._check_name(new_name, instead_of=name)
            data = self._private()
            self._category_entry(data, name)["name"] = new_name
            for payee in data.get("payees", []):
                if payee.get("category") == name:
                    payee["category"] = new_name
            for merchant in data.get("merchants", []):
                if merchant[0] == name:
                    merchant[0] = new_name
            self._save_rules(data)
        return f"“{name}” has been renamed to “{new_name}”."

    def set_category_type(self, name, kind):
        with self._lock:
            allowed = {"income", "neutral"} if self._require(name).direction == "income" else {
                "fixed", "flexible", "neutral",
            }
            if kind not in allowed:
                raise ChangeError("This type is not available for the category.")
            data = self._private()
            self._category_entry(data, name).update(CATEGORY_TYPES[kind])
            self._save_rules(data)
        return f"The type of “{name}” has been changed."

    def delete_category(self, name):
        with self._lock:
            if name not in self._own_categories():
                raise ChangeError("Only categories you have created can be deleted.")
            data = self._private()
            data["categories"] = [c for c in data["categories"] if c.get("name", "").strip() != name]
            in_use = [p for p in data.get("payees", []) if p.get("category") == name]
            data["payees"] = [p for p in data.get("payees", []) if p.get("category") != name]
            merchants = data.get("merchants", [])
            data["merchants"] = [m for m in merchants if m[0] != name]
            self._save_rules(data)
        released = bool(in_use) or len(data["merchants"]) < len(merchants)
        return f"“{name}” has been deleted." + (" Its payees no longer have this category." if released else "")

    def remove_statement(self, statement_id):
        with self._lock:
            record = self.store.remove(statement_id)
            self._undo = lambda: self.store.restore(record)
        return f"{record['name']} has been removed. The PDF itself was not changed."

    def delete_everything(self):
        """Remove all statements. Categories stay, and there is no undo."""
        with self._lock:
            self.store.remove_all()
            self._undo = None
