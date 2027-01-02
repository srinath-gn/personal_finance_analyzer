"""
Desktop app for the Personal Finance Analyzer.

    python app.py

Opens a window in which statement PDFs are added by drag and drop and the
insights are shown. The page in the window (app_ui/) is served to it on this
computer only (127.0.0.1); nothing is loaded from or sent to the internet.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import functools
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if sys.stdout is None:  # the packaged app has no console to print to
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import finance_analyzer
from annual_review import is_statement_pdf
from bank_parsers import MAX_PDF_BYTES, SUPPORTED_BANKS, read_pdf_lines, read_pdf_lines_again
from example_statements import EXAMPLE_TODAY, write_examples
from statement_store import (
    APP_NAME,
    DuplicateStatement,
    StatementError,
    default_data_folder,
    masked_layout,
)
from version import __version__
from workspace import ChangeError, Workspace

PROJECT_FOLDER = Path(__file__).resolve().parent
PAGE = PROJECT_FOLDER / "app_ui" / "index.html"
PUBLIC_RULES = PROJECT_FOLDER / "rules" / "default_categories.json"
THEMES = ("Lavender", "Navy", "Graphite")
MAX_FOLDER_FILES = 500
PDF_FILTER = ("PDF files (*.pdf)",)


def private_rules_file(data_folder):
    """
    The category file next to the source code, shared with the command line
    tools. The packaged app has no source folder and uses its data folder.
    """
    if getattr(sys, "frozen", False):
        return Path(data_folder) / "private_categories.json"
    return Path(finance_analyzer.PRIVATE_RULES_FILE)


def open_with_system(path):
    """Open a file or folder in the program the system uses for it."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - a path from this app's own records
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def answer(method):
    """
    Run one call from the page at a time and always return a dict: the
    result, or {"error": message} to be shown to the user.
    """

    @functools.wraps(method)
    def call(self, *args):
        with self._lock:
            try:
                return method(self, *args) or {}
            except ChangeError as error:
                return {"error": str(error)}
            except OSError as error:
                logging.exception("File access failed")
                return {"error": f"The change could not be saved. {error.strerror or error}"}
            except Exception:
                logging.exception("Unexpected error")
                return {"error": "An unexpected error occurred. Your statements were not changed."}

    return call


class Api:
    """
    Everything the page can ask for. Only names without a leading
    underscore can be called from the page.
    """

    def __init__(self, data_folder=None, rules_file=None):
        self._data_folder = Path(data_folder or default_data_folder())
        self._own = Workspace(
            self._data_folder, PUBLIC_RULES, rules_file or private_rules_file(self._data_folder)
        )
        self._current = self._own
        self._example_folder = None
        self._files = {}  # token -> path chosen in a dialog
        self._window = None
        self._lock = threading.RLock()

    # --- State and pages

    @answer
    def get_state(self):
        workspace = self._current
        unreadable = len(workspace.store.unreadable)
        note = ""
        if workspace.rules and workspace.rules_error:
            note = f"Your own categories are not in use. {workspace.rules_error}"
        elif unreadable:
            note = f"{unreadable} stored statement(s) could not be loaded. Please add the PDFs again."
        theme = self._own.store.settings().get("theme")
        return {
            "version": __version__,
            "theme": theme if theme in THEMES else THEMES[0],
            "statements": len(workspace.store.records),
            "example": self._example_folder is not None,
            "banks": list(SUPPORTED_BANKS.values()),
            "max_bytes": MAX_PDF_BYTES,
            "folder": str(self._data_folder),
            "rules_file": str(self._own.private_rules_file),
            "can_undo": workspace.can_undo,
            "note": note,
        }

    @answer
    def statements(self):
        return self._current.statements()

    @answer
    def statement_detail(self, statement_id):
        self._require_statement(statement_id)
        return self._current.statement_detail(statement_id)

    @answer
    def insights(self, span, month):
        return {"view": self._current.view(span, month)}

    @answer
    def payees(self):
        return self._current.payees()

    @answer
    def payee_payments(self, payee_key):
        return self._current.payee_payments(payee_key)

    # --- Adding statements

    @answer
    def choose_pdfs(self):
        import webview

        chosen = self._window.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True, file_types=PDF_FILTER
        )
        return self._remember(Path(path) for path in chosen or [])

    @answer
    def choose_folder(self):
        import webview

        chosen = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not chosen:
            return {"files": []}
        folder = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
        found = []
        # A subfolder without access is skipped.
        for parent, folders, names in os.walk(folder):
            folders.sort()
            found += [Path(parent) / name for name in sorted(names) if is_statement_pdf(Path(parent) / name)]
            if len(found) > MAX_FOLDER_FILES:
                raise ChangeError(
                    f"The folder holds more than {MAX_FOLDER_FILES} PDFs. Please choose a smaller folder."
                )
        if not found:
            raise ChangeError("No PDFs were found in this folder.")
        return self._remember(found)

    def _remember(self, paths):
        files = []
        for path in paths:
            token = os.urandom(8).hex()
            self._files[token] = path
            files.append({"token": token, "name": path.name})
        return {"files": files}

    @answer
    def add_file(self, token):
        """Read one PDF chosen in a dialog. The page calls this file by file."""
        path = self._files.pop(token, None)
        if path is None:
            raise ChangeError("Please choose the file again.")
        return self._add(path, remember_path=True)

    @answer
    def add_data(self, name, content):
        """Read one PDF dropped on the window, whose path is not known."""
        name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", Path(str(name)).name)[-120:].strip(". ") or "statement.pdf"
        if len(content) > MAX_PDF_BYTES * 4 // 3 + 4:
            limit = MAX_PDF_BYTES // 1024 // 1024
            return self._failure(name, "Too large", f"{name} is larger than {limit} MB and was not processed.")
        try:
            data = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError):
            return self._failure(name, "Could not be read", f"{name} could not be read. Please add it again.")
        with tempfile.TemporaryDirectory(prefix="finance-analyzer-") as folder:
            path = Path(folder) / name
            path.write_bytes(data)
            return self._add(path, remember_path=False)

    def _add(self, path, remember_path):
        try:
            record = self._current.store.add(path, remember_path)
        except DuplicateStatement as error:
            return {"status": "duplicate", "name": path.name, "text": str(error)}
        except StatementError as error:
            return {**self._failure(path.name, error.label, str(error)), "details": masked_layout(path, error.label)}
        return {"status": "added", "name": path.name, "id": record["id"]}

    @staticmethod
    def _failure(name, label, text):
        return {"status": "failed", "name": name, "label": label, "text": text}

    @answer
    def start_examples(self):
        """Switch to made-up statements in a temporary folder."""
        self._leave_examples()
        self._example_folder = tempfile.TemporaryDirectory(prefix="finance-analyzer-example-")
        folder = Path(self._example_folder.name)
        self._current = Workspace(folder / "data", PUBLIC_RULES, today=lambda: EXAMPLE_TODAY)
        return self._remember(write_examples(folder / "statements"))

    @answer
    def leave_examples(self):
        self._leave_examples()

    def _leave_examples(self):
        self._current = self._own
        if self._example_folder:
            self._example_folder.cleanup()
            self._example_folder = None

    # --- Changes

    def _require_statement(self, statement_id):
        if statement_id not in self._current.store.records:
            raise ChangeError("This statement is no longer available.")

    @answer
    def remove_statement(self, statement_id):
        self._require_statement(statement_id)
        return {"message": self._current.remove_statement(statement_id)}

    @answer
    def assign(self, payee_key, category, new_type=None):
        return {"message": self._current.assign(payee_key, category, new_type)}

    @answer
    def find_payments(self, payee_key, words):
        return self._current.find_payments(payee_key, words)

    @answer
    def assign_words(self, payee_key, words, name, category, new_type=None):
        return self._current.assign_words(payee_key, words, name, category, new_type)

    @answer
    def unassign(self, payee_key):
        return {"message": self._current.unassign(payee_key)}

    @answer
    def create_category(self, name, kind):
        return {"message": self._current.create_category(name, kind)}

    @answer
    def rename_category(self, name, new_name):
        return {"message": self._current.rename_category(name, new_name)}

    @answer
    def set_category_type(self, name, kind):
        return {"message": self._current.set_category_type(name, kind)}

    @answer
    def delete_category(self, name):
        return {"message": self._current.delete_category(name)}

    @answer
    def undo(self):
        self._current.undo()

    @answer
    def set_theme(self, theme):
        if theme in THEMES:
            self._own.store.save_setting("theme", theme)

    @answer
    def delete_statements(self):
        self._current.delete_everything()
        return {"message": "All statements have been deleted from the app. Your PDFs were not changed."}

    # --- Other programs

    @answer
    def open_statement(self, statement_id):
        self._require_statement(statement_id)
        path = self._current.store.records[statement_id]["path"]
        if not path or not is_statement_pdf(path):
            raise ChangeError("The PDF is no longer in its original place.")
        open_with_system(path)

    @answer
    def open_data_folder(self):
        self._data_folder.mkdir(parents=True, exist_ok=True)
        open_with_system(self._data_folder)


# --- Self-check ------------------------------------------------------------


def check_engine():
    """Read the example statements from PDF to insights. Returns problems."""
    with tempfile.TemporaryDirectory() as folder:
        api = Api(Path(folder) / "data", Path(folder) / "private_categories.json")
        files = api.start_examples()["files"]
        first = api._files[files[0]["token"]]
        texts = [
            [line.text for page in read(first) for line in page]
            for read in (read_pdf_lines, read_pdf_lines_again)
        ]
        results = [api.add_file(file["token"])["status"] for file in files]
        view = api.insights("Year", None).get("view") or {}
        api.leave_examples()
    problems = []
    if texts[0] != texts[1]:
        problems.append("The two PDF libraries read different text from an example statement")
    if results.count("added") != 10 or results.count("failed") != 1:
        problems.append(f"10 example statements and 1 scan expected, got {results}")
    if not view.get("title", "").startswith("Savings in 2026"):
        problems.append(f"Unexpected insights: {view.get('title')}")
    return problems


def check_window(window, problems, notes, timeout=120):
    """Use the page like a person: load the examples and wait for insights."""
    # The caller can say when it started the program, to include loading it.
    started = float(os.environ.get("FINANCE_ANALYZER_STARTED") or time.time())
    script = "document.querySelector('h1') ? document.querySelector('h1').textContent : ''"

    def wait_for(text):
        end = time.monotonic() + timeout
        shown = ""
        while time.monotonic() < end:
            shown = window.evaluate_js(script) or ""
            if text in shown:
                return True
            time.sleep(0.5)
        problems.append(f"“{text}” expected in the window, but it shows “{shown}”")
        return False

    def click(selector):
        window.evaluate_js(f"document.querySelector('{selector}').click()")

    try:
        # The first start of the system's browser can take longer than the
        # 20 seconds after which evaluate_js gives up.
        if not window.events.loaded.wait(timeout):
            problems.append(f"The page was not loaded within {timeout} seconds")
        elif wait_for("Add your bank statements"):
            notes.append(f"Ready after {time.time() - started:.1f} seconds.")
            click("[data-key=examples]")
            if wait_for("Statements processed: 10 of 11"):
                click("[data-key=nav-Insights]")
                wait_for("Savings in November")
    except Exception as error:
        problems.append(f"The window could not be checked: {error!r}")
    finally:
        window.destroy()


def report(problems, file=None, notes=()):
    text = "\n".join([*problems, *notes] if problems else [*notes, "Check passed."])
    print(text)
    if file:
        Path(file).write_text(text + "\n", encoding="utf-8")
    return 1 if problems else 0


# --- Start -----------------------------------------------------------------


def parse_arguments():
    parser = argparse.ArgumentParser(description="Start the desktop app.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--check", action="store_true", help="read example statements without a window, then exit")
    parser.add_argument("--check-window", action="store_true", help="open the window, try the examples, then exit")
    parser.add_argument("--check-report", metavar="FILE", help="also write the result of a check to this file")
    return parser.parse_args()


def main():
    arguments = parse_arguments()
    # Descriptions and amounts never go to a log, only what went wrong.
    logging.basicConfig(level=logging.ERROR)
    if arguments.check:
        return report(check_engine(), arguments.check_report)

    try:
        import webview
    except ImportError:
        print(
            "The desktop app needs one more package. Install it from the project folder with:\n"
            "    python -m pip install -r requirements-app.txt"
        )
        return 1

    check_folder = tempfile.TemporaryDirectory() if arguments.check_window else None
    api = Api(
        check_folder.name if check_folder else None,
        Path(check_folder.name) / "private_categories.json" if check_folder else None,
    )
    window = webview.create_window(
        APP_NAME, str(PAGE), js_api=api, width=1240, height=860, min_size=(420, 560),
        background_color="#4f5d75", text_select=True,
    )
    api._window = window

    if check_folder:
        problems, notes = [], []
        webview.start(check_window, (window, problems, notes))
        return report(problems, arguments.check_report, notes)
    webview.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
