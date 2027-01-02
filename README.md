# German Personal Finance Analyzer

Turn German bank-statement PDFs into insights about your income, spending and savings, on your own computer. Nothing is uploaded.

There are two ways to use it:

- **[The desktop app](#desktop-app):** drag statement PDFs into a window and look at the results. No command line is needed.
- **[The command line tools](#quick-start-for-the-command-line):** create CSV files, charts and a year-end review in folders.

Both read the same banks and use the same category rules.

> [!WARNING]
> Bank statements, generated reports, logs, `config.py`, and `private_categories.json` can contain personal data. Keep them excluded through `.gitignore` and never commit them.
>
> Adding a file to `.gitignore` does not remove it from existing Git history or stop tracking a file that was already committed.

## Contents

- [Desktop app](#desktop-app)
- [Quick start for the command line](#quick-start-for-the-command-line)
- [Installation, step by step](#installation-step-by-step)
- [Monthly report](#monthly-report)
- [Year-end review](#year-end-review)
- [Getting updates and trying a new version](#getting-updates-and-trying-a-new-version)
- [Troubleshooting](#troubleshooting)
- [Customising categories](#customising-categories)

## Desktop app

![The desktop app with example data: savings in 2026, one tile per month and three points that need attention](docs/desktop_app.png)

*Example data that comes with the app. All names and amounts are made up.*

### What it does

- **Add statements:** drag PDFs or a whole folder into the window, in any order and from any [supported bank](#supported-banks).
- **Check the result:** each statement is compared with its own closing balance. Unreadable files, differences and missing months are listed.
- **Combine several accounts:** statements of all your accounts are added together. Transfers between them count neither as income nor as spending ([how they are recognised](#transfers-between-your-own-accounts)).
- **See insights:** savings, fixed costs, flexible spending and categories for a month, a quarter or a year.
- **Assign categories:** choose a category for a payee once, and it applies to all past and future months. Change or remove a wrong category at any time. Create, rename and delete categories. The last change can be undone.
- **Choose the colours:** Lavender, Navy or Graphite.

To try it without your own data, select **Use example statements** on the first page.

### Install a download

From version 2.0.0 on, the [releases page](https://github.com/srinath-gn/personal_finance_analyzer/releases) has a ZIP file for Windows and one for Mac. Python is not needed.

- **Windows 10 or 11:** unzip the file and start `Finance Analyzer.exe` in the folder. The app is not signed, so Windows may show a warning the first time. Select **More info**, then **Run anyway**.
- **Mac with macOS 11 or later:** unzip the file and open `Finance Analyzer`. The app is not signed, so macOS blocks it the first time. Open **System Settings → Privacy & Security** and select **Open Anyway**. On older versions of macOS, right-click the app and select **Open** instead.

Signing needs a paid certificate. If you prefer not to run an unsigned program, start the app from the source code instead.

### Start it from the source code

Follow [Installation, step by step](#installation-step-by-step) up to step 3, then run these from the project folder with the environment active:

```powershell
python -m pip install -r requirements-app.txt
python app.py
```

This also works on Linux.

### Where your data is stored

The app keeps the payments it has read, not the PDFs. Your PDFs are neither copied nor changed. The data is **not encrypted**, so anyone who can use your account on the computer can read it.

| System | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\Finance Analyzer` |
| Mac | `~/Library/Application Support/Finance Analyzer` |
| Linux | `~/.local/share/Finance Analyzer` |

**Preferences** in the app shows the folder and has a button that deletes all statements.

Categories you assign are saved in `private_categories.json`. The app started from the source code uses the same file as the command line tools (`rules/private_categories.json`). The downloaded app uses the data folder above: to keep the rules you already have, copy your file there. Before each change, the app saves the previous version as `private_categories.backup.json`.

### Transfers between your own accounts

With statements of two or more accounts, the app looks for money that only moved between them. A payment is such a transfer when it names the IBAN of another account you have added, or when the same amount arrives on another of your accounts within five days **and** one of these is true:

- one of the two is already a transfer by the category rules, for example "Umbuchung";
- both name the same person, and neither is a card payment, direct debit or payment to a company.

The same amount alone is not enough. If a transfer is not recognised, open the payee and select **Own account, not spending**. A category you have chosen is never changed.

Statements added with version 2.0 were stored without their account. The app asks you to add these PDFs again when that matters.

### Limits of this version

- The app recognises accounts by the IBAN or account number in the statement. Two accounts at the same bank whose statements print neither cannot be told apart: when they cover the same days, only one is used, and the app says which.
- The year-end review on the command line still expects the statements of one account.
- No export. Use the command line tools for CSV files and charts.

## Example report from the command line

![Example monthly report: income, spending by category, and fixed vs. one-time costs](docs/example_financial_report.png)

*Generated by this tool's own categorization and chart code from 25 made-up transactions. It contains no real financial data.*

## Quick start for the command line

New to Python or the command line? Skip this section and follow [Installation, step by step](#installation-step-by-step) instead.

If Python and Git are already installed, these commands set everything up. Type them one line at a time.

**Windows (PowerShell):**

```powershell
git clone https://github.com/srinath-gn/personal_finance_analyzer
cd personal_finance_analyzer
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python setup_check.py
```

**macOS or Linux (Terminal):**

```bash
git clone https://github.com/srinath-gn/personal_finance_analyzer
cd personal_finance_analyzer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python setup_check.py
```

The last command should end with `Ready.` Then [download a statement PDF](#1-get-your-statement-pdf) from a [supported bank](#supported-banks), put it in the `inbox` folder, and run:

```powershell
python finance_analyzer.py
```

The report appears in `output/<Month Year>/`, for example `output/Aug 2026/`, and the chart opens in your image viewer. At the end of the year, run `python annual_review.py 2026` for the year-end review.

**Every time you come back:** open a new PowerShell or Terminal window, go to the project folder and switch the environment on again before running the tool. The prompt then starts with `(.venv)`.

```powershell
cd C:\path\to\personal_finance_analyzer   # the folder you cloned or unzipped
.\.venv\Scripts\Activate.ps1              # macOS/Linux: source .venv/bin/activate
```

## Requirements

- Python 3.10 or later. Tcl/Tk is **not** needed: charts are saved as images and opened in your normal image viewer.
- Three Python packages, listed in `requirements.txt`: pdfplumber, pandas and matplotlib.
- A text-based, not scanned, German bank-statement PDF.
- A statement from one of the [supported banks](#supported-banks).
- Everything runs locally on your computer. No account, internet service or upload is involved.

## Supported banks

The bank is recognised automatically from the statement's letterhead (bank name or BIC), and the matching layout parser is used. The page footer is only used when the letterhead names no bank, and there only a BIC or the bank's legal name counts, so a transaction that mentions another bank cannot change the result.

| Bank | Layout | Tested with |
|---|---|---|
| Deutsche Bank | `Buchung / Valuta` table, `+`/`-` amounts | Real statements |
| Postbank | Same as Deutsche Bank since Postbank moved to Deutsche Bank's systems in 2023 | Postbank's official sample statement |
| Postbank until 2023 | `Buchung/Wert`, `Vorgang/Buchungsinformation`, `Soll`, `Haben`, signed amounts | Made-up statement built from public descriptions of the layout |
| Commerzbank | `Buchungsdatum:` blocks, `zu Ihren Lasten / zu Ihren Gunsten` columns | Made-up statement built from public parser fixtures |
| ING | `Buchung / Verwendungszweck / Betrag (EUR)`, signed amounts | ING's official sample statement |
| Volksbank, Raiffeisenbank and other banks on the Atruvia system | `Bu-Tag / Wert / Vorgang`, `S`/`H` after each amount | Made-up statement in the Atruvia layout |
| DKB | `Bu.Tag / Wert / Belastung / Gutschrift` columns, the layout used until 2023 | Public example statement |
| Sparkasse | `Buchung / Wert / Vorgang / Verwendungszweck / Betrag (EUR)`, `-` for debits and `+` after credits | AI-generated 5-page test statement with a ground-truth file (all 31 transactions match) |

No real Sparkasse statement is publicly available, so the Sparkasse parser is built from a synthetic statement only. Check the balance-check message on your first real Sparkasse statement.

Statements from an unrecognised bank are read with the Deutsche Bank layout, as before. If that finds nothing or does not match the balances, a general layout is tried, and its result is used only when the payments match the printed balances. If no transactions are found, the PDF goes to `error/` with an explanation that lists the supported banks.

After extracting the transactions, the tool checks them against the statement's own opening and closing balance. When they don't add up, it prints a warning (and logs it) so you can compare the report with the statement. The report is still created.

## Installation, step by step

The examples use Windows PowerShell. On macOS or Linux use `python3` instead of `python` and `source .venv/bin/activate` to activate the environment.

### 1. Install Python

Download Python from [python.org](https://www.python.org/downloads/). In the Windows installer, tick **Add python.exe to PATH**. Check it in a new PowerShell window:

```powershell
python --version
```

If this opens the Microsoft Store or says the command is not found, try `py --version`. If `py` works, use `py` wherever this README says `python` (for example `py -m venv .venv`).

### 2. Get the code

With Git:

```powershell
git clone https://github.com/srinath-gn/personal_finance_analyzer
cd personal_finance_analyzer
```

Without Git: on the GitHub page click **Code → Download ZIP**, unzip it, and open PowerShell in the unzipped folder. With the ZIP you download a fresh copy to update; see [Getting updates](#getting-updates-and-trying-a-new-version).

### 3. Create a virtual environment and install the packages

A virtual environment keeps this tool's packages separate from the rest of your computer. Run these from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

When the environment is active, the prompt starts with `(.venv)`. If PowerShell refuses to run `Activate.ps1`, see [Troubleshooting](#troubleshooting).

### 4. Check the setup

```powershell
python setup_check.py
```

It prints the Python version and packages in use, validates the category rules, and tells you exactly what to install if something is missing. Both scripts run the same check when they start, so a missing package gives a short instruction instead of a long error.

## Monthly report

In short: download the statement PDF, put it in `inbox/`, run `python finance_analyzer.py`, and open the report folder.

### 1. Get your statement PDF

Log in to your bank's online banking in a web browser and open the mailbox for statements. Banks call it `Postfach`, `Kontoauszüge`, `Dokumente` or `Elektronisches Postfach`. Download the statement for the month you want as a PDF. Most banking apps can also share or save the PDF.

Use the PDF exactly as the bank provides it. A scan or a photo of a paper statement does not work, because the tool needs the text inside the PDF.

### 2. Put it in the inbox and run the tool

1. Put exactly one statement PDF in the `inbox` folder inside the project folder. You do not need to rename it.
2. With the environment switched on (the prompt starts with `(.venv)`), run:

   ```powershell
   python finance_analyzer.py
   ```

### 3. Check the result

The chart opens in your default image viewer, and all files are in a folder named after the statement month, such as `output/Aug 2026/`. Open `final_report.csv` in Excel or LibreOffice to see every transaction with its category.

Look for the balance check on screen. It compares the transactions the tool found with the opening and closing balance printed on the statement:

```text
Balance check passed: Transactions match the statement balances (1,207.86 -> 2,676.64).
```

means every transaction was read. If you see this instead:

```text
WARNING: Balance check failed. Transactions add up to ..., but the balance changed by ...
```

some lines were missed or misread. The report is still created, but compare it with the statement before relying on the totals.

The original PDF is moved to `archive/`, so the inbox is empty for next time.

### Several months at once

The tool handles one statement per run. To catch up on several months, repeat steps 2 and 3 for each PDF: put one in the inbox, run, then the next. If you only want the year-end overview, you can skip the monthly runs and use [Statement PDFs only](#statement-pdfs-only).

### Options

Use `python finance_analyzer.py --no-open` if you do not want the chart to open, and `--help` to see the options.

<details>
<summary>What happens during a run, and what to do when it fails or the month already exists</summary>

What happens during a run:

1. The category rules are validated. If they are invalid, nothing is processed.
2. The statement period is read from the header, for example `Kontoauszug vom 01.08.2026 bis 31.08.2026`. If the header cannot be read, a file name such as `DBBankStmtAug2024.pdf` is used instead.
3. A report folder named after the end date is created, for example `Aug 2026`.
4. The bank is recognised, the transactions are extracted with that bank's layout and checked against the statement's opening and closing balance, then categorized, and the CSV files, chart, a copy of the PDF and a completion marker are saved.
5. The original PDF is moved to `archive/`.

If processing fails, the PDF is moved to `error/` together with a `.error.txt` file explaining why. Fix the cause, move the PDF back to `inbox/`, and run again.

If the month's folder already exists, the script asks you to choose:

- `O` — overwrite the existing report folder after typing `YES`. This deletes its existing contents.
- `C` — cancel; the input PDF stays in the inbox.
- `N` — create a numbered folder such as `Aug 2026[1]` or `Aug 2026[2]`.

</details>

### Configuration

By default, the script uses the `inbox/`, `archive/`, `error/`, and `logs/` folders in the project and writes reports to `output/`. No configuration is needed to start.

To use other folders, copy the example configuration and edit `config.py`:

```powershell
Copy-Item config_example.py config.py
```

`config.py` is ignored by Git so personal paths stay private. It can also override the category-rule files with `PUBLIC_RULES_FILE` and `PRIVATE_RULES_FILE` (defaults: `rules/default_categories.json` and the optional `rules/private_categories.json`).

## Year-end review

![Example year-end review: income vs. spending by month, spending by category, and fixed vs. one-time costs](docs/example_annual_report.png)

*Made-up data; June and December are greyed out because they have no report.*

Once a year's monthly reports exist, create an annual summary:

```powershell
python annual_review.py 2026
```

The review reads every completed `output/<Mon> 2026/` folder and writes `output/Annual 2026/`. A folder counts as completed when it has `processing_complete.txt`. Older folders without the marker count when they contain a transactions CSV: `raw_transactions.csv` or `final_report.csv`, also with a suffix such as `raw_transactions_Jan2026.csv`. The raw file is preferred; the summary lists these folders and the file used.

If a month folder has no transactions CSV, the review reads the statement PDF(s) in it with the monthly parser. Every PDF in a folder counts as a statement for the period in its own header, even if it was filed in another month's folder.

<details>
<summary>Quarterly, half-yearly and annual statements: how overlapping statements are combined</summary>

The aim is to cover every month of the year exactly once:

- Each statement's period is read from `Kontoauszug vom DD.MM.YYYY bis DD.MM.YYYY` in its header (for a report folder, from its `source_statement.pdf`). The bank starts the period on the previous statement's closing day (`30.11.2024 bis 31.12.2024` for December), so a period starting on the last day of a month is read as starting on the 1st. Without a readable header, a statement is taken to cover its own month.
- Statements are used **longest period first**, counted in calendar months: annual, then half-yearly, then quarterly, then monthly. Each day of the year is taken from exactly one statement, so a monthly statement only fills days that no longer statement covers. Nothing is counted twice.
- Statements whose periods do not overlap, such as `01.07.–15.07.` and `16.07.–31.07.`, are both used.
- A statement that crosses the year, such as `01.07.2025 bis 30.06.2026`, supplies only the part of the year being reviewed. That is why next year's folders are checked: only the header of their statement PDF is read, and they are used only when that header starts in the reviewed year. Their transactions are not opened otherwise.
- Transactions dated outside their statement's period only fill months that no statement covers.
- When a longer statement wins over a monthly one, the review compares their totals for that month and lists any difference under **Check: statements disagree**, so you can see which is right.
- Among statements with the same period, a finished report folder beats an older one and a PDF, an original file beats a numbered copy (`statement[1].pdf`), and then the newest wins. Exact copies are listed as "same transactions as".

Report folder names may also be ones you made by hand for older versions: German or full month names (`Mär 2025`, `Dezember 2025`), no space (`Jan2025`), or `2025-01`. A folder with the year in its name and report files inside, but a name that is not recognized (such as `Feb 2025 - Copy`), is listed in the summary with a hint to rename it.

</details>

### Statement PDFs only

If you have only the monthly statement PDFs, point the review at the folder that holds them:

```powershell
python annual_review.py 2025 --pdfs "C:\path\to\statements"
```

Each PDF's month is read from the statement period in its header, or from a file name such as `DB_Bank_Stmt_Apr2025.pdf`, exactly as in the monthly workflow. PDFs from other years are ignored. Subfolders are searched too, and temporary files such as `~$name.pdf` are skipped. The PDFs are only read: nothing is moved, archived, or written next to them. When a month has both a report folder and a PDF, the report folder is used.

### What the review writes

| File | Contents |
|---|---|
| `annual_transactions.csv` | All transactions of the year with `Month` and `Source_Folder` columns |
| `monthly_totals.csv` | Income, spending, net and savings rate per month |
| `category_by_month.csv` | Spending per category and month, with a yearly total |
| `annual_summary.txt` | Totals, savings rate, top categories, uncategorized share, missing months |
| `annual_report.png` | Income vs. spending by month, spending by category, fixed vs. one-time costs |
| `neutral_transactions.csv` | Every neutral transaction (own-account transfers, deposits) with the keyword and rule that marked it; only written when there are any |

<details>
<summary>How the review behaves: categories, month boundaries, duplicates, neutral transactions and reruns</summary>

- Transactions are re-categorized with your **current** rules, so all months use the same categories even if you added private rules after older months were processed.
- Each transaction counts in the month of its own date. Rows without a usable date count in the statement's month. A statement covering several months is split across them. Edge days can therefore differ slightly from the monthly reports.
- When a month was processed more than once, such as `Aug 2026` and `Aug 2026[1]`, the folder with `processing_complete.txt`, then the newest, is used. The others are listed as not used.
- Neutral transactions are excluded from the totals, as in the monthly report. Because a wrong neutral match silently lowers spending, the summary shows a **Neutral** section (in, out, net, per category, and the largest items with the keyword that matched) and all of them are listed in `neutral_transactions.csv`. If a real expense shows up there, adjust the rule that matched it, for example a private Transfers rule based on your own name, which can also appear in direct-debit references.
- A folder or PDF that cannot be read is listed under "not used" with the reason; it does not stop the review.
- Missing months do not stop the review; they are listed as a warning and shown greyed out in the chart.
- Rerunning the review replaces the files in `Annual YYYY/`; other files you put there are kept. The new files are built first and swapped in at the end. If one of the old files is open, for example in Excel, the review stops with a message and the previous review stays complete. The summary shows when it was generated. Monthly report folders are never changed.

</details>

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

A few terms used in the report and this README:

- **Neutral**: money that only moves between your own accounts, such as a transfer to your savings account or a rent deposit. It is neither income nor spending, so it is left out of the charts and totals.
- **Other**: no rule recognised the transaction. See [Teach it your shops and payees](#teach-it-your-shops-and-payees).
- **Fixed / Recurring**: costs that come back regularly, such as rent, insurance or subscriptions. **One-Time / Adhoc** is everything else.
- **Payment wrapper**: a payment service such as PayPal or SumUp. Its name alone doesn't say what you bought, so these stay in `Other` unless you add a rule.

Neutral transactions remain visible in the CSV but are excluded from the income and expenditure charts.

The chart's category percentages are based on monetary amounts. They are not percentages of transaction rows.

## Getting updates and trying a new version

All commands run from the project folder. Your statements, reports, `config.py` and private rules are not tracked by Git, so updating does not touch them.

**Get the latest version** (after a change has been merged on GitHub):

```powershell
git switch main
git pull
python -m pip install -r requirements.txt
```

The last line only matters when `requirements.txt` changed, but it is safe to run every time.

**Try a change before it is merged** (a pull request on GitHub shows its branch name near the top, for example `claude/some-change`):

```powershell
git fetch origin
git switch claude/some-change
python -m pip install -r requirements.txt
```

Run the tool and the tests as usual. To go back to the released version:

```powershell
git switch main
```

If `git switch` says your local changes would be overwritten, you edited a tracked file such as `rules/default_categories.json`. Run `git status` to see which. Keep personal changes in `config.py` and `rules/private_categories.json`, which Git ignores.

**Downloaded as ZIP?** Download a new ZIP, unzip it, and copy over your `config.py`, `rules/private_categories.json`, and (if you keep them in the project) the `output/`, `archive/` folders.

## Troubleshooting

| Problem | What to do |
|---|---|
| `pdfminer.six ... has a known security problem` | Your environment has an old PDF library. Run `python -m pip install -U -r requirements.txt` in the project folder. |
| A description in the CSV starts with `'` | The text started with `=`, `+`, `-` or `@`, so the `'` keeps Excel from treating it as a formula. |
| `SETUP PROBLEM: Missing Python package(s)` | Activate the environment (`.\.venv\Scripts\Activate.ps1`) and run `python -m pip install -r requirements.txt`. The message shows which Python is running; it should be inside `.venv`. |
| `ModuleNotFoundError: No module named 'pytest'` | The tests use Python's built-in `unittest`, so no extra package is needed: run `python -m unittest -v`. |
| `python` opens the Microsoft Store or is not found | Use `py` instead, or reinstall Python with **Add python.exe to PATH** ticked. |
| PowerShell: `running scripts is disabled on this system` when activating | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate again. Or use the Command Prompt and run `.venv\Scripts\activate.bat`. |
| Tcl/Tk or `init.tcl` errors | Not needed any more; update to the latest version. The chart is saved as `financial_report.png` and opened in your image viewer. |
| The chart did not open | It is still saved in the report folder; open `financial_report.png` from there. |
| `No PDF found in inbox` | Put the statement PDF in the `inbox` folder of the project, or the folder set as `INPUT_FOLDER` in `config.py`. |
| `More than one PDF is in the inbox` | Leave exactly one PDF in `inbox/` and run again; nothing was moved. |
| The PDF ended up in `error/` | Read the `.error.txt` file next to it. Scanned PDFs and banks outside the [supported list](#supported-banks) are not supported. |
| Many transactions are in `Other` | See [Teach it your shops and payees](#teach-it-your-shops-and-payees). |

### Logs

Each run writes a timestamped operational log to `logs/`. The screen shows only progress messages, warnings and errors; the log file has the full details, including timestamps and the technical traceback when something fails.

For PDF text-extraction diagnostics, set:

```python
DEBUG_PDF_TEXT = True
```

in `config.py`.

This creates a separate debug log that may contain raw statement text and sensitive personal or financial information. Switch it off after troubleshooting.

Do not publish logs, real transaction descriptions, source statements, or report screenshots without carefully removing personal information.

## Customising categories

### Teach it your shops and payees

Most transactions are recognised automatically. When something lands in `Other`, you can teach the tool what it is, without changing any Python code. For example, if your local café `Cafe Sonnenschein` shows up as `Other`:

1. Create your personal rules file by copying the template. Do this only once; if `rules/private_categories.json` already exists, skip to step 2. On macOS/Linux use `cp` instead of `Copy-Item`.

   ```powershell
   Copy-Item rules/private_categories.example.json rules/private_categories.json
   ```

2. Open `rules/private_categories.json` in a text editor such as Notepad or VS Code, and replace the example entries in `merchants` with your own. Each entry is the category name, `expense` or `income`, and a list of words that appear in the transaction description:

   ```json
   {
     "version": 1,
     "merchants": [
       ["Dining", "expense", ["cafe sonnenschein"]],
       ["Groceries", "expense", ["hofladen meier", "biomarkt am eck"]]
     ]
   }
   ```

   Capital letters don't matter. Put a comma between entries, but not after the last one.

3. Check the file for typos:

   ```powershell
   python setup_check.py
   ```

   It says `Category rules OK`, or names the line with the problem.

4. Run the statement again. The next report uses the new rule, and the year-end review applies it to every month.

The category name must be one of these, spelled exactly as shown:

| Spending | Income | Neutral (left out of totals) |
|---|---|---|
| Housing, Mandatory Fees, Utilities & Telecom, Insurance, Healthcare, Childcare & Schooling, Courses & Learning, Groceries, Dining, Transport, Travel, Subscriptions, Fitness, Leisure & Culture, Shopping, Fees & Interest, Government, Legal & Taxes, Donations, ATM Withdrawal | Salary, Benefits, Rental Income, Parking Income, Refunds & Reimbursements | Transfers, Deposits |

`Fitness, Leisure & Culture` and `Government, Legal & Taxes` are each one category with a comma in its name. The full list with its built-in keywords is in `rules/default_categories.json`.

`rules/private_categories.json` stays on your computer: Git ignores it, so it is never uploaded.

**Easier:** the [desktop app](#desktop-app) does the same with a few clicks, and can create and rename categories.

The rest of this section explains the rule files in detail. You only need it to add a new category by hand or understand why a rule matched.

<details>
<summary>Rule files in detail: format, matching order, direction, payment providers and validation</summary>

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

The category name must exactly match a category in the public rules file or in your own `categories` list.

### Your own categories and payees

The private file can also hold these two optional lists. The desktop app writes them, and you can edit them by hand:

```json
"categories": [
  { "name": "Pets", "direction": "expense", "fixed": false },
  { "name": "Eating out", "replaces": "Dining" }
],
"payees": [
  { "name": "Tierarzt Voss", "match": "tierarzt voss", "category": "Pets", "direction": "expense" }
]
```

- `categories` adds a category, or changes a public one with the same name. `replaces` renames a public category.
- `payees` assigns one payee. `match` must appear in the description as whole words; punctuation is ignored. Entries with `"chosen": true` hold words you selected yourself in the app and come before all others. Words that are not next to each other are joined with ` + `, for example `"miete + garage"`; all of them must appear.

Use specific merchant phrases rather than broad fragments, payment references, account numbers, or generic payment-provider names.

### Matching order and behaviour

The first matching rule with an applicable direction wins:

1. Payees from the private file, longest `match` first.
2. Private merchant rules, in file order.
3. Public category keywords, in category and keyword order.
4. Payment-wrapper detection, returning `Other` with `Matched_By = payment_wrapper`.
5. Generic fallback, returning `Other` with `Matched_By = fallback`.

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
- Unique category names, including your own.
- Duplicate public keywords with the same direction.
- Private rules referring to known categories.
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

</details>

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

## Tests

The tests use Python's built-in `unittest`, so nothing extra needs to be installed. Run them from the project folder with the environment active:

```powershell
python -m unittest -v
```

If you prefer pytest, `python -m pip install pytest` and then `python -m pytest` runs the same tests.

To validate the category rules, including your optional private rules, run `python setup_check.py`.

## Project structure

```text
personal_finance_analyzer/
├── app.py                     # desktop app: window and self-check
├── app_ui/                    # its page, styles and fonts
├── workspace.py               # statements, categories and undo
├── statement_store.py         # statements stored for the app
├── insights.py                # figures of each period
├── own_transfers.py           # transfers between own accounts
├── payees.py                  # payee names from descriptions
├── example_statements.py      # made-up statement PDFs
├── packaging/                 # builds the Windows and Mac app
├── finance_analyzer.py
├── categorizer.py
├── annual_review.py
├── setup_check.py
├── version.py
├── test_finance_analyzer.py
├── test_desktop_app.py
├── config_example.py
├── requirements.txt
├── requirements-app.txt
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
- Only the [supported banks](#supported-banks) are read. DKB's layout since 2023 is not supported yet.
- The Commerzbank, ING, Volksbank, DKB and Sparkasse parsers were built from sample and made-up statements, not from many real ones. Check the balance-check message on your first run.
- Keyword-based categorization depends on the text extracted from the PDF.
- Merchant-name variations may need additional rules.
- Short public prefixes and broad private keywords can produce false matches.
- Fixed/recurring classification uses configured categories and description markers; it does not infer recurrence from transaction history.
- Reports should be reviewed before being used for financial decisions.

See `CHANGELOG.md` for the version history.

## License

MIT, see `LICENSE`.