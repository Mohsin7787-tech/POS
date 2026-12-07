from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class ReorderMedicine:
    """Medicine product fields used by reorder calculations and display."""

    med_id: str
    name: str
    generic_salt: str
    units_per_strip: int
    strips_per_box: int
    pack_size_base: int
    reorder_level: int


@dataclass(frozen=True)
class ReorderSupplier:
    """Supplier contact fields used when sharing a purchase order."""

    supplier_id: str
    name: str
    phone: str


@dataclass(frozen=True)
class ReorderSuggestion:
    """Computed replenishment recommendation for one medicine."""

    medicine: ReorderMedicine
    current_stock: int
    sellable_stock: int
    avg_daily_sales: Decimal
    reorder_point: Decimal
    suggested_qty_base: int
    suggested_packs: int
    supplier: Optional[ReorderSupplier]
    estimated_cost_paisa: int
    reason: str


@dataclass(frozen=True)
class PurchaseOrderSelection:
    """One selected medicine line to include in a supplier purchase order."""

    medicine_id: str
    supplier_id: str
    qty_packs: int
    expected_price_paisa: int


@dataclass(frozen=True)
class ReorderSettings:
    """Lead time, safety cover and supplier preferences for a medicine."""

    medicine_id: str
    lead_time_days: int = 7
    safety_days: int = 7
    min_order_packs: int = 1
    preferred_supplier_id: Optional[str] = None
