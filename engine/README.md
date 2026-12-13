# Rule engine

The matching and closing rules, as a command-line program. The web system runs it through an adapter
(`app/engine_adapter`) and reads its result workbooks; it can also be run on its own.

| Part | What it matches |
|---|---|
| Redemptions | bank debits by amount, grouped by dealer, currency and settlement cycle; payee checked against the Dealer Mapping keywords |
| Subscriptions | bank credits by amount, grouped by each dealer's rule (single, by SD, by TD…); payer, ISIN, units, TD and fund name checked in the bank text; early money checked against the previous Outstanding Report |
| CPF/SRS agent banks | listing PDFs and rejection advices against the bank credits, one payment per agent code and TD |
| Platforms | dealer payment breakdowns with the transaction extract and the bank credits |
| Closing | final statuses → platform settlement, commission pages, the final bank credits sheet and the Outstanding Report draft |

## Folders

```
run_recon.py        matching:  python run_recon.py 2026-11-20 --config <settings>
run_close.py        closing:   python run_close.py 2026-11-20 --config <settings>
run_redemption.py   redemptions only
recon/              the rules; recon/ext the agent-bank and platform modules; recon/close the closing
tests/              test_new_modules.py, test_close.py (fictitious data)
config.example.ini  settings template: copy to config.ini and fill in
```

## Statuses

Every trade gets a status and, when it is not settled, a fixed Reason Code saying why:
Reconciled, Matched - Pending Review, Name Mismatch, Unmatched, Credit Not Received, Rejected and Manual
(see `recon/statuses.py`). The final status a person sets is Reconciled, Credit Not Received, Rejected or,
for redemptions, Debit Not Realized.

## Run on the demo data

```bash
cd engine
python run_recon.py 2026-11-20 --config ../demo_data/scenarios/engine.ini --no-db
```

## Tests

```bash
cd engine
python tests/test_new_modules.py     # agent banks, platforms, shared rules
python tests/test_close.py           # closing: final statuses, settlement, late payments, Outstanding roll
```

The repository's pytest suite runs both (`tests/engine/test_engine_suites.py`) and runs the engine on the
demo scenarios, checking every trade (`tests/engine/test_demo_data.py`).
