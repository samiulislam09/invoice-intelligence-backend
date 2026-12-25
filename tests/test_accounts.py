import re
import uuid

import pytest
from fastapi.testclient import TestClient

from app import accounts
from app.config import settings
from app.db import migrate, tx
from app.main import app

from .conftest import KEY, sign_up
from .samples import pdf_bytes
from .test_api import invoices, process, upload

PASSWORD = "a long test phrase"


@pytest.fixture
def other(client):
    second = TestClient(app, headers={"X-API-Key": KEY})
    sign_up(second, "two@example.com")
    return second


def log_in(client, email="one@example.com", password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


# ---- signing up and logging in


def test_sign_up_log_in_and_log_out(client):
    assert client.get("/api/auth/me").json()["email"] == "one@example.com"
    r = log_in(client, " ONE@example.com ")
    assert r.status_code == 200 and "password" not in r.text
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.get("/api/auth/me").status_code == 200  # the other session goes on


def test_wrong_password_and_unknown_address_look_the_same(client):
    a, b = log_in(client, password="wrong password"), log_in(client, email="nobody@example.com")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


@pytest.mark.parametrize(
    "email,password",
    [("one", PASSWORD), ("new@example.com", "short"), ("new@example.com", "Password1"), ("n@example.com", "n@example.com")],
)
def test_bad_sign_ups(client, email, password):
    assert client.post("/api/auth/signup", json={"email": email, "password": password}).status_code == 422


def test_an_address_has_one_account(client):
    r = client.post("/api/auth/signup", json={"email": "One@Example.com", "password": "another long phrase"})
    assert r.status_code == 409 and log_in(client).status_code == 200


def test_guessing_is_stopped(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts", 3)
    assert [log_in(client, password="wrong password").status_code for _ in range(4)] == [401, 401, 401, 429]
    assert log_in(client).status_code == 429  # also with the right password
    with tx() as conn:
        conn.execute("UPDATE login_attempts SET created_at = now() - interval '16 minutes'")
    assert log_in(client).status_code == 200


def test_sign_up_can_be_limited_and_turned_off(client, monkeypatch):
    new = {"email": "new@example.com", "password": PASSWORD}
    monkeypatch.setattr(settings, "signups_per_hour", 1)
    assert client.post("/api/auth/signup", json=new).status_code == 429
    monkeypatch.setattr(settings, "allow_signup", False)
    assert client.post("/api/auth/signup", json=new).status_code == 403


def test_expired_session(client):
    with tx() as conn:
        conn.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")
    assert client.get("/api/documents").status_code == 401


def test_secrets_are_not_stored(client):
    token = client.headers["Authorization"].split()[1]
    with tx() as conn:
        stored = str(conn.execute("SELECT * FROM users").fetchall()) + str(conn.execute("SELECT * FROM sessions").fetchall())
    assert PASSWORD not in stored and token not in stored
    assert accounts.hash_password(PASSWORD) != accounts.hash_password(PASSWORD)


def test_new_password_ends_all_sessions(client):
    assert accounts.set_password("one@example.com", "a completely new one")
    assert client.get("/api/documents").status_code == 401
    assert log_in(client).status_code == 401 and log_in(client, password="a completely new one").status_code == 200


# ---- who sees what


def test_every_route_needs_a_session(client):
    open_routes = {"/api/auth/signup", "/api/auth/login", "/api/auth/logout"}
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith("/api/") or path in open_routes:
            continue
        url = re.sub(r"\{page_no\}", "1", path)
        url = re.sub(r"\{\w+\}", str(uuid.uuid4()), url)
        for method in methods:
            r = client.request(method, url, headers={"Authorization": ""})
            assert r.status_code == 401, f"{method} {path}"
            checked += 1
    assert checked >= 17


def test_users_only_see_their_own_documents(client, other, work):
    mine = process(client, work)
    second = process(client, work, "b.pdf", pdf_bytes({"number": "B-2"}))
    invoice = invoices(client, mine)[0]["id"]
    check = client.post("/api/crosschecks", json={"left_document_id": mine, "right_document_id": second}).json()["id"]
    for path in ("", "/result", "/pages", "/pages/1/image", "/file"):
        assert client.get(f"/api/documents/{mine}{path}").status_code == 200, path
        assert other.get(f"/api/documents/{mine}{path}").status_code == 404, path
    refused = [
        other.post(f"/api/documents/{mine}/reprocess"),
        other.delete(f"/api/documents/{mine}"),
        other.get(f"/api/invoices/{invoice}"),
        other.patch(f"/api/invoices/{invoice}", json={"total": "1.00"}),
        other.post(f"/api/invoices/{invoice}/approve"),
        other.get(f"/api/crosschecks/{check}"),
        other.post("/api/crosschecks", json={"left_document_id": mine, "right_document_id": second}),
    ]
    assert [r.status_code for r in refused] == [404] * len(refused)
    assert other.get("/api/documents").json()["total"] == other.get("/api/invoices").json()["total"] == 0
    assert other.get("/api/crosschecks").json() == [] and other.get("/api/stats").json()["documents"] == {}
    assert invoices(client, mine)[0]["total"] == "220.00"


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search_stays_within_the_account(client, other, work, mode):
    process(client, work)
    letter = pdf_bytes({"number": None, "supplier": "Zebra"})
    upload(client, ("letter.pdf", letter))
    work()
    query = {"q": "steel bracket" if mode == "semantic" else "invoice", "mode": mode}
    found = other.get("/api/search", params=query).json()
    assert client.get("/api/search", params=query).json()["total"] > 0
    assert found["total"] == 0 and found["results"] == [] and found["pages"] == []
    assert other.get("/api/search").json()["total"] == 0


def test_same_file_in_two_accounts(client, other, work):
    data = pdf_bytes()
    mine, theirs = process(client, work, data=data), process(other, work, data=data)
    assert mine != theirs
    # The other account's copy is neither a duplicate nor mentioned.
    assert [invoices(c, d)[0]["status"] for c, d in ((client, mine), (other, theirs))] == ["valid", "valid"]
    assert upload(client, ("again.pdf", data))[0]["status"] == "duplicate"
    assert client.delete(f"/api/documents/{mine}").status_code == 204
    assert other.get(f"/api/documents/{theirs}/file").status_code == 200


def test_documents_from_before_accounts_go_to_the_first_one(client, work):
    process(client, work)
    with tx() as conn:
        conn.execute("UPDATE documents SET owner_id = NULL")
        conn.execute("DELETE FROM users")
    migrate()  # may run any number of times
    assert client.get("/api/documents").status_code == 401
    sign_up(client, "first@example.com")
    assert client.get("/api/documents").json()["total"] == 1
    sign_up(client, "second@example.com")
    assert client.get("/api/documents").json()["total"] == 0
