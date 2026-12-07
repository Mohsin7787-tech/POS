import pandas as pd
import streamlit as st

from ui.common import admin_only, repository
from utils.formatting import money_paisa


admin_only()
repo = repository()
analytics = repo.sales_analytics()
invoices = analytics["invoices"]
items = analytics["top_items"]

st.title("Sales analytics", icon=":material/bar_chart:")
st.caption("Net values exclude voids and reflect invoice returns recorded in SQLite.")
if not invoices:
    st.info("Completed sales will appear here after the first checkout.")
else:
    revenue_paisa = sum(row["net_total_paisa"] for row in invoices)
    tax_paisa = sum(row["tax_paisa"] for row in invoices)
    st_cols = st.columns(4)
    st_cols[0].metric("Invoices", len(invoices))
    st_cols[1].metric("Net revenue", money_paisa(revenue_paisa))
    st_cols[2].metric("Tax charged", money_paisa(tax_paisa))
    st_cols[3].metric("Average invoice", money_paisa(round(revenue_paisa / len(invoices))))

    if items:
        frame = pd.DataFrame(items)
        frame["Revenue"] = frame["revenue_paisa"] / 100
        frame["Units"] = frame["units"]
        st.subheader("Top products by net revenue")
        st.bar_chart(
            frame.set_index("name")["Revenue"],
            x_label="Medicine",
            y_label="Revenue (PKR)",
            alt="Net revenue by top-selling medicine",
        )
        st.dataframe(
            [
                {
                    "Medicine": item["name"],
                    "Net revenue": money_paisa(item["revenue_paisa"]),
                    "Cost of units sold": money_paisa(item["cost_paisa"]),
                    "Gross margin": money_paisa(item["revenue_paisa"] - item["cost_paisa"]),
                    "Net base units": item["units"],
                }
                for item in items
            ],
            hide_index=True,
            alt="Net revenue, cost, and margin by medicine",
        )

    st.subheader("Recent invoice ledger")
    st.dataframe(
        [
            {
                "Invoice": row["invoice_id"],
                "Timestamp": row["timestamp"],
                "Status": row["status"],
                "Net total": money_paisa(row["net_total_paisa"]),
                "Tax": money_paisa(row["tax_paisa"]),
            }
            for row in invoices
        ],
        hide_index=True,
        alt="Recent completed, net-of-returns invoice ledger",
    )
