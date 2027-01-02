# Changelog

Notable changes to this project are documented here.

## [Unreleased]

### Added
- The desktop app adds the statements of several bank accounts together. Before, only one statement counted when two accounts had one for the same month, so the totals were too low. Accounts are recognised by the IBAN or account number in the statement.
- Transfers between your own accounts are recognised on both statements and count neither as income nor as spending.
- With several accounts, the app shows which accounts a period contains and which account has a missing statement.

### Changed
- Statements stored by an earlier version have no account. They can be added again and are replaced; the app asks for it when it matters.

## [2.0.1] - 2027-01-02

### Added
- Change the payee: select the words in a payment that identify it, for example its purpose. Ctrl (Cmd on a Mac) adds single words, Shift all words in between. The app shows which payments contain these words before you save. Payments under one name, such as your own, can this way have different names and categories.

### Changed
- Saving a category takes about a sixth of the time. Only the payments that the change can affect are categorized again, and the statements are not combined anew.
- The start page has a clear area for dragging PDFs or a folder, and the statements page says that more can be dragged into the window.

### Fixed
- The downloads for Windows and Mac are attached to a release automatically. For 2.0.0 this step failed.

## [2.0.0] - 2026-12-31

The first version with a desktop app. The command line tools work as before.

### Added
- Desktop app (`python app.py`, or a download for Windows and Mac): add statement PDFs by drag and drop or from a folder, check them against their closing balance, and see savings, fixed costs, flexible spending and categories for a month, a quarter or a year.
- Assign a payee to a category in the app. The choice applies to all months and to the command line reports. Categories can be created, renamed, changed in type and deleted, and the last change can be undone. The type of a category (fixed or flexible) can also be changed on the insights page. A wrong category can be changed or removed at any time, from the list of payees or from the list of categories.
- The single payments of a payee are listed before a category is chosen, and a selected category is marked at once.
- A PDF whose text cannot be read is tried again with a second PDF library (PDFium). For a PDF that still fails, the app can show a description of its layout with all names and numbers replaced.
- Deutsche Bank statements until July 2023 whose PDFs store wrong character codes (`0NK0TK2023` instead of `01.07.2023`) are repaired while reading.
- Statements whose text falls apart (`- 20,1 1` instead of `- 20,11`, `vom 3 1.08.2024`, `Ka rtenzahlung`) are read completely: gaps inside amounts, dates and words of the form are closed.
- For a statement that does not match its closing balance, the app can show the same description of the layout. A statement read by an older version can be added again and is replaced.
- Payees are named after the merchant. A payment provider (Klarna, SumUp, Zettle, PayPal, Wise) or a city is no longer shown as the payee. When a statement prints no merchant, each payment is listed on its own.
- Postbank statements in the layout used until 2023. Other unknown layouts are read only when the payments match the printed balances.
- Missing months, unreadable PDFs, balance differences and payees without a category are listed with a button that leads to the next step.
- Three colour schemes: Lavender, Navy and Graphite.
- Example statements with made-up data, to try the app without your own PDFs.
- `private_categories.json` can hold your own `categories` and `payees`. Existing files work unchanged.
- Windows and Mac builds and the tests run on GitHub for each pull request (`.github/workflows/desktop-app.yml`).

### Changed
- A statement that begins on the last day of the month before (`31.08.2024 bis 30.09.2024`) no longer takes the place of that month's statement. The app checks the period in the header against the dates of the payments, and payments on that last day are counted. A month whose statement ends on its last booking day is complete, for example 30.08.2024, a Friday.
- Deutsche Bank statements until 2021: pages that begin with a `BIC (SWIFT)` line are no longer skipped, and a payment called `Übertrag` no longer ends the table.
- Withdrawals at a Deutsche Bank cash machine are in `ATM Withdrawal`.
- Categorizing is about three times as fast.
- Each statement PDF is read once instead of about five times, so adding statements takes less than half the time. `packaging/measure_speed.py` measures the app with five years of made-up payments.
- matplotlib is loaded only when a chart is drawn.
- `setup_check.py` also says whether the desktop app is installed.

### Security
- The app loads nothing from the internet and sends nothing. The payments it has read are stored unencrypted in the user's own data folder; PDFs are neither copied nor changed.
- Backups of `private_categories.json` are excluded from Git.

## [1.3.0] - 2026-12-21

### Added
- Support for more German banks. The bank is detected from the statement's letterhead (the page footer counts only for a BIC or the bank's legal name, so a payee or reference that names another bank cannot change it), then the matching parser runs (`bank_parsers.py`): Deutsche Bank and Postbank (same layout since 2023), Commerzbank, ING, Volks- und Raiffeisenbanken (Atruvia layout with S/H markers), DKB (layout until 2023), and Sparkasse (built from a synthetic test statement). The year-end review reads these banks' PDFs too.
- Balance check: the extracted transactions are compared with the statement's opening and closing balance, and a warning is printed and logged when they don't add up. The balances themselves are shown on screen only, not written to the log.
- Statement months are also read from `neuer Kontostand vom DD.MM.YYYY` and `Kontoauszug <Monat> YYYY` headers.

### Documentation
- README rewritten for first-time users: macOS/Linux commands in the Quick start, how to download a statement PDF from online banking, how to process several months, what a passed or failed balance check looks like, a step-by-step example for adding your own shops to a category with the list of category names, and a short glossary. Detailed rules (overlapping statements, matching order, validation) are folded into collapsible sections.

### Security
- CSV reports are safe to open in Excel or LibreOffice: a description that starts with `=`, `+`, `-` or `@` (for example a payee named like a formula) gets a leading `'` so it is shown as text and never runs as a formula. The year-end review removes the `'` again when it reads the CSVs.
- `requirements.txt` now needs pdfplumber 0.11.9 or later, which brings a pdfminer.six without the unsafe font-file loading of CVE-2025-64512. `setup_check.py` stops with an update instruction when an older pdfminer.six is installed. Run `python -m pip install -U -r requirements.txt` once.
- PDFs larger than 20 MB or with more than 100 pages are moved to `error/` instead of being read, so a huge or broken file cannot hang a run.

### Changed
- Cleaner screen output: timestamped log lines no longer appear between the progress messages, and each saved file or error is shown once. Warnings and errors that are not already explained on screen still appear as one plain line. The log file in `logs/` is unchanged.
- Deutsche Bank / Postbank parser: the repeated table header and page-footer lines at a page break no longer leak into the previous transaction's description.

## [1.2.0] - 2026-12-19

### Added
- Year-end review: `python annual_review.py YYYY` combines the year's completed monthly reports into `output/Annual YYYY/` with a combined transactions CSV, monthly totals, category-by-month table, text summary and chart.
- The year-end review also counts older report folders without a completion marker when they contain a transactions CSV, including suffixed names such as `raw_transactions_Jan2026.csv`.
- A report folder whose CSV cannot be read (missing columns, unreadable amounts) is listed as not used instead of stopping the review. Older CSVs in Windows encoding (cp1252) and amounts in German format (`-1.234,56`) are read.
- The year-end review works from statement PDFs alone: `--pdfs FOLDER` reads a folder of monthly statement PDFs, and a month folder without a CSV is read from its PDF. Report folders take priority over PDFs for the same month.
- Year-end review with several PDFs for one month: a folder uses the PDF whose statement period matches its month; identical copies count once; different statements for the same month are listed instead of guessed.
- Year-end review accepts hand-made folder names (`Mär 2025`, `Dezember 2025`, `Jan2025`, `2025-01`), searches `--pdfs` subfolders, and skips temporary PDF files.
- Year-end review robustness: the Annual folder is replaced safely (an old review stays intact when a file is open in Excel); non-overlapping statements for one month are combined; unrecognized folder names are reported; transactions count in the month of their own date, including December rows on a January statement; clear error for an `OUTPUT_ROOT` that is not a folder; negative amounts print as `-€`; no empty category table; a "Generated on" line.
- Year-end review picks statements longest period first (annual, half-yearly, quarterly, monthly), takes each day from exactly one statement, lists months where a monthly statement disagrees with the longer one used, and uses only the in-year part of statements that cross the year.
- Year-end review shows neutral transactions in the summary (totals, per category, largest items with the matched keyword) and lists them in `neutral_transactions.csv`.
- Tests for the year-end review using made-up report folders.
- `python setup_check.py` checks the Python version, the required packages and the category rules, and says what to install when something is missing. Both scripts run the same check at start-up instead of failing with an import traceback.
- `finance_analyzer.py --no-open` skips opening the chart; `--help` lists the options.

### Changed
- Larger text in the monthly and year-end charts (titles, percentages, legends), so the labels stay readable when the image is scaled down; README example charts regenerated.
- The monthly chart is drawn without a GUI toolkit, so a missing or broken Tcl/Tk no longer stops a run or sends the PDF to `error/`. After a successful run the saved chart opens in the default image viewer instead of a matplotlib window, and the script no longer waits for that window to be closed.
- README reorganised for new users: quick start, step-by-step Windows installation, getting updates and trying a branch, troubleshooting table, and an example year-end chart.

## [1.1.1] - 2026-10-19

### Added
- Public category definitions and reusable merchant keywords in `rules/default_categories.json`.
- Optional local merchant overrides in `rules/private_categories.json`, excluded from version control.
- A safe private-rules template in `rules/private_categories.example.json`.
- A dedicated `categorizer.py` module for rule loading, validation, and transaction classification.
- Direction-aware rules for income, expenses, and transactions matching either direction.
- Classification audit fields in `final_report.csv`: `Matched_By`, `Matched_Keyword`, and `Is_Neutral`.
- Rule validation before PDF processing, including checks for required fields, duplicate public keywords, and unknown private-rule categories.
- Tests covering the configurable categorization workflow.

### Changed
- Replaced hard-coded category keyword lists with external JSON configuration.
- Private merchant rules are evaluated before public defaults.
- Public keywords use word-start matching; private keywords use contains matching with an additional punctuation-normalized match.
- Transactions marked neutral remain in the CSV report but are excluded from income and expenditure charts.
- Unresolved payment-provider descriptions remain in `Other` with a `payment_wrapper` audit label.
- Expanded reusable Transport rules for German public-transport operators and associations.
- Updated configuration examples and README documentation for public and private rules.

## [1.1.0] - 2026-09-29

### Added
- Inbox, Archive, Error and Logs workflow; no more renaming files to `statement.pdf`
- Checks that exactly one PDF is in Inbox; refuses to guess when there are several
- Monthly `MMM YYYY` report folders based on the statement period in the PDF header
- Filename fallback for older files named like `DB_Bank_Stmt_Apr2023.pdf`
- Choice to overwrite, cancel or create a numbered folder when a month already exists
- Copy of the source statement and a `processing_complete.txt` marker in each report folder
- Source PDF moved to Archive only after a fully successful run
- Failed PDFs moved to Error with a `.error.txt` reason file; empty report folders removed
- Timestamped log for each run; optional debug log for PDF text, off by default
- Doughnut charts with an external legend; summary card when there is only one income category
- More unit tests (statement period, filename fallback, file naming, categorization)
- `config_example.py` so personal paths stay in an ignored `config.py`

### Changed
- The script now runs with no arguments and reads from Inbox instead of taking a PDF path
- Unit tests run separately with `python -m unittest -v`

### Known limitations
- PDFs must contain selectable text; scanned statements are not supported
- Some older PDFs have a corrupted text layer and are rejected to Error
- Categorization uses keyword matching

## [1.0.0]
- First CLI version: PDF parsing, categorization, CSV and chart output
