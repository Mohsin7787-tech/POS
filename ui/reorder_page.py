from __future__ import annotations

import pandas as pd
import streamlit as st

from models.reorder import PurchaseOrderSelection, ReorderSettings
from services.purchase_order_service import PurchaseOrderService
from services.reorder_service import ReorderService
from ui.common import admin_only, repository
from utils.formatting import money_paisa


user = admin_only()
repo = repository()
reorder = ReorderService(repo)
purchase_orders = PurchaseOrderService(repo)

st.title("Smart reorder and purchase orders", icon=":material/rebase_edit:")
st.caption(
    "Recommendations use a seven-day review cadence and existing medicine low-stock levels. "
    "Sales velocity cannot exclude stockout days because daily stock history is not currently recorded."
)

suggestions = reorder.get_suggestions()
if suggestions:
    editor_rows = []
    for suggestion in suggestions:
        supplier = suggestion.supplier
        editor_rows.append(
            {
                "Select": False,
                "Medicine": suggestion.medicine.name,
                "Medicine ID": suggestion.medicine.med_id,
                "Current stock": suggestion.current_stock,
                "Sellable stock": suggestion.sellable_stock,
                "Avg daily sales": float(suggestion.avg_daily_sales),
                "Reorder point": float(suggestion.reorder_point),
                "Suggested qty (base)": suggestion.suggested_qty_base,
                "Order packs": suggestion.suggested_packs,
                "Supplier": supplier.name if supplier else "Not assigned",
                "Supplier ID": supplier.supplier_id if supplier else "",
                "Estimated cost": money_paisa(suggestion.estimated_cost_paisa),
                "Reason": suggestion.reason,
            }
        )
    editor_rows.sort(key=lambda row: (row["Supplier"].casefold(), row["Medicine"].casefold()))
    initial = pd.DataFrame(editor_rows)
    edited = st.data_editor(
        initial,
        hide_index=True,
        key="smart_reorder_editor",
        alt="Reorder suggestions with editable order packs and supplier assignment",
        column_config={
            "Select": st.column_config.CheckboxColumn("Select"),
            "Medicine ID": st.column_config.TextColumn("Medicine ID", disabled=True),
            "Current stock": st.column_config.NumberColumn("Current stock", disabled=True),
            "Sellable stock": st.column_config.NumberColumn("Sellable stock", disabled=True),
            "Avg daily sales": st.column_config.NumberColumn("Avg daily sales", disabled=True),
            "Reorder point": st.column_config.NumberColumn("Reorder point", disabled=True),
            "Suggested qty (base)": st.column_config.NumberColumn(
                "Suggested qty (base)", disabled=True
            ),
            "Order packs": st.column_config.NumberColumn(
                "Order packs", min_value=0, step=1
            ),
            "Supplier": st.column_config.TextColumn("Supplier", disabled=True),
            "Supplier ID": st.column_config.TextColumn("Supplier ID", disabled=True),
            "Estimated cost": st.column_config.TextColumn("Estimated cost", disabled=True),
            "Reason": st.column_config.TextColumn("Reason", disabled=True),
        },
    )
    if st.button("Create PO", type="primary"):
        selected = []
        for row in edited.to_dict("records"):
            if not row["Select"]:
                continue
            supplier_id = row["Supplier ID"]
            if not supplier_id:
                st.error(f"Assign a preferred supplier before ordering {row['Medicine']}.")
                continue
            if int(row["Order packs"]) < 1:
                st.error(f"Enter at least one pack for {row['Medicine']}.")
                continue
            suggestion = next(
                item for item in suggestions
                if item.medicine.med_id == row["Medicine ID"]
            )
            expected_price = (
                suggestion.estimated_cost_paisa // suggestion.suggested_packs
                if suggestion.suggested_packs
                else 0
            )
            selected.append(
                PurchaseOrderSelection(
                    medicine_id=row["Medicine ID"],
                    supplier_id=supplier_id,
                    qty_packs=int(row["Order packs"]),
                    expected_price_paisa=expected_price,
                )
            )
        if selected:
            try:
                created_ids = purchase_orders.create_po_from_suggestions(selected, user)
                st.success(f"Created draft purchase orders: {', '.join(created_ids)}.")
                st.session_state.pop("smart_reorder_editor", None)
                st.rerun()
            except (ValueError, TypeError) as error:
                st.error(str(error))
        else:
            st.error("Select at least one medicine with an assigned supplier.")
else:
    st.info("No medicines currently meet the reorder conditions.")

st.divider()
st.subheader("Reorder settings")
catalog = reorder.list_medicines()
suppliers = reorder.list_suppliers()
if catalog:
    medicine_ids = [item["med_id"] for item in catalog]
    medicine_names = {item["med_id"]: item["name"] for item in catalog}
    supplier_names = {item["supplier_id"]: item["name"] for item in suppliers}
    medicine_id = st.selectbox(
        "Medicine",
        medicine_ids,
        format_func=lambda key: f"{medicine_names[key]} · {key}",
    )
    current_settings = reorder.get_settings(medicine_id)
    with st.form("reorder_settings_form"):
        setting_cols = st.columns(3)
        lead_time = setting_cols[0].number_input(
            "Lead time (days)", min_value=0, step=1, value=current_settings.lead_time_days
        )
        safety_days = setting_cols[1].number_input(
            "Safety cover (days)", min_value=0, step=1, value=current_settings.safety_days
        )
        minimum_packs = setting_cols[2].number_input(
            "Minimum order (packs)",
            min_value=1,
            step=1,
            value=current_settings.min_order_packs,
        )
        supplier_options = [None, *supplier_names]
        preferred_supplier = st.selectbox(
            "Preferred supplier",
            supplier_options,
            index=(
                supplier_options.index(current_settings.preferred_supplier_id)
                if current_settings.preferred_supplier_id in supplier_options
                else 0
            ),
            format_func=lambda key: "Use latest supplier" if key is None else (
                f"{supplier_names[key]} · {key}"
            ),
        )
        saved = st.form_submit_button("Save reorder settings")
    if saved:
        try:
            reorder.save_settings(
                ReorderSettings(
                    medicine_id=medicine_id,
                    lead_time_days=int(lead_time),
                    safety_days=int(safety_days),
                    min_order_packs=int(minimum_packs),
                    preferred_supplier_id=preferred_supplier,
                ),
                user.user_id,
            )
            st.success("Reorder settings saved.")
            st.session_state.pop("smart_reorder_editor", None)
            st.rerun()
        except ValueError as error:
            st.error(str(error))
else:
    st.info("Register a medicine before configuring reorder settings.")

st.divider()
st.subheader("Purchase orders")
status_filter = st.selectbox(
    "Status filter", ["ALL", "DRAFT", "SENT", "PARTIAL", "RECEIVED", "CANCELLED"]
)
orders = purchase_orders.list_orders(None if status_filter == "ALL" else status_filter)
if orders:
    st.dataframe(
        [
            {
                "PO": row["id"],
                "Supplier": row["supplier_name"],
                "Status": row["status"],
                "Created": row["created_at"],
                "Items": row["item_count"],
            }
            for row in orders
        ],
        hide_index=True,
        alt="Purchase orders filtered by status",
    )
    selected_po_id = st.selectbox(
        "Purchase order",
        [row["id"] for row in orders],
        format_func=lambda key: next(
            f"{row['id']} · {row['supplier_name']} · {row['status']}"
            for row in orders if row["id"] == key
        ),
    )
    selected_po = next(row for row in orders if row["id"] == selected_po_id)
    po_cols = st.columns([1, 1, 2])
    pdf_data = purchase_orders.generate_po_pdf(selected_po_id)
    po_cols[0].download_button(
        "Download PDF",
        data=pdf_data,
        file_name=f"{selected_po_id}.pdf",
        mime="application/pdf",
    )
    po_cols[1].link_button(
        "Share on WhatsApp", purchase_orders.get_whatsapp_link(selected_po_id)
    )
    transitions = {
        "DRAFT": ["SENT", "CANCELLED"],
        "SENT": ["CANCELLED"],
        "PARTIAL": ["CANCELLED"],
    }
    if transitions.get(selected_po["status"]):
        next_status = po_cols[2].selectbox(
            "Update status", transitions[selected_po["status"]], key="po_next_status"
        )
        if po_cols[2].button("Update status", key="po_update_button"):
            try:
                purchase_orders.update_status(selected_po_id, next_status, user)
                st.success(f"Purchase order updated to {next_status}.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))
else:
    st.info("No purchase orders match this status.")
