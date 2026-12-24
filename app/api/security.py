import hmac

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

from ..config import settings

_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_key(key: str | None = Security(_header)) -> None:
    if not key or not hmac.compare_digest(key.encode(), settings.api_key.encode()):
        raise HTTPException(401, "Missing or wrong API key.")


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
