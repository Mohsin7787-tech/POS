from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator, Optional

from models.interaction import normalize_salt_names
from models.medicine import Medicine, OTCMedicine, PrescriptionMedicine
from models.user import Admin, Pharmacist, User


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "pharmacy.sqlite3"


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('Admin', 'Pharmacist')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    tax_id TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS medicines (
    med_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    generic_salt TEXT NOT NULL DEFAULT '',
    manufacturer TEXT NOT NULL DEFAULT '',
    barcode TEXT UNIQUE,
    drug_schedule TEXT NOT NULL DEFAULT 'OTC'
        CHECK (drug_schedule IN ('OTC', 'Rx', 'Controlled-Schedule-B', 'Controlled-Schedule-G')),
    units_per_strip INTEGER NOT NULL DEFAULT 1 CHECK (units_per_strip > 0),
    strips_per_box INTEGER NOT NULL DEFAULT 1 CHECK (strips_per_box > 0),
    reorder_level INTEGER NOT NULL DEFAULT 10 CHECK (reorder_level >= 0)
);
CREATE TABLE IF NOT EXISTS salts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE
);
CREATE TABLE IF NOT EXISTS medicine_salts (
    medicine_id TEXT NOT NULL REFERENCES medicines(med_id) ON DELETE CASCADE,
    salt_id TEXT NOT NULL REFERENCES salts(id),
    strength TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (medicine_id, salt_id)
);
CREATE TABLE IF NOT EXISTS drug_interactions (
    id TEXT PRIMARY KEY,
    salt_a_id TEXT NOT NULL REFERENCES salts(id),
    salt_b_id TEXT NOT NULL REFERENCES salts(id),
    severity TEXT NOT NULL
        CHECK (severity IN ('CONTRAINDICATED', 'MAJOR', 'MODERATE', 'MINOR')),
    description TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    source TEXT NOT NULL,
    reviewed_by TEXT REFERENCES users(user_id),
    reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (salt_a_id, salt_b_id),
    CHECK (salt_a_id < salt_b_id)
);
CREATE TABLE IF NOT EXISTS customer_allergies (
    customer_id TEXT NOT NULL,
    salt_id TEXT NOT NULL REFERENCES salts(id),
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (customer_id, salt_id)
);
CREATE INDEX IF NOT EXISTS idx_customer_allergies_customer ON customer_allergies(customer_id);
CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    med_id TEXT NOT NULL REFERENCES medicines(med_id),
    batch_no TEXT NOT NULL,
    expiry_date TEXT NOT NULL CHECK (date(expiry_date) IS NOT NULL),
    stock_base_units INTEGER NOT NULL DEFAULT 0 CHECK (stock_base_units >= 0),
    bonus_base_units_remaining INTEGER NOT NULL DEFAULT 0 CHECK (bonus_base_units_remaining >= 0),
    trade_price_paisa INTEGER NOT NULL CHECK (trade_price_paisa >= 0),
    retail_price_paisa INTEGER NOT NULL CHECK (retail_price_paisa >= 0),
    gst_percent TEXT NOT NULL DEFAULT '0',
    supplier_id TEXT REFERENCES suppliers(supplier_id),
    UNIQUE (med_id, batch_no),
    CHECK (bonus_base_units_remaining <= stock_base_units)
);
CREATE INDEX IF NOT EXISTS idx_batches_expiry ON batches(expiry_date);
CREATE INDEX IF NOT EXISTS idx_medicines_salt ON medicines(generic_salt);
CREATE TABLE IF NOT EXISTS purchase_invoices (
    purchase_id TEXT PRIMARY KEY,
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    invoice_number TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'unpaid' CHECK (status IN ('unpaid', 'partial', 'paid')),
    subtotal_paisa INTEGER NOT NULL CHECK (subtotal_paisa >= 0),
    paid_paisa INTEGER NOT NULL DEFAULT 0 CHECK (paid_paisa >= 0),
    UNIQUE (supplier_id, invoice_number)
);
CREATE TABLE IF NOT EXISTS purchase_items (
    purchase_item_id TEXT PRIMARY KEY,
    purchase_id TEXT NOT NULL REFERENCES purchase_invoices(purchase_id),
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    quantity_base_units INTEGER NOT NULL CHECK (quantity_base_units >= 0),
    bonus_base_units INTEGER NOT NULL DEFAULT 0 CHECK (bonus_base_units >= 0),
    trade_price_paisa INTEGER NOT NULL CHECK (trade_price_paisa >= 0),
    retail_price_paisa INTEGER NOT NULL CHECK (retail_price_paisa >= 0),
    gst_percent TEXT NOT NULL DEFAULT '0'
);
CREATE TABLE IF NOT EXISTS reorder_settings (
    medicine_id TEXT PRIMARY KEY REFERENCES medicines(med_id),
    lead_time_days INTEGER NOT NULL DEFAULT 7 CHECK (lead_time_days >= 0),
    safety_days INTEGER NOT NULL DEFAULT 7 CHECK (safety_days >= 0),
    min_order_packs INTEGER NOT NULL DEFAULT 1 CHECK (min_order_packs >= 1),
    preferred_supplier_id TEXT REFERENCES suppliers(supplier_id)
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id TEXT PRIMARY KEY,
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (status IN ('DRAFT', 'SENT', 'PARTIAL', 'RECEIVED', 'CANCELLED')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_by TEXT NOT NULL REFERENCES users(user_id)
);
CREATE TABLE IF NOT EXISTS purchase_order_items (
    id TEXT PRIMARY KEY,
    po_id TEXT NOT NULL REFERENCES purchase_orders(id),
    medicine_id TEXT NOT NULL REFERENCES medicines(med_id),
    qty_packs INTEGER NOT NULL CHECK (qty_packs > 0),
    expected_price_paisa INTEGER NOT NULL CHECK (expected_price_paisa >= 0)
);
CREATE TABLE IF NOT EXISTS purchase_order_grns (
    purchase_order_id TEXT NOT NULL REFERENCES purchase_orders(id),
    purchase_id TEXT NOT NULL UNIQUE REFERENCES purchase_invoices(purchase_id),
    PRIMARY KEY (purchase_order_id, purchase_id)
);
CREATE TABLE IF NOT EXISTS shifts (
    shift_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TEXT,
    opening_cash_paisa INTEGER NOT NULL CHECK (opening_cash_paisa >= 0),
    expected_cash_paisa INTEGER,
    counted_cash_paisa INTEGER,
    variance_paisa INTEGER,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed'))
);
CREATE INDEX IF NOT EXISTS idx_shifts_user_status ON shifts(user_id, status);
CREATE TABLE IF NOT EXISTS sales_invoices (
    invoice_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    shift_id TEXT REFERENCES shifts(shift_id),
    timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    customer_name TEXT NOT NULL DEFAULT '',
    customer_phone TEXT NOT NULL DEFAULT '',
    subtotal_paisa INTEGER NOT NULL CHECK (subtotal_paisa >= 0),
    discount_paisa INTEGER NOT NULL CHECK (discount_paisa >= 0),
    tax_paisa INTEGER NOT NULL CHECK (tax_paisa >= 0),
    total_paisa INTEGER NOT NULL CHECK (total_paisa >= 0),
    discount_percent TEXT NOT NULL DEFAULT '0',
    fbr_pos_invoice TEXT,
    fbr_qr_payload TEXT,
    status TEXT NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed', 'partially_returned', 'returned', 'voided'))
);
CREATE INDEX IF NOT EXISTS idx_sales_timestamp ON sales_invoices(timestamp);
CREATE TABLE IF NOT EXISTS interaction_overrides (
    id TEXT PRIMARY KEY,
    invoice_id TEXT NOT NULL REFERENCES sales_invoices(invoice_id),
    interaction_id TEXT REFERENCES drug_interactions(id),
    pharmacist_id TEXT NOT NULL REFERENCES users(user_id),
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_interaction_overrides_invoice ON interaction_overrides(invoice_id);
CREATE TABLE IF NOT EXISTS sales_items (
    sales_item_id TEXT PRIMARY KEY,
    invoice_id TEXT NOT NULL REFERENCES sales_invoices(invoice_id),
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    selling_unit TEXT NOT NULL CHECK (selling_unit IN ('Box', 'Strip', 'Tablet')),
    base_quantity INTEGER NOT NULL CHECK (base_quantity > 0),
    returned_base_units INTEGER NOT NULL DEFAULT 0 CHECK (returned_base_units >= 0),
    bonus_base_quantity INTEGER NOT NULL DEFAULT 0 CHECK (bonus_base_quantity >= 0),
    returned_bonus_base_units INTEGER NOT NULL DEFAULT 0 CHECK (returned_bonus_base_units >= 0),
    unit_price_paisa INTEGER NOT NULL CHECK (unit_price_paisa >= 0),
    cost_price_paisa INTEGER NOT NULL CHECK (cost_price_paisa >= 0),
    subtotal_paisa INTEGER NOT NULL CHECK (subtotal_paisa >= 0),
    discount_paisa INTEGER NOT NULL CHECK (discount_paisa >= 0),
    tax_paisa INTEGER NOT NULL CHECK (tax_paisa >= 0),
    total_paisa INTEGER NOT NULL CHECK (total_paisa >= 0),
    patient_name TEXT NOT NULL DEFAULT '',
    patient_cnic_phone TEXT NOT NULL DEFAULT '',
    doctor_pmdc TEXT NOT NULL DEFAULT '',
    CHECK (returned_base_units <= base_quantity),
    CHECK (bonus_base_quantity <= base_quantity),
    CHECK (returned_bonus_base_units <= bonus_base_quantity)
);
CREATE INDEX IF NOT EXISTS idx_sales_items_invoice ON sales_items(invoice_id);
CREATE TABLE IF NOT EXISTS sales_payments (
    payment_id TEXT PRIMARY KEY,
    invoice_id TEXT NOT NULL REFERENCES sales_invoices(invoice_id),
    payment_method TEXT NOT NULL CHECK (payment_method IN ('Cash', 'Card', 'JazzCash/Easypaisa', 'Credit')),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0)
);
CREATE TABLE IF NOT EXISTS controlled_drug_register (
    register_id TEXT PRIMARY KEY,
    sales_item_id TEXT NOT NULL UNIQUE REFERENCES sales_items(sales_item_id),
    patient_name TEXT NOT NULL,
    patient_cnic_phone TEXT NOT NULL,
    doctor_pmdc TEXT NOT NULL,
    dispensed_base_units INTEGER NOT NULL CHECK (dispensed_base_units > 0),
    dispensed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS customer_credit_ledger (
    entry_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    customer_phone TEXT NOT NULL,
    invoice_id TEXT REFERENCES sales_invoices(invoice_id),
    entry_type TEXT NOT NULL CHECK (entry_type IN ('debit', 'credit')),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_customer_credit ON customer_credit_ledger(customer_phone, created_at);
CREATE TABLE IF NOT EXISTS supplier_ledger (
    entry_id TEXT PRIMARY KEY,
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    purchase_id TEXT REFERENCES purchase_invoices(purchase_id),
    return_note_id TEXT,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('debit', 'credit')),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_supplier_ledger ON supplier_ledger(supplier_id, created_at);
CREATE TABLE IF NOT EXISTS supplier_return_notes (
    return_note_id TEXT PRIMARY KEY,
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    created_by TEXT NOT NULL REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reason TEXT NOT NULL,
    credit_paisa INTEGER NOT NULL CHECK (credit_paisa >= 0)
);
CREATE TABLE IF NOT EXISTS supplier_return_items (
    return_item_id TEXT PRIMARY KEY,
    return_note_id TEXT NOT NULL REFERENCES supplier_return_notes(return_note_id),
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    quantity_base_units INTEGER NOT NULL CHECK (quantity_base_units > 0),
    bonus_base_units INTEGER NOT NULL DEFAULT 0 CHECK (bonus_base_units >= 0),
    credit_paisa INTEGER NOT NULL CHECK (credit_paisa >= 0)
);
CREATE TABLE IF NOT EXISTS sales_returns (
    return_id TEXT PRIMARY KEY,
    invoice_id TEXT NOT NULL REFERENCES sales_invoices(invoice_id),
    user_id TEXT NOT NULL REFERENCES users(user_id),
    refund_method TEXT NOT NULL CHECK (refund_method IN ('Cash', 'Card', 'JazzCash/Easypaisa', 'Credit')),
    refund_paisa INTEGER NOT NULL CHECK (refund_paisa > 0),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sales_return_items (
    return_item_id TEXT PRIMARY KEY,
    return_id TEXT NOT NULL REFERENCES sales_returns(return_id),
    sales_item_id TEXT NOT NULL REFERENCES sales_items(sales_item_id),
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    quantity_base_units INTEGER NOT NULL CHECK (quantity_base_units > 0),
    bonus_base_units INTEGER NOT NULL DEFAULT 0 CHECK (bonus_base_units >= 0),
    cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (cost_paisa >= 0),
    refund_paisa INTEGER NOT NULL CHECK (refund_paisa > 0)
);
CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id TEXT PRIMARY KEY,
    user_id TEXT REFERENCES users(user_id),
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_po_status ON purchase_orders(status, created_at);
"""


def to_paisa(value: Any) -> int:
    from decimal import Decimal, ROUND_HALF_UP

    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _ensure_salts_in_connection(
    connection: sqlite3.Connection, names: list[str]
) -> dict[str, str]:
    salt_ids: dict[str, str] = {}
    for name in names:
        key = name.casefold()
        if key in salt_ids:
            continue
        row = connection.execute(
            "SELECT id FROM salts WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        if row is None:
            salt_id = f"SALT-{uuid.uuid4().hex}"
            connection.execute(
                "INSERT OR IGNORE INTO salts (id, name) VALUES (?, ?)", (salt_id, name)
            )
            row = connection.execute(
                "SELECT id FROM salts WHERE name = ? COLLATE NOCASE", (name,)
            ).fetchone()
            if row is None:
                raise RuntimeError("Salt could not be created or loaded.")
        salt_ids[key] = row["id"]
    return salt_ids


def from_paisa(value: int) -> float:
    return value / 100


class Database:
    """SQLite connection and transaction boundary for the pharmacy database."""

    def __init__(self, path: str | Path = DEFAULT_DB_PATH, import_legacy: bool = True):
        self._memory_uri: Optional[str] = None
        self._keeper: Optional[sqlite3.Connection] = None
        if str(path) == ":memory:":
            self.path = Path(":memory:")
            self._memory_uri = f"file:pharmacy_{uuid.uuid4().hex}?mode=memory&cache=shared"
            self._keeper = sqlite3.connect(self._memory_uri, uri=True, isolation_level=None)
        else:
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize(import_legacy=import_legacy)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._memory_uri or self.path, timeout=15, isolation_level=None,
            uri=self._memory_uri is not None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @contextmanager
    def transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self, import_legacy: bool = True) -> None:
        with closing(self.connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise RuntimeError(f"Database schema version {version} is newer than this application.")
        if import_legacy:
            self._import_legacy_json()
        if version < 3:
            with self.transaction() as connection:
                self._migrate_generic_salts(connection)
                connection.execute("PRAGMA user_version = 3")

    @staticmethod
    def _migrate_generic_salts(connection: sqlite3.Connection) -> None:
        """One-time migration from medicine.generic_salt text to normalized salts."""
        medicines = connection.execute(
            "SELECT med_id, generic_salt FROM medicines ORDER BY med_id"
        ).fetchall()
        for medicine in medicines:
            salt_ids = _ensure_salts_in_connection(
                connection, normalize_salt_names(medicine["generic_salt"] or "")
            )
            for salt_id in salt_ids.values():
                connection.execute(
                    "INSERT OR IGNORE INTO medicine_salts (medicine_id, salt_id, strength) "
                    "VALUES (?, ?, '')",
                    (medicine["med_id"], salt_id),
                )

    def _import_legacy_json(self) -> None:
        data_dir = PROJECT_ROOT / "data"
        users_file = data_dir / "users.json"
        inventory_file = data_dir / "inventory.json"
        with self.transaction() as connection:
            if connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                if users_file.exists():
                    users = json.loads(users_file.read_text(encoding="utf-8"))
                    for row in users:
                        connection.execute(
                            "INSERT OR IGNORE INTO users (user_id, username, password_hash, role) "
                            "VALUES (?, ?, ?, ?)",
                            (row["user_id"], row["username"], row["password_hash"], row["role"]),
                        )
                else:
                    for user in (
                        Admin("U-01", "admin", "admin123"),
                        Pharmacist("U-02", "pharmacist", "pharma123"),
                    ):
                        connection.execute(
                            "INSERT INTO users (user_id, username, password_hash, role) VALUES (?, ?, ?, ?)",
                            (user.user_id, user.username, user.password_hash, user.__class__.__name__),
                        )

            if inventory_file.exists() and connection.execute(
                "SELECT COUNT(*) FROM medicines"
            ).fetchone()[0] == 0:
                inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
                for row in inventory:
                    category = row.get("category", "OTC")
                    schedule = row.get("schedule_type", "")
                    controlled = (
                        schedule if schedule in ("Controlled-Schedule-B", "Controlled-Schedule-G")
                        else "OTC" if category == "OTC" else "Rx"
                    )
                    match = re.search(r"\(([^)]+)\)", row["name"])
                    salt = match.group(1).strip() if match else ""
                    connection.execute(
                        "INSERT OR IGNORE INTO medicines "
                        "(med_id, name, generic_salt, drug_schedule, reorder_level) VALUES (?, ?, ?, ?, ?)",
                        (row["med_id"], row["name"], salt, controlled, int(row.get("reorder_level", 10))),
                    )
                    batch_id = f"B-{uuid.uuid4().hex}"
                    connection.execute(
                        "INSERT OR IGNORE INTO batches "
                        "(batch_id, med_id, batch_no, expiry_date, stock_base_units, "
                        "trade_price_paisa, retail_price_paisa, gst_percent) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            batch_id,
                            row["med_id"],
                            row["batch_no"],
                            row["expiry_date"],
                            int(row["stock"]),
                            to_paisa(row["cost_price"]),
                            to_paisa(row["retail_price"]),
                            "5" if category == "OTC" else "0",
                        ),
                    )


class PharmacyRepository:
    """Parameterized SQLite repositories for pharmacy domain records."""

    def __init__(self, database: Optional[Database] = None):
        self.database = database or Database()

    @staticmethod
    def _user(row: sqlite3.Row) -> User:
        cls = Admin if row["role"] == "Admin" else Pharmacist
        return cls(row["user_id"], row["username"], row["password_hash"], is_hashed=True)

    def users(self) -> list[User]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                "SELECT user_id, username, password_hash, role FROM users WHERE active = 1 ORDER BY username"
            ).fetchall()
            return [self._user(row) for row in rows]

    def user_by_username(self, username: str) -> Optional[User]:
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                "SELECT user_id, username, password_hash, role FROM users "
                "WHERE username = ? AND active = 1",
                (username.strip(),),
            ).fetchone()
            return self._user(row) if row else None

    def set_password_hash(self, user_id: str, password_hash: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("UPDATE users SET password_hash = ? WHERE user_id = ?", (password_hash, user_id))

    def create_user(self, user: User) -> None:
        role = user.__class__.__name__
        if role not in ("Admin", "Pharmacist"):
            raise ValueError("Unsupported user role.")
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO users (user_id, username, password_hash, role) VALUES (?, ?, ?, ?)",
                (user.user_id, user.username, user.password_hash, role),
            )

    @staticmethod
    def _medicine(row: sqlite3.Row) -> Medicine:
        common = dict(
            med_id=row["med_id"],
            name=row["name"],
            batch_no=row["batch_no"],
            expiry_date=row["expiry_date"],
            cost_price=from_paisa(row["trade_price_paisa"]),
            retail_price=from_paisa(row["retail_price_paisa"]),
            stock=row["stock_base_units"],
            reorder_level=row["reorder_level"],
            generic_salt=row["generic_salt"],
            manufacturer=row["manufacturer"],
            barcode=row["barcode"] or "",
            drug_schedule=row["drug_schedule"],
            units_per_strip=row["units_per_strip"],
            strips_per_box=row["strips_per_box"],
            gst_percent=row["gst_percent"],
            batch_id=row["batch_id"],
            bonus_stock=row["bonus_base_units_remaining"],
        )
        cls = OTCMedicine if row["drug_schedule"] == "OTC" else PrescriptionMedicine
        return cls(**common)

    def inventory(self, query: str = "") -> list[Medicine]:
        pattern = f"%{query.strip()}%"
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT m.*, b.batch_id, b.batch_no, b.expiry_date, b.stock_base_units,
                       b.bonus_base_units_remaining, b.trade_price_paisa, b.retail_price_paisa, b.gst_percent
                FROM medicines m JOIN batches b ON b.med_id = m.med_id
                WHERE (? = '' OR m.name LIKE ? COLLATE NOCASE
                       OR m.generic_salt LIKE ? COLLATE NOCASE
                       OR COALESCE(m.barcode, '') LIKE ? COLLATE NOCASE
                       OR b.batch_no LIKE ? COLLATE NOCASE)
                ORDER BY b.expiry_date, m.name
                """,
                (query.strip(), pattern, pattern, pattern, pattern),
            ).fetchall()
            return [self._medicine(row) for row in rows]

    def medicine_catalog(self) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM medicines ORDER BY name"
                ).fetchall()
            ]

    def sales_units_by_medicine(self, start_date: str, end_date: str) -> dict[str, int]:
        """Return sold base units for every medicine in one grouped query."""
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT m.med_id, COALESCE(SUM(sold.base_quantity), 0) AS sold_units
                FROM medicines m
                LEFT JOIN batches b ON b.med_id = m.med_id
                LEFT JOIN (
                    SELECT si.batch_id, SUM(si.base_quantity) AS base_quantity
                    FROM sales_items si
                    JOIN sales_invoices i ON i.invoice_id = si.invoice_id
                    WHERE i.status != 'voided'
                      AND date(i.timestamp) BETWEEN date(?) AND date(?)
                    GROUP BY si.batch_id
                ) sold ON sold.batch_id = b.batch_id
                GROUP BY m.med_id
                """,
                (start_date, end_date),
            ).fetchall()
            return {row["med_id"]: row["sold_units"] for row in rows}

    def reorder_inventory_rows(self) -> list[dict[str, Any]]:
        """Load reorder settings, stock batches, supplier and pending-order totals."""
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                WITH pending AS (
                    SELECT poi.medicine_id,
                           SUM(MAX(
                               0,
                               poi.qty_packs * m.units_per_strip * m.strips_per_box
                               - COALESCE((
                                   SELECT SUM(pi.quantity_base_units)
                                   FROM purchase_order_grns pog
                                   JOIN purchase_items pi ON pi.purchase_id = pog.purchase_id
                                   JOIN batches rb ON rb.batch_id = pi.batch_id
                                   WHERE pog.purchase_order_id = poi.po_id
                                     AND rb.med_id = poi.medicine_id
                               ), 0)
                           )) AS pending_base_units
                    FROM purchase_order_items poi
                    JOIN purchase_orders po ON po.id = poi.po_id
                    JOIN medicines m ON m.med_id = poi.medicine_id
                    WHERE po.status IN ('DRAFT', 'SENT', 'PARTIAL')
                    GROUP BY poi.medicine_id
                ),
                preferred AS (
                    SELECT m.med_id,
                           COALESCE(rs.preferred_supplier_id, (
                               SELECT b.supplier_id
                               FROM batches b
                               LEFT JOIN purchase_items pi ON pi.batch_id = b.batch_id
                               LEFT JOIN purchase_invoices inv ON inv.purchase_id = pi.purchase_id
                               WHERE b.med_id = m.med_id AND b.supplier_id IS NOT NULL
                               ORDER BY COALESCE(inv.received_at, '') DESC
                               LIMIT 1
                           )) AS supplier_id
                    FROM medicines m
                    LEFT JOIN reorder_settings rs ON rs.medicine_id = m.med_id
                )
                SELECT m.med_id, m.name, m.generic_salt, m.units_per_strip, m.strips_per_box,
                       m.reorder_level,
                       COALESCE(rs.lead_time_days, 7) AS lead_time_days,
                       COALESCE(rs.safety_days, 7) AS safety_days,
                       COALESCE(rs.min_order_packs, 1) AS min_order_packs,
                       preferred.supplier_id,
                       s.name AS supplier_name, s.phone AS supplier_phone,
                       COALESCE(p.pending_base_units, 0) AS pending_base_units,
                       COALESCE((
                           SELECT b.trade_price_paisa
                           FROM batches b
                           LEFT JOIN purchase_items pi ON pi.batch_id = b.batch_id
                           LEFT JOIN purchase_invoices inv ON inv.purchase_id = pi.purchase_id
                           WHERE b.med_id = m.med_id
                             AND (preferred.supplier_id IS NULL
                                  OR b.supplier_id = preferred.supplier_id)
                           ORDER BY COALESCE(inv.received_at, '') DESC
                           LIMIT 1
                       ), 0) AS trade_price_paisa,
                       b.batch_id, b.expiry_date, b.stock_base_units
                FROM medicines m
                LEFT JOIN reorder_settings rs ON rs.medicine_id = m.med_id
                LEFT JOIN preferred ON preferred.med_id = m.med_id
                LEFT JOIN suppliers s ON s.supplier_id = preferred.supplier_id
                LEFT JOIN pending p ON p.medicine_id = m.med_id
                LEFT JOIN batches b ON b.med_id = m.med_id
                ORDER BY m.name, b.expiry_date
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def save_reorder_settings(
        self,
        medicine_id: str,
        lead_time_days: int,
        safety_days: int,
        min_order_packs: int,
        preferred_supplier_id: Optional[str],
        user_id: str,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO reorder_settings (
                    medicine_id, lead_time_days, safety_days, min_order_packs, preferred_supplier_id
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(medicine_id) DO UPDATE SET
                    lead_time_days = excluded.lead_time_days,
                    safety_days = excluded.safety_days,
                    min_order_packs = excluded.min_order_packs,
                    preferred_supplier_id = excluded.preferred_supplier_id
                """,
                (medicine_id, lead_time_days, safety_days, min_order_packs, preferred_supplier_id),
            )
            self.record_audit(
                connection, user_id, "reorder_settings_update", "medicine", medicine_id,
                {
                    "lead_time_days": lead_time_days,
                    "safety_days": safety_days,
                    "min_order_packs": min_order_packs,
                    "preferred_supplier_id": preferred_supplier_id,
                },
            )

    def reorder_settings_for(self, medicine_id: str) -> Optional[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                "SELECT * FROM reorder_settings WHERE medicine_id = ?", (medicine_id,)
            ).fetchone()
            return dict(row) if row else None

    def active_supplier_row(
        self, supplier_id: str, connection: sqlite3.Connection
    ) -> Optional[dict[str, Any]]:
        row = connection.execute(
            "SELECT supplier_id FROM suppliers WHERE supplier_id = ? AND active = 1",
            (supplier_id,),
        ).fetchone()
        return dict(row) if row else None

    def medicine_unit_sizes(
        self, medicine_id: str, connection: sqlite3.Connection
    ) -> Optional[dict[str, Any]]:
        row = connection.execute(
            "SELECT med_id, units_per_strip, strips_per_box FROM medicines WHERE med_id = ?",
            (medicine_id,),
        ).fetchone()
        return dict(row) if row else None

    def eligible_expiry_batch_rows(
        self, supplier_id: str, start_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT b.*, m.name, m.generic_salt
                FROM batches b
                JOIN medicines m ON m.med_id = b.med_id
                WHERE b.supplier_id = ? AND b.stock_base_units > 0
                  AND date(b.expiry_date) > date(?) AND date(b.expiry_date) <= date(?)
                ORDER BY b.expiry_date
                """,
                (supplier_id, start_date, end_date),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_purchase_orders(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT po.id, po.supplier_id, s.name AS supplier_name, s.phone AS supplier_phone,
                       po.status, po.created_at, po.created_by,
                       COUNT(poi.id) AS item_count
                FROM purchase_orders po
                JOIN suppliers s ON s.supplier_id = po.supplier_id
                LEFT JOIN purchase_order_items poi ON poi.po_id = po.id
                WHERE (? IS NULL OR po.status = ?)
                GROUP BY po.id
                ORDER BY po.created_at DESC
                """,
                (status, status),
            ).fetchall()
            return [dict(row) for row in rows]

    def purchase_order_details(self, po_id: str) -> Optional[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            order = connection.execute(
                """
                SELECT po.*, s.name AS supplier_name, s.phone AS supplier_phone
                FROM purchase_orders po
                JOIN suppliers s ON s.supplier_id = po.supplier_id
                WHERE po.id = ?
                """,
                (po_id,),
            ).fetchone()
            if order is None:
                return None
            items = connection.execute(
                """
                SELECT poi.id, poi.medicine_id, m.name AS medicine_name, poi.qty_packs,
                       poi.expected_price_paisa
                FROM purchase_order_items poi
                JOIN medicines m ON m.med_id = poi.medicine_id
                WHERE poi.po_id = ?
                ORDER BY m.name
                """,
                (po_id,),
            ).fetchall()
            return {**dict(order), "items": [dict(row) for row in items]}

    def purchase_order_for_receipt(
        self, po_id: str, connection: sqlite3.Connection
    ) -> Optional[dict[str, Any]]:
        order = connection.execute(
            "SELECT id, supplier_id, status FROM purchase_orders WHERE id = ?", (po_id,)
        ).fetchone()
        if order is None:
            return None
        medicine_ids = connection.execute(
            "SELECT medicine_id FROM purchase_order_items WHERE po_id = ?", (po_id,)
        ).fetchall()
        return {**dict(order), "medicine_ids": {row["medicine_id"] for row in medicine_ids}}

    def create_purchase_order(
        self,
        connection: sqlite3.Connection,
        po_id: str,
        supplier_id: str,
        created_by: str,
        items: list[dict[str, Any]],
    ) -> None:
        connection.execute(
            "INSERT INTO purchase_orders (id, supplier_id, status, created_by) VALUES (?, ?, 'DRAFT', ?)",
            (po_id, supplier_id, created_by),
        )
        for item in items:
            connection.execute(
                """
                INSERT INTO purchase_order_items (
                    id, po_id, medicine_id, qty_packs, expected_price_paisa
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    f"POI-{uuid.uuid4().hex}", po_id, item["medicine_id"],
                    item["qty_packs"], item["expected_price_paisa"],
                ),
            )
        self.record_audit(
            connection, created_by, "purchase_order_create", "purchase_order", po_id,
            {"supplier_id": supplier_id, "items": items},
        )

    def update_purchase_order_status(
        self, connection: sqlite3.Connection, po_id: str, status: str, user_id: str
    ) -> None:
        current = connection.execute(
            "SELECT status FROM purchase_orders WHERE id = ?", (po_id,)
        ).fetchone()
        if current is None:
            raise ValueError("Purchase order not found.")
        connection.execute("UPDATE purchase_orders SET status = ? WHERE id = ?", (status, po_id))
        self.record_audit(
            connection, user_id, "purchase_order_status_update", "purchase_order", po_id,
            {"old_status": current["status"], "new_status": status},
        )

    def link_purchase_order_grn(
        self, connection: sqlite3.Connection, po_id: str, purchase_id: str, user_id: str
    ) -> str:
        order = connection.execute(
            "SELECT status FROM purchase_orders WHERE id = ?", (po_id,)
        ).fetchone()
        if order is None:
            raise ValueError("Purchase order not found.")
        connection.execute(
            "INSERT INTO purchase_order_grns (purchase_order_id, purchase_id) VALUES (?, ?)",
            (po_id, purchase_id),
        )
        ordered = connection.execute(
            """
            SELECT poi.medicine_id,
                   poi.qty_packs * m.units_per_strip * m.strips_per_box AS ordered_base_units,
                   COALESCE((
                       SELECT SUM(pi.quantity_base_units)
                       FROM purchase_order_grns pog
                       JOIN purchase_items pi ON pi.purchase_id = pog.purchase_id
                       JOIN batches b ON b.batch_id = pi.batch_id
                       WHERE pog.purchase_order_id = ? AND b.med_id = poi.medicine_id
                   ), 0) AS received_base_units
            FROM purchase_order_items poi
            JOIN medicines m ON m.med_id = poi.medicine_id
            WHERE poi.po_id = ?
            """,
            (po_id, po_id),
        ).fetchall()
        status = "RECEIVED" if ordered and all(
            row["received_base_units"] >= row["ordered_base_units"] for row in ordered
        ) else "PARTIAL"
        self.update_purchase_order_status(connection, po_id, status, user_id)
        return status

    def find_batch(self, med_id: str, batch_no: str, connection: Optional[sqlite3.Connection] = None):
        if connection is None:
            with closing(self.database.connect()) as conn:
                return self.find_batch(med_id, batch_no, conn)
        row = connection.execute(
            "SELECT m.*, b.batch_id, b.batch_no, b.expiry_date, b.stock_base_units, b.bonus_base_units_remaining, "
            "b.trade_price_paisa, b.retail_price_paisa, b.gst_percent "
            "FROM medicines m JOIN batches b ON b.med_id = m.med_id "
            "WHERE m.med_id = ? AND b.batch_no = ?",
            (med_id, batch_no),
        ).fetchone()
        if row is None:
            return None
        return self._medicine(row), row["batch_id"]

    def batch_row(self, batch_id: str, connection: sqlite3.Connection) -> Optional[dict[str, Any]]:
        row = connection.execute(
            "SELECT b.*, m.name, m.generic_salt, m.drug_schedule, m.units_per_strip, "
            "m.strips_per_box FROM batches b JOIN medicines m ON b.med_id = m.med_id WHERE b.batch_id = ?",
            (batch_id,),
        ).fetchone()
        return dict(row) if row else None

    def create_medicine(
        self,
        med_id: str,
        name: str,
        generic_salt: str,
        manufacturer: str,
        barcode: str,
        drug_schedule: str,
        units_per_strip: int,
        strips_per_box: int,
        reorder_level: int,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO medicines (med_id, name, generic_salt, manufacturer, barcode, drug_schedule, "
                "units_per_strip, strips_per_box, reorder_level) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    med_id, name.strip(), generic_salt.strip(), manufacturer.strip(), barcode.strip() or None,
                    drug_schedule, units_per_strip, strips_per_box, reorder_level,
                ),
            )
            self.link_medicine_salts(med_id, generic_salt, connection)

    def ensure_salts(
        self, names: list[str], connection: Optional[sqlite3.Connection] = None
    ) -> dict[str, str]:
        """Return normalized salt IDs, creating missing salt records."""
        normalized = normalize_salt_names("+".join(names))
        if connection is None:
            with self.database.transaction() as conn:
                return _ensure_salts_in_connection(conn, normalized)
        return _ensure_salts_in_connection(connection, normalized)

    def link_medicine_salts(
        self, medicine_id: str, generic_salt: str, connection: sqlite3.Connection
    ) -> None:
        """Persist generic-salt tokens for a medicine."""
        salt_ids = self.ensure_salts(normalize_salt_names(generic_salt), connection)
        for salt_id in salt_ids.values():
            connection.execute(
                "INSERT OR IGNORE INTO medicine_salts (medicine_id, salt_id, strength) "
                "VALUES (?, ?, '')",
                (medicine_id, salt_id),
            )

    def import_inventory_rows(
        self, rows: list[Any], user_id: str, duplicate_mode: str
    ) -> dict[str, int]:
        if duplicate_mode not in ("skip", "merge"):
            raise ValueError("Duplicate import mode must be 'skip' or 'merge'.")
        counts = {"added": 0, "merged": 0}
        with self.database.transaction() as connection:
            for item in rows:
                if item.action == "skip":
                    continue
                existing_batch = connection.execute(
                    "SELECT batch_id, stock_base_units FROM batches WHERE med_id = ? AND batch_no = ?",
                    (item.med_id, item.batch_no),
                ).fetchone()
                if item.action == "merge":
                    if existing_batch is None or duplicate_mode != "merge":
                        raise ValueError(f"Batch {item.batch_no} changed after the import preview.")
                    self.update_stock(
                        existing_batch["batch_id"],
                        existing_batch["stock_base_units"] + item.stock,
                        connection,
                    )
                    counts["merged"] += 1
                    continue
                if existing_batch is not None:
                    raise ValueError(f"Batch {item.batch_no} already exists; reload the import preview.")
                product = connection.execute(
                    "SELECT med_id FROM medicines WHERE med_id = ?", (item.med_id,)
                ).fetchone()
                if product is None:
                    salt_match = re.search(r"\(([^)]+)\)", item.name)
                    generic_salt = salt_match.group(1).strip() if salt_match else ""
                    schedule = "OTC" if item.category == "OTC" else "Rx"
                    connection.execute(
                        "INSERT INTO medicines (med_id, name, generic_salt, drug_schedule, reorder_level) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            item.med_id, item.name, generic_salt,
                            schedule, item.reorder,
                        ),
                    )
                    self.link_medicine_salts(item.med_id, generic_salt, connection)
                self.add_batch(
                    item.med_id, item.batch_no, item.expiry.isoformat(), item.stock,
                    to_paisa(item.cost), to_paisa(item.retail), "5" if item.category == "OTC" else "0",
                    connection=connection,
                )
                counts["added"] += 1
            self.record_audit(
                connection, user_id, "inventory_excel_import", "inventory", "batch-import",
                {"duplicate_mode": duplicate_mode, **counts},
            )
        return counts

    def update_stock(self, batch_id: str, stock: int, connection: sqlite3.Connection) -> None:
        cursor = connection.execute(
            "UPDATE batches SET stock_base_units = ?, bonus_base_units_remaining = "
            "MIN(bonus_base_units_remaining, ?) WHERE batch_id = ? AND stock_base_units >= 0",
            (stock, stock, batch_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Batch stock could not be updated.")

    def consume_stock(
        self, batch_id: str, quantity: int, bonus_quantity: int, connection: sqlite3.Connection
    ) -> None:
        cursor = connection.execute(
            "UPDATE batches SET stock_base_units = stock_base_units - ?, "
            "bonus_base_units_remaining = bonus_base_units_remaining - ? "
            "WHERE batch_id = ? AND stock_base_units >= ? AND bonus_base_units_remaining >= ?",
            (quantity, bonus_quantity, batch_id, quantity, bonus_quantity),
        )
        if cursor.rowcount != 1:
            raise ValueError("Batch stock changed during checkout; retry the sale.")

    def suppliers(self, active_only: bool = True) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            where = "WHERE active = 1" if active_only else ""
            return [
                dict(row)
                for row in connection.execute(
                    f"SELECT * FROM suppliers {where} ORDER BY name"
                ).fetchall()
            ]

    def create_supplier(self, name: str, phone: str, email: str, tax_id: str, address: str) -> str:
        supplier_id = f"SUP-{uuid.uuid4().hex[:10].upper()}"
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO suppliers (supplier_id, name, phone, email, tax_id, address) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (supplier_id, name.strip(), phone.strip(), email.strip(), tax_id.strip(), address.strip()),
            )
        return supplier_id

    def add_batch(
        self,
        med_id: str,
        batch_no: str,
        expiry_date: date | str,
        stock_base_units: int,
        trade_price_paisa: int,
        retail_price_paisa: int,
        gst_percent: str,
        supplier_id: Optional[str] = None,
        connection: Optional[sqlite3.Connection] = None,
    ) -> str:
        batch_id = f"BAT-{uuid.uuid4().hex[:12].upper()}"
        if connection is None:
            with self.database.transaction() as conn:
                return self.add_batch(
                    med_id, batch_no, expiry_date, stock_base_units, trade_price_paisa,
                    retail_price_paisa, gst_percent, supplier_id, conn,
                )
        connection.execute(
            "INSERT INTO batches (batch_id, med_id, batch_no, expiry_date, stock_base_units, "
            "trade_price_paisa, retail_price_paisa, gst_percent, supplier_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                batch_id, med_id, batch_no.strip(), str(expiry_date), stock_base_units,
                trade_price_paisa, retail_price_paisa, str(gst_percent), supplier_id,
            ),
        )
        return batch_id

    def record_audit(
        self,
        connection: sqlite3.Connection,
        user_id: Optional[str],
        action: str,
        entity_type: str,
        entity_id: str,
        details: dict[str, Any],
    ) -> None:
        connection.execute(
            "INSERT INTO audit_logs (audit_id, user_id, action, entity_type, entity_id, details_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (f"AUD-{uuid.uuid4().hex}", user_id, action, entity_type, entity_id, json.dumps(details, default=str)),
        )

    def list_audit_logs(self, limit: int = 500) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT a.*, u.username FROM audit_logs a LEFT JOIN users u ON a.user_id = u.user_id "
                    "ORDER BY a.created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]

    def start_shift(self, user_id: str, opening_cash_paisa: int) -> str:
        shift_id = f"SH-{uuid.uuid4().hex[:10].upper()}"
        with self.database.transaction() as connection:
            exists = connection.execute(
                "SELECT shift_id FROM shifts WHERE user_id = ? AND status = 'open'", (user_id,)
            ).fetchone()
            if exists:
                raise ValueError("This user already has an open shift.")
            connection.execute(
                "INSERT INTO shifts (shift_id, user_id, opening_cash_paisa) VALUES (?, ?, ?)",
                (shift_id, user_id, opening_cash_paisa),
            )
        return shift_id

    def get_open_shift(self, user_id: str) -> Optional[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                "SELECT * FROM shifts WHERE user_id = ? AND status = 'open' ORDER BY opened_at DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    def shift_history(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM shifts WHERE user_id = ? ORDER BY opened_at DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            ]

    def shift_summary(self, shift_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            shift = connection.execute("SELECT * FROM shifts WHERE shift_id = ?", (shift_id,)).fetchone()
            if shift is None:
                raise ValueError("Shift not found.")
            sales = connection.execute(
                "SELECT p.payment_method, COALESCE(SUM(p.amount_paisa), 0) AS amount "
                "FROM sales_payments p JOIN sales_invoices i ON p.invoice_id = i.invoice_id "
                "WHERE i.shift_id = ? GROUP BY p.payment_method",
                (shift_id,),
            ).fetchall()
            refunds = connection.execute(
                "SELECT r.refund_method, COALESCE(SUM(r.refund_paisa), 0) AS amount "
                "FROM sales_returns r JOIN sales_invoices i ON r.invoice_id = i.invoice_id "
                "WHERE i.shift_id = ? GROUP BY r.refund_method",
                (shift_id,),
            ).fetchall()
            sale_map = {r["payment_method"]: r["amount"] for r in sales}
            refund_map = {r["refund_method"]: r["amount"] for r in refunds}
            cash_expected = (
                shift["opening_cash_paisa"]
                + sale_map.get("Cash", 0)
                - refund_map.get("Cash", 0)
            )
            return {
                **dict(shift),
                "sales_by_method": sale_map,
                "refunds_by_method": refund_map,
                "expected_cash_paisa": cash_expected,
            }

    def close_shift(self, shift_id: str, counted_cash_paisa: int, user_id: str) -> dict[str, Any]:
        with self.database.transaction() as connection:
            shift = connection.execute(
                "SELECT * FROM shifts WHERE shift_id = ? AND user_id = ? AND status = 'open'",
                (shift_id, user_id),
            ).fetchone()
            if shift is None:
                raise ValueError("Open shift not found.")
            summary = self.shift_summary_on_connection(shift_id, connection)
            expected = summary["expected_cash_paisa"]
            variance = counted_cash_paisa - expected
            connection.execute(
                "UPDATE shifts SET closed_at = CURRENT_TIMESTAMP, status = 'closed', "
                "expected_cash_paisa = ?, counted_cash_paisa = ?, variance_paisa = ? WHERE shift_id = ?",
                (expected, counted_cash_paisa, variance, shift_id),
            )
            self.record_audit(
                connection, user_id, "shift_close", "shift", shift_id,
                {"expected_cash_paisa": expected, "counted_cash_paisa": counted_cash_paisa,
                 "variance_paisa": variance},
            )
            return {**summary, "counted_cash_paisa": counted_cash_paisa, "variance_paisa": variance}

    @staticmethod
    def shift_summary_on_connection(shift_id: str, connection: sqlite3.Connection) -> dict[str, Any]:
        shift = connection.execute("SELECT * FROM shifts WHERE shift_id = ?", (shift_id,)).fetchone()
        if shift is None:
            raise ValueError("Shift not found.")
        sales = connection.execute(
            "SELECT p.payment_method, COALESCE(SUM(p.amount_paisa), 0) AS amount "
            "FROM sales_payments p JOIN sales_invoices i ON p.invoice_id = i.invoice_id "
            "WHERE i.shift_id = ? GROUP BY p.payment_method",
            (shift_id,),
        ).fetchall()
        refunds = connection.execute(
            "SELECT r.refund_method, COALESCE(SUM(r.refund_paisa), 0) AS amount "
            "FROM sales_returns r JOIN sales_invoices i ON r.invoice_id = i.invoice_id "
            "WHERE i.shift_id = ? GROUP BY r.refund_method",
            (shift_id,),
        ).fetchall()
        sale_map = {r["payment_method"]: r["amount"] for r in sales}
        refund_map = {r["refund_method"]: r["amount"] for r in refunds}
        return {
            **dict(shift),
            "sales_by_method": sale_map,
            "refunds_by_method": refund_map,
            "expected_cash_paisa": (
                shift["opening_cash_paisa"] + sale_map.get("Cash", 0) - refund_map.get("Cash", 0)
            ),
        }

    def invoices(self, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT i.*, u.username AS cashier FROM sales_invoices i "
                    "JOIN users u ON u.user_id = i.user_id ORDER BY i.timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]

    def invoice_items(self, invoice_id: str) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        with closing(self.database.connect()) as connection:
            invoice = connection.execute(
                "SELECT i.*, u.username AS cashier FROM sales_invoices i "
                "JOIN users u ON i.user_id = u.user_id WHERE invoice_id = ?",
                (invoice_id.strip(),),
            ).fetchone()
            if invoice is None:
                return None, []
            items = connection.execute(
                "SELECT si.*, m.name, m.drug_schedule, m.units_per_strip, m.strips_per_box, "
                "b.batch_no, b.expiry_date, "
                "si.base_quantity - si.returned_base_units AS returnable_base_units, "
                "si.total_paisa - COALESCE((SELECT SUM(sri.refund_paisa) FROM sales_return_items sri "
                "WHERE sri.sales_item_id = si.sales_item_id), 0) AS returnable_refund_paisa "
                "FROM sales_items si JOIN batches b ON si.batch_id = b.batch_id "
                "JOIN medicines m ON m.med_id = b.med_id WHERE si.invoice_id = ?",
                (invoice_id.strip(),),
            ).fetchall()
            return dict(invoice), [dict(row) for row in items]

    @staticmethod
    def invoice_items_on_connection(
        invoice_id: str, connection: sqlite3.Connection
    ) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        invoice = connection.execute(
            "SELECT i.*, u.username AS cashier FROM sales_invoices i "
            "JOIN users u ON i.user_id = u.user_id WHERE invoice_id = ?",
            (invoice_id.strip(),),
        ).fetchone()
        if invoice is None:
            return None, []
        items = connection.execute(
            "SELECT si.*, m.name, m.drug_schedule, m.units_per_strip, m.strips_per_box, "
            "b.batch_no, b.expiry_date, "
            "si.base_quantity - si.returned_base_units AS returnable_base_units, "
            "si.total_paisa - COALESCE((SELECT SUM(sri.refund_paisa) FROM sales_return_items sri "
            "WHERE sri.sales_item_id = si.sales_item_id), 0) AS returnable_refund_paisa "
            "FROM sales_items si JOIN batches b ON si.batch_id = b.batch_id "
            "JOIN medicines m ON m.med_id = b.med_id WHERE si.invoice_id = ?",
            (invoice_id.strip(),),
        ).fetchall()
        return dict(invoice), [dict(row) for row in items]

    @staticmethod
    def open_shift_for_user(
        connection: sqlite3.Connection, shift_id: str, user_id: str
    ) -> bool:
        return connection.execute(
            "SELECT 1 FROM shifts WHERE shift_id = ? AND user_id = ? AND status = 'open'",
            (shift_id, user_id),
        ).fetchone() is not None

    def supplier_balance_paisa(
        self, supplier_id: str, connection: Optional[sqlite3.Connection] = None
    ) -> int:
        if connection is None:
            with closing(self.database.connect()) as conn:
                return self.supplier_balance_paisa(supplier_id, conn)
        row = connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN entry_type = 'debit' THEN amount_paisa "
            "ELSE -amount_paisa END), 0) AS balance FROM supplier_ledger WHERE supplier_id = ?",
            (supplier_id,),
        ).fetchone()
        return int(row["balance"])

    def sales_analytics(self, limit: int = 500) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            invoices = [
                dict(row)
                for row in connection.execute(
                    "SELECT i.*, i.total_paisa - COALESCE((SELECT SUM(r.refund_paisa) FROM sales_returns r "
                    "WHERE r.invoice_id = i.invoice_id), 0) AS net_total_paisa "
                    "FROM sales_invoices i WHERE i.status != 'voided' "
                    "ORDER BY i.timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]
            items = [
                dict(row)
                for row in connection.execute(
                    "SELECT m.name, "
                    "SUM(si.subtotal_paisa - si.discount_paisa - "
                    "ROUND((si.subtotal_paisa - si.discount_paisa) * "
                    "si.returned_base_units * 1.0 / si.base_quantity)) AS revenue_paisa, "
                    "SUM(si.cost_price_paisa * (si.base_quantity - si.bonus_base_quantity) - "
                    "COALESCE((SELECT SUM(sri.cost_paisa) FROM sales_return_items sri "
                    "WHERE sri.sales_item_id = si.sales_item_id), 0)) AS cost_paisa, "
                    "SUM(si.base_quantity - si.returned_base_units) AS units "
                    "FROM sales_items si JOIN batches b ON b.batch_id = si.batch_id "
                    "JOIN medicines m ON m.med_id = b.med_id "
                    "JOIN sales_invoices i ON i.invoice_id = si.invoice_id "
                    "WHERE i.status != 'voided' GROUP BY m.med_id "
                    "ORDER BY revenue_paisa DESC LIMIT 20"
                ).fetchall()
            ]
            return {"invoices": invoices, "top_items": items}

    def controlled_register(self, limit: int = 500) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT c.*, si.invoice_id, si.selling_unit, si.quantity, "
                    "m.name AS medicine, m.drug_schedule, b.batch_no, b.expiry_date, u.username AS cashier "
                    "FROM controlled_drug_register c JOIN sales_items si ON si.sales_item_id = c.sales_item_id "
                    "JOIN sales_invoices i ON i.invoice_id = si.invoice_id "
                    "JOIN batches b ON b.batch_id = si.batch_id JOIN medicines m ON m.med_id = b.med_id "
                    "JOIN users u ON u.user_id = i.user_id ORDER BY c.dispensed_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]

    def supplier_ledger(self, supplier_id: Optional[str] = None) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            query = (
                "SELECT s.name AS supplier, l.* FROM supplier_ledger l "
                "JOIN suppliers s ON s.supplier_id = l.supplier_id"
            )
            params: tuple[Any, ...] = ()
            if supplier_id:
                query += " WHERE l.supplier_id = ?"
                params = (supplier_id,)
            query += " ORDER BY l.created_at DESC LIMIT 500"
            return [dict(row) for row in connection.execute(query, params).fetchall()]

    def supplier_balances(self) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT s.supplier_id, s.name, s.phone, "
                    "COALESCE(SUM(CASE WHEN l.entry_type = 'debit' THEN l.amount_paisa "
                    "ELSE -l.amount_paisa END), 0) AS balance_paisa "
                    "FROM suppliers s LEFT JOIN supplier_ledger l ON l.supplier_id = s.supplier_id "
                    "GROUP BY s.supplier_id ORDER BY s.name"
                ).fetchall()
            ]

    def customer_balances(self) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT customer_name, customer_phone, "
                    "SUM(CASE WHEN entry_type = 'debit' THEN amount_paisa ELSE -amount_paisa END) "
                    "AS balance_paisa FROM customer_credit_ledger "
                    "GROUP BY customer_phone, customer_name HAVING balance_paisa > 0 "
                    "ORDER BY customer_name"
                ).fetchall()
            ]

    def create_sale(
        self,
        connection: sqlite3.Connection,
        invoice: dict[str, Any],
        items: list[dict[str, Any]],
        payments: dict[str, int],
    ) -> None:
        connection.execute(
            "INSERT INTO sales_invoices (invoice_id, user_id, shift_id, customer_name, customer_phone, "
            "subtotal_paisa, discount_paisa, tax_paisa, total_paisa, discount_percent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                invoice["invoice_id"], invoice["user_id"], invoice["shift_id"],
                invoice["customer_name"], invoice["customer_phone"], invoice["subtotal_paisa"],
                invoice["discount_paisa"], invoice["tax_paisa"], invoice["total_paisa"],
                invoice["discount_percent"],
            ),
        )
        for item in items:
            sales_item_id = f"SI-{uuid.uuid4().hex}"
            connection.execute(
                "INSERT INTO sales_items (sales_item_id, invoice_id, batch_id, quantity, selling_unit, "
                "base_quantity, bonus_base_quantity, unit_price_paisa, cost_price_paisa, subtotal_paisa, "
                "discount_paisa, tax_paisa, total_paisa, "
                "patient_name, patient_cnic_phone, doctor_pmdc) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sales_item_id, invoice["invoice_id"], item["batch_id"], item["quantity"],
                    item["selling_unit"], item["base_quantity"], item["bonus_base_quantity"],
                    item["unit_price_paisa"],
                    item["cost_price_paisa"], item["subtotal_paisa"], item["discount_paisa"], item["tax_paisa"],
                    item["total_paisa"], item["patient_name"], item["patient_cnic_phone"], item["doctor_pmdc"],
                ),
            )
            if item["drug_schedule"].startswith("Controlled"):
                connection.execute(
                    "INSERT INTO controlled_drug_register (register_id, sales_item_id, patient_name, "
                    "patient_cnic_phone, doctor_pmdc, dispensed_base_units) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        f"CDR-{uuid.uuid4().hex}", sales_item_id, item["patient_name"],
                        item["patient_cnic_phone"], item["doctor_pmdc"], item["base_quantity"],
                    ),
                )

        for method, amount in payments.items():
            if amount <= 0:
                continue
            connection.execute(
                "INSERT INTO sales_payments (payment_id, invoice_id, payment_method, amount_paisa) "
                "VALUES (?, ?, ?, ?)",
                (f"PAY-{uuid.uuid4().hex}", invoice["invoice_id"], method, amount),
            )
            if method == "Credit":
                if not invoice["customer_name"] or not invoice["customer_phone"]:
                    raise ValueError("Credit checkout requires a customer name and phone number.")
                connection.execute(
                    "INSERT INTO customer_credit_ledger (entry_id, customer_name, customer_phone, "
                    "invoice_id, entry_type, amount_paisa, note) VALUES (?, ?, ?, ?, 'debit', ?, ?)",
                    (
                        f"CR-{uuid.uuid4().hex}", invoice["customer_name"], invoice["customer_phone"],
                        invoice["invoice_id"], amount, "Credit sale",
                    ),
                )

        self.record_audit(
            connection, invoice["user_id"], "checkout", "sales_invoice", invoice["invoice_id"],
            {
                "total_paisa": invoice["total_paisa"],
                "payments": payments,
                "discount_paisa": invoice["discount_paisa"],
            },
        )
        if invoice["discount_paisa"]:
            self.record_audit(
                connection, invoice["user_id"], "discount", "sales_invoice", invoice["invoice_id"],
                {"discount_paisa": invoice["discount_paisa"], "discount_percent": invoice["discount_percent"]},
            )

    def record_grn(
        self,
        connection: sqlite3.Connection,
        purchase: dict[str, Any],
        items: list[dict[str, Any]],
    ) -> None:
        connection.execute(
            "INSERT INTO purchase_invoices (purchase_id, supplier_id, invoice_number, subtotal_paisa, paid_paisa, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                purchase["purchase_id"], purchase["supplier_id"], purchase["invoice_number"],
                purchase["subtotal_paisa"], purchase["paid_paisa"], purchase["status"],
            ),
        )
        for item in items:
            connection.execute(
                "INSERT INTO purchase_items (purchase_item_id, purchase_id, batch_id, quantity_base_units, "
                "bonus_base_units, trade_price_paisa, retail_price_paisa, gst_percent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"PI-{uuid.uuid4().hex}", purchase["purchase_id"], item["batch_id"],
                    item["quantity_base_units"], item["bonus_base_units"], item["trade_price_paisa"],
                    item["retail_price_paisa"], item["gst_percent"],
                ),
            )
            cursor = connection.execute(
                "UPDATE batches SET stock_base_units = stock_base_units + ?, "
                "bonus_base_units_remaining = bonus_base_units_remaining + ?, "
                "trade_price_paisa = ?, retail_price_paisa = ?, gst_percent = ?, supplier_id = ? "
                "WHERE batch_id = ?",
                (
                    item["quantity_base_units"] + item["bonus_base_units"], item["bonus_base_units"],
                    item["trade_price_paisa"],
                    item["retail_price_paisa"], item["gst_percent"], purchase["supplier_id"], item["batch_id"],
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("GRN batch could not be updated.")
        if purchase["subtotal_paisa"]:
            connection.execute(
                "INSERT INTO supplier_ledger (entry_id, supplier_id, purchase_id, entry_type, amount_paisa, note) "
                "VALUES (?, ?, ?, 'debit', ?, ?)",
                (
                    f"SL-{uuid.uuid4().hex}", purchase["supplier_id"], purchase["purchase_id"],
                    purchase["subtotal_paisa"], "Goods receipt",
                ),
            )
        if purchase["paid_paisa"]:
            connection.execute(
                "INSERT INTO supplier_ledger (entry_id, supplier_id, purchase_id, entry_type, amount_paisa, note) "
                "VALUES (?, ?, ?, 'credit', ?, ?)",
                (
                    f"SL-{uuid.uuid4().hex}", purchase["supplier_id"], purchase["purchase_id"],
                    purchase["paid_paisa"], "Payment at goods receipt",
                ),
            )
        self.record_audit(
            connection, purchase["created_by"], "goods_receipt", "purchase_invoice",
            purchase["purchase_id"],
            {"invoice_number": purchase["invoice_number"], "subtotal_paisa": purchase["subtotal_paisa"]},
        )

    def record_supplier_payment(
        self, connection: sqlite3.Connection, supplier_id: str, amount_paisa: int, note: str
    ) -> None:
        connection.execute(
            "INSERT INTO supplier_ledger (entry_id, supplier_id, entry_type, amount_paisa, note) "
            "VALUES (?, ?, 'credit', ?, ?)",
            (f"SL-{uuid.uuid4().hex}", supplier_id, amount_paisa, note),
        )
        remaining = amount_paisa
        open_invoices = connection.execute(
            "SELECT purchase_id, subtotal_paisa, paid_paisa FROM purchase_invoices "
            "WHERE supplier_id = ? AND status != 'paid' ORDER BY received_at",
            (supplier_id,),
        ).fetchall()
        for invoice in open_invoices:
            due = invoice["subtotal_paisa"] - invoice["paid_paisa"]
            applied = min(remaining, due)
            remaining -= applied
            status = "paid" if invoice["paid_paisa"] + applied >= invoice["subtotal_paisa"] else "partial"
            connection.execute(
                "UPDATE purchase_invoices SET paid_paisa = paid_paisa + ?, status = ? WHERE purchase_id = ?",
                (applied, status, invoice["purchase_id"]),
            )
            if remaining == 0:
                break

    def insert_supplier_return(
        self,
        connection: sqlite3.Connection,
        note: dict[str, Any],
        items: list[dict[str, Any]],
    ) -> None:
        connection.execute(
            "INSERT INTO supplier_return_notes (return_note_id, supplier_id, created_by, reason, credit_paisa) "
            "VALUES (?, ?, ?, ?, ?)",
            (note["return_note_id"], note["supplier_id"], note["created_by"], note["reason"], note["credit_paisa"]),
        )
        for item in items:
            cursor = connection.execute(
                "UPDATE batches SET stock_base_units = stock_base_units - ?, "
                "bonus_base_units_remaining = bonus_base_units_remaining - MIN(bonus_base_units_remaining, ?) "
                "WHERE batch_id = ? AND stock_base_units >= ?",
                (item["quantity_base_units"], item["quantity_base_units"], item["batch_id"],
                 item["quantity_base_units"]),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"Insufficient stock in batch {item['batch_no']} for expiry return.")
            connection.execute(
                "INSERT INTO supplier_return_items (return_item_id, return_note_id, batch_id, "
                "quantity_base_units, bonus_base_units, credit_paisa) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    f"SRI-{uuid.uuid4().hex}", note["return_note_id"], item["batch_id"],
                    item["quantity_base_units"], item["bonus_base_units"], item["credit_paisa"],
                ),
            )
        if note["credit_paisa"]:
            connection.execute(
                "INSERT INTO supplier_ledger (entry_id, supplier_id, return_note_id, entry_type, amount_paisa, note) "
                "VALUES (?, ?, ?, 'credit', ?, ?)",
                (
                    f"SL-{uuid.uuid4().hex}", note["supplier_id"], note["return_note_id"],
                    note["credit_paisa"], "Supplier expiry return credit",
                ),
            )
        self.record_audit(
            connection, note["created_by"], "supplier_expiry_return", "supplier_return_note",
            note["return_note_id"], {"credit_paisa": note["credit_paisa"], "reason": note["reason"]},
        )

    def insert_customer_return(
        self,
        connection: sqlite3.Connection,
        returned: dict[str, Any],
        items: list[dict[str, Any]],
    ) -> None:
        connection.execute(
            "INSERT INTO sales_returns (return_id, invoice_id, user_id, refund_method, refund_paisa, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                returned["return_id"], returned["invoice_id"], returned["user_id"],
                returned["refund_method"], returned["refund_paisa"], returned["reason"],
            ),
        )
        for item in items:
            cursor = connection.execute(
                "UPDATE sales_items SET returned_base_units = returned_base_units + ?, "
                "returned_bonus_base_units = returned_bonus_base_units + ? "
                "WHERE sales_item_id = ? AND returned_base_units + ? <= base_quantity "
                "AND returned_bonus_base_units + ? <= bonus_base_quantity",
                (
                    item["quantity_base_units"], item["bonus_base_units"], item["sales_item_id"],
                    item["quantity_base_units"], item["bonus_base_units"],
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("The requested return exceeds the unreturned quantity.")
            connection.execute(
                "UPDATE batches SET stock_base_units = stock_base_units + ?, "
                "bonus_base_units_remaining = bonus_base_units_remaining + ? WHERE batch_id = ?",
                (item["quantity_base_units"], item["bonus_base_units"], item["batch_id"]),
            )
            connection.execute(
                "INSERT INTO sales_return_items (return_item_id, return_id, sales_item_id, batch_id, "
                "quantity_base_units, bonus_base_units, cost_paisa, refund_paisa) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"SRI-{uuid.uuid4().hex}", returned["return_id"], item["sales_item_id"],
                    item["batch_id"], item["quantity_base_units"], item["bonus_base_units"],
                    item["cost_paisa"], item["refund_paisa"],
                ),
            )
        remaining = connection.execute(
            "SELECT COUNT(*) FROM sales_items WHERE invoice_id = ? AND returned_base_units < base_quantity",
            (returned["invoice_id"],),
        ).fetchone()[0]
        connection.execute(
            "UPDATE sales_invoices SET status = ? WHERE invoice_id = ?",
            ("partially_returned" if remaining else "returned", returned["invoice_id"]),
        )
        if returned["refund_method"] == "Credit":
            customer = connection.execute(
                "SELECT customer_name, customer_phone FROM sales_invoices WHERE invoice_id = ?",
                (returned["invoice_id"],),
            ).fetchone()
            connection.execute(
                "INSERT INTO customer_credit_ledger (entry_id, customer_name, customer_phone, invoice_id, "
                "entry_type, amount_paisa, note) VALUES (?, ?, ?, ?, 'credit', ?, ?)",
                (
                    f"CR-{uuid.uuid4().hex}",
                    customer["customer_name"],
                    customer["customer_phone"],
                    returned["invoice_id"], returned["refund_paisa"], "Sales return credit",
                ),
            )
        self.record_audit(
            connection, returned["user_id"], "customer_return", "sales_return",
            returned["return_id"],
            {"invoice_id": returned["invoice_id"], "refund_paisa": returned["refund_paisa"]},
        )

    def void_sale(self, connection: sqlite3.Connection, invoice_id: str, user_id: str, reason: str) -> None:
        invoice = connection.execute(
            "SELECT * FROM sales_invoices WHERE invoice_id = ?", (invoice_id,)
        ).fetchone()
        if invoice is None or invoice["status"] in ("voided", "returned", "partially_returned"):
            raise ValueError("Invoice cannot be voided because it is missing, returned, or already voided.")
        if connection.execute(
            "SELECT 1 FROM sales_returns WHERE invoice_id = ? LIMIT 1", (invoice_id,)
        ).fetchone():
            raise ValueError("An invoice with an existing return cannot be voided.")

        items = connection.execute(
            "SELECT * FROM sales_items WHERE invoice_id = ?", (invoice_id,)
        ).fetchall()
        payments = connection.execute(
            "SELECT payment_method, amount_paisa FROM sales_payments WHERE invoice_id = ?",
            (invoice_id,),
        ).fetchall()
        if not payments:
            raise ValueError("Invoice has no recorded payment to reverse.")

        first_return_id = f"RET-{uuid.uuid4().hex[:12].upper()}"
        for index, payment in enumerate(payments):
            return_id = first_return_id if index == 0 else f"RET-{uuid.uuid4().hex[:12].upper()}"
            connection.execute(
                "INSERT INTO sales_returns (return_id, invoice_id, user_id, refund_method, refund_paisa, reason) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    return_id, invoice_id, user_id, payment["payment_method"],
                    payment["amount_paisa"], f"Void: {reason.strip()}",
                ),
            )
            if payment["payment_method"] == "Credit":
                customer = connection.execute(
                    "SELECT customer_name, customer_phone FROM sales_invoices WHERE invoice_id = ?",
                    (invoice_id,),
                ).fetchone()
                if customer["customer_phone"]:
                    connection.execute(
                        "INSERT INTO customer_credit_ledger (entry_id, customer_name, customer_phone, "
                        "invoice_id, entry_type, amount_paisa, note) VALUES (?, ?, ?, ?, 'credit', ?, ?)",
                        (
                            f"CR-{uuid.uuid4().hex}", customer["customer_name"], customer["customer_phone"],
                            invoice_id, payment["amount_paisa"], "Voided sale credit reversal",
                        ),
                    )

        for item in items:
            connection.execute(
                "UPDATE batches SET stock_base_units = stock_base_units + ?, "
                "bonus_base_units_remaining = bonus_base_units_remaining + ? WHERE batch_id = ?",
                (item["base_quantity"], item["bonus_base_quantity"], item["batch_id"]),
            )
            connection.execute(
                "UPDATE sales_items SET returned_base_units = base_quantity, "
                "returned_bonus_base_units = bonus_base_quantity WHERE sales_item_id = ?",
                (item["sales_item_id"],),
            )
            connection.execute(
                "INSERT INTO sales_return_items (return_item_id, return_id, sales_item_id, batch_id, "
                "quantity_base_units, bonus_base_units, cost_paisa, refund_paisa) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"SRI-{uuid.uuid4().hex}", first_return_id, item["sales_item_id"],
                    item["batch_id"], item["base_quantity"], item["bonus_base_quantity"],
                    item["cost_price_paisa"] * (item["base_quantity"] - item["bonus_base_quantity"]),
                    item["total_paisa"],
                ),
            )
        connection.execute(
            "UPDATE sales_invoices SET status = 'voided' WHERE invoice_id = ?", (invoice_id,)
        )
        self.record_audit(
            connection, user_id, "void_bill", "sales_invoice", invoice_id,
            {"reason": reason.strip(), "total_paisa": invoice["total_paisa"]},
        )

    def record_manual_adjustment(
        self,
        connection: sqlite3.Connection,
        user_id: str,
        batch_id: str,
        old_stock: int,
        new_stock: int,
        reason: str,
    ) -> None:
        self.update_stock(batch_id, new_stock, connection)
        self.record_audit(
            connection, user_id, "manual_stock_adjustment", "batch", batch_id,
            {"old_stock": old_stock, "new_stock": new_stock, "reason": reason},
        )
