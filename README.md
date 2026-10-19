# 🇩🇪 German Personal Finance Analyzer

Turn German bank-statement PDFs into monthly financial reports on your own computer. The tool extracts and categorizes transactions, creates CSV reports and charts, and keeps processing local.

Categories are configurable through public JSON rules and optional private merchant rules—no Python changes are needed to customize them.

> [!WARNING]
> Bank statements, generated reports, logs, `config.py`, and `rules/private_categories.json` can contain personal data. Keep them excluded through `.gitignore` and never commit them.
>
> Adding a file to `.gitignore` does not remove it from existing Git history or stop tracking a file that was already committed.

## How it works

```text
Download statement PDF → put it in inbox/ → run the script → open the report folder
```

The script validates the category rules before processing a PDF.

For the one PDF in `inbox/`, it:

1. Finds the statement period in the header, for example `Kontoauszug vom 01.08.2026 bis 31.08.2026`.
2. Creates a report folder named after the end date, for example `Aug 2026`.
3. Extracts and categorizes the transactions.
4. Saves the CSV files, chart, a copy of the PDF, and a completion marker.
5. Moves the original PDF to `archive/`.

If a usable statement period cannot be read from the header, the script also supports a controlled filename fallback, such as `DBBankStmtAug2024.pdf`.

If statement processing fails, the PDF is moved to `error/` with a `.error.txt` file explaining why. If category-rule validation fails, processing stops before a PDF is processed.

## Requirements

- Python 3.10 or later.
- A text-based, not scanned, German bank-statement PDF.
- The parser is tuned for the Deutsche Bank layout; other banks may require parser changes.

## Installation

```powershell
git clone [https://github.com/srinath-gn/personal_finance_analyzer.git](https://github.com/srinath-gn/personal_finance_analyzer.git)
cd personal_finance_analyzer

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
```

The examples in this README use Windows PowerShell.

## Project structure

```text
personal_finance_analyzer/
├── finance_analyzer.py
├── categorizer.py
├── test_finance_analyzer.py
├── config_example.py
├── requirements.txt
├── README.md
├── CHANGELOG.md
├── LICENSE
├── .gitignore
├── rules/
│   ├── default_categories.json
│   ├── private_categories.example.json
│   └── private_categories.json         # Optional; local only
├── config.py                           # Optional; local only
├── inbox/                              # Local statements
├── archive/                            # Successfully processed statements
├── error/                              # Failed statements and explanations
├── logs/                               # Local operational/debug logs
└── output/                             # Generated monthly reports
```

The real private rules, local configuration, and runtime folders are not intended for version control.

## Configuration

By default, the script uses the `inbox/`, `archive/`, `error/`, and `logs/` folders in the project and writes reports to `output/`.

To customize these paths, copy the example configuration:

```powershell
Copy-Item config_example.py config.py
```

Edit `config.py` with your local settings. It is ignored by Git so personal paths stay private.

The category-rule paths default to:

```text
rules/default_categories.json
rules/private_categories.json
```

They can be overridden using `PUBLIC_RULES_FILE` and `PRIVATE_RULES_FILE` in `config.py`.

The public rules file is required. The private rules file is optional: a fresh clone works with public defaults alone.

## Usage

1. Put exactly one statement PDF in `inbox/`. You normally do not need to rename it.
2. Run:

   ```powershell
   python finance_analyzer.py
   ```

3. Open the new report folder, for example:

   ```text
   output/Aug 2026/
   ```

If the month's folder already exists, the script asks you to choose:

- `O` — overwrite the existing report folder after typing `YES`. This deletes its existing contents.
- `C` — cancel; the input PDF stays in the inbox.
- `N` — create a numbered folder such as `Aug 2026[1]` or `Aug 2026[2]`.

## Output

| File | Contents |
|---|---|
| `raw_transactions.csv` | Transactions as extracted from the PDF |
| `final_report.csv` | Categorized transactions, income/expenditure/neutral grouping, expense type, and matching audit fields |
| `financial_report.png` | Income, spending by category, and fixed vs. one-time costs |
| `source_statement.pdf` | Copy of the input statement |
| `processing_complete.txt` | Written after report generation succeeds, before the original PDF is archived |

### Classification audit fields

The final report includes:

| Column | Meaning |
|---|---|
| `Sub-Group` | Assigned category, or `Other` when no category rule matches |
| `Group` | `Income`, `Expenditure`, or `Neutral` |
| `Expense_Type` | `Fixed / Recurring`, `One-Time / Adhoc`, or `Neutral` |
| `Is_Neutral` | Whether the matched category is marked neutral |
| `Matched_By` | `private`, `public`, `payment_wrapper`, or `fallback` |
| `Matched_Keyword` | Keyword responsible for the match; empty for a generic fallback |

Neutral transactions remain visible in the CSV but are excluded from the income and expenditure charts.

The chart's category percentages are based on monetary amounts. They are not percentages of transaction rows.

## Customising categories

Categorization is configured in JSON files rather than hard-coded keyword lists in `finance_analyzer.py`.

| File | Purpose | Commit to Git? |
|---|---|---|
| `rules/default_categories.json` | Public category definitions and reusable merchant keywords | Yes |
| `rules/private_categories.example.json` | Safe template for local rules | Yes |
| `rules/private_categories.json` | Personal merchant rules and local overrides | No |

### Public category definitions

Each category in the public file's `categories` list uses this structure:

```json
{
  "name": "Transport",
  "direction": "expense",
  "fixed": false,
  "neutral": false,
  "keywords": [
    "deutsche bahn",
    "deutschlandticket",
    "mvg",
    "mvv",
    "vgn"
  ]
}
```

This is an example category object, not a replacement for the entire public rules file.

The fields mean:

- `name` — category label used in the report.
- `direction` — `income`, `expense`, or `any`.
- `fixed` — whether matching transactions are treated as fixed/recurring.
- `neutral` — whether matching transactions are excluded from income and expenditure charts.
- `keywords` — merchant or description patterns used for matching.

The public configuration also supports:

- `payment_wrappers` — payment-provider keywords used when no merchant rule matches.
- `fixed_markers` — description fragments that mark non-neutral transactions as fixed/recurring.

Use public rules for reusable merchant/operator identifiers. Keep personal payees, customer references, and statement-specific patterns in private rules.

### Adding private merchant rules

Create a local copy of the template:

```powershell
Copy-Item rules/private_categories.example.json rules/private_categories.json
```

If you already have a private file, edit it instead of overwriting it.

Private rules use this format:

```json
{
  "_about": "Local merchant rules. Never commit this file.",
  "version": 1,
  "merchants": [
    [
      "Transport",
      "expense",
      [
        "example local transport operator"
      ]
    ],
    [
      "Groceries",
      "expense",
      [
        "example neighbourhood grocery"
      ]
    ]
  ]
}
```

Replace the example keywords with confirmed merchant descriptions from your own reports.

Each entry is:

```text
[category name, direction, [keywords]]
```

The category name must exactly match a category defined in the public rules file. To introduce a new category, define it in the public file first.

Use specific merchant phrases rather than broad fragments, payment references, account numbers, or generic payment-provider names.

### Matching order and behaviour

The first matching rule with an applicable direction wins:

1. Private rules, in file order.
2. Public category keywords, in category and keyword order.
3. Payment-wrapper detection, returning `Other` with `Matched_By = payment_wrapper`.
4. Generic fallback, returning `Other` with `Matched_By = fallback`.

Matching is case-insensitive and normalizes whitespace.

Public rules use word-start matching:

- A keyword can match at the start of a word anywhere in the description.
- It does not need to match the start of the whole description.
- It does not require an end-of-word boundary.
- For example, `edeka` can match `EDEKA Center`, while `ard` does not match the middle of `Mastercard`.

Private rules use contains matching and also try a punctuation-normalized form. This helps with merchant descriptions whose punctuation varies between PDF extractions.

Neither mode performs general fuzzy matching or automatically translates umlauts into alternative spellings. Add observed variants when necessary.

### Direction-aware rules

| Direction | Applicable amounts |
|---|---|
| `income` | Positive |
| `expense` | Negative |
| `any` | Either direction, including zero |

For example, an expense-only merchant rule does not automatically classify an incoming refund from the same merchant.

### Payment-provider safety

A payment-provider name alone does not establish the underlying spending category.

If a description identifies only a provider such as PayPal or SumUp, and no specific category rule matches, the transaction remains `Other`.

Add a private rule only after confirming the underlying merchant or purpose. Avoid assigning every transaction from a payment processor to one spending category.

### Rule validation

Rules are validated before statement processing. Checks include:

- Required category fields and their types.
- Valid direction values.
- Unique category names.
- Duplicate public keywords with the same direction.
- Private rules referring to known public categories.
- Conflicting public-category and private-rule directions.

`Other` is reserved for unmatched transactions and should not be added as a public category.

### Improving categorization

After a run:

1. Open `final_report.csv`.
2. Review rows assigned to `Other`.
3. Prioritize recurring merchants and high-value transactions.
4. Add confirmed, specific private keywords.
5. Rerun the statement, preferably using a new numbered report folder for comparison.

Not every one-off transaction needs a permanent rule. Keep uncertain descriptions in `Other` rather than forcing an unreliable classification.

## Behaviour summary

| Situation | Result |
|---|---|
| Public rules are missing or invalid | Stops before processing a PDF |
| Private rules file is absent | Uses public defaults only |
| Existing private rules are invalid | Stops before processing a PDF |
| Inbox is empty | Exits with a message |
| More than one PDF is in the inbox | Lists the files and exits; nothing is moved |
| No usable statement period is found in the header or supported filename | PDF moved to `error/` |
| No transactions are extracted | PDF moved to `error/`; empty report folder removed |
| User cancels an existing-folder prompt | PDF stays in the inbox |
| Processing succeeds | Reports saved and original PDF moved to `archive/` |

## Logging and troubleshooting

Each run writes a timestamped operational log to `logs/`.

For PDF text-extraction diagnostics, set:

```python
DEBUG_PDF_TEXT = True
```

in `config.py`.

This creates a separate debug log that may contain raw statement text and sensitive personal or financial information. Switch it off after troubleshooting.

Do not publish logs, real transaction descriptions, source statements, or report screenshots without carefully removing personal information.

## Tests

Run the unit tests from the project root:

```powershell
python -m unittest -v
```

To verify that the public rules load without a private file:

```powershell
python -c "from categorizer import RuleSet; r = RuleSet.from_files('rules/default_categories.json'); print(f'Loaded {len(r.category_names)} categories and {len(r.rules)} public rules')"
```

To validate public rules together with your optional local private rules:

```powershell
python -c "from categorizer import RuleSet; r = RuleSet.from_files('rules/default_categories.json', 'rules/private_categories.json'); print(f'Loaded {len(r.category_names)} categories and {len(r.rules)} total rules')"
```

## Privacy and version control

Statement processing runs locally. The analyzer does not need an external categorization service.

Before committing changes, verify that your private rules are ignored:

```powershell
git check-ignore -v rules/private_categories.json
```

Review staged filenames and contents:

```powershell
git diff --cached --name-only
git diff --cached
```

Never commit:

- Bank statements or transaction exports.
- Generated reports or source-PDF copies.
- Operational/debug logs.
- `config.py` containing personal paths.
- Your real `private_categories.json`.
- Account, card, customer, invoice, or payment-reference details.

Use fictional, synthetic data for public examples and regression tests.

## Limitations

- Scanned, image-only PDFs are not supported.
- Some older PDFs have corrupted text layers and may fail extraction.
- Other banks' layouts may need parser changes.
- Keyword-based categorization depends on the text extracted from the PDF.
- Merchant-name variations may need additional rules.
- Short public prefixes and broad private keywords can produce false matches.
- Fixed/recurring classification uses configured categories and description markers; it does not infer recurrence from transaction history.
- Reports should be reviewed before being used for financial decisions.

See `CHANGELOG.md` for the version history.

## License

MIT, see `LICENSE`.