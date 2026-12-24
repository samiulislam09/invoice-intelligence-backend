"""REST API. Start with: uvicorn app.main:app"""

from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI

from .api import crosschecks, documents, invoices, search
from .api.security import BodyLimit, require_key, security_headers
from .config import settings
from .db import close_pool, migrate, tx


@asynccontextmanager
async def lifespan(_: FastAPI):
    if len(settings.api_key) < 16 or settings.api_key == "change-me":
        raise RuntimeError("Set API_KEY in backend/.env (scripts/setup.sh creates one).")
    migrate()
    yield
    close_pool()


app = FastAPI(title="Document Intelligence API", version="1.0.0", lifespan=lifespan)
app.middleware("http")(security_headers)
app.add_middleware(BodyLimit, max_bytes=max(settings.max_upload_mb * 2, 1000) * 1_000_000)

api = APIRouter(prefix="/api", dependencies=[Depends(require_key)])


@api.get("/stats", tags=["system"])
def stats() -> dict:
    with tx() as conn:
        documents_ = conn.execute("SELECT status, count(*) AS n FROM documents GROUP BY status").fetchall()
        invoices_ = conn.execute("SELECT status, count(*) AS n FROM invoices GROUP BY status").fetchall()
        queue = conn.execute("SELECT count(*) AS n FROM jobs WHERE status IN ('queued', 'running')").fetchone()["n"]
    return {
        "documents": {r["status"]: r["n"] for r in documents_},
        "invoices": {r["status"]: r["n"] for r in invoices_},
        "jobs_waiting": queue,
        "llm_enabled": bool(settings.gemini_api_key),
    }


for module in (documents, invoices, search, crosschecks):
    api.include_router(module.router)
app.include_router(api)


@app.get("/health", tags=["system"])
def health() -> dict:
    with tx() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}
