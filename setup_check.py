"""
Setup check for the Personal Finance Analyzer.

Imported first by finance_analyzer.py and annual_review.py, so a missing
package or an old Python stops with an instruction instead of a traceback.

Run it on its own to check an installation:

    python setup_check.py
"""
import importlib
import importlib.util
import sys

MIN_PYTHON = (3, 10)

# Import name -> package name in requirements.txt
REQUIRED_PACKAGES = {
    "pdfplumber": "pdfplumber",
    "pandas": "pandas",
    "matplotlib": "matplotlib",
}

# pdfminer.six (installed with pdfplumber) before this release loads CMap
# files with pickle, which a crafted PDF can abuse to run code
# (CVE-2025-64512 and its follow-up fix).
MIN_PDFMINER_VERSION = "20251230"

INSTALL_HINT = (
    "Install the required packages from the project folder with:\n"
    "    python -m pip install -r requirements.txt\n"
    "If you use a virtual environment (.venv), activate it first, then run the "
    "command again."
)


def find_problems():
    """Return a list of human-readable setup problems (empty when ready)."""
    problems = []

    if sys.version_info < MIN_PYTHON:
        problems.append(
            "Python {}.{} or later is required; this is Python {}.{}.".format(
                *MIN_PYTHON, *sys.version_info[:2]
            )
        )

    missing = []
    for module_name, package_name in REQUIRED_PACKAGES.items():
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing.append(package_name)

    if missing:
        problems.append(
            "Missing Python package(s): " + ", ".join(missing) + ".\n" + INSTALL_HINT
        )
    else:
        problem = outdated_pdfminer_problem()
        if problem:
            problems.append(problem)

    return problems


def outdated_pdfminer_problem(installed=None):
    """
    Return a message when the installed pdfminer.six has the known
    security problem, or None. Versions are dates (YYYYMMDD), so comparing
    the leading digits is enough.
    """
    if installed is None:
        try:
            from importlib.metadata import PackageNotFoundError, version

            installed = version("pdfminer.six")
        except PackageNotFoundError:
            return None

    digits = "".join(ch for ch in str(installed).split(".")[0] if ch.isdigit())
    if len(digits) == 8 and digits < MIN_PDFMINER_VERSION:
        return (
            f"pdfminer.six {installed} has a known security problem "
            "(unsafe loading of font files, CVE-2025-64512).\n"
            "Update the packages from the project folder with:\n"
            "    python -m pip install -U -r requirements.txt"
        )
    return None


def require_setup():
    """Exit with a clear message if Python or a required package is missing."""
    if getattr(sys, "frozen", False):
        return  # The packaged app brings its own Python and packages.
    problems = find_problems()
    if problems:
        print("\nSETUP PROBLEM:\n" + "\n\n".join(problems), file=sys.stderr)
        print(f"\nPython in use: {sys.executable}", file=sys.stderr)
        raise SystemExit(1)


def main():
    problems = find_problems()
    print(f"Python {sys.version.split()[0]} at {sys.executable}")

    if problems:
        print("\nSETUP PROBLEM:\n" + "\n\n".join(problems))
        return 1

    for module_name in REQUIRED_PACKAGES:
        module = importlib.import_module(module_name)
        print(f"  {module_name} {getattr(module, '__version__', '?')}")

    from categorizer import RuleConfigError, RuleSet
    from finance_analyzer import PRIVATE_RULES_FILE, PUBLIC_RULES_FILE

    try:
        rules = RuleSet.from_files(PUBLIC_RULES_FILE, PRIVATE_RULES_FILE)
    except RuleConfigError as error:
        print(f"\nCategory rules have a problem: {error}")
        return 1

    print(
        f"  Category rules OK: {len(rules.category_names)} categories, "
        f"{len(rules.rules)} keyword rules"
    )
    if importlib.util.find_spec("webview") is None:
        print("  Desktop app: not installed (python -m pip install -r requirements-app.txt)")
    else:
        print("  Desktop app: ready (python app.py)")

    print("\nReady. Put one statement PDF in inbox/ and run: python finance_analyzer.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
