import hashlib
import hmac
import time
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from .. import accounts
from ..config import settings

_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_key(key: str | None = Security(_header)) -> None:
    if not key or not hmac.compare_digest(key.encode(), settings.api_key.encode()):
        raise HTTPException(401, "Missing or wrong API key.")


Token = Annotated[HTTPAuthorizationCredentials | None, Security(HTTPBearer(auto_error=False))]


def _current_user(token: Token) -> dict:
    user = accounts.session_user(token.credentials) if token else None
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


CurrentUser = Annotated[dict, Depends(_current_user)]


def _owner(user: CurrentUser) -> uuid.UUID:
    return user["id"]


# Every query on documents, or on anything inside them, is limited to this id.
Owner = Annotated[uuid.UUID, Depends(_owner)]


TICKET_SECONDS = 600


def _sign(text: str) -> str:
    return hmac.new(settings.api_key.encode(), f"upload:{text}".encode(), hashlib.sha256).hexdigest()


def upload_ticket(owner: uuid.UUID) -> str:
    """Lets a browser upload for this user, and nothing else, for ten minutes. It never sees the API key or the session."""
    text = f"{owner}.{int(time.time()) + TICKET_SECONDS}"
    return f"{text}.{_sign(text)}"


def _ticket_owner(token: Token) -> uuid.UUID:
    text, _, signature = (token.credentials if token else "").rpartition(".")
    owner, _, until = text.partition(".")
    if not text or not hmac.compare_digest(signature.encode(), _sign(text).encode()) or int(until) < time.time():
        raise HTTPException(401, "The upload took too long to start. Try again.")
    return uuid.UUID(owner)


TicketOwner = Annotated[uuid.UUID, Depends(_ticket_owner)]


class BodyLimit:
    """Stop reading a request once it is larger than allowed, with or without a Content-Length."""

    def __init__(self, app, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if length.isdigit() and int(length) > self.max_bytes:
            return await _too_large(send)
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > self.max_bytes:
                raise HTTPException(413, "The upload is too large.")
            return message

        await self.app(scope, limited, send)


async def _too_large(send) -> None:
    body = b'{"detail":"The upload is too large."}'
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers.setdefault("Cache-Control", "no-store")
    return response
