from __future__ import annotations

import html
import os
from decimal import Decimal
from typing import Any


def money(value: Decimal | float | int) -> str:
    return f"PKR {Decimal(str(value)):,.2f}"


def money_paisa(value: int) -> str:
    return f"PKR {value / 100:,.2f}"


def receipt_html(invoice: dict[str, Any], items: list[dict[str, Any]]) -> str:
    license_number = html.escape(os.getenv("PHARMACY_LICENSE_NUMBER", "Not configured"))
    ntn = html.escape(os.getenv("PHARMACY_NTN", "Not configured"))
    fbr_number = html.escape(invoice.get("fbr_pos_invoice") or "Not integrated")
    item_markup = []
    for item in items:
        item_markup.append(
            "<section class='item'>"
            f"<strong>{html.escape(item['name'])}</strong><br>"
            f"<span>Batch {html.escape(item['batch_no'])} · Exp {html.escape(item['expiry_date'])}</span><br>"
            f"<span>{item['quantity']} {html.escape(item['selling_unit'])} · "
            f"{money_paisa(item['total_paisa'])}</span>"
            f"<small>Tax: {money_paisa(item['tax_paisa'])}</small>"
            "</section>"
        )
    date_text = html.escape(str(invoice["timestamp"]))
    total = money_paisa(invoice["total_paisa"])
    tax = money_paisa(invoice["tax_paisa"])
    subtotal = money_paisa(invoice["subtotal_paisa"])
    discount = money_paisa(invoice["discount_paisa"])
    qr_state = (
        f"FBR QR payload: {html.escape(invoice['fbr_qr_payload'])}"
        if invoice.get("fbr_qr_payload")
        else "FBR QR unavailable — connect an authorized FBR POS integration."
    )
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Receipt {html.escape(invoice['invoice_id'])}</title>
<style>
@page {{ size: 80mm auto; margin: 3mm; }}
body {{ width: 74mm; margin: 0 auto; color: #111; font: 12px/1.35 ui-monospace, Consolas, monospace; }}
h1 {{ text-align: center; font-size: 16px; margin: 4px 0; }}
.center {{ text-align: center; }} .rule {{ border-top: 1px dashed #555; margin: 7px 0; }}
.row {{ display: flex; justify-content: space-between; gap: 8px; }}
.item {{ margin: 7px 0; }} .item span, small {{ display: block; }}
.fbr {{ border: 1px dashed #555; padding: 6px; margin-top: 8px; overflow-wrap: anywhere; }}
</style><body>
<h1>PHARMACY RECEIPT</h1>
<div class="center">License: {license_number}<br>NTN: {ntn}</div><div class="rule"></div>
<div class="row"><span>Invoice</span><span>{html.escape(invoice['invoice_id'])}</span></div>
<div class="row"><span>Date</span><span>{date_text}</span></div>
<div class="row"><span>Cashier</span><span>{html.escape(invoice.get('cashier', ''))}</span></div>
<div class="rule"></div>{''.join(item_markup)}<div class="rule"></div>
<div class="row"><span>Subtotal</span><span>{subtotal}</span></div>
<div class="row"><span>Discount</span><span>-{discount}</span></div>
<div class="row"><span>Tax</span><span>{tax}</span></div>
<div class="row"><strong>Total</strong><strong>{total}</strong></div>
<div class="rule"></div><div class="fbr">
FBR POS invoice: {fbr_number}<br>{qr_state}
</div><p class="center">Thank you</p></body></html>"""
