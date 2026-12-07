from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pandas as pd
import streamlit as st

from models.medicine import SELLING_UNITS
from models.procurement import GoodsReceiptLine
from services.procurement_service import ProcurementService
from ui.common import admin_only, repository
from utils.formatting import money, money_paisa


user = admin_only()
repo = repository()
procurement = ProcurementService(repo)
st.title("Supplier procurement", icon=":material/local_shipping:")
st.caption("Receive goods with batch/expiry traceability and maintain the supplier accounts-payable ledger.")

suppliers = repo.suppliers()
with st.expander("Add supplier", expanded=not bool(suppliers)):
    with st.form("create_supplier"):
        supplier_name = st.text_input("Supplier name")
        supplier_phone = st.text_input("Phone")
        supplier_email = st.text_input("Email")
        supplier_tax = st.text_input("Tax / NTN number")
        supplier_address = st.text_input("Address")
        supplier_submitted = st.form_submit_button("Save supplier", type="primary")
    if supplier_submitted:
        try:
            procurement.create_supplier(
                supplier_name, supplier_phone, supplier_email, supplier_tax, supplier_address
            )
            st.success("Supplier saved.")
            st.rerun()
        except ValueError as error:
            st.error(str(error))

if not suppliers:
    st.info("Add a supplier before creating a goods receipt.")
else:
    workflow = st.segmented_control(
        "Procurement workflow",
        ["Goods receipt", "Supplier payment", "Expiry return", "Ledgers"],
        default="Goods receipt",
        key="procurement_workflow",
    )
    supplier_labels = {
        f"{supplier['name']} · {supplier['phone'] or 'no phone'} · {supplier['supplier_id']}":
            supplier["supplier_id"]
        for supplier in suppliers
    }

    if workflow == "Goods receipt":
        catalog = repo.medicine_catalog()
        if not catalog:
            st.warning("Register medicine products in Inventory before receiving a GRN.")
        else:
            supplier_label = st.selectbox("Supplier", list(supplier_labels))
            selected_supplier_id = supplier_labels[supplier_label]
            open_orders = procurement.open_purchase_orders(selected_supplier_id)
            po_options = [""] + [order["id"] for order in open_orders]
            selected_po_id = st.selectbox(
                "Link to purchase order",
                po_options,
                format_func=lambda key: "No linked PO" if not key else next(
                    f"{order['id']} · {order['status']}" for order in open_orders
                    if order["id"] == key
                ),
            )
            product_labels = {
                f"{product['name']} · {product['generic_salt'] or 'salt not recorded'} · {product['med_id']}":
                    product["med_id"]
                for product in catalog
            }
            default_expiry = (date.today() + timedelta(days=365)).isoformat()
            initial_lines = pd.DataFrame(
                [
                    {
                        "Medicine": next(iter(product_labels)),
                        "Batch no": "",
                        "Expiry (YYYY-MM-DD)": default_expiry,
                        "Unit": "Box",
                        "Quantity": 1,
                        "Bonus qty": 0,
                        "TP / receiving unit": 0.0,
                        "MRP / receiving unit": 0.0,
                        "GST %": 0.0,
                    }
                ]
            )
            with st.form("grn_form"):
                invoice_number = st.text_input("Supplier invoice number")
                st.caption(
                    "Add one row per batch. Prices are per selected receiving unit; stock is converted to base units."
                )
                edited_lines = st.data_editor(
                    initial_lines,
                    num_rows="dynamic",
                    hide_index=True,
                    alt="Supplier goods receipt lines, batches, prices, and quantities",
                    key="grn_lines_editor",
                    column_config={
                        "Medicine": st.column_config.SelectboxColumn(
                            "Medicine", options=list(product_labels), required=True
                        ),
                        "Batch no": st.column_config.TextColumn("Batch no", required=True),
                        "Expiry (YYYY-MM-DD)": st.column_config.TextColumn(
                            "Expiry (YYYY-MM-DD)", required=True
                        ),
                        "Unit": st.column_config.SelectboxColumn(
                            "Unit", options=list(SELLING_UNITS), required=True
                        ),
                        "Quantity": st.column_config.NumberColumn("Quantity", min_value=1, step=1),
                        "Bonus qty": st.column_config.NumberColumn("Bonus qty", min_value=0, step=1),
                        "TP / receiving unit": st.column_config.NumberColumn(
                            "TP / receiving unit", min_value=0, step=1
                        ),
                        "MRP / receiving unit": st.column_config.NumberColumn(
                            "MRP / receiving unit", min_value=0, step=1
                        ),
                        "GST %": st.column_config.NumberColumn("GST %", min_value=0, max_value=100, step=1),
                    },
                )
                paid_amount = st.number_input("Amount paid now (PKR)", min_value=0.0, step=100.0)
                grn_submitted = st.form_submit_button(
                    "Receive goods and post supplier ledger", type="primary"
                )
            if grn_submitted:
                try:
                    lines = []
                    for _, row in edited_lines.iterrows():
                        if pd.isna(row.get("Batch no")) or not str(row.get("Batch no", "")).strip():
                            continue
                        lines.append(
                            GoodsReceiptLine(
                                med_id=product_labels[str(row["Medicine"])],
                                batch_no=str(row["Batch no"]).strip(),
                                expiry_date=date.fromisoformat(
                                    str(row["Expiry (YYYY-MM-DD)"]).strip()
                                ),
                                unit=str(row["Unit"]),
                                quantity=int(row["Quantity"]),
                                bonus_quantity=int(row["Bonus qty"]),
                                trade_price=Decimal(str(row["TP / receiving unit"])),
                                retail_price=Decimal(str(row["MRP / receiving unit"])),
                                gst_percent=Decimal(str(row["GST %"])),
                            )
                        )
                    result = procurement.receive_grn(
                        supplier_id=supplier_labels[supplier_label],
                        invoice_number=invoice_number,
                        created_by=user.user_id,
                        lines=lines,
                        paid_amount=paid_amount,
                        purchase_order_id=selected_po_id or None,
                    )
                    st.success(
                        f"Received {result['purchase_id']} · total {money(result['total'])} · "
                        f"balance {money(result['balance'])}."
                    )
                    if result["purchase_order_status"]:
                        st.info(f"Linked purchase order is now {result['purchase_order_status']}.")
                    st.rerun()
                except (ValueError, KeyError, TypeError, ArithmeticError) as error:
                    st.error(str(error))

    elif workflow == "Supplier payment":
        balances = repo.supplier_balances()
        supplier_label = st.selectbox("Supplier", list(supplier_labels), key="payment_supplier")
        selected_supplier_id = supplier_labels[supplier_label]
        balance = next(
            (row["balance_paisa"] for row in balances if row["supplier_id"] == selected_supplier_id),
            0,
        )
        st.metric("Outstanding payable", money_paisa(balance))
        with st.form("supplier_payment_form"):
            amount = st.number_input("Payment amount (PKR)", min_value=0.01, step=100.0)
            note = st.text_input("Payment reference")
            payment_submitted = st.form_submit_button("Post supplier payment", type="primary")
        if payment_submitted:
            try:
                procurement.record_supplier_payment(
                    selected_supplier_id, amount, note, created_by=user.user_id
                )
                st.success("Supplier payment posted.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))

    elif workflow == "Expiry return":
        supplier_label = st.selectbox("Supplier", list(supplier_labels), key="return_supplier")
        selected_supplier_id = supplier_labels[supplier_label]
        window_days = st.segmented_control(
            "Return window",
            [60, 90],
            default=90,
            format_func=lambda days: f"{days} days",
            key="expiry_window",
        )
        candidates = procurement.eligible_expiry_batches(selected_supplier_id, window_days)
        if not candidates:
            st.info("No supplier-linked, in-stock batches are within this expiry-return window.")
        else:
            with st.form("expiry_return_form"):
                quantities = {}
                for batch in candidates:
                    label = (
                        f"{batch['name']} · {batch['batch_no']} · expires {batch['expiry_date']} · "
                        f"{batch['stock_base_units']} base units"
                    )
                    quantities[batch["batch_id"]] = st.number_input(
                        label,
                        min_value=0,
                        max_value=batch["stock_base_units"],
                        value=0,
                        step=1,
                        key=f"expiry_qty_{batch['batch_id']}",
                    )
                reason = st.text_input("Return reason")
                return_submitted = st.form_submit_button("Create supplier expiry return note")
            if return_submitted:
                try:
                    result = procurement.return_near_expiry(
                        supplier_id=selected_supplier_id,
                        created_by=user.user_id,
                        quantities={key: int(value) for key, value in quantities.items() if value},
                        reason=reason,
                        window_days=window_days,
                    )
                    st.success(
                        f"Return note {result['return_note_id']} · supplier credit "
                        f"{money_paisa(round(result['credit'] * 100))}."
                    )
                    st.rerun()
                except ValueError as error:
                    st.error(str(error))

    elif workflow == "Ledgers":
        st.subheader("Supplier balances")
        balances = repo.supplier_balances()
        st.dataframe(
            [
                {
                    **{key: value for key, value in row.items() if key != "balance_paisa"},
                    "balance": money_paisa(row["balance_paisa"]),
                }
                for row in balances
            ],
            hide_index=True,
            alt="Supplier accounts payable balances",
        )
        st.subheader("Supplier ledger entries")
        ledger = repo.supplier_ledger()
        st.dataframe(
            [
                {
                    **{key: value for key, value in row.items() if key != "amount_paisa"},
                    "amount": money_paisa(row["amount_paisa"]),
                }
                for row in ledger
            ],
            hide_index=True,
            alt="Supplier invoice payment and return ledger",
        )
        st.subheader("Customer credit balances")
        st.dataframe(
            [
                {
                    **{key: value for key, value in row.items() if key != "balance_paisa"},
                    "balance": money_paisa(row["balance_paisa"]),
                }
                for row in repo.customer_balances()
            ],
            hide_index=True,
            alt="Customer credit account balances",
        )
