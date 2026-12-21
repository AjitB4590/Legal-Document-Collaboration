from __future__ import annotations

import copy
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.collab import (
    CollabConnection,
    _serialize_conflict,
    apply_revision_operation,
    collab_manager,
)
from app.database import SessionLocal, atomic_write_transaction, get_db
from app.docx_io import blocks_to_plain_text, compute_content_sha256, ensure_block_runs_and_ids
from app.models import (
    Comment,
    Document,
    DocumentBranch,
    DocumentRevision,
    EditConflict,
    Matter,
    MatterMembership,
    User,
    UserSession,
)
from app.rbac import (
    SESSION_COOKIE_NAME,
    _as_utc,
    get_authorized_document,
    get_current_user,
    not_found_or_denied,
    record_audit,
    role_has_permission,
)
from app.routers.editor import _resolve_branch, _serialize_comment, reconcile_comment_anchors
from app.security import hash_token

router = APIRouter(prefix="/api", tags=["collab"])


class CollabSyncRequest(BaseModel):
    branch_id: Optional[str] = None
    operation_id: str = Field(..., min_length=4, max_length=128)
    base_revision_id: Optional[str] = None
    content_json: dict[str, Any]
    change_note: str = Field(default="Live edit", max_length=500)
    client_sent_at_ms: Optional[int] = None


class ResolveConflictRequest(BaseModel):
    choice: str  # keep_current | keep_incoming | custom
    custom_text: Optional[str] = None
    note: str = Field(default="", max_length=1000)


def _authenticate_ws_token(db: Session, raw_token: str | None) -> Optional[User]:
    if not raw_token:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(raw_token)))
    if sess is None or sess.revoked_at is not None:
        return None
    if _as_utc(sess.expires_at) <= datetime.now(timezone.utc):
        return None
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        return None
    return user


def _authorize_ws_doc(
    db: Session,
    user: User,
    document_id: str,
    branch_id: Optional[str],
    capability: str = "can_view",
) -> tuple[Optional[Document], Optional[Matter], Optional[DocumentBranch], Optional[MatterMembership]]:
    doc = db.get(Document, document_id)
    if doc is None or doc.firm_id != user.firm_id:
        return None, None, None, None
    matter = db.get(Matter, doc.matter_id)
    if matter is None or matter.firm_id != user.firm_id:
        return None, None, None, None
    membership = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == matter.id,
            MatterMembership.user_id == user.id,
            MatterMembership.status == "active",
        )
    )
    if membership is None or not role_has_permission(membership.role, capability):
        return None, None, None, None
    try:
        branch = _resolve_branch(db, doc, branch_id)
    except HTTPException:
        return None, None, None, None
    return doc, matter, branch, membership


@router.post("/documents/{document_id}/collab/sync")
async def sync_operation(
    document_id: str,
    payload: CollabSyncRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Idempotent, conflict-safe edit sync endpoint (used for offline queue replay & retries).
    Rechecks current firm + active case access even when `operation_id` was already processed.
    """
    response.headers["Cache-Control"] = "no-store, private"
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_edit")
    branch = _resolve_branch(db, doc, payload.branch_id)

    http_status, result, should_broadcast = apply_revision_operation(
        db,
        doc=doc,
        matter=matter,
        branch=branch,
        user=user,
        content_json=payload.content_json,
        change_note=payload.change_note,
        operation_id=payload.operation_id,
        base_revision_id=payload.base_revision_id,
        client_sent_at_ms=payload.client_sent_at_ms,
    )

    if should_broadcast:
        await collab_manager.broadcast(
            (doc.id, branch.id),
            {
                "type": "revision_committed",
                "document_id": doc.id,
                "branch_id": branch.id,
                **result,
            },
        )
    elif http_status == 409 and result.get("conflicts"):
        await collab_manager.broadcast(
            (doc.id, branch.id),
            {
                "type": "conflict_detected",
                "document_id": doc.id,
                "branch_id": branch.id,
                "conflicts": result["conflicts"],
            },
        )

    response.status_code = http_status
    return result


@router.get("/documents/{document_id}/conflicts")
def list_conflicts(
    document_id: str,
    response: Response,
    branch_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, private"
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    branch = _resolve_branch(db, doc, branch_id)
    rows = list(
        db.scalars(
            select(EditConflict)
            .where(
                EditConflict.document_id == doc.id,
                EditConflict.branch_id == branch.id,
            )
            .order_by(EditConflict.status.asc(), EditConflict.created_at.desc())
        ).all()
    )
    return {
        "document_id": doc.id,
        "branch_id": branch.id,
        "conflicts": [_serialize_conflict(db, r) for r in rows],
    }


@router.post("/conflicts/{conflict_id}/resolve")
async def resolve_conflict(
    conflict_id: str,
    payload: ResolveConflictRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Explicitly resolve an edit conflict without silently losing either user's text."""
    conflict = db.get(EditConflict, conflict_id)
    if conflict is None:
        raise not_found_or_denied()
    doc, matter, _ = get_authorized_document(db, user, conflict.document_id, "can_edit")

    if conflict.status == "resolved":
        return {"status": "already_resolved", "conflict": _serialize_conflict(db, conflict)}

    choice = payload.choice.strip().lower()
    if choice not in ("keep_current", "keep_incoming", "custom"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="choice must be 'keep_current', 'keep_incoming', or 'custom'.",
        )
    if choice == "custom" and (payload.custom_text is None or not payload.custom_text.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="custom_text is required when choice is 'custom'.",
        )

    branch = _resolve_branch(db, doc, conflict.branch_id)
    server_committed_ms = int(time.time() * 1000)

    with atomic_write_transaction(db):
        head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
        if head_rev is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Branch has no revision.")

        new_content = copy.deepcopy(ensure_block_runs_and_ids(head_rev.content_json))
        blocks = new_content.get("blocks", [])

        chosen_text = (
            conflict.current_text
            if choice == "keep_current"
            else (conflict.incoming_text if choice == "keep_incoming" else payload.custom_text.strip())  # type: ignore[union-attr]
        )

        # Update or remove the conflicted block cleanly while keeping its block_id.
        idx = next((i for i, b in enumerate(blocks) if b.get("block_id") == conflict.block_id), None)
        if chosen_text == "[DELETED]":
            if idx is not None:
                blocks.pop(idx)
        elif idx is not None:
            blocks[idx]["text"] = chosen_text
            blocks[idx]["runs"] = [{"text": chosen_text, "marks": []}]
        else:
            blocks.append(
                {
                    "block_id": conflict.block_id,
                    "type": "paragraph",
                    "style": "Normal",
                    "text": chosen_text,
                    "runs": [{"text": chosen_text, "marks": []}],
                }
            )

        new_content["blocks"] = blocks
        plain_text = blocks_to_plain_text(new_content)
        content_sha = compute_content_sha256(new_content)
        next_version = head_rev.version_number + 1

        new_rev = DocumentRevision(
            document_id=doc.id,
            branch_id=branch.id,
            matter_id=matter.id,
            version_number=next_version,
            parent_revision_id=head_rev.id,
            author_id=user.id,
            change_note=f"Resolved conflict ({choice}): {payload.note.strip()}".strip(": "),
            content_json=new_content,
            plain_text=plain_text,
            content_sha256=content_sha,
            origin="human_edit",
        )
        db.add(new_rev)
        db.flush()

        branch.head_revision_id = new_rev.id
        db.add(branch)

        conflict.status = "resolved"
        conflict.resolved_by_id = user.id
        conflict.resolution_note = payload.note.strip() or f"Resolved with {choice}"
        conflict.resolved_at = datetime.now(timezone.utc)
        db.add(conflict)

        reconcile_comment_anchors(
            db,
            document_id=doc.id,
            branch_id=branch.id,
            prev_content_json=head_rev.content_json,
            new_content_json=new_content,
        )

        record_audit(
            db,
            action="document.conflict_resolved",
            entity_type="edit_conflict",
            entity_id=conflict.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=new_rev.id,
            metadata={"choice": choice, "block_id": conflict.block_id},
        )

        comments = list(
            db.scalars(
                select(Comment)
                .where(Comment.document_id == doc.id, Comment.branch_id == branch.id)
                .order_by(Comment.created_at.asc())
            ).all()
        )
        serialized_conflict = _serialize_conflict(db, conflict)
        rev_payload = {
            "id": new_rev.id,
            "version_number": new_rev.version_number,
            "content_json": new_content,
            "plain_text": plain_text,
            "content_sha256": content_sha,
            "change_note": new_rev.change_note,
            "author_id": user.id,
            "author_name": user.name,
            "created_at": new_rev.created_at.isoformat(),
        }
        comments_payload = [_serialize_comment(db, c) for c in comments]

    await collab_manager.broadcast(
        (doc.id, branch.id),
        {
            "type": "revision_committed",
            "document_id": doc.id,
            "branch_id": branch.id,
            "status": "saved",
            "server_committed_at_ms": server_committed_ms,
            "revision": rev_payload,
            "comments": comments_payload,
        },
    )
    await collab_manager.broadcast(
        (doc.id, branch.id),
        {
            "type": "conflict_resolved",
            "document_id": doc.id,
            "branch_id": branch.id,
            "conflict": serialized_conflict,
        },
    )

    return {
        "status": "resolved",
        "conflict": serialized_conflict,
        "revision": rev_payload,
        "comments": comments_payload,
    }


@router.websocket("/ws/documents/{document_id}")
async def document_collab_ws(
    websocket: WebSocket,
    document_id: str,
    branch_id: Optional[str] = Query(default=None),
    token: Optional[str] = Query(default=None),
) -> None:
    """
    Live collaboration WebSocket scoped strictly to `(document_id, branch_id)`.
    Verifies session + firm + active case membership on connect AND before every message.
    """
    raw_token = token or websocket.cookies.get(SESSION_COOKIE_NAME)

    with SessionLocal() as db:
        user = _authenticate_ws_token(db, raw_token)
        if user is None:
            await websocket.close(code=4401, reason="Authentication required")
            return
        doc, matter, branch, membership = _authorize_ws_doc(db, user, document_id, branch_id, "can_view")
        if doc is None or matter is None or branch is None or membership is None:
            await websocket.close(code=4403, reason="Access denied")
            return
        conn = CollabConnection(
            websocket=websocket,
            user_id=user.id,
            user_name=user.name,
            role=membership.role,
            firm_id=user.firm_id,
            matter_id=matter.id,
            document_id=doc.id,
            branch_id=branch.id,
        )

    await collab_manager.connect(conn)
    room = (conn.document_id, conn.branch_id)

    try:
        while True:
            raw_msg = await websocket.receive_json()
            msg_type = str(raw_msg.get("type") or "")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "ts": int(time.time() * 1000)})
                continue

            if msg_type == "save_op":
                # Fresh DB auth & membership check on EVERY incoming edit!
                with SessionLocal() as db:
                    live_user = _authenticate_ws_token(db, raw_token)
                    if live_user is None:
                        await websocket.send_json({"type": "access_revoked", "detail": "Session revoked."})
                        await websocket.close(code=4401, reason="Session revoked")
                        break
                    doc, matter, branch, _mm = _authorize_ws_doc(
                        db, live_user, conn.document_id, conn.branch_id, "can_edit"
                    )
                    if doc is None or matter is None or branch is None:
                        await websocket.send_json(
                            {
                                "type": "access_revoked",
                                "matter_id": conn.matter_id,
                                "operation_id": raw_msg.get("operation_id"),
                                "detail": "Access revoked or insufficient role. Your unsent edit was NOT saved.",
                            }
                        )
                        await websocket.close(code=4403, reason="Access denied")
                        break

                    http_status, result, should_broadcast = apply_revision_operation(
                        db,
                        doc=doc,
                        matter=matter,
                        branch=branch,
                        user=live_user,
                        content_json=raw_msg.get("content_json") or {},
                        change_note=str(raw_msg.get("change_note") or "Live edit"),
                        operation_id=raw_msg.get("operation_id"),
                        base_revision_id=raw_msg.get("base_revision_id"),
                        client_sent_at_ms=raw_msg.get("client_sent_at_ms"),
                    )

                if should_broadcast:
                    await collab_manager.broadcast(
                        room,
                        {
                            "type": "revision_committed",
                            "document_id": conn.document_id,
                            "branch_id": conn.branch_id,
                            **result,
                        },
                    )
                elif http_status == 409:
                    await websocket.send_json(
                        {
                            "type": "conflict",
                            "document_id": conn.document_id,
                            "branch_id": conn.branch_id,
                            **result,
                        }
                    )
                    if result.get("conflicts"):
                        await collab_manager.broadcast(
                            room,
                            {
                                "type": "conflict_detected",
                                "document_id": conn.document_id,
                                "branch_id": conn.branch_id,
                                "conflicts": result["conflicts"],
                            },
                        )
                else:
                    # Unchanged or idempotent replay -> ack back to sender only.
                    await websocket.send_json(
                        {
                            "type": "save_ack",
                            "document_id": conn.document_id,
                            "branch_id": conn.branch_id,
                            **result,
                        }
                    )
    except WebSocketDisconnect:
        pass
    finally:
        collab_manager.disconnect(conn)
        await collab_manager.broadcast_presence(room)
