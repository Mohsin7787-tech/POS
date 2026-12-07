from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Optional

from models.interfaces import Billable


SELLING_UNITS = ("Box", "Strip", "Tablet")


class Medicine(Billable):
    """Product and batch domain model with stock held in the smallest unit."""

    def __init__(
        self,
        med_id: str,
        name: str,
        batch_no: str,
        expiry_date: str,
        cost_price: float,
        retail_price: float,
        stock: int,
        reorder_level: int = 10,
        *,
        generic_salt: str = "",
        manufacturer: str = "",
        barcode: str = "",
        drug_schedule: str = "OTC",
        units_per_strip: int = 1,
        strips_per_box: int = 1,
        gst_percent: float = 5,
        batch_id: str = "",
        bonus_stock: int = 0,
    ):
        self.med_id = str(med_id)
        self.name = str(name).strip()
        if not self.name:
            raise ValueError("Medicine name is required.")
        self.batch_no = str(batch_no).strip()
        self.batch_id = str(batch_id)
        self.expiry_date = (
            expiry_date if isinstance(expiry_date, date)
            else datetime.strptime(str(expiry_date), "%Y-%m-%d").date()
        )
        self.__cost_price = Decimal("0")
        self.__stock = 0
        self.set_cost_price(cost_price)
        self.retail_price = self._money(retail_price, "Retail price")
        self.add_stock(int(stock))
        self.bonus_stock = int(bonus_stock)
        if self.bonus_stock < 0 or self.bonus_stock > self.__stock:
            raise ValueError("Bonus stock must be between zero and on-hand stock.")
        self.reorder_level = int(reorder_level)
        self.generic_salt = str(generic_salt).strip()
        self.manufacturer = str(manufacturer).strip()
        self.barcode = str(barcode).strip()
        self.drug_schedule = str(drug_schedule).strip() or "OTC"
        self.units_per_strip = int(units_per_strip)
        self.strips_per_box = int(strips_per_box)
        self.gst_percent = self._money(gst_percent, "GST")
        if self.reorder_level < 0:
            raise ValueError("Reorder level cannot be negative.")
        if self.units_per_strip < 1 or self.strips_per_box < 1:
            raise ValueError("Unit conversions must be positive whole numbers.")

    @staticmethod
    def _money(value: float | Decimal, label: str) -> Decimal:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValueError(f"{label} cannot be negative or non-finite.")
        return amount.quantize(Decimal("0.01"))

    @property
    def stock(self) -> int:
        return self.__stock

    @property
    def base_units_per_box(self) -> int:
        return self.units_per_strip * self.strips_per_box

    def add_stock(self, amount: int) -> None:
        if amount < 0:
            raise ValueError("Cannot add negative stock.")
        self.__stock += amount

    def reduce_stock(self, amount: int) -> None:
        if amount <= 0:
            raise ValueError("Reduction amount must be positive.")
        if amount > self.__stock:
            raise ValueError(f"Insufficient stock for {self.name} (Available: {self.__stock}).")
        self.__stock -= amount

    def set_cost_price(self, price: float | Decimal) -> None:
        self.__cost_price = self._money(price, "Cost price")

    def get_unit_profit(self) -> float:
        return float(self.retail_price - self.__cost_price)

    def export_cost_price(self) -> float:
        return float(self.__cost_price)

    def is_expired(self) -> bool:
        return date.today() >= self.expiry_date

    def days_to_expiry(self) -> int:
        return (self.expiry_date - date.today()).days

    def is_low_stock(self) -> bool:
        return self.__stock <= self.reorder_level

    def base_units_for(self, selling_unit: str) -> int:
        conversions = {
            "Box": self.base_units_per_box,
            "Strip": self.units_per_strip,
            "Tablet": 1,
        }
        try:
            return conversions[selling_unit]
        except KeyError:
            raise ValueError(f"Unsupported selling unit: {selling_unit}") from None

    def price_for(self, selling_unit: str) -> Decimal:
        return self.retail_price * self.base_units_for(selling_unit)

    def calculate_final_price(self, quantity: int) -> float:
        return float((self.retail_price * quantity).quantize(Decimal("0.01")))

    def validate_sale(self, metadata: Dict[str, Any]) -> bool:
        if self.is_expired():
            raise PermissionError(f"BLOCKED: Batch {self.batch_no} of {self.name} is expired.")
        return True


class OTCMedicine(Medicine):
    """Non-prescription medicine; GST is configurable per batch."""

    TAX_RATE = Decimal("0.05")

    def calculate_final_price(self, quantity: int) -> float:
        subtotal = self.retail_price * quantity
        return float((subtotal * (1 + self.gst_percent / 100)).quantize(Decimal("0.01")))


class PrescriptionMedicine(Medicine):
    """Prescription medicine with additional safeguards for controlled schedules."""

    def __init__(self, *args, schedule_type: Optional[str] = None, **kwargs):
        if schedule_type is not None and "drug_schedule" not in kwargs:
            kwargs["drug_schedule"] = schedule_type
        super().__init__(*args, **kwargs)
        self.schedule_type = self.drug_schedule

    def validate_sale(self, metadata: Dict[str, Any]) -> bool:
        super().validate_sale(metadata)
        if self.drug_schedule.startswith("Controlled"):
            required = ("patient_name", "patient_cnic_phone", "doctor_pmdc")
            missing = [field for field in required if not str(metadata.get(field, "")).strip()]
            if missing:
                raise ValueError(
                    f"COMPLIANCE ERROR: {self.name} requires patient name, CNIC/phone, "
                    "and prescribing doctor's PMDC number."
                )
        elif self.drug_schedule != "OTC" and not str(metadata.get("doctor_pmdc", "")).strip():
            raise ValueError(f"COMPLIANCE ERROR: {self.name} requires a prescribing doctor's PMDC number.")
        return True

    def calculate_final_price(self, quantity: int) -> float:
        return float((self.retail_price * quantity).quantize(Decimal("0.01")))
