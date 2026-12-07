from __future__ import annotations

from typing import Any

import streamlit as st

from models.user import Admin, User
from repositories.database import PharmacyRepository
from utils.context import get_repository


def current_user() -> User:
    user = st.session_state.get("user")
    if user is None:
        st.error("Sign in to access this page.")
        st.stop()
    return user


def admin_only() -> User:
    user = current_user()
    if not isinstance(user, Admin):
        st.error("This page is restricted to administrators.")
        st.stop()
    return user


def repository() -> PharmacyRepository:
    return get_repository()


def show_rows(rows: list[dict[str, Any]], alt: str) -> None:
    if rows:
        st.dataframe(rows, hide_index=True, alt=alt)
    else:
        st.info("No records to display.")
