# PharmaCare Tier 3 Audit

**Scope:** Read-only audit of the repository's Python/Streamlit application, SQLite schema, feature/UI code, and tests. The checked-in `data/pharmacy.sqlite3` schema was also inspected read-only and compared with the `SCHEMA` definition in `repositories/database.py`.

**Test run:** `python -m pytest -q` — **40 passed, 0 failed** (30.30s). Pytest emitted one dependency deprecation warning: AnyIO imports pytest's deprecated `CallSpec2` alias. No application-code changes were made.

## 1. Feature inventory

| Feature | Status | Evidence and scope |
|---|---|---|
| Expiry dashboard | **Partial** | Inventory includes expired, expiring-within-30-days, and low-stock metrics in `ui/inventory.py`; expiry filtering is implemented in `services/inventory_service.py`. The named dedicated page/module is empty: `ui/expiry_dashboard.py` (0 lines); `services/expiry_service.py`, `repositories/expiry_repository.py`, `models/expiry.py`, and `tests/test_expiry_service.py` are also empty. This is an inventory alert summary, not a separate expiry dashboard/workflow. |
| Smart reorder + purchase orders | **Yes** | `services/reorder_service.py`, `services/sales_velocity_service.py`, `services/purchase_order_service.py`, `ui/reorder_page.py`, and schema/repository methods in `repositories/database.py`. Supports sales-velocity-based suggestions, per-medicine settings, supplier-grouped POs, status transitions, PDF/WhatsApp rendering, and GRN linkage. The UI documents a limitation: stockout days cannot be excluded because daily stock history is not recorded (`ui/reorder_page.py`). |
| Drug interaction checker | **Yes** | `services/interaction_service.py`, `repositories/interaction_repository.py`, `models/interaction.py`, `ui/pos_terminal.py`, and `ui/interaction_admin.py`. Checks configured salt interactions, customer allergies, and duplicate therapy; major/contraindicated warnings require a pharmacist override with a reason. It is decision support dependent on the configured/reviewed reference data, not a substitute for clinical review. |
| Backup/restore | **No (in-app)** | No backup/restore implementation found. `README.md` only advises backing up the database while the app is stopped and protecting backups. |
| Auth hardening (lockout, forced password change) | **Partial** | Passwords use salted PBKDF2-HMAC-SHA256 with 310,000 rounds and constant-time comparisons in `models/user.py`; legacy SHA-256 hashes are upgraded after successful login in `ui/login.py`. `repositories/database.py` filters inactive users. There is no failed-login counter/lockout or forced-password-change flow/flag. `README.md` documents demo credentials and tells operators to change them. |
| Granular RBAC | **Partial** | Two fixed roles (Admin/Pharmacist) and a few explicit restrictions exist in `models/user.py`, `app.py`, `ui/common.py`, `services/billing_service.py`, and `services/interaction_service.py` (including discount caps, admin-only pages/actions, and pharmacist-only overrides). There is no permission matrix, configurable permissions, branch-scoped roles, or general policy layer. `User.get_allowed_pages()` exists but the app navigation is hard-coded in `app.py`. |
| Thermal printing / labels | **Partial** | `utils/formatting.py` builds an 80 mm receipt HTML and `ui/pos_terminal.py` offers it as a download. This can be printed manually by a browser, but there is no direct thermal-printer integration, print workflow, or product/batch-label generation. |
| Accounting/P&L | **Partial** | Basic sales analytics and per-product revenue/cost/gross-margin calculations exist in `repositories/database.py` (`sales_analytics`) and `ui/analytics.py`; supplier/customer ledgers and shift cash reconciliation also exist. There is no expenses table or expense entry workflow, chart of accounts, general ledger, or complete net P&L/accounting package. |
| Docker | **No** | No Dockerfile, Compose file, or container configuration found. `requirements.txt` is the only dependency manifest found. |
| CI | **No** | No CI workflow/configuration (including `.github/workflows/`) found. Tests exist under `tests/`, but no automated CI runner configuration was found. |

## 2. Tier 3 gap check

| Capability | Exists | Missing / assessment |
|---|---|---|
| Multi-branch support | **No** | No `branches` table and no `branch_id` in `batches`, `sales_invoices`, `shifts`, GRN/purchasing records, or `users`. The full schema in `repositories/database.py` (and live DB, `user_version=3`) has no branch table/column. Inventory, procurement, invoices, and shifts are currently unpartitioned in repository queries. The app uses one SQLite database file (`data/pharmacy.sqlite3` by default). |
| Inter-branch stock transfer | **No** | No transfer tables, transfer service, repository operations, or UI workflow found. Existing stock changes cover sales, returns, GRNs, and manual adjustments, not branch-to-branch movement. |
| Central cross-branch dashboard | **No** | `ui/analytics.py` displays sales analytics from the one configured database; there is no branch selection, consolidation, or cross-database aggregation. |
| PostgreSQL support | **No** | Persistence is directly implemented with Python `sqlite3` and SQLite SQL in `repositories/database.py` and `repositories/interaction_repository.py`. No PostgreSQL driver or backend/adapter abstraction is present; `requirements.txt` contains no PostgreSQL dependency. |
| Offline-first sync | **No** | A local SQLite deployment is supported, but no replication/synchronization queue, conflict resolution, outbox, or multi-device sync protocol was found. Local persistence alone is not offline-first synchronization. |
| FBR integration | **No** | `sales_invoices` has nullable `fbr_pos_invoice` and `fbr_qr_payload` fields, but no integration implementation. `ui/compliance_reports.py`, `ui/pos_terminal.py`, and `utils/formatting.py` explicitly state that FBR invoice/QR generation is unavailable until an authorized provider integration is configured. |

## 3. Current branch-sensitive schema and columns

The columns below are the current SQLite columns (confirmed against `PRAGMA table_info` on `data/pharmacy.sqlite3` and the schema source in `repositories/database.py`). **None of these tables has a `branch_id`.** Supporting transaction/ledger tables are included because they inherit branch context through their parent invoice, shift, batch, receipt, return, or user in a branch-aware design.

| Table | Current columns |
|---|---|
| `batches` (stock/batches) | `batch_id`, `med_id`, `batch_no`, `expiry_date`, `stock_base_units`, `bonus_base_units_remaining`, `trade_price_paisa`, `retail_price_paisa`, `gst_percent`, `supplier_id` |
| `sales_invoices` | `invoice_id`, `user_id`, `shift_id`, `timestamp`, `customer_name`, `customer_phone`, `subtotal_paisa`, `discount_paisa`, `tax_paisa`, `total_paisa`, `discount_percent`, `fbr_pos_invoice`, `fbr_qr_payload`, `status` |
| `sales_items` | `sales_item_id`, `invoice_id`, `batch_id`, `quantity`, `selling_unit`, `base_quantity`, `returned_base_units`, `bonus_base_quantity`, `returned_bonus_base_units`, `unit_price_paisa`, `cost_price_paisa`, `subtotal_paisa`, `discount_paisa`, `tax_paisa`, `total_paisa`, `patient_name`, `patient_cnic_phone`, `doctor_pmdc` |
| `sales_payments` | `payment_id`, `invoice_id`, `payment_method`, `amount_paisa` |
| `sales_returns` | `return_id`, `invoice_id`, `user_id`, `refund_method`, `refund_paisa`, `reason`, `created_at` |
| `sales_return_items` | `return_item_id`, `return_id`, `sales_item_id`, `batch_id`, `quantity_base_units`, `bonus_base_units`, `cost_paisa`, `refund_paisa` |
| `interaction_overrides` (invoice-linked) | `id`, `invoice_id`, `interaction_id`, `pharmacist_id`, `reason`, `created_at` |
| `controlled_drug_register` (sale-linked) | `register_id`, `sales_item_id`, `patient_name`, `patient_cnic_phone`, `doctor_pmdc`, `dispensed_base_units`, `dispensed_at` |
| `customer_credit_ledger` (invoice/customer balance) | `entry_id`, `customer_name`, `customer_phone`, `invoice_id`, `entry_type`, `amount_paisa`, `note`, `created_at` |
| `shifts` | `shift_id`, `user_id`, `opened_at`, `closed_at`, `opening_cash_paisa`, `expected_cash_paisa`, `counted_cash_paisa`, `variance_paisa`, `status` |
| `purchase_invoices` (GRN header) | `purchase_id`, `supplier_id`, `invoice_number`, `received_at`, `status`, `subtotal_paisa`, `paid_paisa` |
| `purchase_items` (GRN lines) | `purchase_item_id`, `purchase_id`, `batch_id`, `quantity_base_units`, `bonus_base_units`, `trade_price_paisa`, `retail_price_paisa`, `gst_percent` |
| `purchase_orders` | `id`, `supplier_id`, `status`, `created_at`, `created_by` |
| `purchase_order_items` | `id`, `po_id`, `medicine_id`, `qty_packs`, `expected_price_paisa` |
| `purchase_order_grns` (PO-to-GRN link) | `purchase_order_id`, `purchase_id` |
| `reorder_settings` (currently global per medicine) | `medicine_id`, `lead_time_days`, `safety_days`, `min_order_packs`, `preferred_supplier_id` |
| `supplier_ledger` (procurement/payables) | `entry_id`, `supplier_id`, `purchase_id`, `return_note_id`, `entry_type`, `amount_paisa`, `note`, `created_at` |
| `supplier_return_notes` | `return_note_id`, `supplier_id`, `created_by`, `created_at`, `reason`, `credit_paisa` |
| `supplier_return_items` | `return_item_id`, `return_note_id`, `batch_id`, `quantity_base_units`, `bonus_base_units`, `credit_paisa` |
| `audit_logs` (operational audit trail) | `audit_id`, `user_id`, `action`, `entity_type`, `entity_id`, `details_json`, `created_at` |
| `users` | `user_id`, `username`, `password_hash`, `role`, `active` |

**Expenses:** There is no `expenses` table or expense-entry workflow. **Branch assignment:** There is no `branches` table. `medicines` and `suppliers` are global catalog/master tables today; for example, `medicines.reorder_level` and `reorder_settings` are not branch-specific. A branch design will need an explicit decision about which masters remain shared and which settings/records become branch-specific.

## 4. Database creation, migrations, and role checks

### Database lifecycle

- **Schema source:** `repositories/database.py` — module-level `SCHEMA` SQL string. It uses `CREATE TABLE IF NOT EXISTS` and creates indexes.
- **Default path:** `repositories/database.py` — `DEFAULT_DB_PATH` points to `data/pharmacy.sqlite3` under the project root.
- **Connection creation:** `repositories/database.py` — `Database.__init__()` creates the parent directory (or shared in-memory SQLite URI) and calls `initialize()`; `Database.connect()` creates a `sqlite3.Connection`, sets `sqlite3.Row`, turns foreign keys on, and sets a 15-second busy timeout.
- **Transaction boundary:** `repositories/database.py` — `Database.transaction(immediate=True)` opens a connection, starts `BEGIN IMMEDIATE` by default, commits on success, and rolls back on exception. `Database.initialize()` also enables WAL mode.
- **Initialization and schema version:** `repositories/database.py` — `Database.initialize()` executes `SCHEMA`, checks SQLite `PRAGMA user_version`, rejects versions above 3, imports legacy JSON when enabled, and migrates older data before setting the version to 3.
- **Migration function:** `repositories/database.py` — `Database._migrate_generic_salts(connection)` migrates legacy `medicines.generic_salt` values into `salts` and `medicine_salts`. Versioning uses SQLite `user_version`; there is no separate migration directory/history. The schema's `CREATE TABLE IF NOT EXISTS` statements do not themselves alter existing tables.
- **Legacy import:** `repositories/database.py` — `Database._import_legacy_json()` imports `data/users.json` and `data/inventory.json` when the corresponding tables are empty.
- **Application repository initialization:** `utils/context.py` — cached `get_repository()` returns `PharmacyRepository()`; `repositories/database.py` — `PharmacyRepository.__init__()` creates a `Database()` when one is not supplied. `ui/common.py` exposes repository access to UI modules.

### Where role checks happen

- **Navigation:** `app.py` checks the session user type and builds a hard-coded page list; Admin-only pages are only added for Admin users.
- **UI gate helpers:** `ui/common.py` — `current_user()` requires a logged-in session; `admin_only()` stops for non-Admin users. These are used by pages such as `ui/inventory.py`, `ui/procurement.py`, `ui/reorder_page.py`, `ui/analytics.py`, `ui/compliance_reports.py`, and `ui/interaction_admin.py`.
- **Business/service checks:** `services/billing_service.py` enforces role-specific discount caps, pharmacist-only interaction-warning overrides, and Admin-only invoice voiding. `services/interaction_service.py` enforces active-staff allergy edits, Admin-only interaction maintenance, and Pharmacist-only overrides; it obtains current active role through `repositories/interaction_repository.py` (`get_user_role`).
- **Role model:** `models/user.py` defines `Admin` and `Pharmacist` and discount caps. `get_allowed_pages()` methods exist, but navigation in `app.py` is not driven by those methods.

## 5. Estimated multi-branch change surface

This is an estimate based on current call paths and the concentration of SQL in `repositories/database.py`; it is not a proposed implementation. Expect roughly **25–35 existing files plus new branch/migration/test files**, depending on whether the branch context is selected at login, session level, or per transaction. Every affected query must be branch-filtered, not just the UI.

### Schema / migrations

- **Existing:** `repositories/database.py` — `SCHEMA`, `Database.initialize()`, migration/version handling, and all repository SQL currently live here.
- **Likely new:** a migration module/file (there is no migration directory today) for `branches`, user-to-branch assignments, branch IDs, appropriate indexes/uniqueness constraints, and backfill of existing rows to a default branch.
- Schema changes likely cover `batches`, invoices and dependent sales/return records, `shifts`, GRNs/purchase orders and supplier ledgers/returns, audit records, and branch-specific reorder configuration. Branch-scoped `users` needs a product decision (single assigned branch, multiple assignments, or a home branch plus access table). Expenses would need a new table if required by the accounting scope.

### Repositories

- **Existing:** `repositories/database.py` (dominant impact: inventory, sales/returns, shifts, analytics, purchase/GRN, suppliers, ledgers, audits and stock mutation queries); `repositories/interaction_repository.py` if role/tenant lookups or invoice-linked overrides need branch-aware behavior.
- **Likely new:** `repositories/branch_repository.py` and/or transfer repository for branch CRUD, branch access, transfer lifecycle, and consolidated queries. All read, write, uniqueness, pending-PO, balance, and reporting SQL must include the right branch scope.

### Services

- **Existing likely affected:** `services/billing_service.py`, `services/inventory_service.py`, `services/procurement_service.py`, `services/purchase_order_service.py`, `services/reorder_service.py`, `services/sales_velocity_service.py`, and `services/interaction_service.py` (scope validation, branch-aware stock and velocity, user authorization, and transaction invariants).
- **Likely new:** branch/transfer service and a cross-branch dashboard/aggregation service. `services/excel_service.py` may also need branch selection/validation for imports and exports.

### UI

- **Existing likely affected:** `app.py`, `ui/common.py`, `ui/login.py`, `ui/inventory.py`, `ui/pos_terminal.py`, `ui/returns.py`, `ui/shift_report.py`, `ui/stock_lookup.py`, `ui/procurement.py`, `ui/reorder_page.py`, `ui/analytics.py`, `ui/compliance_reports.py`, and possibly `ui/interaction_admin.py`.
- **Likely new:** branch administration/selection, inter-branch transfer, and consolidated central dashboard pages. `utils/context.py` will likely carry current branch context; `utils/formatting.py` may need branch identity on receipts/reports.

### Tests

- **Existing likely affected:** `tests/test_pharmacy_services.py`, `tests/test_reorder_services.py`, and `tests/test_interaction_service.py`; `tests/test_expiry_service.py` is currently empty and may be filled if branch-aware expiry reporting is added.
- **Likely new:** migration/backfill, branch isolation/access control, branch-scoped inventory/sales/shift/GRN/reorder, inter-branch transfer accounting/stock invariants, cross-branch aggregation, and tests proving users cannot read or mutate another branch's data. Include multi-branch fixture setup and preserve single-branch compatibility.

### Cross-cutting models / support files

These fall outside the five requested grouping labels but are likely touched: `models/medicine.py`, `models/invoice.py`, `models/procurement.py`, `models/reorder.py`, and `models/user.py`; possibly `models/branch.py` and `models/transfer.py` as new modules. `README.md` and `requirements.txt` may change if deployment/database requirements change. `storage/json_repository.py` is legacy JSON storage and should be checked if it remains supported during branch rollout.
