from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Sequence

from models.procurement import GoodsReceiptLine
from repositories.database import PharmacyRepository, from_paisa, to_paisa
from services.purchase_order_service import PurchaseOrderService


class ProcurementService:
    def __init__(self, repository: PharmacyRepository):
        self.repository = repository

    def create_supplier(
        self, name: str, phone: str = "", email: str = "", tax_id: str = "", address: str = ""
    ) -> str:
        if not name.strip():
            raise ValueError("Supplier name is required.")
        return self.repository.create_supplier(name, phone, email, tax_id, address)

    def open_purchase_orders(self, supplier_id: str) -> list[dict[str, Any]]:
        """Return open purchase orders for the selected GRN supplier."""
        return PurchaseOrderService(self.repository).list_open_orders_for_supplier(supplier_id)

    def receive_grn(
        self,
        *,
        supplier_id: str,
        invoice_number: str,
        created_by: str,
        lines: Sequence[GoodsReceiptLine],
        paid_amount: Decimal | float = Decimal("0"),
        purchase_order_id: str | None = None,
    ) -> dict[str, Any]:
        if not supplier_id or not invoice_number.strip() or not lines:
            raise ValueError("Select a supplier, enter its invoice number, and add at least one GRN line.")
        invoice_number = invoice_number.strip()
        paid_paisa = to_paisa(paid_amount)
        purchase_id = f"PO-{uuid.uuid4().hex[:12].upper()}"

        with self.repository.database.transaction() as connection:
            supplier = self.repository.active_supplier_row(supplier_id, connection)
            if supplier is None:
                raise ValueError("Supplier is not active or no longer exists.")
            purchase_order = None
            if purchase_order_id:
                purchase_order = self.repository.purchase_order_for_receipt(
                    purchase_order_id, connection
                )
                if purchase_order is None:
                    raise ValueError("Purchase order not found.")
                if purchase_order["supplier_id"] != supplier_id:
                    raise ValueError("The selected purchase order belongs to a different supplier.")
                if purchase_order["status"] not in ("DRAFT", "SENT", "PARTIAL"):
                    raise ValueError("The selected purchase order is no longer open for receipt.")
            subtotal_paisa = 0
            prepared = []
            for line in lines:
                product = self.repository.medicine_unit_sizes(line.med_id, connection)
                if product is None:
                    raise ValueError("A selected medicine no longer exists.")
                if purchase_order and line.med_id not in purchase_order["medicine_ids"]:
                    raise ValueError("A GRN medicine is not included in the linked purchase order.")
                batch_no = line.batch_no.strip()
                expiry_date = line.expiry_date
                if expiry_date <= date.today():
                    raise ValueError(f"Batch {batch_no} has an expired or same-day expiry date.")
                unit = line.unit
                base_per_unit = {
                    "Box": product["units_per_strip"] * product["strips_per_box"],
                    "Strip": product["units_per_strip"],
                    "Tablet": 1,
                }.get(unit)
                if base_per_unit is None:
                    raise ValueError(f"Unsupported receiving unit: {unit}")
                quantity = line.quantity
                bonus = line.bonus_quantity
                trade_unit = line.trade_price
                retail_unit = line.retail_price
                gst = line.gst_percent
                if trade_unit <= 0 or retail_unit <= 0 or gst < 0 or gst > 100:
                    raise ValueError("TP and MRP must be positive; GST must be between 0 and 100%.")
                trade_base_paisa = to_paisa(trade_unit / base_per_unit)
                retail_base_paisa = to_paisa(retail_unit / base_per_unit)
                line_base_qty = quantity * base_per_unit
                line_net = trade_base_paisa * line_base_qty
                line_tax = to_paisa(Decimal(line_net) * gst / Decimal(10000))
                subtotal_paisa += line_net + line_tax
                existing = self.repository.find_batch(line.med_id, batch_no, connection)
                if existing:
                    medicine, batch_id = existing
                    batch = self.repository.batch_row(batch_id, connection)
                    if batch["expiry_date"] != str(expiry_date):
                        raise ValueError(
                            f"Batch {batch_no} already exists with a different expiry date."
                        )
                    if batch.get("supplier_id") not in (None, supplier_id):
                        raise ValueError(f"Batch {batch_no} is already assigned to a different supplier.")
                else:
                    batch_id = self.repository.add_batch(
                        line.med_id, batch_no, expiry_date, 0,
                        trade_base_paisa, retail_base_paisa, str(gst), supplier_id, connection,
                    )
                prepared.append(
                    {
                        "batch_id": batch_id,
                        "quantity_base_units": line_base_qty,
                        "bonus_base_units": bonus * base_per_unit,
                        "trade_price_paisa": trade_base_paisa,
                        "retail_price_paisa": retail_base_paisa,
                        "gst_percent": str(gst),
                    }
                )
            if paid_paisa < 0 or paid_paisa > subtotal_paisa:
                raise ValueError("Payment must be between zero and the GRN invoice total.")
            purchase = {
                "purchase_id": purchase_id,
                "supplier_id": supplier_id,
                "invoice_number": invoice_number,
                "subtotal_paisa": subtotal_paisa,
                "paid_paisa": paid_paisa,
                "status": "paid" if paid_paisa == subtotal_paisa else (
                    "partial" if paid_paisa else "unpaid"
                ),
                "created_by": created_by,
            }
            self.repository.record_grn(connection, purchase, prepared)
            if purchase_order:
                purchase_order_status = self.repository.link_purchase_order_grn(
                    connection, purchase_order_id, purchase_id, created_by
                )
            else:
                purchase_order_status = None

        return {
            "purchase_id": purchase_id,
            "invoice_number": invoice_number,
            "total": from_paisa(subtotal_paisa),
            "paid": from_paisa(paid_paisa),
            "balance": from_paisa(subtotal_paisa - paid_paisa),
            "purchase_order_status": purchase_order_status,
        }

    def record_supplier_payment(
        self,
        supplier_id: str,
        amount: Decimal | float,
        note: str = "Supplier payment",
        *,
        created_by: str,
    ) -> None:
        amount_paisa = to_paisa(amount)
        if amount_paisa <= 0:
            raise ValueError("Supplier payment must be greater than zero.")
        with self.repository.database.transaction() as connection:
            balance = self.repository.supplier_balance_paisa(supplier_id, connection)
            if balance <= 0:
                raise ValueError("This supplier has no outstanding payable balance.")
            if amount_paisa > balance:
                raise ValueError(f"Payment exceeds the outstanding balance of PKR {from_paisa(balance):,.2f}.")
            self.repository.record_supplier_payment(
                connection, supplier_id, amount_paisa, note.strip() or "Supplier payment"
            )
            self.repository.record_audit(
                connection, created_by, "supplier_payment", "supplier", supplier_id,
                {"amount_paisa": amount_paisa, "reference": note.strip()},
            )

    def eligible_expiry_batches(self, supplier_id: str, window_days: int = 90) -> list[dict[str, Any]]:
        if window_days not in (60, 90):
            raise ValueError("Expiry-return window must be 60 or 90 days.")
        today = date.today()
        return self.repository.eligible_expiry_batch_rows(
            supplier_id,
            today.isoformat(),
            (today + timedelta(days=window_days)).isoformat(),
        )

    def return_near_expiry(
        self,
        *,
        supplier_id: str,
        created_by: str,
        quantities: dict[str, int],
        reason: str,
        window_days: int = 90,
    ) -> dict[str, Any]:
        if window_days not in (60, 90):
            raise ValueError("Expiry-return window must be 60 or 90 days.")
        if not quantities or any(quantity <= 0 for quantity in quantities.values()):
            raise ValueError("Select a positive return quantity for at least one batch.")
        if not reason.strip():
            raise ValueError("Supplier return reason is required.")
        return_note_id = f"SRN-{uuid.uuid4().hex[:12].upper()}"
        with self.repository.database.transaction() as connection:
            prepared = []
            credit_paisa = 0
            for batch_id, quantity in quantities.items():
                batch = self.repository.batch_row(batch_id, connection)
                if batch is None or batch.get("supplier_id") != supplier_id:
                    raise ValueError("One of the selected batches does not belong to this supplier.")
                expiry = date.fromisoformat(batch["expiry_date"])
                if expiry <= date.today() or expiry > date.today() + timedelta(days=window_days):
                    raise ValueError(
                        f"Batch {batch['batch_no']} is outside the configured {window_days}-day return window."
                    )
                if batch["stock_base_units"] < quantity:
                    raise ValueError(f"Insufficient stock in {batch['batch_no']} for supplier return.")
                bonus_return = min(quantity, batch["bonus_base_units_remaining"])
                paid_return = quantity - bonus_return
                line_net = batch["trade_price_paisa"] * paid_return
                line_tax = to_paisa(
                    Decimal(line_net) * Decimal(batch["gst_percent"]) / Decimal(10000)
                )
                line_credit = line_net + line_tax
                credit_paisa += line_credit
                prepared.append(
                    {
                        "batch_id": batch_id,
                        "batch_no": batch["batch_no"],
                        "quantity_base_units": quantity,
                        "bonus_base_units": bonus_return,
                        "credit_paisa": line_credit,
                    }
                )
            note = {
                "return_note_id": return_note_id,
                "supplier_id": supplier_id,
                "created_by": created_by,
                "reason": reason.strip(),
                "credit_paisa": credit_paisa,
            }
            self.repository.insert_supplier_return(connection, note, prepared)
        return {"return_note_id": return_note_id, "credit": from_paisa(credit_paisa)}
