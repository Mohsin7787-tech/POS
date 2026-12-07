# PharmaCare Pharmacy Management & POS

PharmaCare is a modular Streamlit pharmacy prototype with a normalized SQLite persistence layer. It supports batch-level inventory, dispensing, supplier receipts and ledgers, customer returns, shift reconciliation, controlled-drug records, and audit reports.

## Run locally

Use Python 3.10 or later:

```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

The existing demo accounts are `admin` / `admin123` and `pharmacist` / `pharma123`. Change demo credentials before using real business or patient data. Imported SHA-256 password hashes are verified once and upgraded to salted PBKDF2 hashes after successful login.

## Data and migration

The app creates `data/pharmacy.sqlite3` and initializes its schema from `repositories/database.py`. On first initialization it imports the existing `data/users.json` and `data/inventory.json` records in one transaction. The JSON source files are left untouched. After migration, SQLite is the application source of truth.

Schema version 3 normalizes medicine salt text into `salts` and `medicine_salts` once. The sample interaction CSV under `data/seed/` contains DEMO placeholders only and must not be used as clinical reference data.

Back up the database while the app is stopped. Keep the database and any backups access-controlled; sales and controlled-register records contain sensitive customer and patient information.

## Project structure

- `models/` — medicine, batch-oriented invoice, user, supplier, and goods-receipt domain models.
- `repositories/database.py` — normalized schema, idempotent schema migrations, JSON bootstrap, parameterized SQLite repositories, and transaction boundaries.
- `services/` — inventory/search, billing, returns, shift management, and supplier procurement rules.
- `ui/` — role-aware Streamlit pages for POS, lookup, returns, shifts, inventory, procurement, analytics, and compliance.
- `utils/` — cached repository access and receipt formatting.

Amounts are stored as integer paisa. Stock is stored in each batch in base units; box and strip quantities are converted using the medicine product's configured pack sizes. Checkout and GRN receiving use SQLite write transactions.

## Included workflows

- Search by medicine name, generic salt, barcode, and batch; suggest in-stock same-salt alternatives when the requested brand is unavailable.
- FEFO batch dispensing, box/strip/tablet pricing, prescription checks, and controlled schedule register entries.
- Cash, card, JazzCash/Easypaisa, and customer-credit payment allocations with role-based discount caps.
- Supplier GRNs with batch/expiry, trade and retail prices, bonus stock, GST, partial payments, and a supplier payable ledger.
- Smart reorder suggestions use 30-day base-unit sales velocity, a seven-day review cadence, per-medicine lead/safety settings, pack-size rounding, supplier grouping, and purchase orders linked to GRNs. Stockout days are not excluded because historical daily stock levels are not recorded.
- POS interaction checks compare normalized active salts with pharmacist-reviewed interaction records, customer allergies, and duplicate therapy. Major and contraindicated findings require a pharmacist override with a recorded reason. These checks are decision-support only; the pharmacist must verify.
- Supplier expiry-return notes for batches within 60- or 90-day windows, plus customer returns to the invoice's original batch.
- Shift opening float, payment-mode sales and refund totals, expected drawer cash, counted cash, and closing variance.
- Administrator audit log for discounts, voided bills, manual stock adjustments, supplier receipts, and returns.
- Excel inventory template, validated preview/import, and inventory export.

## Receipt and compliance configuration

Set these environment variables for receipt headers:

```powershell
$env:PHARMACY_LICENSE_NUMBER = "your pharmacy license number"
$env:PHARMACY_NTN = "your NTN"
```

An FBR POS invoice number and QR payload are intentionally not fabricated. The receipt clearly marks these as unavailable until an authorized FBR POS integration is configured. This prototype does not independently establish DRAP or FBR compliance; obtain a qualified regulatory review and integrate approved services before commercial deployment.

## Operational notes

- Streamlit 1.57 or later is required for the current multi-page UI.
- SQLite is suitable for a local single-site installation; review concurrency, backups, access control, and deployment requirements before multi-terminal production use.
- Configure and verify the pharmacy's tax, schedule, return, supplier-credit, and discount policies with its authorized operator.
