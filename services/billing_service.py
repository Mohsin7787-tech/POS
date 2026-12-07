from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional

from models.invoice import CartItem, Invoice
from models.user import Admin, Pharmacist, User
from repositories.database import PharmacyRepository, from_paisa, to_paisa
from services.inventory_service import InventoryService
from services.interaction_service import InteractionOverrideRequired, InteractionService


PAYMENT_METHODS = ("Cash", "Card", "JazzCash/Easypaisa", "Credit")


class BillingService:
    def __init__(self, repository: Optional[PharmacyRepository] = None):
        self.repository = repository

    def open_shift(self, user: User, opening_cash: Decimal | float) -> str:
        if self.repository is None:
            raise RuntimeError("Shift management requires a pharmacy repository.")
        amount = to_paisa(opening_cash)
        if amount < 0:
            raise ValueError("Opening cash cannot be negative.")
        return self.repository.start_shift(user.user_id, amount)

    def close_shift(self, user: User, shift_id: str, counted_cash: Decimal | float) -> dict:
        if self.repository is None:
            raise RuntimeError("Shift management requires a pharmacy repository.")
        amount = to_paisa(counted_cash)
        if amount < 0:
            raise ValueError("Counted cash cannot be negative.")
        return self.repository.close_shift(shift_id, amount, user.user_id)

    def checkout(
        self,
        user: User,
        shift_id: str,
        cart_items: List[CartItem],
        payments: Dict[str, float | Decimal],
        *,
        discount_percent: float = 0,
        customer_name: str = "",
        customer_phone: str = "",
        repository: Optional[PharmacyRepository] = None,
        interaction_override_reason: Optional[str] = None,
    ) -> dict:
        repo = repository or self.repository
        if repo is None:
            raise RuntimeError("Checkout requires a pharmacy repository.")
        if not cart_items:
            raise ValueError("Cannot checkout an empty cart.")
        if not shift_id:
            raise ValueError("Open a cashier shift before checkout.")
        discount = Decimal(str(discount_percent))
        discount_cap = Decimal(str(user.get_discount_cap() * 100))
        if discount < 0 or discount > discount_cap:
            raise PermissionError(f"Your role can apply a maximum discount of {discount_cap}%.")
        customer_name, customer_phone = customer_name.strip(), customer_phone.strip()
        interaction_service = InteractionService(repo)
        interaction_warnings = interaction_service.check_cart(
            cart_items, customer_id=customer_phone or None
        )
        override_reason = (interaction_override_reason or "").strip()
        if interaction_service.requires_override(interaction_warnings):
            if not override_reason:
                raise InteractionOverrideRequired(interaction_warnings)
            if not isinstance(user, Pharmacist):
                raise PermissionError("Only a pharmacist can override interaction warnings.")

        with repo.database.transaction() as connection:
            if not repo.open_shift_for_user(connection, shift_id, user.user_id):
                raise ValueError("An open shift assigned to this cashier is required.")

            prepared: list[dict] = []
            total_by_batch: dict[str, int] = defaultdict(int)
            bonus_by_batch: dict[str, int] = defaultdict(int)
            remaining_bonus_by_batch: dict[str, int] = {}
            subtotal_paisa = discount_paisa = tax_paisa = 0

            for cart_item in cart_items:
                result = repo.find_batch(
                    cart_item.medicine.med_id, cart_item.medicine.batch_no, connection
                )
                if result is None:
                    raise ValueError(f"{cart_item.medicine.name} batch no longer exists.")
                medicine, batch_id = result
                medicine.validate_sale(cart_item.metadata)
                batch = repo.batch_row(batch_id, connection)
                if batch is None:
                    raise ValueError(f"{medicine.name} batch no longer exists.")
                base_per_unit = medicine.base_units_for(cart_item.selling_unit)
                base_quantity = base_per_unit * cart_item.quantity
                total_by_batch[batch_id] += base_quantity
                available_bonus = remaining_bonus_by_batch.setdefault(
                    batch_id, batch["bonus_base_units_remaining"]
                )
                bonus_quantity = min(base_quantity, available_bonus)
                remaining_bonus_by_batch[batch_id] -= bonus_quantity
                bonus_by_batch[batch_id] += bonus_quantity
                unit_price = to_paisa(medicine.price_for(cart_item.selling_unit))
                line_subtotal = unit_price * cart_item.quantity
                line_discount = to_paisa(
                    Decimal(line_subtotal) * discount / Decimal(10000)
                )
                taxable = line_subtotal - line_discount
                line_tax = to_paisa(
                    Decimal(taxable) * medicine.gst_percent / Decimal(10000)
                )
                line_total = taxable + line_tax
                subtotal_paisa += line_subtotal
                discount_paisa += line_discount
                tax_paisa += line_tax
                prepared.append(
                    {
                        "batch_id": batch_id,
                        "medicine": medicine,
                        "drug_schedule": medicine.drug_schedule,
                        "quantity": cart_item.quantity,
                        "selling_unit": cart_item.selling_unit,
                        "base_quantity": base_quantity,
                        "bonus_base_quantity": bonus_quantity,
                        "unit_price_paisa": unit_price,
                        "cost_price_paisa": batch["trade_price_paisa"],
                        "subtotal_paisa": line_subtotal,
                        "discount_paisa": line_discount,
                        "tax_paisa": line_tax,
                        "total_paisa": line_total,
                        "patient_name": str(cart_item.metadata.get("patient_name", "")).strip(),
                        "patient_cnic_phone": str(
                            cart_item.metadata.get("patient_cnic_phone", "")
                        ).strip(),
                        "doctor_pmdc": str(cart_item.metadata.get("doctor_pmdc", "")).strip(),
                    }
                )

            for batch_id, required in total_by_batch.items():
                batch = repo.batch_row(batch_id, connection)
                if batch is None:
                    raise ValueError("A selected batch no longer exists.")
                if batch["stock_base_units"] < required:
                    raise ValueError(
                        f"Insufficient stock for {batch['name']} batch {batch['batch_no']} "
                        f"(available {batch['stock_base_units']} base units, requested {required})."
                    )

            total_paisa = subtotal_paisa - discount_paisa + tax_paisa
            payment_paisa = {
                method: to_paisa(amount)
                for method, amount in payments.items()
                if method in PAYMENT_METHODS and to_paisa(amount) > 0
            }
            if any(method not in PAYMENT_METHODS for method in payments):
                raise ValueError("Unsupported payment method.")
            if sum(payment_paisa.values()) != total_paisa:
                raise ValueError("Payment allocations must add up exactly to the invoice total.")
            if payment_paisa.get("Credit", 0) and (not customer_name or not customer_phone):
                raise ValueError("Credit checkout requires a customer name and phone number.")

            invoice_id = Invoice.new_id()
            for batch_id, required in total_by_batch.items():
                repo.consume_stock(batch_id, required, bonus_by_batch[batch_id], connection)

            repo.create_sale(
                connection,
                {
                    "invoice_id": invoice_id,
                    "user_id": user.user_id,
                    "shift_id": shift_id,
                    "customer_name": customer_name,
                    "customer_phone": customer_phone,
                    "subtotal_paisa": subtotal_paisa,
                    "discount_paisa": discount_paisa,
                    "tax_paisa": tax_paisa,
                    "total_paisa": total_paisa,
                    "discount_percent": str(discount),
                },
                prepared,
                payment_paisa,
            )
            if interaction_service.requires_override(interaction_warnings):
                interaction_service.record_override(
                    invoice_id,
                    interaction_warnings,
                    user.user_id,
                    override_reason,
                    connection=connection,
                )

        return {
            "invoice_id": invoice_id,
            "subtotal": from_paisa(subtotal_paisa),
            "discount": from_paisa(discount_paisa),
            "tax": from_paisa(tax_paisa),
            "total": from_paisa(total_paisa),
            "payments": {method: from_paisa(amount) for method, amount in payment_paisa.items()},
        }

    def process_checkout(
        self,
        cashier_name: str,
        cart_items: List[CartItem],
        inventory: Optional[InventoryService] = None,
    ) -> Invoice:
        """In-memory compatibility entry point; application checkout uses the atomic database flow."""
        if not cart_items:
            raise ValueError("Cannot checkout an empty cart.")
        if inventory is not None:
            for item in cart_items:
                live = inventory.find_batch(item.medicine.med_id, item.medicine.batch_no)
                if live is None:
                    raise ValueError(f"{item.medicine.name} is no longer in inventory.")
                item.medicine = live
                item.medicine.validate_sale(item.metadata)
        needed: dict[tuple[str, str], int] = defaultdict(int)
        for item in cart_items:
            needed[(item.medicine.med_id, item.medicine.batch_no)] += item.base_quantity
        for item in cart_items:
            key = (item.medicine.med_id, item.medicine.batch_no)
            if needed[key] > item.medicine.stock:
                raise ValueError(
                    f"Insufficient stock for {item.medicine.name} "
                    f"(Available: {item.medicine.stock}, Requested: {needed[key]})."
                )
        for key, quantity in needed.items():
            medicine = next(
                item.medicine for item in cart_items
                if (item.medicine.med_id, item.medicine.batch_no) == key
            )
            medicine.reduce_stock(quantity)
        return Invoice(Invoice.new_id(), cashier_name, cart_items)

    def process_customer_return(
        self,
        *,
        invoice_id: str,
        user: User,
        item_quantities: dict[str, int],
        refund_method: str,
        reason: str,
    ) -> dict:
        repo = self.repository
        if repo is None:
            raise RuntimeError("Customer returns require a pharmacy repository.")
        if refund_method not in PAYMENT_METHODS:
            raise ValueError("Unsupported refund method.")
        if not item_quantities or any(qty <= 0 for qty in item_quantities.values()):
            raise ValueError("Select at least one positive return quantity.")
        if not reason.strip():
            raise ValueError("A return reason is required.")

        with repo.database.transaction() as connection:
            invoice, original_items = repo.invoice_items_on_connection(invoice_id, connection)
            if invoice is None or invoice["status"] in ("voided", "returned"):
                raise ValueError("Invoice was not found or has already been fully returned.")
            items_by_id = {item["sales_item_id"]: item for item in original_items}
            selected = []
            refund_total = 0
            for sales_item_id, quantity in item_quantities.items():
                original = items_by_id.get(sales_item_id)
                if original is None:
                    raise ValueError("A selected invoice item is invalid.")
                if quantity > original["returnable_base_units"]:
                    raise ValueError(
                        f"Return quantity exceeds the {original['returnable_base_units']} "
                        "base units still returnable for this line."
                    )
                if quantity == original["returnable_base_units"]:
                    line_refund = original["returnable_refund_paisa"]
                else:
                    line_refund = int(
                        (
                            Decimal(original["total_paisa"]) * quantity
                            / Decimal(original["base_quantity"])
                        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    )
                    line_refund = min(line_refund, original["returnable_refund_paisa"])
                if line_refund <= 0:
                    raise ValueError("The selected quantity has no refundable amount.")
                refund_total += line_refund
                selected.append(
                    {
                        "sales_item_id": sales_item_id,
                        "batch_id": original["batch_id"],
                        "quantity_base_units": quantity,
                        "bonus_base_units": min(
                            quantity,
                            original["bonus_base_quantity"] - original["returned_bonus_base_units"],
                        ),
                        "cost_paisa": original["cost_price_paisa"] * (
                            quantity
                            - min(
                                quantity,
                                original["bonus_base_quantity"] - original["returned_bonus_base_units"],
                            )
                        ),
                        "refund_paisa": line_refund,
                    }
                )
            if refund_method == "Credit":
                credit_paid = connection.execute(
                    "SELECT COALESCE(SUM(amount_paisa), 0) FROM sales_payments "
                    "WHERE invoice_id = ? AND payment_method = 'Credit'",
                    (invoice_id.strip(),),
                ).fetchone()[0]
                credit_refunded = connection.execute(
                    "SELECT COALESCE(SUM(refund_paisa), 0) FROM sales_returns "
                    "WHERE invoice_id = ? AND refund_method = 'Credit'",
                    (invoice_id.strip(),),
                ).fetchone()[0]
                if refund_total > credit_paid - credit_refunded:
                    raise ValueError("Credit refund exceeds the remaining credit amount paid on this invoice.")
                if not invoice["customer_name"] or not invoice["customer_phone"]:
                    raise ValueError("Credit refunds require an identified customer on the original invoice.")
            return_id = f"RET-{uuid.uuid4().hex[:12].upper()}"
            repo.insert_customer_return(
                connection,
                {
                    "return_id": return_id,
                    "invoice_id": invoice_id.strip(),
                    "user_id": user.user_id,
                    "refund_method": refund_method,
                    "refund_paisa": refund_total,
                    "reason": reason.strip(),
                },
                selected,
            )
        return {"return_id": return_id, "refund": from_paisa(refund_total)}

    def void_invoice(self, invoice_id: str, user: User, reason: str) -> None:
        if self.repository is None:
            raise RuntimeError("Bill voids require a pharmacy repository.")
        if not isinstance(user, Admin):
            raise PermissionError("Only an administrator may void an invoice.")
        if not reason.strip():
            raise ValueError("A void reason is required.")
        with self.repository.database.transaction() as connection:
            self.repository.void_sale(connection, invoice_id.strip(), user.user_id, reason.strip())
