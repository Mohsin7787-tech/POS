import json
from datetime import date, timedelta
from pathlib import Path
from typing import List, Dict, Any
from models.medicine import Medicine, OTCMedicine, PrescriptionMedicine
from models.user import User, Admin, Pharmacist

# Data folder is anchored to the project root so it works from any launch directory.
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _days_from_today(days: int) -> str:
    return (date.today() + timedelta(days=days)).strftime("%Y-%m-%d")


class JsonRepository:
    """Handles serialization and deserialization of OOP objects to local JSON files."""

    def __init__(self, data_dir=None):
        self.data_path = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.data_path.mkdir(parents=True, exist_ok=True)

        self.inventory_file = self.data_path / "inventory.json"
        self.sales_file = self.data_path / "sales_history.json"
        self.users_file = self.data_path / "users.json"

        self._initialize_defaults_if_missing()

    def _initialize_defaults_if_missing(self) -> None:
        if not self.users_file.exists():
            default_users = [
                Admin("U-01", "admin", "admin123"),
                Pharmacist("U-02", "pharmacist", "pharma123"),
            ]
            self.save_users(default_users)

        if not self.inventory_file.exists():
            # Seed expiry dates are relative to today so the demo cases stay valid.
            default_meds = [
                OTCMedicine(
                    med_id="MED-101",
                    name="Panadol 500mg (Paracetamol)",
                    batch_no="B-901",
                    expiry_date=_days_from_today(400),
                    cost_price=25.0,
                    retail_price=40.0,
                    stock=120,
                    reorder_level=20,
                ),
                OTCMedicine(
                    med_id="MED-102",
                    name="Brufen 400mg (Ibuprofen)",
                    batch_no="B-412",
                    expiry_date=_days_from_today(20),  # Near-expiry test case
                    cost_price=45.0,
                    retail_price=70.0,
                    stock=8,  # Low-stock test case
                    reorder_level=15,
                ),
                PrescriptionMedicine(
                    med_id="MED-201",
                    name="Augmentin 625mg (Co-Amoxiclav)",
                    batch_no="RX-774",
                    expiry_date=_days_from_today(300),
                    cost_price=280.0,
                    retail_price=360.0,
                    stock=45,
                    reorder_level=10,
                    schedule_type="Rx-Antibiotic",
                ),
                PrescriptionMedicine(
                    med_id="MED-202",
                    name="Concor 5mg (Bisoprolol)",
                    batch_no="RX-310",
                    expiry_date=_days_from_today(-30),  # Expired test case (blocked)
                    cost_price=190.0,
                    retail_price=250.0,
                    stock=30,
                    reorder_level=10,
                    schedule_type="Rx-Cardiac",
                ),
            ]
            self.save_medicines(default_meds)

        if not self.sales_file.exists():
            self.sales_file.write_text(json.dumps([], indent=2), encoding="utf-8")

    # --- Medicine Serialization ---
    def load_medicines(self) -> List[Medicine]:
        raw_list = json.loads(self.inventory_file.read_text(encoding="utf-8"))
        medicines: List[Medicine] = []
        for item in raw_list:
            common_args = {
                "med_id": item["med_id"],
                "name": item["name"],
                "batch_no": item["batch_no"],
                "expiry_date": item["expiry_date"],
                "cost_price": item["cost_price"],
                "retail_price": item["retail_price"],
                "stock": item["stock"],
                "reorder_level": item.get("reorder_level", 10),
            }
            if item["category"] == "Prescription":
                medicines.append(
                    PrescriptionMedicine(
                        **common_args,
                        schedule_type=item.get("schedule_type", "Rx"),
                    )
                )
            else:
                medicines.append(OTCMedicine(**common_args))
        return medicines

    def save_medicines(self, medicines: List[Medicine]) -> None:
        serialized = []
        for m in medicines:
            is_rx = isinstance(m, PrescriptionMedicine)
            record = {
                "category": "Prescription" if is_rx else "OTC",
                "med_id": m.med_id,
                "name": m.name,
                "batch_no": m.batch_no,
                "expiry_date": m.expiry_date.strftime("%Y-%m-%d"),
                "cost_price": m.export_cost_price(),
                "retail_price": m.retail_price,
                "stock": m.stock,
                "reorder_level": m.reorder_level,
            }
            if is_rx:
                record["schedule_type"] = m.schedule_type
            serialized.append(record)
        self.inventory_file.write_text(json.dumps(serialized, indent=2), encoding="utf-8")

    # --- User Serialization ---
    def load_users(self) -> List[User]:
        raw_users = json.loads(self.users_file.read_text(encoding="utf-8"))
        users: List[User] = []
        for u in raw_users:
            cls = Admin if u["role"] == "Admin" else Pharmacist
            users.append(cls(u["user_id"], u["username"], u["password_hash"], is_hashed=True))
        return users

    def save_users(self, users: List[User]) -> None:
        serialized = []
        for u in users:
            serialized.append({
                "role": "Admin" if isinstance(u, Admin) else "Pharmacist",
                "user_id": u.user_id,
                "username": u.username,
                "password_hash": u.password_hash,
            })
        self.users_file.write_text(json.dumps(serialized, indent=2), encoding="utf-8")

    # --- Sales History ---
    def load_sales(self) -> List[Dict[str, Any]]:
        return json.loads(self.sales_file.read_text(encoding="utf-8"))

    def append_sale(self, invoice_summary: Dict[str, Any]) -> None:
        sales = self.load_sales()
        sales.append(invoice_summary)
        self.sales_file.write_text(json.dumps(sales, indent=2), encoding="utf-8")
