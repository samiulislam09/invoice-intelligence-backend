from fastapi import APIRouter, HTTPException

from .. import accounts
from ..config import settings
from .schemas import Credentials, Login, Session, User
from .security import CurrentUser, Token

router = APIRouter(prefix="/auth", tags=["accounts"])


def _session(user: dict) -> dict:
    return accounts.start_session(user["id"]) | {"user": user}


@router.post("/signup", status_code=201)
def sign_up(body: Credentials) -> Session:
    if not settings.allow_signup:
        raise HTTPException(403, "New accounts are turned off.")
    try:
        user = accounts.sign_up(body.email, body.password.get_secret_value())
    except accounts.TooManyAttempts:
        raise HTTPException(429, "Too many new accounts. Try again later.") from None
    if not user:
        raise HTTPException(409, "There is already an account with this email address.")
    return _session(user)


@router.post("/login")
def log_in(body: Login) -> Session:
    """Send the token with later requests as `Authorization: Bearer <token>`."""
    try:
        user = accounts.log_in(body.email, body.password.get_secret_value())
    except accounts.TooManyAttempts:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.") from None
    if not user:
        raise HTTPException(401, "Wrong email address or password.")
    return _session(user)


@router.post("/logout", status_code=204)
def log_out(token: Token) -> None:
    if token:
        accounts.end_session(token.credentials)


@router.get("/me")
def me(user: CurrentUser) -> User:
    return user
