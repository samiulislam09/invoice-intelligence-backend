import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Money = Annotated[Decimal, Field(max_digits=17, decimal_places=2)]
Number = Annotated[Decimal, Field(max_digits=17, decimal_places=4)]


def _email(value: str) -> str:
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+", value):
        raise ValueError("This is not an email address.")
    return value


Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=254), AfterValidator(_email)]
_COMMON = {"password", "password1", "12345678", "123456789", "1234567890", "qwertyuiop", "qwerty123", "11111111", "iloveyou"}


class Login(BaseModel):
    email: Email
    password: Annotated[SecretStr, Field(max_length=128)]


class Credentials(Login):
    @field_validator("password")
    @classmethod
    def strong_enough(cls, value: SecretStr, info) -> SecretStr:
        password = value.get_secret_value()
        if len(password) < 8:
            raise ValueError("Use at least 8 characters.")
        if password.lower() in _COMMON or password.lower() == info.data.get("email"):
            raise ValueError("This password is too easy to guess.")
        return value


class User(BaseModel):
    id: UUID
    email: str


class Session(BaseModel):
    token: str
    expires_at: dt.datetime
    user: User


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
