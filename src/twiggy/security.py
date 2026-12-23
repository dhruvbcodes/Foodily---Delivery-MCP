"""Password hashing and opaque bearer tokens."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import bcrypt
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from twiggy.errors import Unauthorized
from twiggy.models import AuthToken, User

TOKEN_PREFIX = "twg_"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(session: Session, user: User, kind: str, ttl: timedelta, label: str | None = None) -> str:
    """Create a token and return the plaintext once. Only its hash is stored."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    session.add(
        AuthToken(
            user_id=user.id,
            token_hash=_hash_token(token),
            kind=kind,
            label=label,
            expires_at=datetime.now(UTC) + ttl,
        )
    )
    session.flush()
    return token


def user_from_token(session: Session, token: str | None) -> User:
    if not token or not token.startswith(TOKEN_PREFIX):
        raise Unauthorized("UNAUTHORIZED", "Missing or malformed bearer token.")
    row = session.scalar(select(AuthToken).where(AuthToken.token_hash == _hash_token(token)))
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        raise Unauthorized("UNAUTHORIZED", "Token is invalid, revoked or expired.")
    session.execute(update(AuthToken).where(AuthToken.id == row.id).values(last_used_at=now))
    return row.user


def revoke_token(session: Session, token: str) -> None:
    session.execute(
        update(AuthToken)
        .where(AuthToken.token_hash == _hash_token(token), AuthToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
