import pymupdf
import pytest

from .samples import pdf_bytes

ROWS = [
    ("K-101", "2026-01-10", "Brightline Office", "Ergonomic desk chair", "450.00", "EUR"),
    ("K-102", "2026-02-10", "Harbour Seafood", "Fresh salmon fillets", "90.00", "EUR"),
    ("K-103", "2026-03-10", "Volt Electrical", "Copper cable 100m", "210.00", "GBP"),
    ("K-104", "2026-04-10", "CloudNine Hosting", "Web server rental, monthly", "35.00", "USD"),
]


@pytest.fixture
def library(client, work):
    csv = "Invoice No,Invoice Date,Supplier,Description,Qty,Line Total,Total,Currency\n"
    csv += "\n".join(f'{n},{d},{s},"{i}",1,{t},{t},{c}' for n, d, s, i, t, c in ROWS)
    client.post("/api/documents", files=[("files", ("r.csv", csv.encode())), ("files", ("p.pdf", pdf_bytes()))])
    work()
    return client


def find(client, **params) -> list:
    r = client.get("/api/search", params=params)
    assert r.status_code == 200, r.text
    return [x["invoice_number"] for x in r.json()["results"]]


def test_keyword_search(library):
    assert find(library, q="salmon", mode="keyword") == ["K-102"]
    assert find(library, q="inv-2041", mode="keyword") == ["INV-2041"]
    assert find(library, q="2041", mode="keyword") == ["INV-2041"]  # part of a number
    assert find(library, q='"desk chair"', mode="keyword") == ["K-101"]
    assert find(library, q="Market Street", mode="keyword") == ["INV-2041"]  # only in the page text
    assert find(library, q="zeppelin", mode="keyword") == []


def test_snippet_marks_the_match(library):
    hit = library.get("/api/search", params={"q": "salmon", "mode": "keyword"}).json()["results"][0]
    assert "\x02salmon\x03" in hit["snippet"]


@pytest.mark.parametrize(
    "q,expected",
    [("furniture for sitting", "K-101"), ("fish", "K-102"), ("electric wiring", "K-103"), ("website hosting", "K-104")],
)
def test_semantic_search_finds_meaning(library, q, expected):
    assert find(library, q=q, mode="semantic")[0] == expected


def test_semantic_search_in_pdfs(client, work):
    boring = [("Ledger paper", "1", "1.00", "1.00")]
    pages = [{"number": f"P-{n}", "items": boring} for n in range(8)]
    pages[5] = {"number": "P-55", "items": [("Safety gloves size L", "1", "1.00", "1.00")]}
    client.post("/api/documents", files=[("files", ("many.pdf", pdf_bytes(*pages)))])
    work()
    assert find(client, q="hand protection", mode="semantic")[0] == "P-55"


def test_hybrid_puts_exact_matches_first(library):
    assert find(library, q="K-103")[0] == "K-103"


def test_filters(library):
    assert find(library, supplier="harbour") == ["K-102"]
    assert find(library, date_from="2026-02-01", date_to="2026-03-10") == ["K-103", "K-102"]
    assert set(find(library, total_min=200, total_max=300, currency="GBP")) == {"INV-2041", "K-103"}
    assert find(library, kind="pdf") == ["INV-2041"]
    assert find(library, q="food", mode="semantic", currency="GBP", total_max=215) in (["K-103"], [])  # never K-102


def test_corrected_values_are_searchable(library, work):
    hit = library.get("/api/search", params={"q": "K-102"}).json()["results"][0]
    library.patch(f"/api/invoices/{hit['id']}", json={"supplier_name": "Ocean Traders"})
    assert find(library, q="Ocean", mode="keyword") == ["K-102"]
    assert work() == 1
    assert find(library, q="Ocean Traders", mode="semantic")[0] == "K-102"


def test_pages_without_an_invoice_are_found(client, work):
    doc = pymupdf.open(stream=pdf_bytes(), filetype="pdf")
    doc.new_page(0).insert_text((50, 80), "Covering letter about the marmalade shipment")
    client.post("/api/documents", files=[("files", ("mixed.pdf", doc.tobytes()))])
    work()
    pages = client.get("/api/search", params={"q": "marmalade"}).json()["pages"]
    assert [(p["filename"], p["page_no"]) for p in pages] == [("mixed.pdf", 1)]


@pytest.mark.parametrize("q", ["'; DROP TABLE invoices; --", "%", '"', "\\", "a" * 300, "( & | !"])
def test_odd_queries_are_safe(library, q):
    for mode in ("keyword", "hybrid"):
        find(library, q=q, mode=mode)
    assert library.get("/api/search", params={"currency": "x"}).status_code == 422


def test_a_cut_off_count_is_marked(client, work):
    rows = "\n".join(f"K-{n},Foo Ltd,{n}.00" for n in range(1, 151))
    client.post("/api/documents", files=[("files", ("r.csv", f"Invoice No,Supplier,Total\n{rows}\n".encode()))])
    work()
    results = {m: client.get("/api/search", params={"q": "foo", "mode": m}).json() for m in ("hybrid", "keyword", "semantic")}
    assert {m: r["capped"] for m, r in results.items()} == {"hybrid": True, "keyword": False, "semantic": True}
    assert results["keyword"]["total"] == 150
