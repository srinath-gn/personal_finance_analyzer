"""
Safe default configuration (committed to Git).

To use your own folders and merchants, copy this file to config.py and edit
config.py. config.py is listed in .gitignore, so it never reaches GitHub.
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent

INPUT_FOLDER = PROJECT_ROOT / "inbox"
ARCHIVE_FOLDER = PROJECT_ROOT / "archive"
ERROR_FOLDER = PROJECT_ROOT / "error"
LOG_FOLDER = PROJECT_ROOT / "logs"

# Parent output folder in which the MMM YYYY report folders are created.
OUTPUT_ROOT = PROJECT_ROOT / "output"

# True only while diagnosing PDF text extraction.
# Debug logs can contain names, addresses, IBANs and transactions.
DEBUG_PDF_TEXT = False

PUBLIC_RULES_FILE = PROJECT_ROOT / "rules" / "default_categories.json"
PRIVATE_RULES_FILE = PROJECT_ROOT / "rules" / "private_categories.json"

# Categories that never get a nudge (python nudges.py and after the monthly
# report). Uncomment to choose your own.
# NUDGE_SKIP_CATEGORIES = {
#     "Housing", "Mandatory Fees", "Government, Legal & Taxes",
#     "Childcare & Schooling", "Healthcare",
# }
