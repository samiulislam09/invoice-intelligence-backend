"""Poor scans are read several times with different settings. Here the readings vote on each field.

Misread letters differ from one reading to the next, while a value that is read correctly stays the same.
"""

import re
from collections import defaultdict

from .rules import balances
from .types import AMOUNT_FIELDS, FIELDS, Invoice, Value

AGREED = 0.9  # most readings say the same
DISPUTED = 0.55  # below the review threshold


def vote(readings: list[Invoice]) -> Invoice:
    """The first reading is the best single one. It settles ties, and gives what can't be voted on."""
    result = Invoice(readings[0].page_from, readings[0].page_to)
    weights = [1.0 + 0.01 * (n == 0) for n in range(len(readings))]
    for name in FIELDS:
        votes: dict[object, float] = defaultdict(float)
        best: dict[object, Value] = {}
        for reading, weight in zip(readings, weights, strict=True):
            value = reading.fields.get(name)
            if value is None:
                continue
            key = _key(value.value)
            # Amounts that add up are hardly ever misread.
            votes[key] += weight * value.confidence + (name in AMOUNT_FIELDS and _adds_up(reading))
            if key not in best or value.confidence > best[key].confidence:
                best[key] = value
        if not votes:
            continue
        winner = max(votes, key=votes.get)
        value = best[winner]
        same = sum(r.fields.get(name) is not None and _key(r.fields[name].value) == winner for r in readings)
        others = sum(r.fields.get(name) is not None for r in readings) - same
        if same >= 3 and same > 2 * others:
            value.confidence = max(value.confidence, AGREED)
        elif others >= same:
            value.confidence = min(value.confidence, DISPUTED)
        result.fields[name] = value
    if "invoice_date" not in result.fields:
        unclear = next((r for r in readings if r.date_options), readings[0])
        result.date_options, result.date_raw = unclear.date_options, unclear.date_raw
    result.items = max((r for r in readings), key=lambda r: (_items_add_up(r, result), bool(r.items))).items
    return result


def _key(value: object) -> object:
    return re.sub(r"\W", "", value).lower() if isinstance(value, str) else value


def _adds_up(invoice: Invoice) -> bool:
    subtotal, total, tax = invoice.get("subtotal"), invoice.get("total"), invoice.get("tax")
    if subtotal is None or total is None or tax is None:
        return False
    return balances(subtotal, invoice.get("discount"), invoice.get("shipping"), tax, total)


def _items_add_up(reading: Invoice, result: Invoice) -> bool:
    if not reading.items or any(i.amount is None for i in reading.items):
        return False
    return sum(i.amount for i in reading.items) in (result.get("subtotal"), result.get("total"))
