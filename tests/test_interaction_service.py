from __future__ import annotations

from contextlib import closing
from decimal import Decimal

import pytest

from models.interaction import Severity
from models.invoice import CartItem
from models.user import Admin, Pharmacist
from repositories.database import Database, PharmacyRepository
from repositories.interaction_repository import InteractionRepository
from services.billing_service import BillingService
from services.interaction_service import (
    InteractionOverrideRequired,
    InteractionService,
)


@pytest.fixture
def pharmacy():
    database = Database(":memory:", import_legacy=False)
    repository = PharmacyRepository(database)
    admin = Admin("U-ADMIN-I", "interaction-admin", "secret")
    pharmacist = Pharmacist("U-PHARM-I", "interaction-pharmacist", "secret")
    repository.create_user(admin)
    repository.create_user(pharmacist)
    supplier_id = repository.create_supplier("Interaction supplier", "", "", "", "")
    return repository, admin, pharmacist, supplier_id


def add_product(
    repository: PharmacyRepository,
    supplier_id: str,
    med_id: str,
    name: str,
    salts: str,
):
    repository.create_medicine(
        med_id, name, salts, "maker", "", "OTC", 1, 1, 10
    )
    repository.add_batch(
        med_id, f"B-{med_id}", "2030-01-01", 100, 100, 1000, "0", supplier_id
    )
    return next(medicine for medicine in repository.inventory() if medicine.med_id == med_id)


def interaction_row(salt_a: str, salt_b: str, severity: str = "MAJOR") -> dict[str, str]:
    return {
        "salt_a": salt_a,
        "salt_b": salt_b,
        "severity": severity,
        "description": "DEMO TEST - reviewed placeholder.",
        "recommendation": "DEMO TEST - pharmacist review required.",
        "source": "DEMO TEST",
    }


def test_bulk_import_normalizes_pair_order_and_updates_existing(pharmacy):
    repository, admin, _, _ = pharmacy
    interaction_repository = InteractionRepository(repository)
    salts = repository.ensure_salts(["Salt A", "Salt B"])
    row_ab = {
        "salt_a": "Salt A",
        "salt_b": "Salt B",
        "severity": "MAJOR",
        "description": "Placeholder AB",
        "recommendation": "Review.",
        "source": "DEMO",
    }
    row_ba = {
        **row_ab,
        "salt_a": "Salt B",
        "salt_b": "Salt A",
    }

    interaction_repository.bulk_import_interactions([row_ab], admin.user_id)
    interaction_repository.bulk_import_interactions([row_ba], admin.user_id)
    records = interaction_repository.list_interactions()

    assert len(records) == 1
    assert records[0]["salt_a_id"] < records[0]["salt_b_id"]
    assert records[0]["description"] == "Placeholder AB"
    assert salts["salt a"] in (records[0]["salt_a_id"], records[0]["salt_b_id"])


def test_interaction_detected_regardless_of_cart_order(pharmacy):
    repository, admin, _, supplier_id = pharmacy
    medicine_a = add_product(repository, supplier_id, "MED-IA", "Product A", "Salt A")
    medicine_b = add_product(repository, supplier_id, "MED-IB", "Product B", "Salt B")
    service = InteractionService(repository)
    service.bulk_import_interactions([interaction_row("Salt A", "Salt B")], admin.user_id)

    forward = service.check_cart([CartItem(medicine_a, 1), CartItem(medicine_b, 1)])
    reverse = service.check_cart([CartItem(medicine_b, 1), CartItem(medicine_a, 1)])

    assert len(forward) == len(reverse) == 1
    assert forward[0].kind == reverse[0].kind == "INTERACTION"
    assert forward[0].severity == reverse[0].severity == Severity.MAJOR


def test_customer_allergy_detected_saved_updated_and_removed(pharmacy):
    repository, _, pharmacist, supplier_id = pharmacy
    medicine = add_product(repository, supplier_id, "MED-ALLERGY", "Allergy product", "Salt allergy")
    service = InteractionService(repository)
    customer_id = "03001234567"
    service.save_customer_allergy(customer_id, "Salt allergy", "Reported by customer", pharmacist.user_id)
    service.save_customer_allergy(customer_id, "Salt allergy", "Confirmed by pharmacist", pharmacist.user_id)

    warnings = service.check_cart([CartItem(medicine, 1)], customer_id)
    allergies = service.get_customer_allergies(customer_id)
    assert len(warnings) == 1
    assert warnings[0].kind == "ALLERGY"
    assert warnings[0].severity == Severity.CONTRAINDICATED
    assert allergies[0]["note"] == "Confirmed by pharmacist"
    assert service.remove_customer_allergy(
        customer_id, allergies[0]["salt_id"], pharmacist.user_id
    )
    assert service.get_customer_allergies(customer_id) == []
    assert {
        row["action"] for row in repository.list_audit_logs()
    }.issuperset({"customer_allergy_add", "customer_allergy_update", "customer_allergy_delete"})


def test_duplicate_therapy_detected_case_insensitively(pharmacy):
    repository, _, _, supplier_id = pharmacy
    medicine_a = add_product(repository, supplier_id, "MED-DUP-A", "Product A", "Salt X")
    medicine_b = add_product(repository, supplier_id, "MED-DUP-B", "Product B", "salt x")

    warnings = InteractionService(repository).check_cart(
        [CartItem(medicine_a, 1), CartItem(medicine_b, 1)]
    )

    assert len(warnings) == 1
    assert warnings[0].kind == "DUPLICATE_THERAPY"
    assert warnings[0].salt_a.casefold() == "salt x"
    assert not InteractionService.requires_override(warnings)


def test_nonblocking_duplicate_warning_does_not_change_checkout(pharmacy):
    repository, _, pharmacist, supplier_id = pharmacy
    medicine_a = add_product(repository, supplier_id, "MED-NONBLOCK-A", "Product A", "Salt X")
    medicine_b = add_product(repository, supplier_id, "MED-NONBLOCK-B", "Product B", "salt x")
    billing = BillingService(repository)
    shift_id = billing.open_shift(pharmacist, Decimal("0"))

    result = billing.checkout(
        pharmacist,
        shift_id,
        [CartItem(medicine_a, 1), CartItem(medicine_b, 1)],
        {"Cash": Decimal("20")},
    )

    assert result["total"] == 20
    with closing(repository.database.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM interaction_overrides").fetchone()[0] == 0


def test_combination_medicine_links_multiple_normalized_salts(pharmacy):
    repository, admin, _, supplier_id = pharmacy
    combination = add_product(
        repository, supplier_id, "MED-COMBO", "Combination product",
        "Salt A + Salt B, salt a",
    )
    other = add_product(repository, supplier_id, "MED-OTHER", "Other product", "Salt C")
    service = InteractionService(repository)
    service.bulk_import_interactions([interaction_row("Salt B", "Salt C", "MODERATE")], admin.user_id)

    salt_map = InteractionRepository(repository).get_salts_for_medicines(
        ["MED-COMBO", "MED-OTHER"]
    )
    warnings = service.check_cart([CartItem(combination, 1), CartItem(other, 1)])

    assert {salt["name"] for salt in salt_map["MED-COMBO"]} == {"Salt A", "Salt B"}
    assert len(warnings) == 1
    assert {warnings[0].salt_a, warnings[0].salt_b} == {"Salt B", "Salt C"}
    assert warnings[0].severity == Severity.MODERATE


def test_warnings_are_sorted_by_severity(pharmacy):
    repository, admin, _, supplier_id = pharmacy
    products = [
        add_product(repository, supplier_id, f"MED-SORT-{salt}", f"Product {salt}", f"Salt {salt}")
        for salt in ("A", "B", "C")
    ]
    service = InteractionService(repository)
    service.bulk_import_interactions(
        [
            interaction_row("Salt A", "Salt B", "MINOR"),
            interaction_row("Salt A", "Salt C", "MODERATE"),
            interaction_row("Salt B", "Salt C", "MAJOR"),
        ],
        admin.user_id,
    )

    warnings = service.check_cart([CartItem(product, 1) for product in products])

    assert [warning.severity for warning in warnings] == [
        Severity.MAJOR, Severity.MODERATE, Severity.MINOR
    ]


def test_interaction_editor_validates_saves_and_updates_with_audit(pharmacy):
    repository, admin, pharmacist, _ = pharmacy
    service = InteractionService(repository)
    with pytest.raises(PermissionError, match="administrator"):
        service.save_interaction(
            **interaction_row("Salt A", "Salt B"),
            reviewed_by=pharmacist.user_id,
        )
    interaction_id = service.save_interaction(
        **interaction_row("Salt A", "Salt B"),
        reviewed_by=admin.user_id,
    )
    service.save_interaction(
        **interaction_row("Salt B", "Salt A", "MODERATE"),
        reviewed_by=admin.user_id,
        interaction_id=interaction_id,
    )

    saved = service.list_interactions()
    assert len(saved) == 1
    assert saved[0]["severity"] == "MODERATE"
    assert {
        row["action"] for row in repository.list_audit_logs()
    }.issuperset({"drug_interaction_create", "drug_interaction_update"})
    with pytest.raises(ValueError, match="different salts"):
        service.save_interaction(
            **interaction_row("Salt A", "salt a"),
            reviewed_by=admin.user_id,
        )


def test_override_requires_reason_and_major_warning(pharmacy):
    repository, admin, pharmacist, supplier_id = pharmacy
    a = add_product(repository, supplier_id, "MED-OVR-A", "Override A", "Salt A")
    b = add_product(repository, supplier_id, "MED-OVR-B", "Override B", "Salt B")
    service = InteractionService(repository)
    service.bulk_import_interactions([interaction_row("Salt A", "Salt B")], admin.user_id)
    warnings = service.check_cart([CartItem(a, 1), CartItem(b, 1)])

    assert service.requires_override(warnings)
    with pytest.raises(ValueError, match="reason is required"):
        service.record_override("INV-MISSING", warnings, pharmacist.user_id, "  ")
    assert not service.requires_override(
        [warning for warning in warnings if warning.severity == Severity.MINOR]
    )


def test_checkout_blocks_major_warning_and_records_pharmacist_override(pharmacy):
    repository, admin, pharmacist, supplier_id = pharmacy
    medicine_a = add_product(repository, supplier_id, "MED-CHECK-A", "Checkout A", "Salt A")
    medicine_b = add_product(repository, supplier_id, "MED-CHECK-B", "Checkout B", "Salt B")
    interaction_service = InteractionService(repository)
    interaction_service.bulk_import_interactions(
        [interaction_row("Salt A", "Salt B")], admin.user_id
    )
    billing = BillingService(repository)
    shift_id = billing.open_shift(pharmacist, Decimal("0"))
    cart = [CartItem(medicine_a, 1), CartItem(medicine_b, 1)]
    payments = {"Cash": Decimal("20")}

    with pytest.raises(InteractionOverrideRequired):
        billing.checkout(pharmacist, shift_id, cart, payments)
    with closing(repository.database.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM sales_invoices").fetchone()[0] == 0

    result = billing.checkout(
        pharmacist,
        shift_id,
        cart,
        payments,
        interaction_override_reason="Reviewed by pharmacist; proceeding.",
    )
    with closing(repository.database.connect()) as connection:
        overrides = connection.execute(
            "SELECT invoice_id, pharmacist_id, reason FROM interaction_overrides"
        ).fetchall()
    assert len(overrides) == 1
    assert tuple(overrides[0]) == (
        result["invoice_id"],
        pharmacist.user_id,
        "Reviewed by pharmacist; proceeding.",
    )
    assert any(
        row["action"] == "interaction_override" for row in repository.list_audit_logs()
    )


def test_checkout_override_is_pharmacist_only(pharmacy):
    repository, admin, pharmacist, supplier_id = pharmacy
    medicine_a = add_product(repository, supplier_id, "MED-ADMIN-A", "Admin A", "Salt A")
    medicine_b = add_product(repository, supplier_id, "MED-ADMIN-B", "Admin B", "Salt B")
    InteractionService(repository).bulk_import_interactions(
        [interaction_row("Salt A", "Salt B")], admin.user_id
    )
    billing = BillingService(repository)
    shift_id = billing.open_shift(admin, Decimal("0"))

    with pytest.raises(PermissionError, match="Only a pharmacist"):
        billing.checkout(
            admin,
            shift_id,
            [CartItem(medicine_a, 1), CartItem(medicine_b, 1)],
            {"Cash": Decimal("20")},
            interaction_override_reason="Trying to override.",
        )


def test_generic_salt_migration_splits_and_deduplicates_names(pharmacy):
    repository, _, _, _ = pharmacy
    repository.create_medicine(
        "MED-MIGRATE", "Migration medicine", "Salt A + Salt B, salt a, SALT B",
        "maker", "", "OTC", 1, 1, 10,
    )
    with repository.database.transaction() as connection:
        connection.execute("DELETE FROM medicine_salts WHERE medicine_id = ?", ("MED-MIGRATE",))
        connection.execute("PRAGMA user_version = 2")

    repository.database.initialize(import_legacy=False)
    salts = InteractionRepository(repository).get_salts_for_medicines(["MED-MIGRATE"])

    assert [salt["name"] for salt in salts["MED-MIGRATE"]] == ["Salt A", "Salt B"]


def test_admin_bulk_import_validation_and_audit(pharmacy):
    repository, admin, _, _ = pharmacy
    service = InteractionService(repository)
    assert service.bulk_import_interactions(
        [interaction_row("Salt A", "Salt B")], admin.user_id
    ) == 1
    assert len(service.list_salts()) == 2
    assert any(
        row["action"] == "drug_interaction_import" for row in repository.list_audit_logs()
    )
    with pytest.raises(ValueError, match="duplicate salt pair"):
        service.bulk_import_interactions(
            [
                interaction_row("Salt A", "Salt B"),
                interaction_row("salt b", "salt a"),
            ],
            admin.user_id,
        )
    with pytest.raises(ValueError, match="severity"):
        service.bulk_import_interactions(
            [interaction_row("Salt C", "Salt D", "UNKNOWN")], admin.user_id
        )
