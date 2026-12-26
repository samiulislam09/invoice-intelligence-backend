"""Gemini, or Groq when Gemini fails, fills in what the rules could not read with confidence.

The model is not trusted: a value is used only if its quote is really in the document.
"""

import base64
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import httpx
from rapidfuzz import fuzz

from ..config import settings
from .rules import balances
from .types import AMOUNT_FIELDS, FIELDS, REQUIRED, Invoice, Item, Value
from .values import SYMBOLS, find_currency, infer_day_first, parse_amount, parse_date, uses_comma_decimal

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
NAMES = {"gemini": "Gemini", "groq": "Groq"}
PROMPT = Path(__file__).with_name("prompt.md").read_text()
SCAN_CONFIDENCE = 0.6  # below the review threshold
CONFIRMED = 0.9  # read the same from the text and from the image
MAX_CHARS = 14_000  # per invoice; keeps five invoices well inside one request
GROQ_MAX_CHARS = 6_000  # with an image and the answer this has to fit 8,000 tokens a minute
GROQ_MAX_TOKENS = 2_500
# Groq enforces the schema but doesn't show it to the model, which then tries to write amounts as bare numbers and fails.
GROQ_FORMAT = """
Answer with JSON only. Every value is a JSON string in double quotes, amounts and quantities too; only `page` is a number.
A field: {"value": "1234.50", "quote": "Total 1,234.50", "page": 1}, or null.
A line item: {"description": "Paper A4", "quantity": "2", "unit_price": "4.50", "amount": "9.00"}.
Use null for what is not printed.
The answer: {"documents": [{"id": "<id of the document>", <every field>, "line_items": [...]}]}.
The fields are: """ + ", ".join(FIELDS)

_FIELD = {
    "anyOf": [
        {"type": "null"},
        {
            "type": "object",
            "required": ["value", "quote", "page"],
            "properties": {"value": {"type": "string"}, "quote": {"type": "string"}, "page": {"type": "integer"}},
        },
    ]
}
_TEXT = {"anyOf": [{"type": "null"}, {"type": "string"}]}
SCHEMA = {
    "type": "object",
    "required": ["documents"],
    "properties": {
        "documents": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", *FIELDS, "line_items"],
                "properties": {
                    "id": {"type": "string"},
                    **{f: _FIELD for f in FIELDS},
                    "line_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["description", "quantity", "unit_price", "amount"],
                            "properties": {k: _TEXT for k in ("description", "quantity", "unit_price", "amount")},
                        },
                    },
                },
            },
        }
    },
}


class LLMError(Exception):
    """The call failed. `retry_after` is set when trying again later can help."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(slots=True)
class Request:
    id: str
    pages: dict[int, str]  # page number -> text
    image: bytes | None = None  # PNG, for scans the OCR could not read well
    others: list[dict[int, str]] = field(default_factory=list)  # more readings of the same pages, to check quotes against


def needs_llm(invoice: Invoice, threshold: float, receipt: bool = False) -> bool:
    fields = invoice.fields
    wanted = REQUIRED if receipt else (*REQUIRED, "customer_name")
    if any(f not in fields for f in wanted) and not invoice.date_options:
        return True
    if any(v.confidence < threshold for v in fields.values()) or not invoice.items:
        return True
    total, subtotal = invoice.get("total"), invoice.get("subtotal")
    return (
        total is not None
        and subtotal is not None
        and not balances(subtotal, invoice.get("discount"), invoice.get("shipping"), invoice.get("tax"), total)
    )


def _document(request: Request, limit: int) -> str:
    parts = [f"[page {n}]\n{text}" for n, text in request.pages.items()]
    text = "\n".join(parts)
    if len(text) > limit:  # headers are at the start and totals at the end
        text = text[: limit // 2] + "\n[... pages omitted ...]\n" + text[-limit // 2 :]
    text = text.replace("</document", "< /document")
    return f'<document id="{request.id}">\n{text}\n</document>'


def providers() -> list[str]:
    """The services that have a key, in the order they are tried."""
    keys = {"gemini": settings.gemini_api_key, "groq": settings.groq_api_key}
    return [name for name, key in keys.items() if key]


def batch_size(provider: str) -> int:
    return 1 if provider == "groq" else settings.llm_invoices_per_request


def ask(requests: list[Request], client: httpx.Client | None = None, provider: str = "gemini") -> dict[str, dict]:
    """One API call for several invoices. Returns the raw answers by request id."""
    name = NAMES[provider]
    url, headers, body = _groq_call(requests) if provider == "groq" else _gemini_call(requests)
    try:
        response = (client or httpx).post(url, json=body, headers=headers, timeout=90)
    except httpx.HTTPError as e:
        raise LLMError(f"{name} can't be reached ({type(e).__name__}).", retry_after=20) from None
    if response.status_code == 429 or response.status_code >= 500:
        raise LLMError(f"{name} is busy or out of quota (HTTP {response.status_code}).", _retry_delay(response))
    if response.status_code >= 400:
        raise LLMError(f"{name} refused the request (HTTP {response.status_code}): {_error_text(response)}")
    try:
        data = response.json()
        text = data["choices"][0]["message"]["content"] if provider == "groq" else _gemini_text(data)
        return {str(d["id"]): d for d in json.loads(text)["documents"]}
    except (KeyError, IndexError, TypeError, ValueError):
        raise LLMError(f"{name} returned an answer that isn't valid JSON.", retry_after=5) from None


def _gemini_call(requests: list[Request]) -> tuple[str, dict, dict]:
    parts = [{"type": "text", "text": PROMPT}]
    for r in requests:
        parts.append({"type": "text", "text": _document(r, MAX_CHARS)})
        if r.image:
            parts.append({"type": "text", "text": f"Image of document {r.id}:"})
            parts.append({"type": "image", "mime_type": "image/png", "data": base64.b64encode(r.image).decode()})
    body = {
        "model": settings.gemini_model,
        "input": parts,
        "store": False,
        "response_format": {"type": "text", "mime_type": "application/json", "schema": SCHEMA},
        "generation_config": {"thinking_level": "low"},
    }
    return GEMINI_URL, {"x-goog-api-key": settings.gemini_api_key, "Api-Revision": "2026-05-20"}, body


def _gemini_text(data: dict) -> str:
    return "".join(
        c["text"]
        for step in data["steps"]
        if step.get("type") == "model_output"
        for c in step.get("content", [])
        if c.get("type") == "text"
    )


def _groq_call(requests: list[Request]) -> tuple[str, dict, dict]:
    parts = []
    for r in requests:
        parts.append({"type": "text", "text": _document(r, GROQ_MAX_CHARS)})
        if r.image:
            parts.append({"type": "text", "text": f"Image of document {r.id}:"})
            url = f"data:image/png;base64,{base64.b64encode(r.image).decode()}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
    body = {
        "model": settings.groq_model,
        "messages": [{"role": "system", "content": PROMPT + GROQ_FORMAT}, {"role": "user", "content": parts}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "documents", "strict": True, "schema": _strict(SCHEMA)},
        },
        "reasoning_effort": "none",
        "temperature": 0,
        "max_completion_tokens": GROQ_MAX_TOKENS,
    }
    return GROQ_URL, {"Authorization": f"Bearer {settings.groq_api_key}"}, body


def _strict(schema):
    """The same schema with additionalProperties: false on every object, which Groq's strict mode asks for."""
    if isinstance(schema, list):
        return [_strict(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _strict(v) for k, v in schema.items()}
    return out | {"additionalProperties": False} if schema.get("type") == "object" else out


def _retry_delay(response: httpx.Response) -> float:
    if (header := response.headers.get("retry-after", "")).isdigit():
        return min(float(header), 3600)
    m = re.search(r"retry (?:in|after) (\d+(?:\.\d+)?)\s*s", response.text, re.I)
    return min(float(m[1]) + 1, 3600) if m else 30


def _error_text(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["message"])[:200]
    except Exception:
        return "no details"


# ---------------------------------------------------------------- checking the answer


def _squash(text: str) -> str:
    return re.sub(r"[^\w]", "", text).lower()


def _ground(
    name: str,
    answer: dict | None,
    pages: dict[int, str],
    comma: bool,
    has_image: bool,
    others: list[dict[int, str]],
    day_first: bool | None,
) -> Value | None:
    """Turn one answer into a Value if the document supports it."""
    if not isinstance(answer, dict) or not answer.get("value") or not answer.get("quote"):
        return None
    text, quote = str(answer["value"]).strip(), str(answer["quote"]).strip()
    value: object = text
    supported = False
    if name in AMOUNT_FIELDS:
        value = parse_amount(text)
        if value is None:
            return None
        numbers = re.findall(r"\d[\d.,' ]*", quote)
        supported = any(parse_amount(n, comma) == abs(value) for n in numbers)
        if name == "discount":
            value = abs(value)
    elif name == "invoice_date":
        try:
            value = dt.date.fromisoformat(text)
        except ValueError:
            value = parse_date(text)[0]
        if value is None:
            return None
        printed, options, _ = parse_date(quote, day_first)
        if options:
            return None  # the document itself is ambiguous; a person decides
        supported = printed == value
    elif name == "currency":
        value = text.upper()
        found = find_currency(quote.upper())
        supported = bool(found and found[0] == value) or SYMBOLS.get(quote.strip()[:1]) == value
    else:
        supported = bool(_squash(text)) and _squash(text) in _squash(quote)

    page = answer.get("page")
    texts = [(n, t) for reading in (pages, *others) for n, t in reading.items()]
    where = [n for n, t in texts if len(_squash(quote)) > 0 and _squash(quote) in _squash(t)]
    if supported and where:
        return Value(value, 0.9, "llm", page if page in where else where[0], quote)
    if supported and has_image:
        # Read from the picture, so it can't be checked against the text: a person must confirm it.
        return Value(value, 0.5, "llm", page if page in pages else next(iter(pages)), quote)
    return None


def _ground_items(answers: list, pages: dict[int, str], comma: bool) -> list[Item]:
    text = "\n".join(pages.values())
    printed = {parse_amount(n, comma) for n in re.findall(r"\d[\d.,']*(?: \d{3}[.,]\d{2})?", text)}
    printed |= {parse_amount(n, comma) for n in re.findall(r"\d[\d.,']*", text)}
    squashed = _squash(text)
    items = []
    for a in answers if isinstance(answers, list) else []:
        numbers = {}
        for k in ("quantity", "unit_price", "amount"):
            v = parse_amount(str(a.get(k) or ""))
            numbers[k] = v if v is not None and abs(v) in printed else None
        description = (a.get("description") or "").strip() or None
        if description and _squash(description) not in squashed and fuzz.partial_ratio(_squash(description), squashed) < 85:
            description = None
        if numbers["amount"] is not None:
            items.append(Item(description, **numbers))
    return items


def merge(
    invoice: Invoice,
    answer: dict,
    pages: dict[int, str],
    threshold: float,
    has_image: bool = False,
    scanned: bool = False,
    others: list[dict[int, str]] = (),
) -> list[str]:
    """Fill gaps in place. Returns the fields that were changed.

    On a scan the quote is checked against OCR text, which can be misread itself. So there a filled value
    waits for a person, and agreeing with the rules proves nothing: both read the same text.

    With an image the model reads the page itself. That is a second, independent reading, and on a poor scan the
    better one: agreement confirms a value, and where they differ its value is used, but a person has to confirm it.
    """
    comma = uses_comma_decimal("\n".join(pages.values()))
    day_first = infer_day_first(["\n".join(reading.values()) for reading in (pages, *others)])
    changed = []
    for name in FIELDS:
        if name == "invoice_date" and invoice.date_options:
            continue
        found = _ground(name, answer.get(name), pages, comma, has_image, others, day_first)
        if not found:
            continue
        sure = found.confidence >= threshold
        if scanned:
            found.confidence = min(found.confidence, SCAN_CONFIDENCE)
        known = invoice.fields.get(name)
        if known is None:
            invoice.fields[name] = found
            changed.append(name)
        elif _same(known.value, found.value):
            if has_image:
                known.confidence = max(known.confidence, CONFIRMED)
            elif not scanned:
                known.confidence = max(known.confidence, min(0.95, found.confidence + 0.05))
        elif has_image and scanned:
            found.confidence = min(found.confidence, SCAN_CONFIDENCE)
            invoice.fields[name] = found
            changed.append(name)
        elif known.confidence < threshold and found.confidence > known.confidence:
            invoice.fields[name] = found
            changed.append(name)
        elif sure:
            known.confidence = min(known.confidence, 0.65)  # they disagree: a person decides
    items = _ground_items(answer.get("line_items"), pages, comma)
    if items and _items_fit(items, invoice) > _items_fit(invoice.items, invoice):
        invoice.items = items
        changed.append("line_items")
    return changed


def _same(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return _squash(a) == _squash(b)
    return a == b


def _items_fit(items: list[Item], invoice: Invoice) -> int:
    """0 = none, 1 = some rows, 2 = the rows add up to the subtotal or total."""
    if not items:
        return 0
    total = sum((i.amount or Decimal(0) for i in items), Decimal(0))
    targets = [invoice.get("subtotal"), invoice.get("total")]
    return 2 if any(t is not None and abs(total - t) <= Decimal("0.05") for t in targets) else 1
