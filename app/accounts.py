"""Users, passwords and sessions.

There is no reset by email. An administrator sets a new password with: python -m app.accounts EMAIL
"""

import hashlib
import hmac
import secrets
import threading

from .config import settings
from .db import tx

_N, _R, _P = 2**15, 8, 1  # about 32 MB and 0.1 s per password
_busy = threading.BoundedSemaphore(4)  # so that many logins at once can't use up the memory


class TooManyAttempts(Exception):
    pass


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _busy:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${_scrypt(password, salt, _N, _R, _P).hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p)), bytes.fromhex(digest))


_NOBODY = f"scrypt${_N}${_R}${_P}${'00' * 16}${'00' * 32}"


def sign_up(email: str, password: str) -> dict | None:
    """Create an account. None if the address is taken."""
    password_hash = hash_password(password)
    with tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(727004)")
        known = conn.execute(
            "SELECT count(*) AS n, count(*) FILTER (WHERE created_at > now() - interval '1 hour') AS new FROM users"
        ).fetchone()
        if known["new"] >= settings.signups_per_hour:
            raise TooManyAttempts
        user = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING RETURNING id, email",
            (email, password_hash),
        ).fetchone()
        if user and known["n"] == 0:
            # Documents from before there were accounts go to the first one.
            conn.execute("UPDATE documents SET owner_id = %s WHERE owner_id IS NULL", (user["id"],))
        return user


def log_in(email: str, password: str) -> dict | None:
    """The user, or None. An unknown address takes as long and counts the same as a wrong password."""
    with tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (email,))
        conn.execute("DELETE FROM login_attempts WHERE created_at < now() - interval '15 minutes'")
        tried = conn.execute("SELECT count(*) AS n FROM login_attempts WHERE email = %s", (email,)).fetchone()["n"]
        if tried >= settings.login_attempts:
            raise TooManyAttempts
        # Counted before the check, so that many requests at once don't get extra tries.
        conn.execute("INSERT INTO login_attempts (email) VALUES (%s)", (email,))
        user = conn.execute("SELECT id, email, password_hash FROM users WHERE email = %s", (email,)).fetchone()
    if not verify_password(password, user["password_hash"] if user else _NOBODY) or not user:
        return None
    with tx() as conn:
        conn.execute("DELETE FROM login_attempts WHERE email = %s", (email,))
    return {"id": user["id"], "email": user["email"]}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user_id) -> dict:
    """Only a hash of the token is stored, so a copy of the database opens no sessions."""
    token = secrets.token_urlsafe(32)
    with tx() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < now()")
        row = conn.execute(
            """INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, now() + make_interval(days => %s))
               RETURNING expires_at""",
            (_digest(token), user_id, settings.session_days),
        ).fetchone()
    return {"token": token, "expires_at": row["expires_at"]}


def session_user(token: str) -> dict | None:
    with tx() as conn:
        return conn.execute(
            """SELECT u.id, u.email FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = %s AND s.expires_at > now()""",
            (_digest(token),),
        ).fetchone()


def end_session(token: str) -> None:
    with tx() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = %s", (_digest(token),))


def set_password(email: str, password: str) -> bool:
    """Set a new password and sign the user out everywhere."""
    with tx() as conn:
        user = conn.execute(
            "UPDATE users SET password_hash = %s WHERE email = %s RETURNING id", (hash_password(password), email)
        ).fetchone()
        if user:
            conn.execute("DELETE FROM sessions WHERE user_id = %s", (user["id"],))
            conn.execute("DELETE FROM login_attempts WHERE email = %s", (email,))
        return user is not None


if __name__ == "__main__":
    import getpass
    import sys

    from pydantic import ValidationError

    from .api.schemas import Credentials

    if len(sys.argv) != 2:
        sys.exit("Usage: python -m app.accounts EMAIL")
    try:
        new = Credentials(email=sys.argv[1], password=getpass.getpass("New password: "))
    except ValidationError as e:
        sys.exit(e.errors()[0]["msg"])
    print("Password changed." if set_password(new.email, new.password.get_secret_value()) else "There is no such account.")
