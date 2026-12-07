from __future__ import annotations

import uuid
from datetime import date

import streamlit as st

from models.medicine import Medicine
from services.excel_service import ExcelService
from services.inventory_service import InventoryService
from ui.common import admin_only, repository
from utils.formatting import money


user = admin_only()
repo = repository()
inventory = InventoryService(repository=repo)
st.title("Inventory", icon=":material/inventory_2:")
st.caption("Manage product records, batch-level stock, expiry exposure, and accountable adjustments.")

with st.expander("Register a medicine product", expanded=False):
    with st.form("new_product"):
        name = st.text_input("Brand / product name")
        generic_salt = st.text_input("Generic salt")
        manufacturer = st.text_input("Manufacturer")
        barcode = st.text_input("Barcode (optional)")
        schedule = st.selectbox(
            "Drug schedule",
            ["OTC", "Rx", "Controlled-Schedule-B", "Controlled-Schedule-G"],
        )
        unit_cols = st.columns(3)
        units_per_strip = unit_cols[0].number_input(
            "Tablets per strip", min_value=1, value=10, step=1
        )
        strips_per_box = unit_cols[1].number_input(
            "Strips per box", min_value=1, value=10, step=1
        )
        reorder_level = unit_cols[2].number_input(
            "Reorder level (base units)", min_value=0, value=10, step=1
        )
        product_submitted = st.form_submit_button("Save product", type="primary")
    if product_submitted:
        if not name.strip():
            st.error("Product name is required.")
        elif schedule != "OTC" and not generic_salt.strip():
            st.error("Generic salt is required for prescription and controlled medicines.")
        else:
            try:
                inventory.add_product(
                    med_id=f"MED-{uuid.uuid4().hex[:12].upper()}",
                    name=name,
                    generic_salt=generic_salt,
                    manufacturer=manufacturer,
                    barcode=barcode,
                    drug_schedule=schedule,
                    units_per_strip=int(units_per_strip),
                    strips_per_box=int(strips_per_box),
                    reorder_level=int(reorder_level),
                )
                st.success("Product registered. Receive stock through procurement.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))

st.subheader("Batch inventory")
search = st.text_input("Filter inventory", type="search", key="inventory_filter")
rows = [
    {
        "Medicine": med.name,
        "Salt": med.generic_salt,
        "Manufacturer": med.manufacturer,
        "Schedule": med.drug_schedule,
        "Barcode": med.barcode,
        "Batch": med.batch_no,
        "Expiry": med.expiry_date.isoformat(),
        "Base units": med.stock,
        "Bonus base units": med.bonus_stock,
        "Retail / tablet": money(med.retail_price),
        "Status": (
            "Expired" if med.is_expired()
            else "Near expiry" if med.days_to_expiry() <= 30
            else "Low stock" if med.is_low_stock()
            else "Available"
        ),
    }
    for med in inventory.medicines
    if not search.strip()
    or search.casefold() in " ".join(
        (med.name, med.generic_salt, med.manufacturer, med.barcode, med.batch_no)
    ).casefold()
]
if rows:
    st.dataframe(rows, hide_index=True, alt="Pharmacy product and batch inventory")
else:
    st.info("No inventory batches match this filter.")

with st.expander("Import or export Excel inventory", expanded=False):
    template_col, export_col = st.columns(2)
    template_col.download_button(
        "Download import template",
        data=ExcelService.build_template(),
        file_name="pharmacare-import-template.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    export_col.download_button(
        "Export current inventory",
        data=ExcelService.export_inventory(inventory.medicines),
        file_name=f"pharmacare-inventory-{date.today():%Y%m%d}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        disabled=not inventory.medicines,
    )
    duplicate_mode_label = st.selectbox(
        "If an identical medicine batch is present",
        ["Skip existing batch", "Add imported quantity to existing stock"],
    )
    duplicate_mode = "merge" if duplicate_mode_label.startswith("Add") else "skip"
    upload = st.file_uploader("Upload .xlsx inventory", type=["xlsx"], key="inventory_excel_upload")
    if upload is not None:
        report = ExcelService.parse_import(
            upload.getvalue(), inventory.medicines, duplicate_mode
        )
        if report.file_error:
            st.error(report.file_error)
        else:
            st.caption(
                f"Rows: {report.total_rows} · ready: {report.importable} · "
                f"skipped: {report.count('skip')} · rejected: {len(report.errors)}"
            )
            st.dataframe(
                [
                    {
                        "Row": row.row_no,
                        "Medicine": row.name,
                        "Batch": row.batch_no,
                        "Expiry": row.expiry.isoformat(),
                        "Stock": row.stock,
                        "Action": row.action,
                    }
                    for row in report.rows[:200]
                ],
                hide_index=True,
                alt="Validated inventory import preview",
            )
            if report.errors:
                st.dataframe(
                    [
                        {"Row": issue.row_no, "Medicine": issue.name, "Problem": issue.message}
                        for issue in report.errors[:200]
                    ],
                    hide_index=True,
                    alt="Rejected inventory import rows and validation messages",
                )
            if report.importable and st.button(
                f"Import {report.importable} batch rows", type="primary", key="confirm_inventory_import"
            ):
                try:
                    counts = repo.import_inventory_rows(report.rows, user.user_id, duplicate_mode)
                    st.success(
                        f"Import complete: {counts['added']} batches added and "
                        f"{counts['merged']} batch quantities merged."
                    )
                    st.rerun()
                except ValueError as error:
                    st.error(f"Import failed; no rows were changed: {error}")

st.subheader("Expiry and replenishment alerts")
alert_cols = st.columns(3)
alert_cols[0].metric("Expired batches", len(inventory.get_expired_batches()))
alert_cols[1].metric("Expiring within 30 days", len(inventory.get_near_expiry_alerts(30)))
alert_cols[2].metric("Low-stock batches", len(inventory.get_low_stock_alerts()))

with st.expander("Record a manual stock adjustment", expanded=False):
    batches = {
        f"{med.name} · Batch {med.batch_no} · Current {med.stock} base units": med
        for med in inventory.medicines
    }
    if not batches:
        st.info("Receive a batch before adjusting stock.")
    else:
        chosen = st.selectbox("Batch", list(batches), key="adjust_batch")
        med: Medicine = batches[chosen]
        with st.form("manual_adjustment"):
            new_stock = st.number_input(
                "Correct base-unit quantity",
                min_value=0,
                value=med.stock,
                step=1,
                key="adjust_quantity",
            )
            reason = st.text_input("Reason (required)")
            adjustment_submitted = st.form_submit_button("Save audited adjustment")
        if adjustment_submitted:
            try:
                inventory.adjust_stock(med.batch_id, int(new_stock), user.user_id, reason)
                st.success(f"Stock for batch {med.batch_no} updated.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))
