from __future__ import annotations

import csv
import io
import os

import streamlit as st

from ui.common import admin_only, repository


admin_only()
repo = repository()
st.title("Compliance reports", icon=":material/fact_check:")
st.caption("Controlled dispensing records and administrator-visible audit events.")

license_number = os.getenv("PHARMACY_LICENSE_NUMBER", "")
ntn = os.getenv("PHARMACY_NTN", "")
st.info(
    f"Receipt configuration · Pharmacy license: {license_number or 'not configured'} · "
    f"NTN: {ntn or 'not configured'}"
)
st.warning(
    "FBR POS invoicing and QR generation require an authorized FBR provider integration. "
    "This prototype deliberately does not fabricate an FBR invoice number or QR payload."
)

register = repo.controlled_register(limit=1000)
st.subheader("Controlled drug register")
st.caption("One record is written atomically with every controlled-medicine sale.")
if register:
    columns = [
        "dispensed_at",
        "invoice_id",
        "medicine",
        "drug_schedule",
        "batch_no",
        "expiry_date",
        "dispensed_base_units",
        "patient_name",
        "patient_cnic_phone",
        "doctor_pmdc",
        "cashier",
    ]
    st.dataframe(
        [{key: row[key] for key in columns} for row in register],
        hide_index=True,
        alt="Controlled medicine dispensing register",
    )
    csv_buffer = io.StringIO()
    writer = csv.DictWriter(csv_buffer, fieldnames=columns)
    writer.writeheader()
    writer.writerows({key: row[key] for key in columns} for row in register)
    st.download_button(
        "Download controlled drug register (CSV)",
        data=csv_buffer.getvalue(),
        file_name="controlled-drug-register.csv",
        mime="text/csv",
        icon=":material/download:",
    )
else:
    st.info("No controlled drug dispensings have been recorded.")

st.divider()
st.subheader("Audit log")
logs = repo.list_audit_logs(limit=1000)
if logs:
    actions = sorted({row["action"] for row in logs})
    selected_actions = st.multiselect("Filter actions", actions, default=actions)
    filtered = [row for row in logs if row["action"] in selected_actions]
    st.dataframe(
        [
            {
                "Time": row["created_at"],
                "User": row["username"] or "System",
                "Action": row["action"],
                "Entity": f"{row['entity_type']} · {row['entity_id']}",
                "Details": row["details_json"],
            }
            for row in filtered
        ],
        hide_index=True,
        alt="Administrator audit history of sales, discounts, voids, and stock edits",
    )
else:
    st.info("Audit events will appear here as transactions are recorded.")
