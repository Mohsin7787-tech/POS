import streamlit as st

from models.user import Admin
from services.billing_service import BillingService, PAYMENT_METHODS
from ui.common import current_user, repository
from utils.formatting import money, money_paisa


user = current_user()
repo = repository()
billing = BillingService(repo)
st.title("Customer returns", icon=":material/assignment_return:")
st.caption("All returned quantities are restored to the exact batch on the original invoice.")

with st.form("invoice_lookup"):
    invoice_id = st.text_input("Original invoice ID")
    lookup_submitted = st.form_submit_button("Find invoice", icon=":material/search:")
if lookup_submitted:
    st.session_state.return_invoice_id = invoice_id.strip()

active_invoice_id = st.session_state.get("return_invoice_id", "")
if active_invoice_id:
    invoice, items = repo.invoice_items(active_invoice_id)
    if invoice is None:
        st.error("Invoice not found.")
        st.session_state.return_invoice_id = ""
    else:
        st.subheader(f"Invoice {invoice['invoice_id']}")
        st.caption(
            f"{invoice['timestamp']} · cashier {invoice['cashier']} · "
            f"status {invoice['status']} · original total {money_paisa(invoice['total_paisa'])}"
        )
        st.dataframe(
            [
                {
                    "Medicine": item["name"],
                    "Batch": item["batch_no"],
                    "Expiry": item["expiry_date"],
                    "Sold": f"{item['quantity']} {item['selling_unit']} ({item['base_quantity']} base units)",
                    "Returned": item["returned_base_units"],
                    "Remaining": item["returnable_base_units"],
                    "Remaining refundable": money_paisa(item["returnable_refund_paisa"]),
                }
                for item in items
            ],
            hide_index=True,
            alt="Original invoice items and unreturned quantities",
        )
        returnable_items = [item for item in items if item["returnable_base_units"] > 0]
        if returnable_items and invoice["status"] not in ("voided", "returned"):
            choices = {
                f"{item['name']} · Batch {item['batch_no']} · "
                f"{item['returnable_base_units']} base units available": item
                for item in returnable_items
            }
            chosen = st.selectbox("Item to return", list(choices), key="return_item_choice")
            item = choices[chosen]
            with st.form("return_item_form"):
                quantity = st.number_input(
                    "Quantity to return (base units / tablets)",
                    min_value=1,
                    max_value=item["returnable_base_units"],
                    value=1,
                    step=1,
                )
                refund_method = st.selectbox("Refund method", PAYMENT_METHODS)
                reason = st.text_input("Return reason")
                return_submitted = st.form_submit_button("Process return", type="primary")
            if return_submitted:
                try:
                    result = billing.process_customer_return(
                        invoice_id=active_invoice_id,
                        user=user,
                        item_quantities={item["sales_item_id"]: int(quantity)},
                        refund_method=refund_method,
                        reason=reason,
                    )
                    st.success(f"Return {result['return_id']} processed · refund {money(result['refund'])}.")
                    st.rerun()
                except (ValueError, PermissionError) as error:
                    st.error(str(error))
        elif invoice["status"] in ("voided", "returned"):
            st.info("This invoice is voided or fully returned.")
        else:
            st.info("There are no remaining units to return.")

        if isinstance(user, Admin) and invoice["status"] not in ("voided", "returned", "partially_returned"):
            with st.expander("Void this bill (administrator)", expanded=False):
                with st.form("void_invoice_form"):
                    void_reason = st.text_input("Reason for void")
                    void_confirm = st.checkbox("Confirm full stock restoration and payment reversal")
                    void_submitted = st.form_submit_button("Void invoice", type="primary")
                if void_submitted:
                    if not void_confirm:
                        st.error("Confirm the void before proceeding.")
                    else:
                        try:
                            billing.void_invoice(active_invoice_id, user, void_reason)
                            st.success("Invoice voided and recorded in the audit log.")
                            st.rerun()
                        except (ValueError, PermissionError) as error:
                            st.error(str(error))
