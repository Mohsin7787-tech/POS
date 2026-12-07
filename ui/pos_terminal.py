from __future__ import annotations

import streamlit as st

from models.invoice import CartItem
from models.medicine import SELLING_UNITS
from models.user import Pharmacist
from services.billing_service import BillingService
from services.inventory_service import InventoryService
from services.interaction_service import InteractionService
from repositories.database import from_paisa, to_paisa
from ui.common import current_user, repository
from utils.formatting import money, money_paisa, receipt_html


user = current_user()
repo = repository()
billing = BillingService(repo)
interaction_service = InteractionService(repo)
st.title("Point of sale", icon=":material/point_of_sale:")
st.caption("FEFO batch dispensing, prescription safeguards, and split tender checkout.")
st.caption("Decision-support only. Pharmacist must verify.")

shift = repo.get_open_shift(user.user_id)
if shift is None:
    with st.container(border=True):
        st.subheader("Open cashier shift")
        with st.form("open_shift_form"):
            opening_float = st.number_input("Opening cash float (PKR)", min_value=0.0, step=500.0)
            open_submitted = st.form_submit_button("Open shift", type="primary")
        if open_submitted:
            try:
                billing.open_shift(user, opening_float)
                st.success("Shift opened.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))
    st.info("A shift must be open before a bill can be checked out.")
else:
    st.caption(f"Open shift `{shift['shift_id']}` · Float {money_paisa(shift['opening_cash_paisa'])}")

inventory = InventoryService(repository=repo)
query = st.text_input(
    "Medicine or barcode search",
    type="search",
    placeholder="Scan barcode or search brand / generic salt",
    live=True,
    key="pos_search",
)

matches = inventory.search(query, limit=50) if query.strip() else []
selected = None
if matches:
    options = {
        f"{med.name} · {med.generic_salt or 'salt not recorded'} · "
        f"{med.batch_no} · Exp {med.expiry_date} · {med.stock} base units": med
        for med in matches
    }
    selected = st.selectbox("Search results (FEFO order)", list(options), key="pos_result")
    medicine = options[selected]

    if medicine.stock == 0 or medicine.is_expired():
        st.warning(f"{medicine.name} batch {medicine.batch_no} is unavailable.")
        substitutes = inventory.generic_substitutes(medicine)
        if substitutes:
            substitute_options = {
                f"{med.name} · Batch {med.batch_no} · Exp {med.expiry_date} · {med.stock} base units": med
                for med in substitutes
            }
            chosen_substitute = st.selectbox(
                "In-stock generic substitute (confirm with patient/prescriber)",
                list(substitute_options),
                key="pos_substitute",
            )
            medicine = substitute_options[chosen_substitute]

    st.subheader(medicine.name)
    st.caption(
        f"{medicine.drug_schedule} · Salt: {medicine.generic_salt or 'not recorded'} · "
        f"{medicine.manufacturer or 'Manufacturer not recorded'} · "
        f"Batch {medicine.batch_no} expires {medicine.expiry_date}"
    )
    unit_col, quantity_col = st.columns(2)
    unit = unit_col.selectbox("Selling unit", SELLING_UNITS, key="pos_unit")
    base_per_unit = medicine.base_units_for(unit)
    available_quantity = medicine.stock // base_per_unit
    quantity = quantity_col.number_input(
        "Quantity",
        min_value=1,
        max_value=max(1, available_quantity),
        value=1,
        step=1,
        disabled=available_quantity == 0 or medicine.is_expired(),
        key="pos_quantity",
    )
    unit_price = medicine.price_for(unit)
    st.metric("Price per selected unit", money(unit_price))
    metadata = {}
    if medicine.drug_schedule.startswith("Controlled"):
        st.warning("Controlled medicine: patient and prescriber details are mandatory.")
        patient_name = st.text_input("Patient name", key="pos_controlled_patient")
        patient_cnic_phone = st.text_input("Patient CNIC or phone", key="pos_controlled_id")
        doctor_pmdc = st.text_input("Prescribing doctor's PMDC number", key="pos_controlled_doctor")
        metadata.update(
            patient_name=patient_name,
            patient_cnic_phone=patient_cnic_phone,
            doctor_pmdc=doctor_pmdc,
        )
    elif medicine.drug_schedule != "OTC":
        doctor_pmdc = st.text_input("Prescribing doctor's PMDC number", key="pos_rx_doctor")
        patient_name = st.text_input("Patient name (optional)", key="pos_rx_patient")
        metadata.update(patient_name=patient_name, doctor_pmdc=doctor_pmdc)

    add_disabled = available_quantity == 0 or medicine.is_expired()
    if st.button("Add to bill", type="primary", icon=":material/add_shopping_cart:",
                 disabled=add_disabled, key="pos_add"):
        try:
            pending = sum(
                item.base_quantity for item in st.session_state.cart
                if item.medicine.med_id == medicine.med_id and item.medicine.batch_no == medicine.batch_no
            )
            requested = int(quantity) * base_per_unit
            if pending + requested > medicine.stock:
                raise ValueError(f"Only {medicine.stock - pending} base units remain available.")
            st.session_state.cart.append(
                CartItem(
                    medicine,
                    int(quantity),
                    metadata,
                    selling_unit=unit,
                )
            )
            st.session_state["pos_interaction_override_reason"] = ""
            st.rerun()
        except (ValueError, PermissionError) as error:
            st.error(str(error))
elif query.strip():
    st.warning("No matching medicine or barcode found.")

st.divider()
st.subheader("Current bill")
cart = st.session_state.cart
customer_phone = st.text_input(
    "Customer phone (required for credit)", key="pos_customer_phone"
)
allergies = interaction_service.get_customer_allergies(customer_phone)
with st.expander("Customer allergy profile", expanded=bool(allergies)):
    if not customer_phone.strip():
        st.caption("Enter the customer's phone number to view or record allergies.")
    else:
        st.caption(f"Allergy profile keyed by phone: {customer_phone.strip()}")
        if allergies:
            for allergy in allergies:
                allergy_cols = st.columns([3, 1])
                allergy_cols[0].write(
                    f"{allergy['salt_name']}"
                    + (f" — {allergy['note']}" if allergy["note"] else "")
                )
                if allergy_cols[1].button(
                    "Remove",
                    key=f"remove_allergy_{customer_phone}_{allergy['salt_id']}",
                ):
                    try:
                        interaction_service.remove_customer_allergy(
                            customer_phone, allergy["salt_id"], user.user_id
                        )
                        st.rerun()
                    except (ValueError, PermissionError) as error:
                        st.error(str(error))
        known_salts = interaction_service.list_salts()
        if known_salts:
            with st.form("customer_allergy_form"):
                salt_options = {salt["name"]: salt["id"] for salt in known_salts}
                selected_salt = st.selectbox("Allergy salt", list(salt_options))
                allergy_note = st.text_input("Note (optional)")
                allergy_submitted = st.form_submit_button("Save allergy")
            if allergy_submitted:
                try:
                    interaction_service.save_customer_allergy(
                        customer_phone, selected_salt, allergy_note, user.user_id
                    )
                    st.success("Customer allergy saved.")
                    st.rerun()
                except (ValueError, PermissionError) as error:
                    st.error(str(error))
        else:
            st.info("No salts are registered yet; add medicine ingredients or configure an interaction.")

if not cart:
    st.info("Search for a medicine or scan a barcode to begin.")
else:
    rows = []
    for index, item in enumerate(cart):
        rows.append(
            {
                "Medicine": item.medicine.name,
                "Batch": item.medicine.batch_no,
                "Unit": item.selling_unit,
                "Quantity": item.quantity,
                "Base units": item.base_quantity,
                "Line total (incl. GST)": money(item.line_total),
            }
        )
    st.dataframe(rows, hide_index=True, alt="Current point of sale cart")
    for index, item in enumerate(cart):
        if st.button(
            f"Remove {item.medicine.name} · {item.selling_unit} × {item.quantity}",
            key=f"pos_remove_{index}",
            icon=":material/delete:",
        ):
            st.session_state.cart.pop(index)
            st.session_state["pos_interaction_override_reason"] = ""
            st.rerun()

    discount_cap = user.get_discount_cap() * 100
    discount_percent = st.number_input(
        f"Invoice discount (maximum {discount_cap:g}% for your role)",
        min_value=0.0,
        max_value=discount_cap,
        step=1.0,
        key="pos_discount",
    )
    estimated_subtotal_paisa = sum(to_paisa(item.line_subtotal) for item in cart)
    estimated_discount_paisa = sum(
        to_paisa(
            to_paisa(item.line_subtotal) * discount_percent / 10000
        )
        for item in cart
    )
    estimated_tax_paisa = sum(
        to_paisa(
            (to_paisa(item.line_subtotal) - to_paisa(
                to_paisa(item.line_subtotal) * discount_percent / 10000
            ))
            * item.medicine.gst_percent / 10000
        )
        for item in cart
    )
    estimated_total = from_paisa(
        estimated_subtotal_paisa - estimated_discount_paisa + estimated_tax_paisa
    )
    st.metric("Estimated total", money(estimated_total))

    customer_name = st.text_input("Customer name (required for credit)", key="pos_customer")
    cart_warnings = interaction_service.check_cart(
        cart, customer_id=customer_phone.strip() or None
    )
    warning_signature = tuple(
        (
            warning.kind, warning.severity.value, warning.interaction_id,
            warning.medicine_a, warning.medicine_b, warning.salt_a, warning.salt_b,
        )
        for warning in cart_warnings
    )
    if st.session_state.get("pos_warning_signature") != warning_signature:
        st.session_state.pop("pos_interaction_override_reason", None)
        st.session_state["pos_warning_signature"] = warning_signature
    for warning in cart_warnings:
        message = (
            f"{warning.severity.value} · {warning.kind}: {warning.medicine_a}"
            + (f" / {warning.medicine_b}" if warning.medicine_b else "")
            + f" · {warning.salt_a}"
            + (f" / {warning.salt_b}" if warning.salt_b else "")
            + f"\n\n{warning.description}\n\nRecommendation: {warning.recommendation}"
            + (f"\n\nSource: {warning.source}" if warning.source else "")
        )
        if warning.severity.value in ("MAJOR", "CONTRAINDICATED"):
            st.error(message)
        elif warning.severity.value == "MODERATE":
            st.warning(message)
        else:
            st.info(message)
    st.caption("Allocate the full total across one or more tenders. Amounts must reconcile exactly.")
    payment_columns = st.columns(4)
    payment_inputs = {
        "Cash": payment_columns[0].number_input("Cash (PKR)", min_value=0.0, step=100.0, key="pos_cash"),
        "Card": payment_columns[1].number_input("Card (PKR)", min_value=0.0, step=100.0, key="pos_card"),
        "JazzCash/Easypaisa": payment_columns[2].number_input(
            "JazzCash/Easypaisa (PKR)", min_value=0.0, step=100.0, key="pos_mobile"
        ),
        "Credit": payment_columns[3].number_input(
            "Customer credit (PKR)", min_value=0.0, step=100.0, key="pos_credit"
        ),
    }

    override_reason = None
    if interaction_service.requires_override(cart_warnings):
        if isinstance(user, Pharmacist):
            with st.form("interaction_override_form"):
                override_reason = st.text_area(
                    "Pharmacist override reason (required)",
                    key="pos_interaction_override_reason",
                )
                checkout_submitted = st.form_submit_button(
                    "Complete checkout with override",
                    type="primary",
                    disabled=shift is None,
                )
        else:
            st.error("Only a pharmacist can authorize checkout with this warning.")
            checkout_submitted = False
    else:
        checkout_submitted = st.button(
            "Complete checkout",
            type="primary",
            icon=":material/payments:",
            disabled=shift is None,
            key="pos_checkout",
        )
    if checkout_submitted:
        try:
            result = billing.checkout(
                user,
                shift["shift_id"],
                cart,
                payment_inputs,
                discount_percent=discount_percent,
                customer_name=customer_name,
                customer_phone=customer_phone,
                interaction_override_reason=override_reason,
            )
            st.session_state.cart = []
            st.session_state.last_invoice_id = result["invoice_id"]
            st.rerun()
        except (ValueError, PermissionError) as error:
            st.error(str(error))

if st.session_state.get("last_invoice_id"):
    invoice, receipt_items = repo.invoice_items(st.session_state.last_invoice_id)
    if invoice:
        st.divider()
        st.subheader(f"Completed sale · {invoice['invoice_id']}")
        st.metric("Receipt total", money_paisa(invoice["total_paisa"]))
        html_receipt = receipt_html(invoice, receipt_items)
        st.download_button(
            "Download 80 mm receipt",
            data=html_receipt,
            file_name=f"{invoice['invoice_id']}-receipt.html",
            mime="text/html",
            icon=":material/receipt_long:",
        )
        st.caption(
            "The FBR POS invoice and QR block remain unpopulated until an authorized FBR POS integration is configured."
        )
        st.dataframe(
            [
                {
                    "Medicine": item["name"],
                    "Batch": item["batch_no"],
                    "Expiry": item["expiry_date"],
                    "Quantity": f"{item['quantity']} {item['selling_unit']}",
                    "Tax": money_paisa(item["tax_paisa"]),
                    "Total": money_paisa(item["total_paisa"]),
                }
                for item in receipt_items
            ],
            hide_index=True,
            alt="Completed sale receipt items",
        )
