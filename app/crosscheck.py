"""Cross-verify two documents: PDF against PDF, or PDF against Excel."""

from collections import defaultdict
from decimal import Decimal

from rapidfuzz import fuzz, process
from rapidfuzz.distance import Levenshtein

from .validate import LABELS, number_key, supplier_key

COMPARED = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total")
TOLERANCE = Decimal("0.02")


def compare(left: list[dict], right: list[dict]) -> dict:
    """Each invoice is a row of `invoices` plus `items`. Every invoice appears exactly once in the result."""
    pairs, left_only, right_only = _match(left, right)
    # A register without a date column is not missing the date of every invoice.
    shared = {f for f in COMPARED if any(a[f] is not None for a in left) and any(b[f] is not None for b in right)}
    results = []
    for a, b, matched_by in pairs:
        differences = _differences(a, b, shared)
        results.append(
            {
                "status": "mismatch" if differences else "match",
                "matched_by": matched_by,
                "left": _brief(a),
                "right": _brief(b),
                "differences": differences,
            }
        )
    results += [{"status": "left_only", "left": _brief(a), "right": None, "differences": []} for a in left_only]
    results += [{"status": "right_only", "left": None, "right": _brief(b), "differences": []} for b in right_only]
    order = {"mismatch": 0, "left_only": 1, "right_only": 2, "match": 3}
    results.sort(key=lambda r: order[r["status"]])
    counts = {s: sum(r["status"] == s for r in results) for s in order}
    return {"summary": counts, "results": results}


def _match(left: list[dict], right: list[dict]):
    pairs = []
    by_number: dict[str, list[dict]] = defaultdict(list)
    for b in right:
        if key := number_key(b["invoice_number"]):
            by_number[key].append(b)
    used: set = set()
    rest = []
    for a in left:
        options = [b for b in by_number.get(number_key(a["invoice_number"]) or "", []) if b["id"] not in used]
        if options:
            best = max(options, key=lambda b: _similarity(a, b))
            used.add(best["id"])
            pairs.append((a, best, "invoice number"))
        else:
            rest.append(a)

    # A misread or missing number: supplier or number must be close, and total or date must agree.
    by_fact: dict[tuple, list[dict]] = defaultdict(list)
    for b in right:
        if b["id"] not in used:
            for fact in ("total", "invoice_date"):
                if b[fact] is not None:
                    by_fact[(fact, b[fact])].append(b)
    left_only = []
    for a in rest:
        nearby = {b["id"]: b for f in ("total", "invoice_date") if a[f] is not None for b in by_fact.get((f, a[f]), [])}
        options = [(s, b) for b in nearby.values() if b["id"] not in used and (s := _similarity(a, b)) >= 3]
        if options:
            best = max(options, key=lambda o: o[0])[1]
            used.add(best["id"])
            pairs.append((a, best, "similar details"))
        else:
            left_only.append(a)
    return pairs, left_only, [b for b in right if b["id"] not in used]


def _similarity(a: dict, b: dict) -> int:
    na, nb = number_key(a["invoice_number"]), number_key(b["invoice_number"])
    # Consecutive numbers from one supplier are different invoices, not typos.
    close_number = bool(na and nb) and len(na) >= 4 and Levenshtein.distance(na, nb, score_cutoff=1) <= 1
    same_total = a["total"] is not None and a["total"] == b["total"]
    if not same_total and not close_number and na != nb:
        return 0  # date and supplier alone never make a match
    if na != nb and not same_total and a["total"] is not None and b["total"] is not None:
        return 0  # 1003 and 1004 with different totals are two invoices, even on the same day
    score = 2 if same_total else 0
    if a["invoice_date"] and a["invoice_date"] == b["invoice_date"]:
        score += 1
    if _same_name(a["supplier_name"], b["supplier_name"]):
        score += 1
    if na and nb:
        score += 1 if close_number else -1
    return score


def _same_name(a: str | None, b: str | None) -> bool:
    ka, kb = supplier_key(a), supplier_key(b)
    return bool(ka and kb) and fuzz.ratio(ka, kb) >= 88


def _differences(a: dict, b: dict, shared: set[str]) -> list[dict]:
    out = []
    for name in COMPARED:
        x, y = a[name], b[name]
        if x is None and y is None:
            continue
        if x is None or y is None:
            if name in shared and name in ("invoice_number", "invoice_date", "total"):
                out.append(_difference(name, x, y, "missing"))
            continue
        if name == "invoice_number":
            same = number_key(x) == number_key(y)
        elif name in ("supplier_name", "customer_name"):
            same = _same_name(x, y)
        elif isinstance(x, Decimal):
            same = abs(x - y) <= TOLERANCE
        else:
            same = x == y
        if not same:
            out.append(_difference(name, x, y, "different"))
    if a["items"] and b["items"]:
        out += _item_differences(a["items"], b["items"])
    return out


def _difference(name: str, x, y, kind: str) -> dict:
    entry = {"field": name, "label": LABELS.get(name, name), "left": _plain(x), "right": _plain(y), "kind": kind}
    if isinstance(x, Decimal) and isinstance(y, Decimal):
        entry["delta"] = str(y - x)
    return entry


def _item_differences(left: list[dict], right: list[dict]) -> list[dict]:
    out = []
    remaining = dict(enumerate(right))
    for item in left:
        names = {k: (r["description"] or "").lower() for k, r in remaining.items()}
        best = process.extract((item["description"] or "").lower(), names, scorer=fuzz.token_sort_ratio, limit=5, score_cutoff=70)
        if not best:
            out.append(_difference("line_items", _item_text(item), None, "missing") | {"label": "Line item"})
            continue
        # Several rows can share a description: prefer the one with the same amount.
        top = best[0][1]
        key = next((k for _, s, k in best if s >= top - 3 and remaining[k]["amount"] == item["amount"]), best[0][2])
        other = remaining.pop(key)
        if any(
            item[f] is not None and other[f] is not None and abs(item[f] - other[f]) > TOLERANCE
            for f in ("quantity", "unit_price", "amount")
        ):
            out.append(_difference("line_items", _item_text(item), _item_text(other), "different") | {"label": "Line item"})
    for other in remaining.values():
        out.append(_difference("line_items", None, _item_text(other), "missing") | {"label": "Line item"})
    return out


def _item_text(item: dict) -> str:
    text = item["description"] or "No description"
    if item["quantity"] is not None and item["unit_price"] is not None:
        text += f", {item['quantity'].normalize():f} x {item['unit_price'].normalize():f}"
    return f"{text} = {item['amount']}" if item["amount"] is not None else text


def _plain(value):
    return None if value is None else str(value)


def _brief(row: dict) -> dict:
    return {"id": str(row["id"]), "seq": row["seq"], "page": row["page_from"], **{f: _plain(row[f]) for f in COMPARED}}
