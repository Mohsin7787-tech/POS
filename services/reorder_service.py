from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Optional

from models.reorder import (
    ReorderMedicine,
    ReorderSettings,
    ReorderSuggestion,
    ReorderSupplier,
)
from repositories.database import PharmacyRepository
from services.sales_velocity_service import get_velocity_for_all


class ReorderService:
    """Calculate replenishment recommendations and maintain reorder preferences."""

    REVIEW_DAYS = 7

    def __init__(self, repository: PharmacyRepository):
        self.repository = repository

    def list_medicines(self) -> list[dict]:
        """Return the medicine catalog for reorder configuration."""
        return self.repository.medicine_catalog()

    def list_suppliers(self) -> list[dict]:
        """Return active suppliers for reorder configuration."""
        return self.repository.suppliers(active_only=True)

    def get_suggestions(self, today: Optional[date] = None) -> list[ReorderSuggestion]:
        """Return suggestions using seven-day review cadence and existing low-stock levels."""
        reference_day = today or date.today()
        velocities = get_velocity_for_all(repository=self.repository, today=reference_day)
        grouped: dict[str, list[dict]] = {}
        for row in self.repository.reorder_inventory_rows():
            grouped.setdefault(row["med_id"], []).append(row)

        suggestions: list[ReorderSuggestion] = []
        for medicine_id, rows in grouped.items():
            first = rows[0]
            avg_daily = velocities.get(medicine_id, Decimal(0))
            batches = [
                row for row in rows
                if row["batch_id"] is not None and row["stock_base_units"] > 0
            ]
            current_stock = sum(row["stock_base_units"] for row in batches)
            sellable_stock = self._sellable_stock(batches, avg_daily, reference_day)
            lead_time = first["lead_time_days"]
            safety_stock = avg_daily * first["safety_days"]
            reorder_point = avg_daily * lead_time + safety_stock
            target = avg_daily * (lead_time + self.REVIEW_DAYS) + safety_stock
            pending = first["pending_base_units"]
            base_per_pack = first["units_per_strip"] * first["strips_per_box"]
            low_stock = current_stock <= first["reorder_level"]

            if avg_daily == 0 and not low_stock:
                continue
            if avg_daily == 0:
                required = max(
                    Decimal(0),
                    Decimal(first["reorder_level"] + 1 - sellable_stock - pending),
                )
                suggested_packs = int(
                    (required / Decimal(base_per_pack)).to_integral_value(rounding=ROUND_CEILING)
                )
                if suggested_packs:
                    suggested_packs = max(suggested_packs, first["min_order_packs"])
                reason = "No recorded sales; replenishment is triggered by the low-stock threshold."
            else:
                required = max(Decimal(0), target - sellable_stock - pending)
                suggested_packs = int(
                    (required / Decimal(base_per_pack)).to_integral_value(rounding=ROUND_CEILING)
                )
                if suggested_packs:
                    suggested_packs = max(suggested_packs, first["min_order_packs"])
                reason = (
                    f"Target {target.normalize()} base units; {sellable_stock} sellable, "
                    f"{pending} pending, reorder point {reorder_point.normalize()}."
                )
            if suggested_packs == 0:
                continue

            supplier_id = first["supplier_id"]
            supplier = (
                ReorderSupplier(
                    supplier_id=supplier_id,
                    name=first["supplier_name"],
                    phone=first["supplier_phone"],
                )
                if supplier_id and first["supplier_name"]
                else None
            )
            medicine = ReorderMedicine(
                med_id=medicine_id,
                name=first["name"],
                generic_salt=first["generic_salt"],
                units_per_strip=first["units_per_strip"],
                strips_per_box=first["strips_per_box"],
                pack_size_base=base_per_pack,
                reorder_level=first["reorder_level"],
            )
            expected_price = first["trade_price_paisa"] * base_per_pack
            suggestions.append(
                ReorderSuggestion(
                    medicine=medicine,
                    current_stock=current_stock,
                    sellable_stock=sellable_stock,
                    avg_daily_sales=avg_daily,
                    reorder_point=reorder_point,
                    suggested_qty_base=suggested_packs * base_per_pack,
                    suggested_packs=suggested_packs,
                    supplier=supplier,
                    estimated_cost_paisa=suggested_packs * expected_price,
                    reason=reason,
                )
            )
        return sorted(suggestions, key=lambda suggestion: suggestion.medicine.name.casefold())

    def save_settings(self, settings: ReorderSettings, user_id: str) -> None:
        """Persist validated medicine reorder preferences and audit the change."""
        if not settings.medicine_id.strip():
            raise ValueError("Medicine is required for reorder settings.")
        integer_values = (
            settings.lead_time_days, settings.safety_days, settings.min_order_packs
        )
        if any(isinstance(value, bool) or not isinstance(value, int) for value in integer_values):
            raise ValueError("Reorder settings must use whole numbers of days and packs.")
        if settings.lead_time_days < 0 or settings.safety_days < 0:
            raise ValueError("Lead time and safety days cannot be negative.")
        if settings.min_order_packs < 1:
            raise ValueError("Minimum order quantity must be at least one pack.")
        self.repository.save_reorder_settings(
            settings.medicine_id,
            settings.lead_time_days,
            settings.safety_days,
            settings.min_order_packs,
            settings.preferred_supplier_id,
            user_id,
        )

    def get_settings(self, medicine_id: str) -> ReorderSettings:
        """Return saved reorder preferences or the documented default policy."""
        row = self.repository.reorder_settings_for(medicine_id)
        if row is None:
            return ReorderSettings(medicine_id=medicine_id)
        return ReorderSettings(
            medicine_id=row["medicine_id"],
            lead_time_days=row["lead_time_days"],
            safety_days=row["safety_days"],
            min_order_packs=row["min_order_packs"],
            preferred_supplier_id=row["preferred_supplier_id"],
        )

    @staticmethod
    def _sellable_stock(
        batches: list[dict], avg_daily: Decimal, today: date
    ) -> int:
        """Estimate how much stock can sell before each FEFO batch expires."""
        if avg_daily == 0:
            return sum(
                row["stock_base_units"]
                for row in batches
                if date.fromisoformat(row["expiry_date"]) > today
            )
        prior_sellable = Decimal(0)
        sellable = 0
        for batch in sorted(batches, key=lambda row: row["expiry_date"]):
            expiry = date.fromisoformat(batch["expiry_date"])
            if expiry <= today:
                continue
            demand_before_expiry = avg_daily * (expiry - today).days
            available_demand = max(Decimal(0), demand_before_expiry - prior_sellable)
            batch_sellable = int(
                min(Decimal(batch["stock_base_units"]), available_demand).to_integral_value(
                    rounding=ROUND_FLOOR
                )
            )
            sellable += batch_sellable
            prior_sellable += batch_sellable
        return sellable
