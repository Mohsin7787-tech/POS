"""Excel import / export for the medicine inventory.

Pure Python (no Streamlit imports). Uses pandas + openpyxl.

Import flow:  parse_import()  ->  ImportReport (validated rows + row-level errors)
                               ->  apply_import()  mutates the inventory list.
Nothing is changed in the inventory until apply_import() is called.
"""
from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any, Dict, List, Optional

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from models.medicine import Medicine, OTCMedicine, PrescriptionMedicine

# --------------------------------------------------------------------------- #
# Column definitions
# --------------------------------------------------------------------------- #
TEMPLATE_COLUMNS = [
    "Category", "Medicine Name", "Batch No", "Expiry Date",
    "Cost Price", "Retail Price", "Stock", "Reorder Level", "Schedule Type",
]
REQUIRED_FIELDS = ["category", "name", "batch", "expiry", "cost", "retail", "stock"]
FIELD_LABELS = {
    "category": "Category", "name": "Medicine Name", "batch": "Batch No",
    "expiry": "Expiry Date", "cost": "Cost Price", "retail": "Retail Price",
    "stock": "Stock", "reorder": "Reorder Level", "schedule": "Schedule Type",
}

# normalised header text -> internal field
HEADER_ALIASES = {
    "category": "category", "type": "category", "class": "category",
    "medicinename": "name", "name": "name", "medicine": "name", "product": "name",
    "productname": "name", "itemname": "name",
    "batchno": "batch", "batchnumber": "batch", "batch": "batch", "lot": "batch", "lotno": "batch",
    "expirydate": "expiry", "expiry": "expiry", "exp": "expiry", "expdate": "expiry",
    "costprice": "cost", "cost": "cost", "wholesalecost": "cost", "wholesaleprice": "cost",
    "purchaseprice": "cost",
    "retailprice": "retail", "retail": "retail", "price": "retail", "sellingprice": "retail",
    "mrp": "retail", "unitprice": "retail",
    "stock": "stock", "quantity": "stock", "qty": "stock", "stockqty": "stock",
    "initialstock": "stock", "initialstockqty": "stock",
    "reorderlevel": "reorder", "reorder": "reorder", "minstock": "reorder",
    "scheduletype": "schedule", "schedule": "schedule",
}

CATEGORY_ALIASES = {
    "otc": "OTC", "overthecounter": "OTC", "nonprescription": "OTC",
    "rx": "Prescription", "prescription": "Prescription", "prescriptionmedicine": "Prescription",
    "pom": "Prescription",
}

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000
DEFAULT_REORDER = 10
DEFAULT_SCHEDULE = "Rx-General"

# --------------------------------------------------------------------------- #
# Styling constants
# --------------------------------------------------------------------------- #
_TEAL = "0F766E"
_SLATE = "475569"
_BORDER = Border(*(Side(style="thin", color="E2E8F0"),) * 4)
_HEADER_FONT = Font(bold=True, color="FFFFFF", name="Calibri", size=11)


# --------------------------------------------------------------------------- #
# Result containers
# --------------------------------------------------------------------------- #
@dataclass
class ImportRow:
    row_no: int
    category: str            # "OTC" | "Prescription"
    name: str
    batch_no: str
    expiry: date
    cost: float
    retail: float
    stock: int
    reorder: int
    schedule: str
    med_id: str
    action: str              # "new" | "merge" | "skip"


@dataclass
class ImportIssue:
    row_no: int
    name: str
    message: str


@dataclass
class ImportReport:
    rows: List[ImportRow] = field(default_factory=list)
    errors: List[ImportIssue] = field(default_factory=list)
    warnings: List[ImportIssue] = field(default_factory=list)
    total_rows: int = 0
    file_error: Optional[str] = None

    def count(self, action: str) -> int:
        return sum(1 for r in self.rows if r.action == action)

    @property
    def importable(self) -> int:
        return self.count("new") + self.count("merge")


# --------------------------------------------------------------------------- #
# Cell parsing helpers
# --------------------------------------------------------------------------- #
def _norm_header(header: Any) -> str:
    text = re.sub(r"\(.*?\)", "", str(header)).lower()
    return re.sub(r"[^a-z0-9]", "", text)


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _parse_category(value: Any) -> str:
    key = re.sub(r"[^a-z]", "", str(value).lower())
    if key not in CATEGORY_ALIASES:
        raise ValueError(f"Category '{_clean_text(value)}' is not valid (use OTC or Prescription)")
    return CATEGORY_ALIASES[key]


def _parse_date(value: Any) -> date:
    parsed: Optional[date] = None
    if isinstance(value, (datetime, pd.Timestamp)):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, bool):
        pass
    elif isinstance(value, (int, float)):
        if 1 < float(value) < 2958466:  # Excel serial date
            parsed = (datetime(1899, 12, 30) + timedelta(days=int(value))).date()
    else:
        text = str(value).strip()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                continue
    if parsed is None:
        raise ValueError(f"Expiry Date '{_clean_text(value)}' is not a valid date (use YYYY-MM-DD)")
    if not (2000 <= parsed.year <= 2100):
        raise ValueError(f"Expiry Date year {parsed.year} is out of range")
    return parsed


def _parse_number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = re.sub(r"(?i)pkr|rs\.?", "", str(value)).replace(",", "").strip()
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"{label} '{_clean_text(value)}' is not a number") from None
    if math.isnan(number) or math.isinf(number):
        raise ValueError(f"{label} is not a valid number")
    return number


def _parse_int(value: Any, label: str) -> int:
    number = _parse_number(value, label)
    if number != int(number):
        raise ValueError(f"{label} must be a whole number")
    return int(number)


def _new_med_id(used: set) -> str:
    while True:
        candidate = f"MED-{uuid.uuid4().hex[:4].upper()}"
        if candidate not in used:
            used.add(candidate)
            return candidate


# --------------------------------------------------------------------------- #
# Workbook helpers
# --------------------------------------------------------------------------- #
def _put(ws, row: int, col: int, value: Any):
    """Write a cell; strings are forced to plain text so '=...' can never become a formula."""
    cell = ws.cell(row=row, column=col)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
    cell.border = _BORDER
    return cell


def _style_header(ws, headers: List[str], required: set, start_col: int = 1) -> None:
    for i, header in enumerate(headers):
        cell = ws.cell(row=1, column=start_col + i, value=header)
        fill = _TEAL if header in required else _SLATE
        cell.fill = PatternFill("solid", fgColor=fill)
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _BORDER
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"


def _set_widths(ws, widths: List[int]) -> None:
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width


def _to_bytes(wb: Workbook) -> bytes:
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _status_text(med: Medicine) -> str:
    if med.is_expired():
        return "Expired"
    parts = []
    if med.days_to_expiry() <= 30:
        parts.append("Near expiry")
    if med.is_low_stock():
        parts.append("Low stock")
    return ", ".join(parts) or "OK"


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #
class ExcelService:
    """Stateless helpers for bulk inventory import and export."""

    # ---------------------------- template ---------------------------------
    @staticmethod
    def build_template() -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.title = "Medicines"
        required_labels = {FIELD_LABELS[f] for f in REQUIRED_FIELDS}
        _style_header(ws, TEMPLATE_COLUMNS, required_labels)
        _set_widths(ws, [16, 34, 14, 14, 13, 13, 10, 15, 18])

        last = 1000
        cat_dv = DataValidation(type="list", formula1='"OTC,Prescription"', allow_blank=True,
                                showErrorMessage=True, errorTitle="Invalid category",
                                error="Choose OTC or Prescription.")
        num_dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0",
                                allow_blank=True, showErrorMessage=True,
                                error="Enter a number of 0 or more.")
        int_dv = DataValidation(type="whole", operator="greaterThanOrEqual", formula1="0",
                                allow_blank=True, showErrorMessage=True,
                                error="Enter a whole number of 0 or more.")
        for dv in (cat_dv, num_dv, int_dv):
            ws.add_data_validation(dv)
        cat_dv.add(f"A2:A{last}")
        num_dv.add(f"E2:F{last}")
        int_dv.add(f"G2:H{last}")
        for r in range(2, last + 1):
            ws.cell(row=r, column=4).number_format = "yyyy-mm-dd"
            ws.cell(row=r, column=5).number_format = "#,##0.00"
            ws.cell(row=r, column=6).number_format = "#,##0.00"

        # Instructions
        info = wb.create_sheet("Instructions")
        lines = [
            ("PharmaCare – Inventory Import Guide", True),
            ("", False),
            ("1. Fill in the 'Medicines' sheet, one row per batch. Teal headers are required.", False),
            ("2. Category must be OTC or Prescription (prescription drugs require doctor/patient details at sale).", False),
            ("3. Expiry Date: use a real Excel date or YYYY-MM-DD (DD/MM/YYYY also accepted).", False),
            ("4. Cost Price and Retail Price are per unit (PKR). Stock must be a whole number of 1 or more.", False),
            ("5. Reorder Level is optional (default 10). Schedule Type is optional and only used for Prescription.", False),
            ("6. A batch is identified by Medicine Name + Batch No. Existing batches are skipped or have their stock increased, as you choose during import.", False),
            ("7. Rows with problems are rejected and listed with the reason; valid rows can still be imported.", False),
            ("8. Limits: .xlsx only, up to 5,000 rows and 5 MB. Extra columns are ignored.", False),
            ("9. See the 'Example' sheet for sample rows. Do not upload the example rows by mistake.", False),
        ]
        for i, (text, bold) in enumerate(lines, start=1):
            c = info.cell(row=i, column=1, value=text)
            c.font = Font(bold=bold, size=14 if bold else 11, color=_TEAL if bold else "0F172A")
        info.column_dimensions["A"].width = 120

        # Example
        ex = wb.create_sheet("Example")
        _style_header(ex, TEMPLATE_COLUMNS, required_labels)
        _set_widths(ex, [16, 34, 14, 14, 13, 13, 10, 15, 18])
        today = date.today()
        samples = [
            ("OTC", "Panadol Extra 500mg", "PX-2201", today + timedelta(days=540), 28.0, 45.0, 150, 25, ""),
            ("Prescription", "Amoxil 500mg Capsules", "AM-118", today + timedelta(days=365), 95.0, 140.0, 60, 15, "Rx-Antibiotic"),
            ("OTC", "ORS Sachet Orange", "ORS-77", today + timedelta(days=210), 12.0, 20.0, 300, 50, ""),
        ]
        for r, row in enumerate(samples, start=2):
            for c, val in enumerate(row, start=1):
                cell = _put(ex, r, c, val if val != "" else None)
            ex.cell(row=r, column=4).number_format = "yyyy-mm-dd"
        return _to_bytes(wb)

    # ----------------------------- export ----------------------------------
    @staticmethod
    def export_inventory(medicines: List[Medicine]) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.title = "Inventory"
        extra = ["Med ID", "Unit Profit", "Status"]
        headers = TEMPLATE_COLUMNS + extra
        _style_header(ws, headers, {FIELD_LABELS[f] for f in REQUIRED_FIELDS})
        _set_widths(ws, [16, 34, 14, 14, 13, 13, 10, 15, 18, 12, 13, 20])

        ordered = sorted(medicines, key=lambda m: (m.name.lower(), m.expiry_date))
        for r, m in enumerate(ordered, start=2):
            is_rx = isinstance(m, PrescriptionMedicine)
            values = [
                "Prescription" if is_rx else "OTC", m.name, m.batch_no, m.expiry_date,
                m.export_cost_price(), m.retail_price, m.stock, m.reorder_level,
                m.schedule_type if is_rx else None,
                m.med_id, m.get_unit_profit(), _status_text(m),
            ]
            for c, val in enumerate(values, start=1):
                _put(ws, r, c, val)
            ws.cell(row=r, column=4).number_format = "yyyy-mm-dd"
            for c in (5, 6, 11):
                ws.cell(row=r, column=c).number_format = "#,##0.00"
            status = ws.cell(row=r, column=12)
            if m.is_expired():
                status.fill = PatternFill("solid", fgColor="FEE2E2")
                status.font = Font(color="B91C1C", bold=True)
            elif status.value != "OK":
                status.fill = PatternFill("solid", fgColor="FEF3C7")
                status.font = Font(color="B45309", bold=True)
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(ordered) + 1, 2)}"
        return _to_bytes(wb)

    # ----------------------------- import ----------------------------------
    @classmethod
    def parse_import(cls, file_bytes: bytes, existing: List[Medicine],
                     duplicate_mode: str = "skip") -> ImportReport:
        """Validate an uploaded workbook against the current inventory (no changes made).

        duplicate_mode: 'skip' leaves existing batches alone; 'merge' adds the stock quantity.
        """
        report = ImportReport()
        if len(file_bytes) > MAX_BYTES:
            report.file_error = "File is larger than 5 MB."
            return report

        try:
            xl = pd.ExcelFile(BytesIO(file_bytes), engine="openpyxl")
            sheet = next(
                (s for s in xl.sheet_names if s.strip().lower() in ("medicines", "inventory")),
                xl.sheet_names[0],
            )
            df = xl.parse(sheet, dtype=object, header=0)
        except Exception:
            report.file_error = "Could not read this file. Upload a valid .xlsx workbook."
            return report

        colmap: Dict[str, Any] = {}
        for col in df.columns:
            fld = HEADER_ALIASES.get(_norm_header(col))
            if fld and fld not in colmap:
                colmap[fld] = col
        missing = [FIELD_LABELS[f] for f in REQUIRED_FIELDS if f not in colmap]
        if missing:
            report.file_error = (
                "Missing required column(s): " + ", ".join(missing)
                + ". Row 1 of the sheet must contain the headers (download the template)."
            )
            return report

        df = df.dropna(how="all")
        if len(df) > MAX_ROWS:
            report.file_error = f"File has more than {MAX_ROWS:,} rows."
            return report

        # Lookups from the current inventory
        by_key = {(m.name.strip().lower(), m.batch_no.strip().lower()): m for m in existing}
        id_by_name = {m.name.strip().lower(): m.med_id for m in existing}
        cat_by_name = {
            m.name.strip().lower(): ("Prescription" if isinstance(m, PrescriptionMedicine) else "OTC")
            for m in existing
        }
        used_ids = {m.med_id for m in existing}
        seen: Dict[tuple, int] = {}
        today = date.today()

        for idx, raw_row in df.iterrows():
            raw = {f: raw_row[c] for f, c in colmap.items()}
            if all(_is_blank(v) for v in raw.values()):
                continue
            row_no = int(idx) + 2  # header is row 1
            report.total_rows += 1
            errors: List[str] = []
            warns: List[str] = []
            name_label = _clean_text(raw["name"]) if not _is_blank(raw.get("name")) else ""

            def need(field_key: str, parser, *args):
                value = raw.get(field_key)
                if _is_blank(value):
                    errors.append(f"{FIELD_LABELS[field_key]} is required")
                    return None
                try:
                    return parser(value, *args)
                except ValueError as exc:
                    errors.append(str(exc))
                    return None

            category = need("category", _parse_category)
            name = need("name", lambda v: _clean_text(v))
            batch = need("batch", lambda v: _clean_text(v))
            expiry = need("expiry", _parse_date)
            cost = need("cost", _parse_number, "Cost Price")
            retail = need("retail", _parse_number, "Retail Price")
            stock = need("stock", _parse_int, "Stock")

            reorder = DEFAULT_REORDER
            if not _is_blank(raw.get("reorder")):
                try:
                    reorder = _parse_int(raw["reorder"], "Reorder Level")
                    if reorder < 0:
                        errors.append("Reorder Level cannot be negative")
                except ValueError as exc:
                    errors.append(str(exc))

            if name and len(name) > 120:
                errors.append("Medicine Name is longer than 120 characters")
            if batch and len(batch) > 40:
                errors.append("Batch No is longer than 40 characters")
            if cost is not None and cost < 0:
                errors.append("Cost Price cannot be negative")
            if retail is not None and retail <= 0:
                errors.append("Retail Price must be greater than 0")
            if stock is not None and stock < 1:
                errors.append("Stock must be at least 1")

            schedule = DEFAULT_SCHEDULE
            if category == "Prescription" and not _is_blank(raw.get("schedule")):
                schedule = _clean_text(raw["schedule"])[:40]

            if errors:
                report.errors.append(ImportIssue(row_no, name_label, "; ".join(errors)))
                continue

            lname, lbatch = name.lower(), batch.lower()
            key = (lname, lbatch)

            if key in seen:
                report.errors.append(ImportIssue(
                    row_no, name, f"Duplicate of row {seen[key]} (same Medicine Name + Batch No)"))
                continue
            if lname in cat_by_name and cat_by_name[lname] != category:
                report.errors.append(ImportIssue(
                    row_no, name,
                    f"'{name}' is already registered as {cat_by_name[lname]}; category cannot differ"))
                continue

            if retail < cost:
                warns.append("Retail price is below cost price (negative margin)")
            if expiry <= today:
                warns.append("Batch is already expired; it will be blocked from sale")

            if key in by_key:
                match = by_key[key]
                action = "merge" if duplicate_mode == "merge" else "skip"
                med_id = match.med_id
                if match.expiry_date != expiry:
                    warns.append(f"Existing batch expires {match.expiry_date}; the existing date is kept")
                if action == "merge":
                    warns.append("Only stock is added; existing prices and expiry are kept")
            else:
                action = "new"
                med_id = id_by_name.get(lname) or _new_med_id(used_ids)

            id_by_name.setdefault(lname, med_id)
            cat_by_name[lname] = category
            seen[key] = row_no
            report.rows.append(ImportRow(row_no, category, name, batch, expiry, round(cost, 2),
                                         round(retail, 2), stock, reorder, schedule, med_id, action))
            for w in warns:
                report.warnings.append(ImportIssue(row_no, name, w))
        return report

    @staticmethod
    def apply_import(existing: List[Medicine], report: ImportReport) -> Dict[str, int]:
        """Apply a validated report to the inventory list. Returns counts per action."""
        index = {(m.name.strip().lower(), m.batch_no.strip().lower()): m for m in existing}
        counts = {"added": 0, "merged": 0, "skipped": 0}

        # Phase 1: build everything first so a failure leaves the inventory untouched.
        to_create: List[Medicine] = []
        to_merge: List[tuple] = []
        for row in report.rows:
            if row.action == "skip":
                counts["skipped"] += 1
                continue
            key = (row.name.lower(), row.batch_no.lower())
            target = index.get(key)
            if row.action == "merge" and target is not None:
                to_merge.append((target, row.stock))
                continue
            args = (row.med_id, row.name, row.batch_no, row.expiry.strftime("%Y-%m-%d"),
                    row.cost, row.retail, row.stock, row.reorder)
            if row.category == "Prescription":
                to_create.append(PrescriptionMedicine(*args, schedule_type=row.schedule))
            else:
                to_create.append(OTCMedicine(*args))

        # Phase 2: mutate.
        for med, qty in to_merge:
            med.add_stock(qty)
            counts["merged"] += 1
        existing.extend(to_create)
        counts["added"] = len(to_create)
        return counts
