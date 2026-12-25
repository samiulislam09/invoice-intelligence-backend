"""Search over invoices: keyword, semantic, or both combined."""

import os
from dataclasses import dataclass, fields

from .config import settings
from .validate import number_key

MIN_SIMILARITY = 0.55
CANDIDATES = 100
_model = None


def _embedder():
    global _model
    if _model is None:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")  # setup.sh downloads the model once
        from fastembed import TextEmbedding

        _model = TextEmbedding(settings.embedding_model, cache_dir=str(settings.models_dir), threads=2)
    return _model


def embed_passages(texts: list[str]) -> list:
    # The model reads about 500 tokens.
    return list(_embedder().passage_embed([t[:2000] for t in texts], batch_size=16))


def embed_query(text: str):
    return next(iter(_embedder().query_embed(text)))


@dataclass(slots=True)
class Filters:
    supplier: str | None = None
    customer: str | None = None
    currency: str | None = None
    status: str | None = None
    kind: str | None = None
    date_from: object = None
    date_to: object = None
    total_min: object = None
    total_max: object = None

    def args(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def any(self) -> bool:
        return any(v is not None for v in self.args().values())


_FILTER = """d.owner_id = %(owner)s AND (%(supplier)s::text IS NULL OR position(lower(%(supplier)s) in lower(i.supplier_name)) > 0)
  AND (%(customer)s::text IS NULL OR position(lower(%(customer)s) in lower(i.customer_name)) > 0)
  AND (%(currency)s::text IS NULL OR i.currency = %(currency)s) AND (%(status)s::text IS NULL OR i.status = %(status)s)
  AND (%(kind)s::text IS NULL OR d.kind = %(kind)s)
  AND (%(date_from)s::date IS NULL OR i.invoice_date >= %(date_from)s) AND (%(date_to)s::date IS NULL OR i.invoice_date <= %(date_to)s)
  AND (%(total_min)s::numeric IS NULL OR i.total >= %(total_min)s) AND (%(total_max)s::numeric IS NULL OR i.total <= %(total_max)s)"""
_FROM = "FROM invoices i JOIN documents d ON d.id = i.document_id"
_MATCH = """(i.tsv @@ websearch_to_tsquery('simple', %(q)s)
  OR (%(key)s::text IS NOT NULL AND position(%(key)s in i.number_key) > 0))"""


def search(conn, owner, q: str, mode: str, filters: Filters, limit: int, offset: int) -> dict:
    # Part of an invoice number is enough, but only when the query looks like one.
    key = number_key(q) if any(c.isdigit() for c in q) and len(q) >= 3 else None
    args = filters.args() | {"owner": owner, "q": q, "key": key, "limit": limit, "offset": offset, "n": CANDIDATES}
    if not q:
        total = conn.execute(f"SELECT count(*) AS n {_FROM} WHERE {_FILTER}", args).fetchone()["n"]
        ids = conn.execute(
            f"SELECT i.id {_FROM} WHERE {_FILTER} ORDER BY i.invoice_date DESC NULLS LAST, i.id LIMIT %(limit)s OFFSET %(offset)s",
            args,
        ).fetchall()
        return {"total": total, "capped": False, "results": _details(conn, [(r["id"], None) for r in ids], q), "pages": []}
    capped = False  # whether only the best matches were looked at, so that `total` is not all there is
    if mode == "keyword":
        total = conn.execute(f"SELECT count(*) AS n {_FROM} WHERE {_FILTER} AND {_MATCH}", args).fetchone()["n"]
        ids = _keyword(conn, args, "LIMIT %(limit)s OFFSET %(offset)s")
        ranked = [(i, None) for i in ids]
    else:
        similar = _semantic(conn, args, q)
        scores = dict(similar)
        order = list(scores)
        words = _keyword(conn, args, "LIMIT %(n)s") if mode == "hybrid" else []
        if words:
            order = _fuse([words, order])
        total = len(order)
        capped = len(similar) == CANDIDATES or len(words) == CANDIDATES
        ranked = [(i, scores.get(i)) for i in order[offset : offset + limit]]
    # Pages that belong to no invoice, such as letters, are only found by their text.
    pages = _loose_pages(conn, owner, q) if mode != "semantic" and not filters.any() and offset == 0 else []
    return {"total": total, "capped": capped, "results": _details(conn, ranked, q), "pages": pages}


def _keyword(conn, args: dict, limit: str) -> list:
    rows = conn.execute(
        f"""SELECT i.id {_FROM} WHERE {_FILTER} AND {_MATCH}
            ORDER BY (i.number_key IS NOT DISTINCT FROM %(key)s AND %(key)s::text IS NOT NULL) DESC,
              ts_rank(i.tsv, websearch_to_tsquery('simple', %(q)s), 1) DESC, i.id {limit}""",
        args,
    )
    return [r["id"] for r in rows]


def _semantic(conn, args: dict, q: str) -> list[tuple]:
    conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")  # keep looking when filters drop results
    conn.execute("SET LOCAL hnsw.ef_search = 100")
    rows = conn.execute(
        f"""SELECT i.id, 1 - (i.embedding <=> %(v)s) AS similarity {_FROM}
            WHERE i.embedding IS NOT NULL AND {_FILTER} ORDER BY i.embedding <=> %(v)s LIMIT %(n)s""",
        args | {"v": embed_query(q)},
    ).fetchall()
    rows.sort(key=lambda r: -r["similarity"])
    return [(r["id"], round(float(r["similarity"]), 3)) for r in rows if r["similarity"] >= MIN_SIMILARITY]


def _fuse(rankings: list[list]) -> list:
    """Reciprocal rank fusion: good places in either list count, without comparing their scores."""
    scores: dict = {}
    for ranking in rankings:
        for place, i in enumerate(ranking):
            scores[i] = scores.get(i, 0) + 1 / (60 + place)
    return sorted(scores, key=lambda i: -scores[i])


# Control characters mark the match, so the page can highlight it without trusting HTML from a document.
_HEADLINE = "StartSel=\x02, StopSel=\x03, MaxWords=24, MinWords=10, MaxFragments=1"


def _details(conn, ranked: list[tuple], q: str) -> list[dict]:
    rows = conn.execute(
        """SELECT i.id, i.document_id, i.seq, d.filename, d.kind, i.page_from, i.page_to, i.invoice_number, i.invoice_date,
             i.supplier_name, i.customer_name, i.currency, i.total::text, i.status,
             CASE WHEN i.tsv @@ websearch_to_tsquery('simple', %(q)s) THEN ts_headline('simple',
               left(i.search_text, 100000), websearch_to_tsquery('simple', %(q)s), %(options)s) END AS snippet
           FROM invoices i JOIN documents d ON d.id = i.document_id WHERE i.id = ANY(%(ids)s)""",
        {"q": q, "ids": [i for i, _ in ranked], "options": _HEADLINE},
    )
    by_id = {r["id"]: r for r in rows}
    return [by_id[i] | {"similarity": s} for i, s in ranked if i in by_id]


def _loose_pages(conn, owner, q: str) -> list[dict]:
    return conn.execute(
        """SELECT p.document_id, d.filename, p.page_no,
             ts_headline('simple', left(p.text, 100000), websearch_to_tsquery('simple', %(q)s), %(options)s) AS snippet
           FROM pages p JOIN documents d ON d.id = p.document_id
           WHERE d.owner_id = %(owner)s AND p.tsv @@ websearch_to_tsquery('simple', %(q)s) AND p.method <> 'sheet' AND NOT EXISTS (
             SELECT 1 FROM invoices i WHERE i.document_id = p.document_id AND p.page_no BETWEEN i.page_from AND i.page_to)
           ORDER BY p.id DESC LIMIT 10""",
        {"owner": owner, "q": q, "options": _HEADLINE},
    ).fetchall()
