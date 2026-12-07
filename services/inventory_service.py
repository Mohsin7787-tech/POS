from __future__ import annotations

from typing import List, Optional

from models.medicine import Medicine
from repositories.database import PharmacyRepository


class InventoryService:
    def __init__(
        self,
        medicines: Optional[List[Medicine]] = None,
        repository: Optional[PharmacyRepository] = None,
    ):
        self.repository = repository
        self.medicines = medicines if medicines is not None else (
            repository.inventory() if repository is not None else []
        )

    def get_sellable_batches(self) -> List[Medicine]:
        """Return non-expired batches in FEFO order."""
        return sorted(
            (m for m in self.medicines if not m.is_expired() and m.stock > 0),
            key=lambda m: m.expiry_date,
        )

    def get_near_expiry_alerts(self, days_threshold: int = 30) -> List[Medicine]:
        if days_threshold < 0:
            raise ValueError("Expiry warning days cannot be negative.")
        return [m for m in self.medicines if 0 < m.days_to_expiry() <= days_threshold]

    def get_expired_batches(self) -> List[Medicine]:
        return [m for m in self.medicines if m.is_expired()]

    def get_low_stock_alerts(self) -> List[Medicine]:
        return [m for m in self.medicines if m.is_low_stock()]

    def find_batch(self, med_id: str, batch_no: str) -> Optional[Medicine]:
        return next(
            (m for m in self.medicines if m.med_id == med_id and m.batch_no == batch_no),
            None,
        )

    def search(self, query: str, limit: int = 50) -> list[Medicine]:
        """Search brand, generic salt, barcode, and batch without case sensitivity."""
        term = query.strip().casefold()
        if not term:
            return self.get_sellable_batches()[:limit]
        found = [
            med for med in self.medicines
            if term in med.name.casefold()
            or term in med.generic_salt.casefold()
            or term in med.barcode.casefold()
            or term in med.batch_no.casefold()
        ]
        return sorted(found, key=lambda med: (med.is_expired(), med.expiry_date))[:limit]

    def generic_substitutes(self, medicine: Medicine) -> list[Medicine]:
        if not medicine.generic_salt:
            return []
        salt = medicine.generic_salt.casefold()
        candidates = [
            med for med in self.medicines
            if med.med_id != medicine.med_id
            and med.generic_salt.casefold() == salt
            and med.stock > 0
            and not med.is_expired()
        ]
        return sorted(candidates, key=lambda med: med.expiry_date)

    def add_product(
        self,
        *,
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
        if self.repository is None:
            raise RuntimeError("Product persistence requires a pharmacy repository.")
        self.repository.create_medicine(
            med_id, name, generic_salt, manufacturer, barcode, drug_schedule,
            units_per_strip, strips_per_box, reorder_level,
        )

    def adjust_stock(self, batch_id: str, new_stock: int, user_id: str, reason: str) -> None:
        if self.repository is None:
            raise RuntimeError("Stock adjustment requires a pharmacy repository.")
        if new_stock < 0 or not reason.strip():
            raise ValueError("Stock cannot be negative and an adjustment reason is required.")
        with self.repository.database.transaction() as connection:
            row = self.repository.batch_row(batch_id, connection)
            if row is None:
                raise ValueError("Batch not found.")
            self.repository.record_manual_adjustment(
                connection, user_id, batch_id, row["stock_base_units"], new_stock, reason.strip()
            )
