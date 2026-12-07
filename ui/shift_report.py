import streamlit as st

from services.billing_service import BillingService
from ui.common import current_user, repository
from utils.formatting import money_paisa


user = current_user()
repo = repository()
billing = BillingService(repo)
st.title("Shift report", icon=":material/point_of_sale:")
st.caption("Cash-drawer reconciliation includes the opening float, tenders, and refunds.")

shift = repo.get_open_shift(user.user_id)
if shift:
    summary = repo.shift_summary(shift["shift_id"])
    st.subheader(f"Open shift · {shift['shift_id']}")
    st.metric("Opening float", money_paisa(shift["opening_cash_paisa"]))
    methods = sorted(set(summary["sales_by_method"]) | set(summary["refunds_by_method"]))
    st.dataframe(
        [
            {
                "Payment mode": method,
                "Sales": money_paisa(summary["sales_by_method"].get(method, 0)),
                "Refunds": money_paisa(summary["refunds_by_method"].get(method, 0)),
                "Net": money_paisa(
                    summary["sales_by_method"].get(method, 0)
                    - summary["refunds_by_method"].get(method, 0)
                ),
            }
            for method in methods
        ],
        hide_index=True,
        alt="Sales and refunds by payment method for this shift",
    )
    st.metric("Expected cash in drawer", money_paisa(summary["expected_cash_paisa"]))
    with st.form("close_shift_form"):
        counted = st.number_input("Counted drawer cash (PKR)", min_value=0.0, step=500.0)
        close_submitted = st.form_submit_button("Close shift and create Z-report", type="primary")
    if close_submitted:
        try:
            closed = billing.close_shift(user, shift["shift_id"], counted)
            st.success(
                f"Shift closed. Cash variance: {money_paisa(closed['variance_paisa'])}."
            )
            st.rerun()
        except ValueError as error:
            st.error(str(error))
else:
    st.info("There is no open shift for your account. Open one from Point of sale.")

history = repo.shift_history(user.user_id)
if history:
    st.subheader("Recent shifts")
    st.dataframe(
        [
            {
                "Shift": row["shift_id"],
                "Opened": row["opened_at"],
                "Closed": row["closed_at"] or "Open",
                "Status": row["status"],
                "Expected cash": (
                    money_paisa(row["expected_cash_paisa"])
                    if row["expected_cash_paisa"] is not None else "—"
                ),
                "Counted cash": (
                    money_paisa(row["counted_cash_paisa"])
                    if row["counted_cash_paisa"] is not None else "—"
                ),
                "Variance": (
                    money_paisa(row["variance_paisa"])
                    if row["variance_paisa"] is not None else "—"
                ),
            }
            for row in history
        ],
        hide_index=True,
        alt="Recent cashier shifts and closing variances",
    )

