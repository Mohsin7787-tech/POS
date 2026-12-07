from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from models.interaction import Severity
from services.interaction_service import InteractionService
from ui.common import admin_only, repository


user = admin_only()
repo = repository()
interactions = InteractionService(repo)

st.title("Drug interaction reference", icon=":material/medication_liquid:")
st.caption("Decision-support only. Pharmacist must verify.")
st.warning(
    "Only enter interaction data reviewed by an authorized clinical source. "
    "The bundled DEMO rows are placeholders and must not be used for clinical decisions."
)

records = interactions.list_interactions()
record_by_id = {row["id"]: row for row in records}
record_ids = ["NEW", *record_by_id]
selected_id = st.selectbox(
    "Interaction record",
    record_ids,
    format_func=lambda key: "Add new interaction" if key == "NEW" else (
        f"{record_by_id[key]['salt_a']} + {record_by_id[key]['salt_b']} "
        f"· {record_by_id[key]['severity']}"
    ),
)
selected = record_by_id.get(selected_id, {})
with st.form("interaction_editor_form"):
    salt_cols = st.columns(2)
    salt_a = salt_cols[0].text_input("Salt A", value=selected.get("salt_a", ""))
    salt_b = salt_cols[1].text_input("Salt B", value=selected.get("salt_b", ""))
    severity = st.selectbox(
        "Severity",
        [item.value for item in Severity],
        index=(
            [item.value for item in Severity].index(selected["severity"])
            if selected.get("severity") in [item.value for item in Severity]
            else 0
        ),
    )
    description = st.text_area("Description", value=selected.get("description", ""))
    recommendation = st.text_area(
        "Recommendation", value=selected.get("recommendation", "")
    )
    source = st.text_input("Source", value=selected.get("source", ""))
    saved = st.form_submit_button("Save reviewed interaction")
if saved:
    try:
        interaction_id = interactions.save_interaction(
            salt_a=salt_a,
            salt_b=salt_b,
            severity=severity,
            description=description,
            recommendation=recommendation,
            source=source,
            reviewed_by=user.user_id,
            interaction_id=None if selected_id == "NEW" else selected_id,
        )
        st.success(f"Interaction {interaction_id} saved.")
        st.rerun()
    except (ValueError, PermissionError) as error:
        st.error(str(error))

st.subheader("Import CSV or Excel")
upload = st.file_uploader(
    "Upload reviewed interaction records",
    type=["csv", "xlsx"],
    key="interaction_import",
)
required_columns = (
    "salt_a", "salt_b", "severity", "description", "recommendation", "source"
)
if upload is not None:
    try:
        if Path(upload.name).suffix.casefold() == ".csv":
            imported_frame = pd.read_csv(upload)
        else:
            imported_frame = pd.read_excel(upload)
        imported_frame.columns = [str(column).strip().casefold() for column in imported_frame.columns]
        missing_columns = set(required_columns) - set(imported_frame.columns)
        if missing_columns:
            st.error(f"Missing columns: {', '.join(sorted(missing_columns))}.")
        else:
            imported_frame = imported_frame[list(required_columns)].fillna("")
            st.dataframe(
                imported_frame,
                hide_index=True,
                alt="Preview of interaction reference rows before import",
            )
            if st.button("Validate and import records", type="primary"):
                try:
                    rows = [
                        {key: str(value).strip() for key, value in row.items()}
                        for row in imported_frame.to_dict("records")
                    ]
                    count = interactions.bulk_import_interactions(rows, user.user_id)
                    st.success(f"Imported {count} interaction record(s).")
                    st.rerun()
                except (ValueError, PermissionError) as error:
                    st.error(str(error))
    except (ValueError, OSError, ImportError) as error:
        st.error(f"Could not read interaction file: {error}")

st.subheader("Current reference")
if records:
    st.dataframe(
        [
            {
                "Salt A": row["salt_a"],
                "Salt B": row["salt_b"],
                "Severity": row["severity"],
                "Description": row["description"],
                "Recommendation": row["recommendation"],
                "Source": row["source"],
                "Reviewed": row["reviewed_at"],
            }
            for row in records
        ],
        hide_index=True,
        alt="Pharmacist-reviewed drug interaction reference",
    )
else:
    st.info("No interaction records are configured.")
