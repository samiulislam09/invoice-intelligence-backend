import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Money = Annotated[Decimal, Field(max_digits=17, decimal_places=2)]
Number = Annotated[Decimal, Field(max_digits=17, decimal_places=4)]


class UploadResult(BaseModel):
    filename: str
    document_id: UUID | None = None
    status: Literal["queued", "duplicate", "rejected"]
    message: str | None = None


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: Text | None = None
    quantity: Number | None = None
    unit_price: Number | None = None
    amount: Money | None = None


class Correction(BaseModel):
    """Send only the fields to change. null clears a field."""

    model_config = ConfigDict(extra="forbid")
    invoice_number: Text | None = None
    invoice_date: dt.date | None = None
    supplier_name: Text | None = None
    customer_name: Text | None = None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    subtotal: Money | None = None
    discount: Money | None = None
    shipping: Money | None = None
    tax: Money | None = None
    total: Money | None = None
    line_items: Annotated[list[ItemIn], Field(max_length=5000)] | None = None


class CrosscheckIn(BaseModel):
    left_document_id: UUID
    right_document_id: UUID
