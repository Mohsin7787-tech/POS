from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from typing import Any, Optional, Sequence

from repositories.database import PharmacyRepository


class InteractionRepository:
    """Parameterized SQLite access for salts, interactions, allergies and overrides."""

    def __init__(self, repository: PharmacyRepository):
        self.repository = repository
        self.database = repository.database

    def get_salts_for_medicines(self, medicine_ids: Sequence[str]) -> dict[str, list[dict[str, str]]]:
        """Return normalized salts for many medicines with one SQL query."""
        ids = list(dict.fromkeys(medicine_ids))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT ms.medicine_id, s.id AS salt_id, s.name, ms.strength
                FROM medicine_salts ms
                JOIN salts s ON s.id = ms.salt_id
                WHERE ms.medicine_id IN ({placeholders})
                ORDER BY ms.medicine_id, s.name COLLATE NOCASE
                """,
                ids,
            ).fetchall()
        result: dict[str, list[dict[str, str]]] = {medicine_id: [] for medicine_id in ids}
        for row in rows:
            result[row["medicine_id"]].append(
                {
                    "salt_id": row["salt_id"],
                    "name": row["name"],
                    "strength": row["strength"],
                }
            )
        return result

    def get_interactions_for_salt_set(self, salt_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Return every configured interaction within a set of salt IDs in one query."""
        ids = list(dict.fromkeys(salt_ids))
        if len(ids) < 2:
            return []
        placeholders = ",".join("?" for _ in ids)
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT d.id, d.salt_a_id, a.name AS salt_a, d.salt_b_id, b.name AS salt_b,
                       d.severity, d.description, d.recommendation, d.source,
                       d.reviewed_by, d.reviewed_at
                FROM drug_interactions d
                JOIN salts a ON a.id = d.salt_a_id
                JOIN salts b ON b.id = d.salt_b_id
                WHERE d.salt_a_id IN ({placeholders})
                  AND d.salt_b_id IN ({placeholders})
                ORDER BY d.id
                """,
                [*ids, *ids],
            ).fetchall()
            return [dict(row) for row in rows]

    def get_customer_allergies(self, customer_id: str) -> list[dict[str, str]]:
        """Return the customer's recorded salt allergies."""
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT a.customer_id, a.salt_id, s.name AS salt_name, a.note
                FROM customer_allergies a
                JOIN salts s ON s.id = a.salt_id
                WHERE a.customer_id = ?
                ORDER BY s.name COLLATE NOCASE
                """,
                (customer_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_salts(self) -> list[dict[str, str]]:
        """Return all normalized salts for configuration forms."""
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                "SELECT id, name FROM salts ORDER BY name COLLATE NOCASE"
            ).fetchall()
            return [dict(row) for row in rows]

    def list_interactions(self) -> list[dict[str, Any]]:
        """Return all reviewed interaction records and salt names."""
        with closing(self.database.connect()) as connection:
            rows = connection.execute(
                """
                SELECT d.id, d.salt_a_id, a.name AS salt_a, d.salt_b_id, b.name AS salt_b,
                       d.severity, d.description, d.recommendation, d.source,
                       d.reviewed_by, d.reviewed_at
                FROM drug_interactions d
                JOIN salts a ON a.id = d.salt_a_id
                JOIN salts b ON b.id = d.salt_b_id
                ORDER BY a.name COLLATE NOCASE, b.name COLLATE NOCASE
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def get_user_role(
        self, user_id: str, connection: Optional[sqlite3.Connection] = None
    ) -> Optional[str]:
        if connection is None:
            with closing(self.database.connect()) as conn:
                return self.get_user_role(user_id, conn)
        row = connection.execute(
            "SELECT role FROM users WHERE user_id = ? AND active = 1", (user_id,)
        ).fetchone()
        return row["role"] if row else None

    def save_interaction(
        self,
        *,
        salt_a: str,
        salt_b: str,
        severity: str,
        description: str,
        recommendation: str,
        source: str,
        reviewed_by: str,
        interaction_id: Optional[str] = None,
    ) -> str:
        """Insert or update one interaction and record the administrator audit event."""
        if salt_a.casefold() == salt_b.casefold():
            raise ValueError("An interaction requires two different salts.")
        saved_id = interaction_id or f"INT-{uuid.uuid4().hex}"
        with self.database.transaction() as connection:
            salt_ids = self.repository.ensure_salts([salt_a, salt_b], connection)
            salt_a_id = salt_ids[salt_a.casefold()]
            salt_b_id = salt_ids[salt_b.casefold()]
            if salt_a_id > salt_b_id:
                salt_a_id, salt_b_id = salt_b_id, salt_a_id
            if interaction_id:
                cursor = connection.execute(
                    """
                    UPDATE drug_interactions
                    SET salt_a_id = ?, salt_b_id = ?, severity = ?, description = ?,
                        recommendation = ?, source = ?, reviewed_by = ?,
                        reviewed_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        salt_a_id, salt_b_id, severity, description, recommendation,
                        source, reviewed_by, interaction_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ValueError("Interaction to edit was not found.")
            else:
                connection.execute(
                    """
                    INSERT INTO drug_interactions (
                        id, salt_a_id, salt_b_id, severity, description,
                        recommendation, source, reviewed_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        saved_id, salt_a_id, salt_b_id, severity, description,
                        recommendation, source, reviewed_by,
                    ),
                )
            self.repository.record_audit(
                connection, reviewed_by,
                "drug_interaction_update" if interaction_id else "drug_interaction_create",
                "drug_interaction", saved_id,
                {"salt_a_id": salt_a_id, "salt_b_id": salt_b_id, "severity": severity},
            )
        return saved_id

    def bulk_import_interactions(
        self, rows: Sequence[dict[str, str]], reviewed_by: str
    ) -> int:
        """Import reviewed interaction rows, ordering salt ID pairs before writes."""
        with self.database.transaction() as connection:
            names = [
                name for row in rows for name in (row["salt_a"], row["salt_b"])
            ]
            salt_ids = self.repository.ensure_salts(names, connection)
            saved_ids = []
            for row in rows:
                salt_a_id = salt_ids[row["salt_a"].casefold()]
                salt_b_id = salt_ids[row["salt_b"].casefold()]
                if salt_a_id == salt_b_id:
                    raise ValueError("An interaction requires two different salts.")
                if salt_a_id > salt_b_id:
                    salt_a_id, salt_b_id = salt_b_id, salt_a_id
                existing = connection.execute(
                    "SELECT id FROM drug_interactions WHERE salt_a_id = ? AND salt_b_id = ?",
                    (salt_a_id, salt_b_id),
                ).fetchone()
                interaction_id = (
                    existing["id"] if existing else f"INT-{uuid.uuid4().hex}"
                )
                connection.execute(
                    """
                    INSERT INTO drug_interactions (
                        id, salt_a_id, salt_b_id, severity, description,
                        recommendation, source, reviewed_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(salt_a_id, salt_b_id) DO UPDATE SET
                        severity = excluded.severity,
                        description = excluded.description,
                        recommendation = excluded.recommendation,
                        source = excluded.source,
                        reviewed_by = excluded.reviewed_by,
                        reviewed_at = CURRENT_TIMESTAMP
                    """,
                    (
                        interaction_id, salt_a_id, salt_b_id, row["severity"],
                        row["description"], row["recommendation"], row["source"],
                        reviewed_by,
                    ),
                )
                saved_ids.append(interaction_id)
            self.repository.record_audit(
                connection, reviewed_by, "drug_interaction_import", "drug_interaction",
                "bulk-import", {"row_count": len(rows), "interaction_ids": saved_ids},
            )
        return len(rows)

    def save_customer_allergy(
        self, customer_id: str, salt_name: str, note: str, user_id: str
    ) -> str:
        with self.database.transaction() as connection:
            salt_id = self.repository.ensure_salts([salt_name], connection)[
                salt_name.casefold()
            ]
            exists = connection.execute(
                "SELECT 1 FROM customer_allergies WHERE customer_id = ? AND salt_id = ?",
                (customer_id, salt_id),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO customer_allergies (customer_id, salt_id, note) VALUES (?, ?, ?)
                ON CONFLICT(customer_id, salt_id) DO UPDATE SET note = excluded.note
                """,
                (customer_id, salt_id, note),
            )
            self.repository.record_audit(
                connection, user_id,
                "customer_allergy_update" if exists else "customer_allergy_add",
                "customer_allergy", f"{customer_id}:{salt_id}",
                {"salt_id": salt_id, "note": note},
            )
            return salt_id

    def delete_customer_allergy(
        self, customer_id: str, salt_id: str, user_id: str
    ) -> bool:
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM customer_allergies WHERE customer_id = ? AND salt_id = ?",
                (customer_id, salt_id),
            )
            if cursor.rowcount:
                self.repository.record_audit(
                    connection, user_id, "customer_allergy_delete", "customer_allergy",
                    f"{customer_id}:{salt_id}", {"salt_id": salt_id},
                )
            return cursor.rowcount > 0

    def save_override(
        self,
        invoice_id: str,
        interaction_id: Optional[str],
        pharmacist_id: str,
        reason: str,
        warning_details: dict[str, Any],
        connection: sqlite3.Connection,
    ) -> None:
        override_id = f"IOV-{uuid.uuid4().hex}"
        connection.execute(
            """
            INSERT INTO interaction_overrides (
                id, invoice_id, interaction_id, pharmacist_id, reason
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (override_id, invoice_id, interaction_id, pharmacist_id, reason),
        )
        self.repository.record_audit(
            connection, pharmacist_id, "interaction_override", "sales_invoice", invoice_id,
            {
                "override_id": override_id,
                "interaction_id": interaction_id,
                "reason": reason,
                **warning_details,
            },
        )
