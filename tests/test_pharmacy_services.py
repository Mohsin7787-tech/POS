from __future__ import annotations

import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from models.invoice import CartItem
from models.procurement import GoodsReceiptLine
from models.user import Admin, Pharmacist
from repositories.database import Database, PharmacyRepository
from services.billing_service import BillingService
from services.procurement_service import ProcurementService


class PharmacyServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = PharmacyRepository(
            Database(Path(self.temp_dir.name) / "test.sqlite3", import_legacy=False)
        )
        self.admin = Admin("U-ADMIN", "admin-test", "secret")
        self.pharmacist = Pharmacist("U-PHARM", "pharmacist-test", "secret")
        self.repo.create_user(self.admin)
        self.repo.create_user(self.pharmacist)
        self.supplier_id = self.repo.create_supplier("Test supplier", "03000000000", "", "", "")
        self.billing = BillingService(self.repo)
        self.procurement = ProcurementService(self.repo)
        self.repo.create_medicine(
            "MED-BOX", "Box medicine", "salt-a", "Maker", "barcode-a",
            "OTC", 10, 10, 5,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def receive(
        self,
        *,
        med_id: str = "MED-BOX",
        batch_no: str = "B-1",
        expiry: date | None = None,
        unit: str = "Box",
        quantity: int = 2,
        bonus: int = 1,
        trade: str = "1000",
        retail: str = "1500",
        gst: str = "5",
        paid: str = "0",
    ) -> dict:
        return self.procurement.receive_grn(
            supplier_id=self.supplier_id,
            invoice_number=f"GRN-{batch_no}",
            created_by=self.admin.user_id,
            lines=[
                GoodsReceiptLine(
                    med_id=med_id,
                    batch_no=batch_no,
                    expiry_date=expiry or date.today() + timedelta(days=365),
                    unit=unit,
                    quantity=quantity,
                    bonus_quantity=bonus,
                    trade_price=Decimal(trade),
                    retail_price=Decimal(retail),
                    gst_percent=Decimal(gst),
                )
            ],
            paid_amount=Decimal(paid),
        )

    def test_grn_converts_units_tracks_bonus_and_posts_supplier_balance(self) -> None:
        result = self.receive(paid="100")
        medicine = self.repo.inventory()[0]
        self.assertEqual(medicine.stock, 300)
        self.assertEqual(medicine.bonus_stock, 100)
        self.assertEqual(medicine.base_units_per_box, 100)
        self.assertEqual(result["total"], 2100.0)
        self.assertEqual(result["balance"], 2000.0)
        self.assertEqual(self.repo.supplier_balances()[0]["balance_paisa"], 200000)

    def test_checkout_is_atomic_and_registers_controlled_dispensing(self) -> None:
        self.repo.create_medicine(
            "MED-C", "Controlled medicine", "salt-c", "Maker", "",
            "Controlled-Schedule-B", 10, 10, 5,
        )
        self.receive(med_id="MED-C")
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-C")
        shift_id = self.billing.open_shift(self.admin, Decimal("5000"))
        metadata = {
            "patient_name": "Patient",
            "patient_cnic_phone": "03000000000",
            "doctor_pmdc": "PMDC-100",
        }
        cart = [CartItem(medicine, 1, metadata, selling_unit="Box")]
        sale = self.billing.checkout(
            self.admin,
            shift_id,
            cart,
            {"Cash": 1000, "Credit": 575},
            customer_name="Patient",
            customer_phone="03000000000",
        )
        self.assertEqual(sale["total"], 1575.0)
        invoice, items = self.repo.invoice_items(sale["invoice_id"])
        self.assertEqual(invoice["status"], "completed")
        self.assertEqual(items[0]["batch_no"], "B-1")
        self.assertEqual(items[0]["bonus_base_quantity"], 100)

        with closing(self.repo.database.connect()) as connection:
            batch = connection.execute(
                "SELECT stock_base_units, bonus_base_units_remaining FROM batches WHERE batch_no = 'B-1'"
            ).fetchone()
            register_count = connection.execute(
                "SELECT COUNT(*) FROM controlled_drug_register"
            ).fetchone()[0]
        self.assertEqual(tuple(batch), (200, 0))
        self.assertEqual(register_count, 1)

        returned = self.billing.process_customer_return(
            invoice_id=sale["invoice_id"],
            user=self.admin,
            item_quantities={items[0]["sales_item_id"]: 10},
            refund_method="Cash",
            reason="Partial return",
        )
        self.assertEqual(returned["refund"], 157.5)
        with closing(self.repo.database.connect()) as connection:
            batch = connection.execute(
                "SELECT stock_base_units, bonus_base_units_remaining FROM batches WHERE batch_no = 'B-1'"
            ).fetchone()
        self.assertEqual(tuple(batch), (210, 10))
        self.assertEqual(self.repo.shift_summary(shift_id)["expected_cash_paisa"], 584250)
        self.assertEqual(self.repo.sales_analytics()["invoices"][0]["net_total_paisa"], 141750)

    def test_invalid_tender_rolls_back_without_deducting_stock(self) -> None:
        self.receive(bonus=0)
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        shift_id = self.billing.open_shift(self.admin, 0)
        cart = [CartItem(medicine, 1, selling_unit="Box")]
        with self.assertRaisesRegex(ValueError, "allocations must add up"):
            self.billing.checkout(self.admin, shift_id, cart, {"Cash": 1})
        refreshed = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        self.assertEqual(refreshed.stock, 200)
        with closing(self.repo.database.connect()) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sales_invoices").fetchone()[0],
                0,
            )

    def test_credit_return_reverses_only_credit_paid_on_original_invoice(self) -> None:
        self.receive(bonus=0)
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        shift_id = self.billing.open_shift(self.admin, 0)
        cash_sale = self.billing.checkout(
            self.admin,
            shift_id,
            [CartItem(medicine, 1, selling_unit="Tablet")],
            {"Cash": 15.75},
        )
        _, cash_items = self.repo.invoice_items(cash_sale["invoice_id"])
        with self.assertRaisesRegex(ValueError, "exceeds the remaining credit amount"):
            self.billing.process_customer_return(
                invoice_id=cash_sale["invoice_id"],
                user=self.admin,
                item_quantities={cash_items[0]["sales_item_id"]: 1},
                refund_method="Credit",
                reason="Refund as credit",
            )

        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        credit_sale = self.billing.checkout(
            self.admin,
            shift_id,
            [CartItem(medicine, 1, selling_unit="Tablet")],
            {"Credit": 15.75},
            customer_name="Test customer",
            customer_phone="03000000000",
        )
        _, credit_items = self.repo.invoice_items(credit_sale["invoice_id"])
        self.billing.process_customer_return(
            invoice_id=credit_sale["invoice_id"],
            user=self.admin,
            item_quantities={credit_items[0]["sales_item_id"]: 1},
            refund_method="Credit",
            reason="Reverse credit sale",
        )
        with closing(self.repo.database.connect()) as connection:
            ledger_balance = connection.execute(
                "SELECT SUM(CASE WHEN entry_type = 'debit' THEN amount_paisa ELSE -amount_paisa END) "
                "FROM customer_credit_ledger WHERE customer_phone = '03000000000'"
            ).fetchone()[0]
        self.assertEqual(ledger_balance, 0)

    def test_database_failure_after_stock_decrement_rolls_checkout_back(self) -> None:
        self.receive(bonus=0)
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        shift_id = self.billing.open_shift(self.admin, 0)
        cart = [CartItem(medicine, 1, selling_unit="Tablet")]
        with patch.object(self.repo, "create_sale", side_effect=RuntimeError("simulated write failure")):
            with self.assertRaisesRegex(RuntimeError, "simulated write failure"):
                self.billing.checkout(self.admin, shift_id, cart, {"Cash": 15.75})
        refreshed = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        self.assertEqual(refreshed.stock, 200)
        with closing(self.repo.database.connect()) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sales_invoices").fetchone()[0],
                0,
            )

    def test_grn_validation_failure_rolls_back_batch_and_payable(self) -> None:
        with self.assertRaisesRegex(ValueError, "Payment must be between"):
            self.receive(paid="999999")
        self.assertEqual(self.repo.inventory(), [])
        self.assertEqual(self.repo.supplier_balances()[0]["balance_paisa"], 0)
        with closing(self.repo.database.connect()) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM purchase_invoices").fetchone()[0],
                0,
            )

    def test_pharmacist_discount_cap_is_enforced_by_service(self) -> None:
        self.receive(bonus=0)
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        shift_id = self.billing.open_shift(self.pharmacist, 0)
        cart = [CartItem(medicine, 1, selling_unit="Tablet")]
        with self.assertRaises(PermissionError):
            self.billing.checkout(
                self.pharmacist,
                shift_id,
                cart,
                {"Cash": 1},
                discount_percent=6,
            )

    def test_controlled_sale_requires_patient_and_prescriber_details(self) -> None:
        self.repo.create_medicine(
            "MED-C", "Controlled medicine", "salt-c", "Maker", "",
            "Controlled-Schedule-G", 10, 10, 5,
        )
        self.receive(med_id="MED-C")
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-C")
        with self.assertRaisesRegex(ValueError, "patient name"):
            CartItem(medicine, 1)

    def test_expiry_supplier_return_credits_only_paid_stock(self) -> None:
        self.receive(
            batch_no="EXP-1",
            expiry=date.today() + timedelta(days=30),
            unit="Tablet",
            quantity=10,
            bonus=2,
            trade="100",
            retail="200",
            paid="0",
        )
        candidates = self.procurement.eligible_expiry_batches(self.supplier_id, 60)
        self.assertEqual(len(candidates), 1)
        batch_id = candidates[0]["batch_id"]
        result = self.procurement.return_near_expiry(
            supplier_id=self.supplier_id,
            created_by=self.admin.user_id,
            quantities={batch_id: 4},
            reason="Near expiry",
            window_days=60,
        )
        self.assertEqual(result["credit"], 210.0)
        with closing(self.repo.database.connect()) as connection:
            batch = connection.execute(
                "SELECT stock_base_units, bonus_base_units_remaining FROM batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
        self.assertEqual(tuple(batch), (8, 0))
        self.assertEqual(self.repo.supplier_balances()[0]["balance_paisa"], 84000)

    def test_supplier_return_rejects_batches_outside_selected_window(self) -> None:
        self.receive(
            batch_no="EXP-120",
            expiry=date.today() + timedelta(days=120),
            unit="Tablet",
            quantity=10,
            bonus=0,
            trade="100",
            retail="200",
        )
        batch_id = self.repo.inventory()[0].batch_id
        with self.assertRaisesRegex(ValueError, "outside the configured"):
            self.procurement.return_near_expiry(
                supplier_id=self.supplier_id,
                created_by=self.admin.user_id,
                quantities={batch_id: 1},
                reason="Test",
                window_days=90,
            )

    def test_void_restores_stock_and_reverses_each_tender_atomically(self) -> None:
        self.receive(bonus=0)
        medicine = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        shift_id = self.billing.open_shift(self.admin, 0)
        sale = self.billing.checkout(
            self.admin,
            shift_id,
            [CartItem(medicine, 1, selling_unit="Tablet")],
            {"Cash": 10, "Card": 5.75},
        )
        self.billing.void_invoice(sale["invoice_id"], self.admin, "Duplicate bill")
        invoice, _ = self.repo.invoice_items(sale["invoice_id"])
        refreshed = next(med for med in self.repo.inventory() if med.med_id == "MED-BOX")
        self.assertEqual(invoice["status"], "voided")
        self.assertEqual(refreshed.stock, 200)
        self.assertEqual(self.repo.shift_summary(shift_id)["expected_cash_paisa"], 0)
        self.assertTrue(any(row["action"] == "void_bill" for row in self.repo.list_audit_logs()))


if __name__ == "__main__":
    unittest.main()
