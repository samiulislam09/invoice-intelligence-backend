import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from ..db import tx
from ..search import Filters, search
from .security import Owner

router = APIRouter(prefix="/search", tags=["search"])
Part = Annotated[str | None, Query(min_length=1, max_length=200)]


@router.get("")
def search_invoices(
    owner: Owner,
    q: str = Query("", max_length=300),
    mode: Literal["hybrid", "keyword", "semantic"] = "hybrid",
    supplier: Part = None,
    customer: Part = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    status: Literal["valid", "needs_review", "approved"] | None = None,
    kind: Literal["pdf", "image", "xlsx", "xls", "csv"] | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    total_min: Decimal | None = None,
    total_max: Decimal | None = None,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    """Keyword search supports "exact phrases", OR and -exclusions. Semantic search finds related meaning."""
    filters = Filters(supplier, customer, currency, status, kind, date_from, date_to, total_min, total_max)
    with tx() as conn:
        return search(conn, owner, q.replace("\x00", "").strip(), mode, filters, limit, offset)
