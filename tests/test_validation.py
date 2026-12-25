import datetime as dt
import uuid
from decimal import Decimal as D

import pytest

from app.crosscheck import compare
from app.extract.types import Invoice, Item, Value
from app.validate import number_key, status_for, supplier_key, validate

TODAY = dt.date(2026, 6, 1)
GOOD = {
    "invoice_number": "A-1", "invoice_date": dt.date(2026, 5, 1), "supplier_name": "Foo Ltd", "customer_name": "Bar",
    "currency": "EUR", "subtotal": D("100.00"), "tax": D("20.00"), "total": D("120.00"),
}  # fmt: skip
ITEMS = [Item("Nut", D(2), D("30"), D("60.00")), Item("Bolt", D(4), D("10"), D("40.00"))]


def invoice(items=ITEMS, conf=0.95, **changes) -> Invoice:
    values = {k: v for k, v in (GOOD | changes).items() if v is not None}
    return Invoice(1, 1, {k: Value(v, conf, "rule") for k, v in values.items()}, list(items))


def codes(inv: Invoice) -> set:
    return {i.code for i in validate(inv, 0.7, TODAY)}


def test_correct_invoice_passes():
    issues = validate(invoice(), 0.7, TODAY)
    assert issues == [] and status_for(issues) == "valid"


@pytest.mark.parametrize("changes,code", [
    ({"invoice_number": None}, "missing_field"),
    ({"total": None}, "missing_field"),
    ({"total": D("121.00")}, "total_mismatch"),
    ({"tax": D("-20.00")}, "negative_amount"),
    ({"subtotal": D("20"), "tax": D("100")}, "unusual_tax"),
    ({"invoice_date": dt.date(2026, 9, 1)}, "future_date"),
    ({"invoice_date": dt.date(1999, 9, 1)}, "old_date"),
    ({"items": [Item("Nut", D(2), D(30), D("60.00"))]}, "line_sum_mismatch"),
    ({"items": [Item("Nut", D(2), D(30), D("100.00"))]}, "line_mismatch"),
    ({"items": [Item("Nut", D(2), D(30), None)]}, "line_amount_missing"),
    ({"conf": 0.5}, "low_confidence"),
])  # fmt: skip
def test_problems_are_flagged_for_review(changes, code):
    issues = validate(invoice(**changes), 0.7, TODAY)
    assert code in {i.code for i in issues} and status_for(issues) == "needs_review"


def test_a_total_with_nothing_to_check_it_against_is_flagged():
    lone = invoice(items=[], subtotal=None, tax=None)
    assert codes(lone) == {"unverified_total"}
    assert validate(lone, 0.7, TODAY, printed=False) == []  # normal in a register
    assert "unverified_total" not in codes(invoice(subtotal=None, tax=None, items=[Item("All", D(1), D(120), D("120.00"))]))


def test_ambiguous_date_names_both_readings():
    inv = invoice(invoice_date=None)
    inv.date_options, inv.date_raw = [dt.date(2026, 4, 3), dt.date(2026, 3, 4)], "03/04/2026"
    (issue,) = validate(inv, 0.7, TODAY)
    assert issue.message == '"03/04/2026" can mean 3 April 2026 or 4 March 2026.'


def test_discount_and_shipping_are_part_of_the_total():
    assert codes(invoice(discount=D(10), shipping=D(5), total=D("115.00"))) == set()


def test_rounding_is_tolerated():
    assert codes(invoice(items=[Item("Bulk", D(3000), D("0.03"), D("100.00"))])) == set()  # 0.0333 printed as 0.03
    assert codes(invoice(total=D("120.01"))) == set()


def test_line_amounts_may_include_tax():
    assert codes(invoice(items=[Item("All", None, None, D("120.00"))])) == set()


def test_credit_note_is_not_an_error():
    inv = invoice(items=[], subtotal=D(-100), tax=D(-20), total=D(-120))
    assert codes(inv) == {"credit_note"}


def test_keys():
    assert number_key("inv 001") == number_key("INV-001") == "INV001"
    assert supplier_key("Foo Trading, Inc.") == supplier_key("FOO TRADING") != supplier_key("Bar")
    assert supplier_key("Acme Retail Incorporated") == supplier_key("Acme Retail Inc")
    assert supplier_key("The Company") is not None


# ---- cross-verification


def row(items=(), **changes) -> dict:
    base = {"id": uuid.uuid4(), "seq": 1, "page_from": 1, "discount": None, "shipping": None} | GOOD | changes
    return base | {"items": [{"description": d, "quantity": q, "unit_price": p, "amount": a} for d, q, p, a in items]}


def test_crosscheck_reports_every_invoice_once():
    left = [row(), row(invoice_number="A-2"), row(invoice_number="B-900", supplier_name="Zed", total=D(5))]
    right = [
        row(invoice_number="a1"),
        row(invoice_number="A-2", total=D("125.00")),
        row(invoice_number="C-5", supplier_name="Q", total=D(9)),
    ]
    out = compare(left, right)
    assert out["summary"] == {"mismatch": 1, "left_only": 1, "right_only": 1, "match": 1}
    (difference,) = out["results"][0]["differences"]
    assert (difference["field"], difference["left"], difference["right"], difference["delta"]) == (
        "total",
        "120.00",
        "125.00",
        "5.00",
    )


def test_crosscheck_matches_a_misread_number():
    out = compare([row(invoice_number="INV-2041")], [row(invoice_number="INV-2O41")])
    assert out["results"][0]["matched_by"] == "similar details"
    assert out["results"][0]["differences"][0]["field"] == "invoice_number"


def test_crosscheck_does_not_pair_different_invoices_of_one_supplier():
    out = compare([row(invoice_number="INV-2041", total=D(7))], [row(invoice_number="INV-9988")])
    assert out["summary"]["left_only"] == out["summary"]["right_only"] == 1


def test_crosscheck_does_not_pair_consecutive_invoices_with_different_totals():
    out = compare([row(invoice_number="CMP-1003")], [row(invoice_number="CMP-1004", total=D(7))])
    assert out["summary"]["left_only"] == out["summary"]["right_only"] == 1


def test_crosscheck_ignores_columns_a_register_does_not_have():
    assert compare([row()], [row(customer_name=None, tax=None, subtotal=None)])["summary"]["match"] == 1


def test_crosscheck_compares_line_items():
    a = row(items=[("Copper pipe", D(2), D(5), D(10)), ("Clamp", D(1), D(3), D(3))])
    b = row(items=[("copper pipe", D(3), D(5), D(15)), ("Valve", D(1), D(9), D(9))])
    kinds = [(d["left"], d["right"]) for d in compare([a], [b])["results"][0]["differences"]]
    assert kinds == [
        ("Copper pipe, 2 x 5 = 10", "copper pipe, 3 x 5 = 15"),
        ("Clamp, 1 x 3 = 3", None),
        (None, "Valve, 1 x 9 = 9"),
    ]


def test_crosscheck_is_fast_enough_for_large_files():
    import time

    left = [row(invoice_number=f"L-{n:05}", total=D(n)) for n in range(3000)]
    right = [row(invoice_number=f"L-{n:05}", total=D(n)) for n in range(1000, 4000)]
    start = time.perf_counter()
    assert compare(left, right)["summary"]["match"] == 2000
    assert time.perf_counter() - start < 5
