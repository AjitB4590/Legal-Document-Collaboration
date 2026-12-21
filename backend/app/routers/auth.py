from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import atomic_write_transaction, get_db
from app.models import Firm, User
from app.rbac import (
    AuthContext,
    SESSION_COOKIE_NAME,
    create_user_session,
    get_auth_context,
    record_audit,
)
from app.schemas import LoginRequest, LoginResponse, UserSummary
from app.security import verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _user_summary(db: Session, user: User) -> UserSummary:
    firm = db.get(Firm, user.firm_id)
    return UserSummary(
        id=user.id,
        code=user.code,
        name=user.name,
        email=user.email,
        firm_id=user.firm_id,
        firm_name=firm.name if firm else "",
        firm_role=user.firm_role,
    )


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """Authenticate a user and create a DB-backed revocable session."""
    normalized_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    with atomic_write_transaction(db):
        raw_token, session_row = create_user_session(db, user)
        record_audit(
            db,
            action="auth.login",
            entity_type="session",
            entity_id=session_row.id,
            firm_id=user.firm_id,
            actor_user_id=user.id,
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=False,  # local HTTP prototype
        path="/",
    )
    response.headers["Cache-Control"] = "no-store, private"

    return LoginResponse(
        token=raw_token,
        expires_at=session_row.expires_at,
        user=_user_summary(db, user),
    )


@router.post("/logout")
def logout(
    response: Response,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Revoke the current session server-side and clear the session cookie."""
    with atomic_write_transaction(db):
        session_row = auth.session
        db.add(session_row)
        session_row.revoked_at = datetime.now(timezone.utc)
        record_audit(
            db,
            action="auth.logout",
            entity_type="session",
            entity_id=session_row.id,
            firm_id=auth.user.firm_id,
            actor_user_id=auth.user.id,
        )

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.headers["Cache-Control"] = "no-store, private"
    return {"status": "logged_out"}


@router.get("/me", response_model=UserSummary)
def get_me(
    response: Response,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> UserSummary:
    """Return the currently authenticated user profile."""
    response.headers["Cache-Control"] = "no-store, private"
    return _user_summary(db, auth.user)
