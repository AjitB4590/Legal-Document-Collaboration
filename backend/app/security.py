from __future__ import annotations

import hashlib
import secrets

import bcrypt


def hash_password(plain_password: str) -> str:
    """Hash a password with bcrypt and a fresh salt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a password against its stored bcrypt hash."""
    return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a cryptographically secure random token for sessions or invitations."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Hash a session or invitation token so raw tokens are never stored in the database."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
