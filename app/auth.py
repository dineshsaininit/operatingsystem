"""Password hashing, login sessions and access checks.

There are two kinds of user. The single admin signs in with the credentials in
.env. Each team member signs in with the username and password the admin gave them.
"""
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .db import get_db
from .models import LoginSession, Person

COOKIE_NAME = "task_assigner_session"
SESSION_LIFETIME = timedelta(days=7)
MAX_FAILURES = 5
LOCKOUT_SECONDS = 300

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(candidate.hex(), digest)
    except ValueError:
        return False


# Checked for unknown usernames too, so response time doesn't reveal which exist.
_DUMMY_HASH = hash_password(secrets.token_hex(16))


def admin_username() -> str:
    return os.getenv("ADMIN_USERNAME", "admin").strip().lower()


def _admin_password_matches(password: str) -> bool:
    expected = os.getenv("ADMIN_PASSWORD", "")
    return bool(expected) and hmac.compare_digest(password.encode(), expected.encode())


_failures: dict[str, tuple[int, float]] = {}


def _check_not_locked(username: str) -> None:
    count, since = _failures.get(username, (0, 0.0))
    if count >= MAX_FAILURES and time.monotonic() - since < LOCKOUT_SECONDS:
        raise HTTPException(429, "Too many failed attempts. Try again in 5 minutes.")


def _record_failure(username: str) -> None:
    if len(_failures) > 10_000:
        _failures.clear()
    count, since = _failures.get(username, (0, 0.0))
    if time.monotonic() - since >= LOCKOUT_SECONDS:
        count, since = 0, time.monotonic()
    _failures[username] = (count + 1, since)


def authenticate(db: Session, username: str, password: str) -> tuple[bool, Person | None]:
    """Return (is_admin, person) for good credentials; raise 401 or 429 otherwise."""
    username = username.strip().lower()
    _check_not_locked(username)

    if username == admin_username():
        if _admin_password_matches(password):
            _failures.pop(username, None)
            return True, None
    else:
        person = db.scalar(select(Person).where(Person.username == username))
        stored = person.password_hash if person and person.password_hash else _DUMMY_HASH
        if verify_password(password, stored) and person and person.password_hash:
            _failures.pop(username, None)
            return False, person

    _record_failure(username)
    raise HTTPException(401, "Wrong username or password.")


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, request: Request, response: Response, person: Person | None) -> None:
    db.execute(delete(LoginSession).where(LoginSession.expires_at < _utc_now()))
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(token_hash=_token_hash(token), person_id=person.id if person else None,
                        expires_at=_utc_now() + SESSION_LIFETIME))
    db.commit()
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https",
                        max_age=int(SESSION_LIFETIME.total_seconds()))


def end_session(db: Session, request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == _token_hash(token)))
        db.commit()
    response.delete_cookie(COOKIE_NAME)


def end_person_sessions(db: Session, person_id: int, keep_token: str | None = None) -> None:
    """Sign a person out everywhere, optionally staying signed in on this device."""
    query = delete(LoginSession).where(LoginSession.person_id == person_id)
    if keep_token:
        query = query.where(LoginSession.token_hash != _token_hash(keep_token))
    db.execute(query)


@dataclass(frozen=True)
class Viewer:
    is_admin: bool
    person: Person | None


def current_viewer(request: Request, db: Session = Depends(get_db)) -> Viewer:
    token = request.cookies.get(COOKIE_NAME)
    login = db.get(LoginSession, _token_hash(token)) if token else None
    if login is None or login.expires_at < _utc_now():
        raise HTTPException(401, "Please sign in.")
    if login.person_id is None:
        return Viewer(is_admin=True, person=None)
    person = db.get(Person, login.person_id)
    if person is None:
        raise HTTPException(401, "Please sign in.")
    return Viewer(is_admin=False, person=person)


def require_admin(viewer: Viewer = Depends(current_viewer)) -> Viewer:
    if not viewer.is_admin:
        raise HTTPException(403, "Only the admin can do this.")
    return viewer


def require_person(viewer: Viewer = Depends(current_viewer)) -> Person:
    if viewer.person is None:
        raise HTTPException(403, "This page is for team members.")
    return viewer.person
