# Multi-Branch Contract v2 (based on docs/TIER3_AUDIT.md). Do not change without Daniyal's approval.

Default branch: branch_id=1, code 'MAIN', name 'Main Branch'. All existing rows are backfilled to branch 1.
Shared (global) masters: medicines, suppliers, salts, interactions, reorder_settings. Branch-specific: batches (stock), sales_invoices, shifts, purchase_invoices.

## Schema (owner: Abdullah). Schema version goes from user_version 3 -> 4.
branches(branch_id PK, code UNIQUE, name, address, phone, license_no, ntn, active INTEGER DEFAULT 1, created_at)
users.branch_id            INTEGER NULL  (NULL = all branches; existing Admin users -> NULL, existing Pharmacists -> 1)
batches.branch_id, sales_invoices.branch_id, shifts.branch_id, purchase_invoices.branch_id   INTEGER NOT NULL DEFAULT 1
stock_transfers(transfer_id PK, transfer_no UNIQUE, from_branch_id, to_branch_id,
  status[REQUESTED|APPROVED|IN_TRANSIT|RECEIVED|REJECTED|CANCELLED],
  requested_by, approved_by, dispatched_by, received_by, note, reject_reason, created_at, updated_at)
stock_transfer_items(transfer_item_id PK, transfer_id, med_id, source_batch_id, qty_base,
  received_qty_base, destination_batch_id)
Transfer direction: from_branch = the branch SENDING stock, to_branch = the branch REQUESTING/RECEIVING stock.

## Python API (owner: Abdullah)
User model gets `branch_id: int | None`.
BranchService: create_branch, update_branch, set_active, list_branches(active_only=True), get_branch(branch_id), resolve_branch(user, requested_branch_id=None)
TransferService: create_request(from_branch_id, to_branch_id, items, user), approve(transfer_id, user), reject(transfer_id, reason, user),
  dispatch(transfer_id, user), receive(transfer_id, received_items, user), cancel(transfer_id, user),
  get_transfer(transfer_id), list_transfers(branch_id=None, status=None, direction=None),
  suggest_batches_fefo(branch_id, med_id, qty_base)
Existing inventory/billing/shift/procurement services get a `branch_id` argument (default 1 for backward compatibility).

## Reporting API (owner: Mohsin, read-only)
BranchReportService(database):
  get_branch_summary(user, date_from, date_to, branch_ids=None) -> list[BranchSummary(branch_id, branch_name, net_sales_paisa,
      invoice_count, stock_value_paisa, near_expiry_value_paisa, low_stock_count)]
  get_stock_by_branch(user, med_id) -> list[BranchStock(branch_id, branch_name, qty_base)]
  compare_branches(user, date_from, date_to, metric) -> list[(branch_name, value)]
Users with branch_id NOT NULL see only their own branch. Admin (branch_id NULL) sees all.

## Permission fallback (no RBAC exists)
Admin (branch_id NULL): everything.  Pharmacist: only own branch.
 - request/receive: user belongs to to_branch_id (the receiver). approve/reject/dispatch: user belongs to from_branch_id (the sender).
 - cancel: the requester or Admin.  Admin may do any step.
Services must raise PermissionError (or the project's existing error type) and audit-log the attempt.

## File ownership
Abdullah ONLY: repositories/database.py, repositories/branch_migration.py, models/user.py, models/branch.py, models/transfer.py,
  repositories/branch_repository.py, repositories/transfer_repository.py, services/branch_service.py, services/transfer_service.py,
  services/billing_service.py, services/inventory_service.py, services/procurement_service.py, tests/test_branch_*.py, tests/test_transfer_*.py
Mohsin ONLY (all NEW files): models/branch_report.py, repositories/branch_report_repository.py, services/branch_report_service.py,
  ui/branch_dashboard.py, ui/branch_management.py, ui/transfer_request.py, ui/transfer_inbox.py, ui/branch_stock_lookup.py, tests/test_branch_report_*.py
Daniyal ONLY (after merging both): app.py, ui/common.py, ui/login.py, utils/context.py, utils/formatting.py, and the existing ui/ pages that must pass branch_id.
Nobody else edits repositories/database.py except Abdullah. Mohsin must put his SQL in his own repository, using database.connect().