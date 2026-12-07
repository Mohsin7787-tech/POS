from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid

from models.interfaces import ReportGenerator
from models.medicine import Medicine


class CartItem:
    def __init__(
        self,
        medicine: Medicine,
        quantity: int,
        metadata: Optional[Dict[str, Any]] = None,
        *,
        selling_unit: str = "Tablet",
        discount_percent: float = 0,
    ):
        if quantity <= 0:
            raise ValueError("Quantity must be a positive whole number.")
        if discount_percent < 0 or discount_percent > 100:
            raise ValueError("Discount must be between 0 and 100 percent.")
        self.medicine = medicine
        self.quantity = int(quantity)
        self.selling_unit = selling_unit
        self.base_quantity = medicine.base_units_for(selling_unit) * self.quantity
        self.metadata = metadata or {}
        self.discount_percent = Decimal(str(discount_percent))
        medicine.validate_sale(self.metadata)
        self.line_subtotal = (medicine.price_for(selling_unit) * quantity).quantize(Decimal("0.01"))
        self.line_discount = (
            self.line_subtotal * self.discount_percent / 100
        ).quantize(Decimal("0.01"))
        self.line_tax = (
            (self.line_subtotal - self.line_discount) * medicine.gst_percent / 100
        ).quantize(Decimal("0.01"))
        self.line_total = self.line_subtotal - self.line_discount + self.line_tax
        self.line_profit = round(medicine.get_unit_profit() * self.base_quantity, 2)


class Invoice(ReportGenerator):
    def __init__(self, invoice_id: str, cashier_name: str, items: List[CartItem]):
        self.invoice_id = invoice_id
        self.cashier_name = cashier_name
        self.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.items = items

    def get_grand_total(self) -> float:
        return float(sum((item.line_total for item in self.items), Decimal("0")))

    def get_total_profit(self) -> float:
        return round(sum(item.line_profit for item in self.items), 2)

    def generate_summary(self) -> Dict[str, Any]:
        return {
            "invoice_id": self.invoice_id,
            "timestamp": self.timestamp,
            "cashier": self.cashier_name,
            "total_amount": self.get_grand_total(),
            "net_profit": self.get_total_profit(),
            "items": [
                {
                    "name": item.medicine.name,
                    "batch": item.medicine.batch_no,
                    "qty": item.quantity,
                    "unit": item.selling_unit,
                    "base_qty": item.base_quantity,
                    "subtotal": float(item.line_total),
                    "rx_info": item.metadata,
                }
                for item in self.items
            ],
        }

    @staticmethod
    def new_id() -> str:
        return f"INV-{uuid.uuid4().hex[:10].upper()}"
