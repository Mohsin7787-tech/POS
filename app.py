"""PharmaCare Streamlit entry point and role-aware page navigation."""
import streamlit as st

from models.user import Admin
from ui.common import get_repository


st.set_page_config(
    page_title="PharmaCare | Pharmacy OS",
    page_icon=":material/medication:",
    layout="wide",
)

st.session_state.setdefault("cart", [])
st.session_state.setdefault("last_invoice_id", None)
repository = get_repository()


def sign_out() -> None:
    st.session_state.pop("user", None)
    st.session_state.cart = []
    st.session_state.last_invoice_id = None


user = st.session_state.get("user")
if user is None:
    pages = [
        st.Page(
            "ui/login.py",
            title="Sign in",
            icon=":material/lock:",
            help="Sign in to the pharmacy workspace using your assigned staff account.",
            default=True,
        )
    ]
else:
    if not isinstance(user, Admin) and user.__class__.__name__ != "Pharmacist":
        sign_out()
        st.rerun()

    st.sidebar.title("PharmaCare")
    st.sidebar.caption(f"{user.username} · {user.__class__.__name__}")
    st.sidebar.button("Sign out", icon=":material/logout:", on_click=sign_out, width="stretch")
    pages = [
        st.Page("ui/pos_terminal.py", title="Point of sale", icon=":material/point_of_sale:",
                help="Search, dispense, collect split payments, and issue a batch-traceable receipt."),
        st.Page("ui/stock_lookup.py", title="Stock lookup", icon=":material/search:",
                help="Search inventory by brand, generic salt, barcode, or batch and review substitutions."),
        st.Page("ui/returns.py", title="Customer returns", icon=":material/assignment_return:",
                help="Locate a prior invoice and process a full or partial return to its original batch."),
        st.Page("ui/shift_report.py", title="Shift report", icon=":material/point_of_sale:",
                help="Open or close a till shift and reconcile cash, sales, payment modes, and refunds."),
    ]
    if isinstance(user, Admin):
        pages.extend(
            [
                st.Page("ui/inventory.py", title="Inventory", icon=":material/inventory_2:",
                        help="Register medicine products, view stock and expiry alerts, and audit adjustments."),
                st.Page("ui/procurement.py", title="Procurement", icon=":material/local_shipping:",
                        help="Receive supplier GRNs, manage payables, and issue near-expiry supplier returns."),
                st.Page("ui/reorder_page.py", title="Smart reorder", icon=":material/rebase_edit:",
                        help="Review replenishment suggestions and create, share, and track supplier purchase orders."),
                st.Page("ui/interaction_admin.py", title="Interaction reference",
                        icon=":material/medication_liquid:",
                        help="Maintain pharmacist-reviewed drug interaction reference records."),
                st.Page("ui/compliance_reports.py", title="Compliance reports", icon=":material/fact_check:",
                        help="Print controlled-drug dispensing records and review the privileged audit log."),
                st.Page("ui/analytics.py", title="Analytics", icon=":material/bar_chart:",
                        help="Review sales, payment mix, and top-selling products from database invoices."),
            ]
        )

page = st.navigation(pages, position="sidebar")
page.run()
