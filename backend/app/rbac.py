from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import AuditLog, Document, Folder, Matter, MatterMembership, User, UserSession
from app.security import generate_opaque_token, hash_token

SESSION_COOKIE_NAME = "vaidh_session"

# Explicit RBAC capability matrix (single source of truth across backend + UI).
ROLE_PERMISSIONS: dict[str, dict[str, bool]] = {
    "partner": {
        "can_view": True,
        "can_search": True,
        "can_preview": True,
        "can_download": True,
        "can_comment": True,
        "can_upload": True,
        "can_manage_folders": True,
        "can_rename_move": True,
        "can_edit": True,
        "can_create_branch": True,
        "can_request_review": True,
        "can_approve": True,
        "can_merge": True,
        "can_manage_members": True,
        "can_invite": True,
        "can_view_audit": True,
    },
    "editor": {
        "can_view": True,
        "can_search": True,
        "can_preview": True,
        "can_download": True,
        "can_comment": True,
        "can_upload": True,
        "can_manage_folders": True,
        "can_rename_move": True,
        "can_edit": True,
        "can_create_branch": True,
        "can_request_review": True,
        "can_approve": False,
        "can_merge": True,  # only after partner approval (enforced in Task 04)
        "can_manage_members": False,
        "can_invite": False,
        "can_view_audit": True,
    },
    "invited_reviewer": {
        "can_view": True,
        "can_search": True,
        "can_preview": True,
        "can_download": True,
        "can_comment": True,
        "can_upload": False,
        "can_manage_folders": False,
        "can_rename_move": False,
        "can_edit": False,
        "can_create_branch": False,
        "can_request_review": False,
        "can_approve": False,
        "can_merge": False,
        "can_manage_members": False,
        "can_invite": False,
        "can_view_audit": False,
    },
}

VALID_ROLES = set(ROLE_PERMISSIONS.keys())


def _as_utc(dt: datetime) -> datetime:
    """SQLite strips timezone info on read; normalize naive timestamps as UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def permissions_for_role(role: str) -> dict[str, bool]:
    return dict(ROLE_PERMISSIONS.get(role, {}))


def role_has_permission(role: str, capability: str) -> bool:
    return bool(ROLE_PERMISSIONS.get(role, {}).get(capability, False))


def not_found_or_denied() -> HTTPException:
    """Generic non-leaking error so unauthorised callers cannot probe private IDs."""
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Resource not found or access denied.",
    )


def create_user_session(db: Session, user: User) -> tuple[str, UserSession]:
    """Create a DB-backed revocable session; returns (raw_token, session_record)."""
    settings = get_settings()
    raw_token = generate_opaque_token(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
    session_row = UserSession(
        token_hash=hash_token(raw_token),
        user_id=user.id,
        expires_at=expires_at,
    )
    db.add(session_row)
    db.flush()
    return raw_token, session_row


def extract_session_token(request: Request) -> Optional[str]:
    """Read session token from Authorization: Bearer header or HttpOnly cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token.strip()
    return None


@dataclass
class AuthContext:
    user: User
    session: UserSession
    raw_token: str


def get_auth_context(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    """Authenticate the caller against the live sessions & users tables."""
    raw_token = extract_session_token(request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    token_digest = hash_token(raw_token)
    session_row = db.scalar(
        select(UserSession).where(UserSession.token_hash == token_digest)
    )
    if session_row is None or session_row.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session is invalid or has been revoked.",
        )
    if _as_utc(session_row.expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has expired.",
        )

    user = db.get(User, session_row.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is inactive.",
        )

    return AuthContext(user=user, session=session_row, raw_token=raw_token)


def get_current_user(auth: AuthContext = Depends(get_auth_context)) -> User:
    return auth.user


def get_authorized_matter(
    db: Session,
    user: User,
    matter_id_or_code: str,
    required_capability: str = "can_view",
) -> tuple[Matter, MatterMembership]:
    """
    Core server-side authorization gate for every matter-scoped operation.

    Verifies:
      1. Matter exists (accepts internal UUID or code label).
      2. Caller belongs to the SAME firm as the matter.
      3. Caller has an ACTIVE MatterMembership on that exact matter.
      4. Caller's matter role grants `required_capability`.

    Missing access returns generic 404 (never reveals private matter names/existence).
    Role denial *within* an authorised matter returns 403.
    """
    matter = db.scalar(
        select(Matter).where(
            (Matter.id == matter_id_or_code) | (Matter.code == matter_id_or_code)
        )
    )
    if matter is None or matter.firm_id != user.firm_id:
        raise not_found_or_denied()

    membership = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == matter.id,
            MatterMembership.user_id == user.id,
            MatterMembership.status == "active",
        )
    )
    if membership is None:
        raise not_found_or_denied()

    if not role_has_permission(membership.role, required_capability):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role on this case does not allow this action.",
        )

    return matter, membership


def get_authorized_document(
    db: Session,
    user: User,
    document_id: str,
    required_capability: str = "can_view",
) -> tuple[Document, Matter, MatterMembership]:
    """Authorize access to a specific document ID by verifying firm + active case membership."""
    doc = db.get(Document, document_id)
    if doc is None or doc.firm_id != user.firm_id:
        raise not_found_or_denied()
    matter, membership = get_authorized_matter(db, user, doc.matter_id, required_capability)
    return doc, matter, membership


def get_authorized_folder(
    db: Session,
    user: User,
    folder_id: str,
    required_capability: str = "can_view",
) -> tuple[Folder, Matter, MatterMembership]:
    """Authorize access to a specific folder ID by verifying firm + active case membership."""
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise not_found_or_denied()
    matter, membership = get_authorized_matter(db, user, folder.matter_id, required_capability)
    return folder, matter, membership


def active_matter_ids_for_user(db: Session, user: User) -> list[str]:
    """Return IDs of matters in the user's firm where the user has an active membership."""
    stmt = (
        select(Matter.id)
        .join(MatterMembership, MatterMembership.matter_id == Matter.id)
        .where(
            Matter.firm_id == user.firm_id,
            MatterMembership.user_id == user.id,
            MatterMembership.status == "active",
        )
    )
    return list(db.scalars(stmt).all())


# Keys stripped from audit metadata to prevent accidental text/secret leakage.
_SENSITIVE_METADATA_KEYS = {
    "password",
    "password_hash",
    "token",
    "raw_token",
    "secret",
    "content",
    "extracted_text",
    "plain_text",
    "body",
}


def sanitize_audit_metadata(metadata: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not metadata:
        return {}
    clean: dict[str, Any] = {}
    for key, value in metadata.items():
        if key.lower() in _SENSITIVE_METADATA_KEYS:
            continue
        clean[key] = value
    return clean


def record_audit(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: Optional[str] = None,
    firm_id: Optional[str] = None,
    matter_id: Optional[str] = None,
    actor_user_id: Optional[str] = None,
    document_id: Optional[str] = None,
    revision_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> AuditLog:
    """Append an attributable operational audit entry with no sensitive document text."""
    entry = AuditLog(
        firm_id=firm_id,
        matter_id=matter_id,
        actor_user_id=actor_user_id,
        document_id=document_id,
        revision_id=revision_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        metadata_json=sanitize_audit_metadata(metadata),
    )
    db.add(entry)
    return entry
