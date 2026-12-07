from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from repositories.database import PharmacyRepository


def _sales_window(days: int, today: Optional[date]) -> tuple[date, date]:
    if days <= 0:
        raise ValueError("Sales history window must be a positive number of days.")
    end_date = today or date.today()
    return end_date - timedelta(days=days - 1), end_date


def get_avg_daily_sales(
    medicine_id: str,
    days: int = 30,
    today: Optional[date] = None,
    *,
    repository: Optional[PharmacyRepository] = None,
) -> Decimal:
    """Return sold base units per calendar day; no stock-history series exists yet.

    PharmaCare records current batch stock and invoice sales, but not daily stock
    snapshots. Consequently this average cannot exclude days with zero stock.
    """
    start_date, end_date = _sales_window(days, today)
    repo = repository or PharmacyRepository()
    units = repo.sales_units_by_medicine(start_date.isoformat(), end_date.isoformat())
    return Decimal(units.get(medicine_id, 0)) / Decimal(days)


def get_velocity_for_all(
    days: int = 30,
    today: Optional[date] = None,
    *,
    repository: Optional[PharmacyRepository] = None,
) -> dict[str, Decimal]:
    """Return average daily base-unit sales for all medicines with one SQL query.

    Stockout days cannot be excluded because the current database has no stock
    history; this is the same documented limitation as ``get_avg_daily_sales``.
    """
    start_date, end_date = _sales_window(days, today)
    repo = repository or PharmacyRepository()
    totals = repo.sales_units_by_medicine(start_date.isoformat(), end_date.isoformat())
    return {medicine_id: Decimal(units) / Decimal(days) for medicine_id, units in totals.items()}
