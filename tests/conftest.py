"""Every test process gets its own database, so several test runs can go in parallel."""

import os

import psycopg
import pytest

from app.config import settings

KEY = "test-key-0123456789abcdef"


@pytest.fixture(scope="session")
def database(tmp_path_factory):
    if not settings.test_database_url:
        pytest.skip("TEST_DATABASE_URL is not set")
    base = settings.test_database_url
    name = f"{base.rsplit('/', 1)[1]}_{os.getpid()}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    from app.db import close_pool, migrate

    settings.database_url = f"{base.rsplit('/', 1)[0]}/{name}"
    settings.api_key = KEY
    settings.gemini_api_key = ""
    settings.groq_api_key = ""
    tessdata, models = settings.tessdata_dir, settings.models_dir
    settings.data_dir = tmp_path_factory.mktemp("data")
    settings.tessdata_dir.symlink_to(tessdata)
    settings.models_dir.symlink_to(models)
    migrate()
    yield
    close_pool()
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def sign_up(client, email: str, password: str = "a long test phrase") -> None:
    r = client.post("/api/auth/signup", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    client.headers["Authorization"] = f"Bearer {r.json()['token']}"


@pytest.fixture
def client(database):
    from fastapi.testclient import TestClient

    from app.db import tx
    from app.main import app

    with tx() as conn:
        conn.execute("TRUNCATE users, login_attempts, documents, llm_calls CASCADE")
    client = TestClient(app, headers={"X-API-Key": KEY})
    sign_up(client, "one@example.com")
    return client


@pytest.fixture
def work(database):
    """Run queued jobs in this process until none are left."""
    from app import jobs
    from app.pipeline import run_job

    def run(limit: int = 500) -> int:
        done = 0
        while done < limit and (job := jobs.claim()):
            run_job(job)
            done += 1
        return done

    return run
