from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import atomic_write_transaction, get_db
from app.events import event_broker
from app.models import (
    AuditLog,
    Client,
    Document,
    DocumentBranch,
    Firm,
    Folder,
    Invitation,
    Matter,
    MatterMembership,
    ReviewRequest,
    SourceFileRevision,
    User,
)
from app.rbac import (
    ROLE_PERMISSIONS,
    VALID_ROLES,
    _as_utc,
    get_authorized_matter,
    get_current_user,
    permissions_for_role,
    record_audit,
)
from app.schemas import (
    InvitationAcceptRequest,
    InvitationCreateRequest,
    MemberRoleUpdateRequest,
)
from app.security import generate_opaque_token, hash_password, hash_token

router = APIRouter(prefix="/api", tags=["workspace"])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"


def _serialize_folder_tree(folders: list[Folder]) -> list[dict]:
    return [
        {
            "id": f.id,
            "matter_id": f.matter_id,
            "parent_folder_id": f.parent_folder_id,
            "name": f.name,
            "created_at": f.created_at.isoformat(),
            "updated_at": f.updated_at.isoformat(),
        }
        for f in folders
    ]


@router.get("/workspace")
def get_workspace(
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return ONLY the user's firm, permitted clients, and active assigned matters."""
    _no_store(response)
    firm = db.get(Firm, user.firm_id)

    rows = db.execute(
        select(Matter, Client, MatterMembership)
        .join(Client, Client.id == Matter.client_id)
        .join(MatterMembership, MatterMembership.matter_id == Matter.id)
        .where(
            Matter.firm_id == user.firm_id,
            MatterMembership.user_id == user.id,
            MatterMembership.status == "active",
        )
        .order_by(Matter.code.asc())
    ).all()

    clients_seen: dict[str, dict] = {}
    matters_out: list[dict] = []

    for matter, client, membership in rows:
        clients_seen.setdefault(
            client.id,
            {"id": client.id, "code": client.code, "name": client.name},
        )
        doc_count = (
            db.scalar(
                select(func.count(Document.id)).where(
                    Document.matter_id == matter.id,
                    Document.is_archived.is_(False),
                )
            )
            or 0
        )
        member_count = (
            db.scalar(
                select(func.count(MatterMembership.id)).where(
                    MatterMembership.matter_id == matter.id,
                    MatterMembership.status == "active",
                )
            )
            or 0
        )
        branch_count = (
            db.scalar(
                select(func.count(DocumentBranch.id)).where(
                    DocumentBranch.matter_id == matter.id,
                )
            )
            or 0
        )
        matters_out.append(
            {
                "id": matter.id,
                "code": matter.code,
                "name": matter.name,
                "client_id": client.id,
                "client_name": client.name,
                "is_restricted": matter.is_restricted,
                "role": membership.role,
                "permissions": permissions_for_role(membership.role),
                "counts": {
                    "documents": doc_count,
                    "members": member_count,
                    "branches": branch_count,
                },
            }
        )

    return {
        "user": {
            "id": user.id,
            "code": user.code,
            "name": user.name,
            "email": user.email,
            "firm_role": user.firm_role,
        },
        "firm": {
            "id": firm.id if firm else user.firm_id,
            "code": firm.code if firm else "",
            "name": firm.name if firm else "",
        },
        "clients": list(clients_seen.values()),
        "matters": matters_out,
        "role_matrix": ROLE_PERMISSIONS,
        "access_limit_notice": (
            "Removing access blocks future reads, searches, previews, downloads, "
            "and live updates, but cannot erase a file already downloaded by a user."
        ),
    }


@router.get("/matters/{matter_id}")
def get_matter_overview(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Complete case overview: documents, folders, members, branches, reviews, activity."""
    _no_store(response)
    matter, membership = get_authorized_matter(db, user, matter_id, "can_view")
    client = db.get(Client, matter.client_id)
    firm = db.get(Firm, matter.firm_id)
    perms = permissions_for_role(membership.role)

    folders = list(
        db.scalars(
            select(Folder)
            .where(Folder.matter_id == matter.id)
            .order_by(Folder.name.asc())
        ).all()
    )

    docs = list(
        db.scalars(
            select(Document)
            .where(Document.matter_id == matter.id, Document.is_archived.is_(False))
            .order_by(Document.title.asc())
        ).all()
    )

    documents_out = []
    for doc in docs:
        src_rev = (
            db.get(SourceFileRevision, doc.current_source_revision_id)
            if doc.current_source_revision_id
            else None
        )
        documents_out.append(
            {
                "id": doc.id,
                "title": doc.title,
                "source_code": doc.source_code,
                "doc_kind": doc.doc_kind,
                "mime_type": doc.mime_type,
                "folder_id": doc.folder_id,
                "current_source_revision_id": doc.current_source_revision_id,
                "default_branch_id": doc.default_branch_id,
                "revision_number": src_rev.revision_number if src_rev else None,
                "original_filename": src_rev.original_filename if src_rev else None,
                "size_bytes": src_rev.size_bytes if src_rev else None,
                "sha256_hash": src_rev.sha256_hash if src_rev else None,
                "encryption_alg": src_rev.encryption_alg if src_rev else None,
                "is_unavailable": src_rev.is_unavailable if src_rev else False,
                "updated_at": doc.updated_at.isoformat(),
            }
        )

    member_rows = db.execute(
        select(MatterMembership, User)
        .join(User, User.id == MatterMembership.user_id)
        .where(MatterMembership.matter_id == matter.id)
        .order_by(MatterMembership.status.asc(), User.name.asc())
    ).all()

    members_out = []
    for mm, member_user in member_rows:
        # Non-managers only see active team members.
        if mm.status != "active" and not perms["can_manage_members"]:
            continue
        members_out.append(
            {
                "user_id": member_user.id,
                "code": member_user.code,
                "name": member_user.name,
                "email": member_user.email,
                "role": mm.role,
                "status": mm.status,
                "access_version": mm.access_version,
                "granted_at": mm.granted_at.isoformat(),
                "revoked_at": mm.revoked_at.isoformat() if mm.revoked_at else None,
            }
        )

    branch_rows = db.execute(
        select(DocumentBranch, Document.title)
        .join(Document, Document.id == DocumentBranch.document_id)
        .where(DocumentBranch.matter_id == matter.id)
        .order_by(DocumentBranch.updated_at.desc())
    ).all()
    branches_out = [
        {
            "id": b.id,
            "document_id": b.document_id,
            "document_title": doc_title,
            "name": b.name,
            "is_default": b.is_default,
            "status": b.status,
            "head_revision_id": b.head_revision_id,
        }
        for b, doc_title in branch_rows
    ]

    reviews = list(
        db.scalars(
            select(ReviewRequest)
            .where(ReviewRequest.matter_id == matter.id)
            .order_by(ReviewRequest.updated_at.desc())
            .limit(20)
        ).all()
    )
    reviews_out = [
        {
            "id": r.id,
            "title": r.title,
            "state": r.state,
            "document_id": r.document_id,
            "updated_at": r.updated_at.isoformat(),
        }
        for r in reviews
    ]

    activity_out = []
    if perms["can_view_audit"]:
        logs = db.execute(
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.matter_id == matter.id)
            .order_by(AuditLog.created_at.desc())
            .limit(30)
        ).all()
        activity_out = [
            {
                "id": log.id,
                "action": log.action,
                "entity_type": log.entity_type,
                "entity_id": log.entity_id,
                "actor_name": actor_name or "System",
                "metadata": log.metadata_json,
                "created_at": log.created_at.isoformat(),
            }
            for log, actor_name in logs
        ]

    return {
        "matter": {
            "id": matter.id,
            "code": matter.code,
            "name": matter.name,
            "is_restricted": matter.is_restricted,
            "firm_name": firm.name if firm else "",
            "client_name": client.name if client else "",
        },
        "my_role": membership.role,
        "my_access_version": membership.access_version,
        "permissions": perms,
        "folders": _serialize_folder_tree(folders),
        "documents": documents_out,
        "members": members_out,
        "branches": branches_out,
        "review_requests": reviews_out,
        "recent_activity": activity_out,
        "access_limit_notice": (
            "Removing access blocks future reads, searches, previews, downloads, "
            "and live updates, but cannot erase a file already downloaded."
        ),
    }


@router.get("/matters/{matter_id}/members")
def list_matter_members(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    matter, membership = get_authorized_matter(db, user, matter_id, "can_view")
    perms = permissions_for_role(membership.role)

    rows = db.execute(
        select(MatterMembership, User)
        .join(User, User.id == MatterMembership.user_id)
        .where(MatterMembership.matter_id == matter.id)
        .order_by(MatterMembership.status.asc(), User.name.asc())
    ).all()

    items = []
    for mm, member_user in rows:
        if mm.status != "active" and not perms["can_manage_members"]:
            continue
        items.append(
            {
                "user_id": member_user.id,
                "name": member_user.name,
                "email": member_user.email,
                "role": mm.role,
                "status": mm.status,
                "access_version": mm.access_version,
                "granted_at": mm.granted_at.isoformat(),
                "revoked_at": mm.revoked_at.isoformat() if mm.revoked_at else None,
            }
        )
    return {"matter_id": matter.id, "members": items}


@router.patch("/matters/{matter_id}/members/{target_user_id}")
async def update_matter_member_role(
    matter_id: str,
    target_user_id: str,
    payload: MemberRoleUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only: change an active member's role on this case and notify open tabs."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_manage_members")
    new_role = payload.role.strip()
    if new_role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid role. Allowed roles: {', '.join(sorted(VALID_ROLES))}.",
        )

    target_membership = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == matter.id,
            MatterMembership.user_id == target_user_id,
            MatterMembership.status == "active",
        )
    )
    if target_membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active case member not found.",
        )

    if target_membership.role == "partner" and new_role != "partner":
        active_partners = (
            db.scalar(
                select(func.count(MatterMembership.id)).where(
                    MatterMembership.matter_id == matter.id,
                    MatterMembership.role == "partner",
                    MatterMembership.status == "active",
                )
            )
            or 0
        )
        if active_partners <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote the last active partner on this case.",
            )

    old_role = target_membership.role
    with atomic_write_transaction(db):
        target_membership.role = new_role
        target_membership.access_version += 1
        db.add(target_membership)
        record_audit(
            db,
            action="membership.role_changed",
            entity_type="matter_membership",
            entity_id=target_membership.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={
                "target_user_id": target_user_id,
                "old_role": old_role,
                "new_role": new_role,
                "access_version": target_membership.access_version,
            },
        )

    event_broker.publish(
        matter.id,
        "role_changed",
        {
            "target_user_id": target_user_id,
            "new_role": new_role,
            "access_version": target_membership.access_version,
        },
    )
    from app.collab import collab_manager

    await collab_manager.notify_role_changed(matter.id, target_user_id, new_role)

    return {
        "matter_id": matter.id,
        "user_id": target_user_id,
        "role": new_role,
        "access_version": target_membership.access_version,
    }


@router.delete("/matters/{matter_id}/members/{target_user_id}")
async def revoke_matter_member(
    matter_id: str,
    target_user_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only: immediately revoke case access and push revocation event to open tabs."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_manage_members")

    target_membership = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == matter.id,
            MatterMembership.user_id == target_user_id,
            MatterMembership.status == "active",
        )
    )
    if target_membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active case member not found.",
        )

    if target_membership.role == "partner":
        active_partners = (
            db.scalar(
                select(func.count(MatterMembership.id)).where(
                    MatterMembership.matter_id == matter.id,
                    MatterMembership.role == "partner",
                    MatterMembership.status == "active",
                )
            )
            or 0
        )
        if active_partners <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the last active partner from this case.",
            )

    with atomic_write_transaction(db):
        target_membership.status = "revoked"
        target_membership.revoked_at = datetime.now(timezone.utc)
        target_membership.access_version += 1
        db.add(target_membership)
        record_audit(
            db,
            action="membership.revoked",
            entity_type="matter_membership",
            entity_id=target_membership.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={
                "target_user_id": target_user_id,
                "access_version": target_membership.access_version,
            },
        )

    event_broker.publish(
        matter.id,
        "access_revoked",
        {
            "target_user_id": target_user_id,
            "access_version": target_membership.access_version,
        },
    )
    from app.collab import collab_manager

    await collab_manager.disconnect_user_from_matter(matter.id, target_user_id)

    return {
        "matter_id": matter.id,
        "user_id": target_user_id,
        "status": "revoked",
        "access_version": target_membership.access_version,
        "note": (
            "Future reads, searches, previews, downloads, and live updates are blocked. "
            "Files already downloaded cannot be erased remotely."
        ),
    }


@router.get("/matters/{matter_id}/invitations")
def list_invitations(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    matter, _ = get_authorized_matter(db, user, matter_id, "can_invite")
    rows = list(
        db.scalars(
            select(Invitation)
            .where(Invitation.matter_id == matter.id)
            .order_by(Invitation.created_at.desc())
        ).all()
    )
    now = datetime.now(timezone.utc)
    items = []
    for inv in rows:
        if inv.revoked_at is not None:
            inv_status = "revoked"
        elif inv.accepted_at is not None:
            inv_status = "accepted"
        elif _as_utc(inv.expires_at) <= now:
            inv_status = "expired"
        else:
            inv_status = "pending"
        items.append(
            {
                "id": inv.id,
                "email": inv.email,
                "role": inv.role,
                "status": inv_status,
                "expires_at": inv.expires_at.isoformat(),
                "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
                "created_at": inv.created_at.isoformat(),
            }
        )
    return {"matter_id": matter.id, "invitations": items}


@router.post("/matters/{matter_id}/invitations", status_code=status.HTTP_201_CREATED)
def create_invitation(
    matter_id: str,
    payload: InvitationCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only: generate a single-use expiring invitation token (raw token returned once)."""
    _no_store(response)
    settings = get_settings()
    matter, _ = get_authorized_matter(db, user, matter_id, "can_invite")

    role = payload.role.strip()
    if role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid role. Allowed roles: {', '.join(sorted(VALID_ROLES))}.",
        )

    ttl_minutes = (
        payload.expires_in_minutes
        if payload.expires_in_minutes is not None
        else settings.invitation_ttl_hours * 60
    )
    raw_token = generate_opaque_token(24)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    normalized_email = payload.email.strip().lower()

    with atomic_write_transaction(db):
        invitation = Invitation(
            token_hash=hash_token(raw_token),
            firm_id=matter.firm_id,
            matter_id=matter.id,
            email=normalized_email,
            role=role,
            invited_by_id=user.id,
            expires_at=expires_at,
        )
        db.add(invitation)
        db.flush()
        record_audit(
            db,
            action="invitation.created",
            entity_type="invitation",
            entity_id=invitation.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"email": normalized_email, "role": role, "ttl_minutes": ttl_minutes},
        )

    return {
        "id": invitation.id,
        "matter_id": matter.id,
        "email": normalized_email,
        "role": role,
        "expires_at": expires_at.isoformat(),
        "token": raw_token,
        "invite_path": f"/invite?token={raw_token}",
        "single_use": True,
    }


@router.delete("/matters/{matter_id}/invitations/{invitation_id}")
def revoke_invitation(
    matter_id: str,
    invitation_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    matter, _ = get_authorized_matter(db, user, matter_id, "can_invite")
    invitation = db.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.matter_id == matter.id,
        )
    )
    if invitation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found.",
        )

    with atomic_write_transaction(db):
        invitation.revoked_at = datetime.now(timezone.utc)
        db.add(invitation)
        record_audit(
            db,
            action="invitation.revoked",
            entity_type="invitation",
            entity_id=invitation.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
        )

    return {"status": "revoked"}


@router.get("/invitations/validate")
def validate_invitation(
    response: Response,
    token: str = Query(..., min_length=10),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Safely check an invitation token without leaking private details on invalid tokens."""
    _no_store(response)
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token.strip())))
    if inv is None or inv.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation is invalid or no longer active.",
        )
    if inv.accepted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This invitation has already been used.",
        )
    if _as_utc(inv.expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This invitation has expired.",
        )

    existing_user = db.scalar(select(User).where(User.email == inv.email))
    firm = db.get(Firm, inv.firm_id)
    matter = db.get(Matter, inv.matter_id)
    return {
        "valid": True,
        "email": inv.email,
        "role": inv.role,
        "firm_name": firm.name if firm else "",
        "matter_code": matter.code if matter else "",
        "matter_name": matter.name if matter else "",
        "expires_at": inv.expires_at.isoformat(),
        "account_exists": existing_user is not None,
    }


@router.post("/invitations/accept")
def accept_invitation(
    payload: InvitationAcceptRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Atomically accept a single-use expiring invitation.
    Creates a new user account if needed (or attaches membership to an existing same-firm user).
    """
    _no_store(response)
    token_digest = hash_token(payload.token.strip())

    with atomic_write_transaction(db):
        inv = db.scalar(select(Invitation).where(Invitation.token_hash == token_digest))
        if inv is None or inv.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invitation is invalid or no longer active.",
            )
        if inv.accepted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This invitation has already been used.",
            )
        if _as_utc(inv.expires_at) <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This invitation has expired.",
            )

        user = db.scalar(select(User).where(User.email == inv.email))
        if user is None:
            if not payload.name or not payload.password:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Name and password (min 6 chars) are required for a new invited account.",
                )
            user = User(
                code=f"INV-{uuid4().hex[:8].upper()}",
                firm_id=inv.firm_id,
                name=payload.name.strip(),
                email=inv.email,
                password_hash=hash_password(payload.password),
                firm_role=inv.role,
                is_active=True,
            )
            db.add(user)
            db.flush()
        elif user.firm_id != inv.firm_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cannot accept invitation across different firms.",
            )

        membership = db.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == inv.matter_id,
                MatterMembership.user_id == user.id,
            )
        )
        if membership is None:
            membership = MatterMembership(
                matter_id=inv.matter_id,
                user_id=user.id,
                role=inv.role,
                status="active",
                access_version=1,
                invited_by_id=inv.invited_by_id,
            )
            db.add(membership)
        else:
            membership.role = inv.role
            membership.status = "active"
            membership.revoked_at = None
            membership.access_version += 1
            db.add(membership)

        inv.accepted_at = datetime.now(timezone.utc)
        inv.accepted_by_id = user.id
        db.add(inv)
        db.flush()

        record_audit(
            db,
            action="invitation.accepted",
            entity_type="invitation",
            entity_id=inv.id,
            firm_id=inv.firm_id,
            matter_id=inv.matter_id,
            actor_user_id=user.id,
            metadata={"role": inv.role},
        )

    event_broker.publish(
        inv.matter_id,
        "member_joined",
        {"user_id": user.id, "role": inv.role},
    )

    return {
        "status": "accepted",
        "matter_id": inv.matter_id,
        "email": user.email,
        "role": inv.role,
    }


@router.get("/matters/{matter_id}/events")
async def stream_matter_events(
    matter_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """
    Live SSE subscription scoped strictly to one authorised matter.
    Immediately sends `access_revoked` and closes the stream if membership is removed.
    """
    matter, _ = get_authorized_matter(db, user, matter_id, "can_view")
    target_matter_id = matter.id
    user_id = user.id

    queue = event_broker.subscribe(target_matter_id)

    async def event_generator():
        try:
            yield f"data: {json.dumps({'type': 'connected', 'matter_id': target_matter_id})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    raw_msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    msg = json.loads(raw_msg)
                    if msg.get("type") == "access_revoked" and msg.get("target_user_id") == user_id:
                        yield f"data: {json.dumps({'type': 'access_revoked', 'matter_id': target_matter_id})}\n\n"
                        break
                    yield f"data: {raw_msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_broker.unsubscribe(target_matter_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store, private",
            "X-Accel-Buffering": "no",
        },
    )
