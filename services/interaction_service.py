from __future__ import annotations

import sqlite3
from typing import Any, Optional, Sequence

from models.interaction import InteractionWarning, Severity
from models.invoice import CartItem
from repositories.database import PharmacyRepository
from repositories.interaction_repository import InteractionRepository


_SEVERITY_ORDER = {
    Severity.CONTRAINDICATED: 0,
    Severity.MAJOR: 1,
    Severity.MODERATE: 2,
    Severity.MINOR: 3,
}


class InteractionOverrideRequired(PermissionError):
    """Raised when checkout requires a pharmacist decision and documented reason."""

    def __init__(self, warnings: Sequence[InteractionWarning]):
        self.warnings = list(warnings)
        super().__init__(
            "A major or contraindicated warning requires a pharmacist override with a reason."
        )


class InteractionService:
    """Check POS carts against pharmacist-reviewed interactions and customer allergies."""

    def __init__(
        self,
        repository: PharmacyRepository,
        interaction_repository: Optional[InteractionRepository] = None,
    ):
        self.repository = repository
        self.interactions = interaction_repository or InteractionRepository(repository)

    def check_cart(
        self, cart_items: Sequence[CartItem], customer_id: Optional[str] = None
    ) -> list[InteractionWarning]:
        """Return interaction, allergy and duplicate-therapy warnings for a cart."""
        if not cart_items:
            return []
        medicine_ids = [item.medicine.med_id for item in cart_items]
        salts_by_medicine = self.interactions.get_salts_for_medicines(medicine_ids)
        salt_ids = {
            salt["salt_id"]
            for salts in salts_by_medicine.values()
            for salt in salts
        }
        names_by_id = {
            salt["salt_id"]: salt["name"]
            for salts in salts_by_medicine.values()
            for salt in salts
        }
        interactions = self.interactions.get_interactions_for_salt_set(sorted(salt_ids))
        warnings: list[InteractionWarning] = []

        for index, first_item in enumerate(cart_items):
            first_salts = {
                salt["salt_id"] for salt in salts_by_medicine.get(first_item.medicine.med_id, [])
            }
            for second_item in cart_items[index + 1:]:
                if first_item.medicine.med_id == second_item.medicine.med_id:
                    continue
                second_salts = {
                    salt["salt_id"]
                    for salt in salts_by_medicine.get(second_item.medicine.med_id, [])
                }
                for interaction in interactions:
                    a_id, b_id = interaction["salt_a_id"], interaction["salt_b_id"]
                    if a_id in first_salts and b_id in second_salts:
                        medicine_a, medicine_b = first_item, second_item
                    elif b_id in first_salts and a_id in second_salts:
                        medicine_a, medicine_b = second_item, first_item
                    else:
                        continue
                    warnings.append(
                        InteractionWarning(
                            kind="INTERACTION",
                            severity=Severity(interaction["severity"]),
                            medicine_a=medicine_a.medicine.name,
                            medicine_b=medicine_b.medicine.name,
                            salt_a=interaction["salt_a"],
                            salt_b=interaction["salt_b"],
                            description=interaction["description"],
                            recommendation=interaction["recommendation"],
                            source=interaction["source"],
                            interaction_id=interaction["id"],
                        )
                    )

                for salt_id in sorted(first_salts & second_salts):
                    salt_name = names_by_id[salt_id]
                    warnings.append(
                        InteractionWarning(
                            kind="DUPLICATE_THERAPY",
                            severity=Severity.MINOR,
                            medicine_a=first_item.medicine.name,
                            medicine_b=second_item.medicine.name,
                            salt_a=salt_name,
                            salt_b=salt_name,
                            description="The same active salt is listed in both selected medicines.",
                            recommendation="Verify these products are intended to be used together.",
                            source="Duplicate-therapy check",
                        )
                    )

        if customer_id and customer_id.strip():
            allergies = self.interactions.get_customer_allergies(customer_id.strip())
            allergies_by_salt = {allergy["salt_id"]: allergy for allergy in allergies}
            for item in cart_items:
                for salt in salts_by_medicine.get(item.medicine.med_id, []):
                    allergy = allergies_by_salt.get(salt["salt_id"])
                    if allergy is None:
                        continue
                    note = allergy["note"].strip()
                    description = f"Customer has a recorded allergy to {allergy['salt_name']}."
                    if note:
                        description = f"{description} Note: {note}"
                    warnings.append(
                        InteractionWarning(
                            kind="ALLERGY",
                            severity=Severity.CONTRAINDICATED,
                            medicine_a=item.medicine.name,
                            medicine_b=None,
                            salt_a=allergy["salt_name"],
                            salt_b=None,
                            description=description,
                            recommendation="Do not dispense until the allergy is reviewed by the pharmacist.",
                            source="Customer allergy record",
                        )
                    )
        return sorted(
            warnings,
            key=lambda warning: (
                _SEVERITY_ORDER[warning.severity],
                warning.kind,
                warning.medicine_a.casefold(),
                (warning.medicine_b or "").casefold(),
                warning.salt_a.casefold(),
            ),
        )

    @staticmethod
    def requires_override(warnings: Sequence[InteractionWarning]) -> bool:
        """Return whether warnings include a major or contraindicated finding."""
        return any(
            warning.severity in (Severity.MAJOR, Severity.CONTRAINDICATED)
            for warning in warnings
        )

    def record_override(
        self,
        invoice_id: str,
        warnings: Sequence[InteractionWarning],
        pharmacist_id: str,
        reason: str,
        *,
        connection: Optional[sqlite3.Connection] = None,
    ) -> None:
        """Persist blocking warning overrides and audit them in the sale transaction."""
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValueError("A reason is required for an interaction override.")
        if connection is None:
            with self.repository.database.transaction() as conn:
                self._record_overrides(invoice_id, warnings, pharmacist_id, clean_reason, conn)
            return
        self._record_overrides(invoice_id, warnings, pharmacist_id, clean_reason, connection)

    def list_salts(self) -> list[dict[str, str]]:
        """List known salts for POS and interaction administration."""
        return self.interactions.list_salts()

    def list_interactions(self) -> list[dict[str, Any]]:
        """List configured interactions for the admin editor."""
        return self.interactions.list_interactions()

    def save_interaction(
        self,
        *,
        salt_a: str,
        salt_b: str,
        severity: Severity | str,
        description: str,
        recommendation: str,
        source: str,
        reviewed_by: str,
        interaction_id: Optional[str] = None,
    ) -> str:
        """Create or edit one reviewed interaction after validating its fields."""
        self._require_admin(reviewed_by)
        prepared = self._prepare_interaction_row(
            {
                "salt_a": salt_a,
                "salt_b": salt_b,
                "severity": severity.value if isinstance(severity, Severity) else severity,
                "description": description,
                "recommendation": recommendation,
                "source": source,
            }
        )
        pair = {prepared["salt_a"].casefold(), prepared["salt_b"].casefold()}
        existing_pair = next(
            (
                row for row in self.interactions.list_interactions()
                if {row["salt_a"].casefold(), row["salt_b"].casefold()} == pair
                and row["id"] != interaction_id
            ),
            None,
        )
        if existing_pair:
            raise ValueError("An interaction for this salt pair already exists.")
        return self.interactions.save_interaction(
            salt_a=prepared["salt_a"],
            salt_b=prepared["salt_b"],
            severity=prepared["severity"],
            description=prepared["description"],
            recommendation=prepared["recommendation"],
            source=prepared["source"],
            reviewed_by=reviewed_by,
            interaction_id=interaction_id,
        )

    def bulk_import_interactions(
        self, rows: Sequence[dict[str, Any]], reviewed_by: str
    ) -> int:
        """Validate spreadsheet rows then persist them as reviewed interactions."""
        self._require_admin(reviewed_by)
        if not rows:
            raise ValueError("The interaction import contains no rows.")
        prepared_rows = [self._prepare_interaction_row(row) for row in rows]
        keys = [tuple(sorted((row["salt_a"].casefold(), row["salt_b"].casefold()))) for row in prepared_rows]
        if len(set(keys)) != len(keys):
            raise ValueError("The import contains a duplicate salt pair.")
        return self.interactions.bulk_import_interactions(prepared_rows, reviewed_by)

    def get_customer_allergies(self, customer_id: str) -> list[dict[str, str]]:
        """List the customer's saved salt allergies."""
        if not customer_id.strip():
            return []
        return self.interactions.get_customer_allergies(customer_id.strip())

    def save_customer_allergy(
        self, customer_id: str, salt_name: str, note: str, user_id: str
    ) -> None:
        """Add or update a customer allergy with an audit event."""
        if not customer_id.strip() or not salt_name.strip():
            raise ValueError("Customer phone and allergy salt are required.")
        if self.interactions.get_user_role(user_id) not in ("Admin", "Pharmacist"):
            raise PermissionError("Only active pharmacy staff can update customer allergies.")
        self.interactions.save_customer_allergy(
            customer_id.strip(), salt_name.strip(), note.strip(), user_id
        )

    def remove_customer_allergy(
        self, customer_id: str, salt_id: str, user_id: str
    ) -> bool:
        """Remove a customer allergy and audit the change."""
        if self.interactions.get_user_role(user_id) not in ("Admin", "Pharmacist"):
            raise PermissionError("Only active pharmacy staff can update customer allergies.")
        return self.interactions.delete_customer_allergy(
            customer_id.strip(), salt_id, user_id
        )

    @staticmethod
    def _prepare_interaction_row(row: dict[str, Any]) -> dict[str, str]:
        required = ("salt_a", "salt_b", "severity", "description", "recommendation", "source")
        missing = [field for field in required if not str(row.get(field, "")).strip()]
        if missing:
            raise ValueError(f"Interaction row is missing: {', '.join(missing)}.")
        salt_a, salt_b = str(row["salt_a"]).strip(), str(row["salt_b"]).strip()
        if salt_a.casefold() == salt_b.casefold():
            raise ValueError("An interaction requires two different salts.")
        try:
            severity = Severity(str(row["severity"]).strip().upper()).value
        except ValueError:
            raise ValueError(f"Unsupported interaction severity: {row['severity']}") from None
        return {
            "salt_a": salt_a,
            "salt_b": salt_b,
            "severity": severity,
            "description": str(row["description"]).strip(),
            "recommendation": str(row["recommendation"]).strip(),
            "source": str(row["source"]).strip(),
        }

    def _require_admin(self, user_id: str) -> None:
        if self.interactions.get_user_role(user_id) != "Admin":
            raise PermissionError("Only an active administrator can edit drug interactions.")

    def _record_overrides(
        self,
        invoice_id: str,
        warnings: Sequence[InteractionWarning],
        pharmacist_id: str,
        reason: str,
        connection: sqlite3.Connection,
    ) -> None:
        if self.interactions.get_user_role(pharmacist_id, connection) != "Pharmacist":
            raise PermissionError("Only an active pharmacist can override interaction warnings.")
        for warning in warnings:
            if warning.severity not in (Severity.MAJOR, Severity.CONTRAINDICATED):
                continue
            self.interactions.save_override(
                invoice_id,
                warning.interaction_id,
                pharmacist_id,
                reason,
                {
                    "kind": warning.kind,
                    "severity": warning.severity.value,
                    "medicine_a": warning.medicine_a,
                    "medicine_b": warning.medicine_b,
                    "salt_a": warning.salt_a,
                    "salt_b": warning.salt_b,
                    "description": warning.description,
                },
                connection,
            )
