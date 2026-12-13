# Payment Reconciliation

**Daily cash reconciliation for investment funds: automated, evidenced and controlled.**

A rule engine matches every subscription and redemption to the bank statement. A web workflow then takes the
day from file upload to an Outstanding Report that balances to the bank to the cent, approved and locked by
a second person.

[![CI](https://github.com/zoe-lan/payment-reconciliation/actions/workflows/ci.yml/badge.svg)](https://github.com/zoe-lan/payment-reconciliation/actions/workflows/ci.yml)
[![CodeQL](https://github.com/zoe-lan/payment-reconciliation/actions/workflows/codeql.yml/badge.svg)](https://github.com/zoe-lan/payment-reconciliation/actions/workflows/codeql.yml)
![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

<p align="center">
  <img src="docs/screenshots/demo-tour.gif" width="900" alt="A tour of one settlement date: dashboard, inputs, results, match evidence, Outstanding Report, review and reports">
</p>

**Role:** end-to-end delivery as operations automation analyst: process analysis, requirements and controls
design, matching rules and back-testing, the web application, testing and deployment.

## What the tool does

- **Imports and checks the day's files.** Each file is recognised by its content (trade record, bank
  statement, transaction extracts, platform breakdowns, agent-bank PDF listings), checked against the
  settlement date and stored once; files that cover several days are reused automatically.
- **Matches every trade to the bank, dealer by dealer.** Each dealer's payment rule decides how trades are
  grouped, which payer keywords and details must appear in the bank text and when money usually arrives.
  Amounts must match to the cent.
- **Settles automatically only when the evidence is complete.** A name that does not fit, two possible
  payments or money not yet received becomes an exception with a reason code. Every match keeps its
  evidence: the rule applied and each check, expected vs actual.
- **Guides the maker through the exceptions.** One final status per trade, overrides flagged for the
  checker, late payments recognised when the money arrives, and an edit lock so two people never change
  the same day.
- **Builds the Outstanding Report and proves it balances.** The previous report is rolled forward, items
  settled today are removed with the reason, and the total must equal the bank statement's closing balance
  in each currency.
- **Enforces maker-checker approval.** A readiness checklist, submission, approval by a different person
  and a lock; every action is recorded with before, after and reason.
- **Keeps the rules under control.** Dealer rules, fund settlement cycles and holidays are versioned; a
  change made in the web is approved by a second person before it is used.
- **Reports on open items and controls.** Credits not received and debits not realised with days
  outstanding, exceptions by day and dealer, overrides, returns and time to lock; each exports as CSV.

## At a glance

| | Before | After |
|---|---|---|
| Daily matching | About three hours by hand in Excel, trade by trade | Runs in one to two minutes; people work only the exceptions |
| Evidence | A bank reference typed into a cell | Each match records the rule applied and every check, expected vs actual |
| Closing | Outstanding Report rebuilt by hand | Draft generated; the final report must balance to the bank statement |
| Control | Review of a shared spreadsheet | Maker-checker approval, lock, append-only audit trail |
| Dealer rules | Knowledge in people's heads and formulas | A versioned rule table; each change approved by a second person |

## Results

| Measure | Result |
|---|---|
| Back-test on four months of history (Jul–Oct 2026) | Redemptions: 5,022 of 5,073 trades identical to the manual reconciliation (99.0%). Subscriptions: no program error in 5,085 trades over 76 days. Agent-bank and platform payments: 2,494 of 2,553 identical (97.7%). Every difference was traced: manual errors in the history, or cases left to a person by design |
| Live use of the rule engine, 10 days | 866 of 880 trades in scope reconciled automatically (98.4%) |
| Web system vs command line, on a real day | 10,757 cells compared (results, closing workbook, Outstanding Report): 0 differences |
| Demo month (fictitious data, below) | 21 settlement dates, 12,627 trades, 99.4% reconciled by the program, every day balanced to 0.00 and locked |
| Software quality | 200+ automated tests plus 10 browser tests, 88% line and branch coverage, every change through a five-stage CI pipeline and CodeQL |

## The problem

Every business day, the subscriptions (money in) and redemptions (money out) of a range of investment funds
must be matched to the bank account before the day can be closed. The inputs come from several systems: the
day's trade record, the bank statement, payment breakdowns from distribution platforms, and PDF listings from
the CPF/SRS agent banks. Payments are often bundled (one bank credit for dozens of trades), arrive early or
late, and every dealer pays in its own way.

The team matched these by hand, rebuilt the Outstanding Report (the items still open at the end of the day)
and had it reviewed. It took about three hours a day, left little record of why a match was made, and relied
on careful people rather than built-in controls.

<details>
<summary><b>Terms used</b></summary>

| Term | Meaning |
|---|---|
| Settlement date (SD) | The day the cash for a trade is due; the system works one SD at a time |
| Subscription / redemption | An investor buying / selling units of a fund |
| P&R record | The day's list of trades to be paid and received |
| CPF / SRS | Singapore retirement schemes; their payments come through agent banks, with PDF listings |
| Outstanding Report | The open items at the end of the day (money received early, credits not received, payments not yet made); its total must equal the bank balance |
| Maker / checker | The person who prepares the day, and a different person who approves it |

</details>

## The solution

```mermaid
flowchart LR
    U["1 · Upload<br/>the day's files"] --> M["2 · Match<br/>rule engine"]
    M --> X["3 · Work exceptions<br/>maker"]
    X --> C["4 · Close<br/>Outstanding Report"]
    C --> S["5 · Submit<br/>maker"]
    S --> A["6 · Approve and lock<br/>checker"]
    S -.->|returned with comment| X
```

1. **Upload.** Each file is recognised by its content, checked against the settlement date and stored once.
   Files that cover several days (listings, extracts, breakdowns) are reused automatically.
2. **Match.** Each dealer's payment rule comes from a rule table: how payments are grouped, the payer
   keywords, which details must appear in the bank text, when money usually arrives. Amounts must match
   exactly, and the result keeps its evidence.
3. **Work exceptions.** The maker gives each open trade a final status. Overriding a program result is
   flagged for the checker.
4. **Close.** Late payments are recognised and the Outstanding Report draft is built. The final report
   is edited in the browser or in Excel; it must balance to the bank, and every change from the draft needs
   a reason.
5. **Submit, approve and lock.** A checker who did not prepare the day approves it, which locks it, or
   returns it with a comment. Every action is in the audit trail.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/match-detail.png" alt="Match detail"><br><sub><b>Match evidence.</b> The rule applied, the group of trades and each check with expected and actual values.</sub></td>
    <td width="50%"><img src="docs/screenshots/review.png" alt="Review"><br><sub><b>Maker-checker review.</b> Readiness checklist, changes made by hand, balance check, who submitted and who approved.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/outstanding.png" alt="Outstanding Report"><br><sub><b>Outstanding Report.</b> Balanced to the bank statement in both currencies; each difference from the draft has a reason.</sub></td>
    <td><img src="docs/screenshots/reports.png" alt="Reports"><br><sub><b>Reports.</b> Open and resolved items with days outstanding, exceptions per day, dealers, control figures.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/mapping.png" alt="Dealer rules"><br><sub><b>Dealer rules.</b> Versioned reference data, edited in the grid and approved by a second person.</sub></td>
    <td><img src="docs/screenshots/audit.png" alt="Audit trail"><br><sub><b>Audit trail.</b> Who did what and when, with before, after and reason; exportable.</sub></td>
  </tr>
</table>

## How it is built

```mermaid
flowchart LR
    B["Browser<br/>Bootstrap · JavaScript<br/>AG Grid · Chart.js"] --> W["Flask application<br/>routes → services"]
    W --> D[("PostgreSQL<br/>SQLAlchemy · Alembic")]
    W --> F[["File store<br/>by SHA-256"]]
    W --> Q[("Redis")]
    Q --> C["Celery worker"]
    C --> E["Rule engine<br/>pandas · openpyxl · pdfplumber"]
    C --> D
```

- **The validated engine is wrapped, not rewritten.** An adapter gives the engine exactly the files the
  command line would, runs it in its own process and loads its result workbooks. A parity test proves the
  web result equals the command-line result, cell by cell.
- **Business rules live in one layer.** Pages only collect input and display; the service layer checks
  permissions, applies the workflow and writes the audit trail, so a rule cannot be bypassed from the browser.
- **Controls are enforced in the back end.** The maker of a day can never approve it; a locked day refuses
  every change; on PostgreSQL a trigger stops any update or delete of the audit trail.
- **Money is exact.** Amounts are stored as `NUMERIC(18,2)` and handled as `Decimal`, never floating point.

Ten architecture decision records explain the main choices and the alternatives considered:
[docs/adr](docs/adr/README.md).

## Skills and tools

| Area | Applied here | Tools |
|---|---|---|
| Process analysis and requirements | Mapped the manual process; user stories with acceptance criteria; change control after sign-off; UAT cases traced to requirements | User stories, flow diagrams, traceability matrix |
| Controls design | Maker-checker, segregation of duties, balance to zero, locked periods, approved reference-data changes, audit trail | Role-based access control |
| Data automation | Readers for Excel, legacy `.xls` and text PDFs; a rule engine with exact amount matching and evidence | Python, pandas, openpyxl, xlrd, pdfplumber |
| Validation | Back-test against manual results; parity (golden-master) test of the new system against the engine | pytest |
| Web application | Workflow screens, background jobs with progress, role-based pages | Flask, Jinja2, SQLAlchemy, Alembic, Celery, Redis, Bootstrap, AG Grid, Chart.js |
| Data and databases | 18-table schema, migrations, development on SQLite, production on PostgreSQL | PostgreSQL, SQLite |
| Testing | Unit, integration, engine and end-to-end browser tests; coverage gate | pytest, Playwright, coverage.py |
| DevSecOps | CI on every change; security lint; dependency audit; weekly dependency updates; code scanning | GitHub Actions, ruff (bandit rules), pip-audit, Dependabot, CodeQL |
| Operations | One-command environment; health endpoint; structured JSON logs with a request id | Docker Compose, gunicorn |

## Delivery approach

1. **Discovery.** Analysed the daily process and a sample of real files; set the goal as fewer manual hours,
   evidence for every match and controls built into the tool.
2. **Rules first, proven on history.** Wrote the matching rules dealer by dealer, then back-tested them on
   four months of history and reviewed every difference with the team before relying on them.
3. **Requirements and design, signed off.** User stories, screen designs and a technical design with
   decision records; later changes went through a change log.
4. **Build in stages, with a demo after each.** View results → run the day → work exceptions →
   maker-checker → rule maintenance and reports.
5. **Prove it.** Parity test against the engine, automated tests on two databases, browser tests of the
   approval flow.

Status: built and tested. User acceptance testing and a parallel run beside the existing process are next.

## Try it

### Docker (recommended)

```bash
git clone https://github.com/zoe-lan/payment-reconciliation.git
cd payment-reconciliation
docker compose up --build        # then open http://localhost:8000
```

The first start loads the demo month in the background (about ten minutes); the settlement dates appear one
by one. Sign in with password `Demo-password-2026` (set by `DEMO_PASSWORD` in `docker-compose.yml`):

| User | Role | Try |
|---|---|---|
| `alex.tan` | maker | Open a settlement date, look at the evidence of a match, edit the Dealer Mapping |
| `bella.lim` | checker | Review a day; approve a mapping change |
| `chris.wong` | viewer | Read-only access |
| `admin` | admin | Accounts |

### Without Docker

```bash
python3.14 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                       # set SECRET_KEY; CELERY_TASK_ALWAYS_EAGER=true runs jobs inline
flask --app wsgi db upgrade
DEMO_PASSWORD='Choose-a-password-1' flask --app wsgi seed-demo-users
flask --app wsgi load-demo --days 3        # the first three days of the demo month (all 21: about 8 minutes)
flask --app wsgi run --port 5001
```

### Tests

```bash
pytest                 # unit, integration and engine tests
pytest --cov           # with line and branch coverage
pytest -m e2e          # browser tests (python -m playwright install chromium first)
pytest -m demo         # the whole demo month through the system (about 8 minutes)
```

## Demo data

All names are invented: the fund house (Northwind) and its funds, the dealers, the platforms (Platform A,
B, C), the agent banks (ALD, BRCH, CDR), the brokers and every investor. Two sets are generated by scripts
with a fixed seed:

- **`demo_data/month/`**: every working day of November 2026, 500–700 trades a day, in the layouts of the
  real inputs. The program reconciles 99.4%. The rest end as *Credit Not Received* (agent-bank money that
  arrives after the SD and is matched as a late payment when it comes), *Rejected* (the refund is checked in
  the custodian's transfer) or *Debit Not Realized* (payments held back and paid a few days later).
- **`demo_data/scenarios/`**: one trade per scenario, covering every program result; used by the engine
  tests.

## Repository map

```
app/            web application: models, services, routes, engine adapter, background jobs, pages
engine/         rule engine (command line: run_recon.py, run_close.py) and its test suites
migrations/     database migrations
tests/          unit, integration, engine and browser tests
demo_data/      fictitious input files
docs/           architecture decision records, screenshots
scripts/        demo data generators
```

This repository is produced from a private working repository by an export script that replaces
company-specific names with fictitious ones, ships demo data only and fails if any listed name remains
([ADR-009](docs/adr/0009-repositories.md)).
