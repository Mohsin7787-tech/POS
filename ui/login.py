import streamlit as st

from ui.common import repository


st.title("PharmaCare")
st.caption("Pharmacy management and point of sale")
st.subheader("Sign in")

with st.form("login_form", clear_on_submit=False):
    username = st.text_input("Username", autocomplete="username")
    password = st.text_input("Password", type="password", autocomplete="current-password")
    submitted = st.form_submit_button("Sign in", type="primary", icon=":material/login:")

if submitted:
    repo = repository()
    matched = repo.user_by_username(username)
    if matched is None or not matched.verify_password(password):
        st.error("Invalid username or password.")
    else:
        if not matched.password_hash.startswith("pbkdf2_sha256$"):
            matched.replace_password_hash(password)
            repo.set_password_hash(matched.user_id, matched.password_hash)
        st.session_state.user = matched
        st.session_state.cart = []
        st.rerun()

st.caption("Existing JSON user accounts are imported on first database initialization.")
