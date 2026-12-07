from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from models.medicine import SELLING_UNITS


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str
    phone: str = ""
    email: str = ""
    tax_id: str = ""
    address: str = ""

    def __post_init__(self) -> None:
        if not self.supplier_id.strip() or not self.name.strip():
            raise ValueError("Supplier ID and name are required.")


@dataclass(frozen=True)
class GoodsReceiptLine:
    med_id: str
    batch_no: str
    expiry_date: date
    unit: str
    quantity: int
    bonus_quantity: int
    trade_price: Decimal
    retail_price: Decimal
    gst_percent: Decimal

    def __post_init__(self) -> None:
        if not self.med_id.strip() or not self.batch_no.strip():
            raise ValueError("A medicine and supplier batch number are required.")
        if self.unit not in SELLING_UNITS:
            raise ValueError(f"Unsupported receiving unit: {self.unit}")
        if self.quantity <= 0 or self.bonus_quantity < 0:
            raise ValueError("Received quantity must be positive; bonus quantity cannot be negative.")
        if self.trade_price <= 0 or self.retail_price <= 0:
            raise ValueError("Trade price and retail price must be greater than zero.")
        if self.gst_percent < 0 or self.gst_percent > 100:
            raise ValueError("GST must be between 0 and 100 percent.")
