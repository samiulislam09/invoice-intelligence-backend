import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

TEXT_FIELDS = ("invoice_number", "supplier_name", "customer_name", "currency")
AMOUNT_FIELDS = ("subtotal", "discount", "shipping", "tax", "total")
FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", *AMOUNT_FIELDS)
REQUIRED = ("invoice_number", "invoice_date", "supplier_name", "total")


@dataclass(slots=True)
class Value:
    value: Any
    confidence: float
    source: str  # rule | sheet | llm | manual
    page: int | None = None
    raw: str = ""
    bbox: list[float] | None = None

    def evidence(self) -> dict:
        return {
            "confidence": round(self.confidence, 2),
            "source": self.source,
            "page": self.page,
            "raw": self.raw[:300],
            "bbox": self.bbox,
        }


@dataclass(slots=True)
class Item:
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None


@dataclass(slots=True)
class Invoice:
    page_from: int
    page_to: int
    fields: dict[str, Value] = field(default_factory=dict)
    items: list[Item] = field(default_factory=list)
    date_options: list[dt.date] = field(default_factory=list)  # set when the date is ambiguous
    date_raw: str = ""

    def get(self, name: str) -> Any:
        v = self.fields.get(name)
        return v.value if v else None

    def is_empty(self) -> bool:
        """Not an invoice: no number and no amounts."""
        return not any(self.get(f) is not None for f in ("invoice_number", "subtotal", "total")) and not self.items
