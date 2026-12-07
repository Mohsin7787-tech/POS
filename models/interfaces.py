from abc import ABC, abstractmethod
from typing import Dict, Any


class Billable(ABC):
    """Abstract interface ensuring every sellable item supports pricing and sale validation."""

    @abstractmethod
    def calculate_final_price(self, quantity: int) -> float:
        pass

    @abstractmethod
    def validate_sale(self, metadata: Dict[str, Any]) -> bool:
        pass


class ReportGenerator(ABC):
    """Abstract interface for generating standardized financial and inventory reports."""

    @abstractmethod
    def generate_summary(self) -> Dict[str, Any]:
        pass
