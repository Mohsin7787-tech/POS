import streamlit as st

from repositories.database import PharmacyRepository


@st.cache_resource
def get_repository() -> PharmacyRepository:
    return PharmacyRepository()
