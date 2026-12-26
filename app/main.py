"""REST API. Start with: uvicorn app.main:app"""

from contextlib import asynccontextmanager

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api import auth, crosschecks, documents, invoices, search
from .api.security import BodyLimit, Owner, require_key, security_headers
from .config import settings
from .db import close_pool, migrate, tx


@asynccontextmanager
async def lifespan(_: FastAPI):
    if len(settings.api_key) < 16 or settings.api_key == "change-me":
        raise RuntimeError("Set API_KEY in .env (scripts/setup.sh creates one).")
    migrate()
    yield
    close_pool()


app = FastAPI(title="Document Intelligence API", version="1.0.0", lifespan=lifespan)
app.middleware("http")(security_headers)
app.add_middleware(BodyLimit, max_bytes=max(settings.max_upload_mb * 2, 1000) * 1_000_000)


@app.exception_handler(psycopg.errors.DeadlockDetected)
def clash(_: Request, __: Exception) -> JSONResponse:
    """A worker was changing the same document. Nothing was saved."""
    return JSONResponse({"detail": "The document is being processed. Try again in a moment."}, 409)


if settings.web_origin:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.web_origin.rstrip("/")],
        allow_methods=["POST"],
        allow_headers=["authorization"],
    )

api = APIRouter(prefix="/api", dependencies=[Depends(require_key)])


@api.get("/stats", tags=["system"])
def stats(owner: Owner) -> dict:
    with tx() as conn:
        documents_ = conn.execute(
            "SELECT status, count(*) AS n FROM documents WHERE owner_id = %s GROUP BY status", (owner,)
        ).fetchall()
        invoices_ = conn.execute(
            """SELECT i.status, count(*) AS n FROM invoices i JOIN documents d ON d.id = i.document_id
               WHERE d.owner_id = %s GROUP BY i.status""",
            (owner,),
        ).fetchall()
        queue = conn.execute(
            """SELECT count(*) AS n FROM jobs j JOIN documents d ON d.id = j.document_id
               WHERE d.owner_id = %s AND j.status IN ('queued', 'running')""",
            (owner,),
        ).fetchone()["n"]
    return {
        "documents": {r["status"]: r["n"] for r in documents_},
        "invoices": {r["status"]: r["n"] for r in invoices_},
        "jobs_waiting": queue,
        "llm_enabled": bool(settings.gemini_api_key or settings.groq_api_key),
    }


for module in (auth, documents, invoices, search, crosschecks):
    api.include_router(module.router)
app.include_router(api)
app.include_router(documents.direct)


@app.get("/health", tags=["system"])
def health() -> dict:
    with tx() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}
