from __future__ import annotations

import uuid
from io import BytesIO
from typing import Sequence
from urllib.parse import quote
from xml.sax.saxutils import escape

from models.reorder import PurchaseOrderSelection
from models.user import User
from repositories.database import PharmacyRepository


class PurchaseOrderService:
    """Create, track and render supplier purchase orders."""

    _STATUS_TRANSITIONS = {
        "DRAFT": {"SENT", "CANCELLED"},
        "SENT": {"CANCELLED"},
        "PARTIAL": {"CANCELLED"},
        "RECEIVED": set(),
        "CANCELLED": set(),
    }

    def __init__(self, repository: PharmacyRepository):
        self.repository = repository

    def list_orders(self, status: str | None = None) -> list[dict]:
        """List purchase orders, optionally filtered to one status."""
        return self.repository.list_purchase_orders(status)

    def list_open_orders_for_supplier(self, supplier_id: str) -> list[dict]:
        """List draft, sent and partial orders eligible for a GRN."""
        return [
            order for order in self.repository.list_purchase_orders()
            if order["supplier_id"] == supplier_id
            and order["status"] in ("DRAFT", "SENT", "PARTIAL")
        ]

    def create_po_from_suggestions(
        self, selected_items: Sequence[PurchaseOrderSelection], user: User | str
    ) -> list[str]:
        """Create one audited DRAFT order per supplier in a single transaction."""
        if not selected_items:
            raise ValueError("Select at least one purchase order item.")
        created_by = user.user_id if isinstance(user, User) else str(user)
        if not created_by.strip():
            raise ValueError("A user is required to create a purchase order.")

        catalog_ids = {row["med_id"] for row in self.repository.medicine_catalog()}
        supplier_ids = {
            row["supplier_id"] for row in self.repository.suppliers(active_only=True)
        }
        grouped: dict[str, list[dict[str, int | str]]] = {}
        seen: set[tuple[str, str]] = set()
        for item in selected_items:
            if not isinstance(item, PurchaseOrderSelection):
                raise TypeError("Purchase order selections must use PurchaseOrderSelection.")
            if item.medicine_id not in catalog_ids:
                raise ValueError(f"Medicine {item.medicine_id} no longer exists.")
            if item.supplier_id not in supplier_ids:
                raise ValueError(f"Supplier {item.supplier_id} is inactive or no longer exists.")
            if (
                isinstance(item.qty_packs, bool)
                or not isinstance(item.qty_packs, int)
                or isinstance(item.expected_price_paisa, bool)
                or not isinstance(item.expected_price_paisa, int)
                or item.qty_packs <= 0
                or item.expected_price_paisa < 0
            ):
                raise ValueError("Order packs must be positive and price cannot be negative.")
            settings = self.repository.reorder_settings_for(item.medicine_id)
            minimum_packs = settings["min_order_packs"] if settings else 1
            if item.qty_packs < minimum_packs:
                raise ValueError(
                    f"{item.medicine_id} requires a minimum order of {minimum_packs} pack(s)."
                )
            key = (item.supplier_id, item.medicine_id)
            if key in seen:
                raise ValueError("A medicine can only appear once per supplier in an order.")
            seen.add(key)
            grouped.setdefault(item.supplier_id, []).append(
                {
                    "medicine_id": item.medicine_id,
                    "qty_packs": item.qty_packs,
                    "expected_price_paisa": item.expected_price_paisa,
                }
            )

        order_ids = [f"PO-{uuid.uuid4().hex[:12].upper()}" for _ in grouped]
        with self.repository.database.transaction() as connection:
            for po_id, (supplier_id, items) in zip(order_ids, grouped.items()):
                self.repository.create_purchase_order(
                    connection, po_id, supplier_id, created_by, items
                )
        return order_ids

    def update_status(self, po_id: str, status: str, user: User | str) -> None:
        """Apply a valid purchase order status transition and audit it."""
        new_status = status.strip().upper()
        if new_status not in self._STATUS_TRANSITIONS:
            raise ValueError("Unsupported purchase order status.")
        user_id = user.user_id if isinstance(user, User) else str(user)
        with self.repository.database.transaction() as connection:
            order = self.repository.purchase_order_for_receipt(po_id, connection)
            if order is None:
                raise ValueError("Purchase order not found.")
            if new_status == order["status"]:
                return
            if new_status not in self._STATUS_TRANSITIONS[order["status"]]:
                raise ValueError(
                    f"Purchase order cannot move from {order['status']} to {new_status}."
                )
            self.repository.update_purchase_order_status(
                connection, po_id, new_status, user_id
            )

    def generate_po_text(self, po_id: str) -> str:
        """Render a concise WhatsApp-ready purchase order message."""
        order = self._get_order(po_id)
        lines = [
            f"Purchase Order {order['id']}",
            f"Supplier: {order['supplier_name']}",
            f"Status: {order['status']}",
            "",
        ]
        total_paisa = 0
        for item in order["items"]:
            line_total = item["qty_packs"] * item["expected_price_paisa"]
            total_paisa += line_total
            lines.append(
                f"- {item['medicine_name']}: {item['qty_packs']} pack(s) "
                f"@ {self._format_paisa(item['expected_price_paisa'])} "
                f"= {self._format_paisa(line_total)}"
            )
        lines.extend(("", f"Estimated total: {self._format_paisa(total_paisa)}"))
        return "\n".join(lines)

    def generate_po_pdf(self, po_id: str) -> bytes:
        """Generate a downloadable purchase order PDF using ReportLab."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        order = self._get_order(po_id)
        output = BytesIO()
        document = SimpleDocTemplate(
            output, pagesize=A4, rightMargin=18 * mm, leftMargin=18 * mm,
            topMargin=18 * mm, bottomMargin=18 * mm,
        )
        styles = getSampleStyleSheet()
        content = [
            Paragraph(f"Purchase Order {escape(order['id'])}", styles["Title"]),
            Paragraph(f"Supplier: {escape(order['supplier_name'])}", styles["Normal"]),
            Paragraph(f"Status: {order['status']}", styles["Normal"]),
            Spacer(1, 8 * mm),
        ]
        table_data = [["Medicine", "Packs", "Price / pack", "Line total"]]
        total_paisa = 0
        for item in order["items"]:
            line_total = item["qty_packs"] * item["expected_price_paisa"]
            total_paisa += line_total
            table_data.append(
                [
                    Paragraph(escape(item["medicine_name"]), styles["Normal"]),
                    str(item["qty_packs"]),
                    self._format_paisa(item["expected_price_paisa"]),
                    self._format_paisa(line_total),
                ]
            )
        table_data.append(["", "", "Estimated total", self._format_paisa(total_paisa)])
        table = Table(table_data, repeatRows=1, hAlign="LEFT")
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183B56")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B8C7D1")),
                    ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTNAME", (2, -1), (-1, -1), "Helvetica-Bold"),
                    ("PADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        content.append(table)
        document.build(content)
        return output.getvalue()

    def get_whatsapp_link(self, po_id: str) -> str:
        """Build a wa.me share URL with the generated order text."""
        order = self._get_order(po_id)
        phone = "".join(character for character in order["supplier_phone"] if character.isdigit())
        if phone.startswith("0"):
            phone = f"92{phone[1:]}"
        recipient = phone or ""
        return f"https://wa.me/{recipient}?text={quote(self.generate_po_text(po_id))}"

    def _get_order(self, po_id: str) -> dict:
        order = self.repository.purchase_order_details(po_id)
        if order is None:
            raise ValueError("Purchase order not found.")
        return order

    @staticmethod
    def _format_paisa(amount: int) -> str:
        rupees, paisa = divmod(amount, 100)
        return f"PKR {rupees:,}.{paisa:02d}"
