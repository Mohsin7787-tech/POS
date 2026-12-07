from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, Optional


class Severity(str, Enum):
    """Configured severity for pharmacist-reviewed interaction records."""

    CONTRAINDICATED = "CONTRAINDICATED"
    MAJOR = "MAJOR"
    MODERATE = "MODERATE"
    MINOR = "MINOR"


@dataclass(frozen=True)
class InteractionWarning:
    """Decision-support warning raised for a POS cart."""

    kind: Literal["INTERACTION", "ALLERGY", "DUPLICATE_THERAPY"]
    severity: Severity
    medicine_a: str
    medicine_b: Optional[str]
    salt_a: str
    salt_b: Optional[str]
    description: str
    recommendation: str
    source: str
    interaction_id: Optional[str] = None


def normalize_salt_names(value: str) -> list[str]:
    """Split a generic-salt string and deduplicate its names without case sensitivity."""
    names: list[str] = []
    seen: set[str] = set()
    for raw_name in value.replace(",", "+").split("+"):
        name = raw_name.strip()
        key = name.casefold()
        if name and key not in seen:
            names.append(name)
            seen.add(key)
    return names
