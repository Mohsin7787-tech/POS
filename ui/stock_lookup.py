import streamlit as st

from services.inventory_service import InventoryService
from ui.common import current_user, repository
from utils.formatting import money


current_user()
repo = repository()
st.title("Stock lookup", icon=":material/search:")
st.caption("Search brand names, generic salts, barcodes, or batch numbers.")
query = st.text_input("Search medicine", type="search", placeholder="Scan barcode or search a name or salt")

if not query.strip():
    st.info("Enter a search term to find a product or batch.")
else:
    inventory = InventoryService(repository=repo)
    matches = inventory.search(query)
    rows = [
        {
            "Medicine": med.name,
            "Generic salt": med.generic_salt,
            "Manufacturer": med.manufacturer,
            "Barcode": med.barcode,
            "Schedule": med.drug_schedule,
            "Batch": med.batch_no,
            "Expiry": med.expiry_date.isoformat(),
            "Base units": med.stock,
            "Price / tablet": money(med.retail_price),
            "Availability": "In stock" if med.stock > 0 and not med.is_expired() else "Unavailable",
        }
        for med in matches
    ]
    if rows:
        st.dataframe(rows, hide_index=True, alt="Medicine and batch search results")
    else:
        st.warning("No matching medicine or batch was found.")

    depleted = [med for med in matches if med.stock == 0 or med.is_expired()]
    alternatives = []
    seen = set()
    for med in depleted:
        for substitute in inventory.generic_substitutes(med):
            key = (substitute.med_id, substitute.batch_no)
            if key not in seen:
                alternatives.append(substitute)
                seen.add(key)
    if alternatives:
        st.subheader("In-stock generic alternatives")
        st.caption("Same recorded generic salt; confirm suitability with the prescriber and patient.")
        st.dataframe(
            [
                {
                    "Medicine": med.name,
                    "Generic salt": med.generic_salt,
                    "Batch": med.batch_no,
                    "Expiry": med.expiry_date.isoformat(),
                    "Base units": med.stock,
                }
                for med in alternatives
            ],
            hide_index=True,
            alt="In-stock generic alternatives for unavailable medicines",
        )
