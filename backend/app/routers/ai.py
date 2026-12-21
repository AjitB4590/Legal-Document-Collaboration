from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.collab import collab_manager
from app.config import get_settings
from app.database import atomic_write_transaction, get_db
from app.docx_io import (
    blocks_to_plain_text,
    compute_content_sha256,
    ensure_block_runs_and_ids,
)
from app.models import (
    AIAttempt,
    AIRequest,
    AIServicePolicy,
    CaseContext,
    Document,
    DocumentBranch,
    DocumentRevision,
    IdempotencyKey,
    SourceFileRevision,
    User,
)
from app.rbac import (
    get_authorized_document,
    get_authorized_matter,
    get_current_user,
    not_found_or_denied,
    record_audit,
)
from app.routers.editor import _resolve_branch, reconcile_comment_anchors

router = APIRouter(prefix="/api", tags=["ai"])


# ------------------------------------------------------------------------------
# Request Schemas
# ------------------------------------------------------------------------------


class ContextCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=4000)
    source_file_revision_id: Optional[str] = None


class ContextUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    content: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    source_file_revision_id: Optional[str] = None


class PolicyUpdateRequest(BaseModel):
    is_allowed: bool
    allow_case_context: bool = False


class CreateAIRequestBody(BaseModel):
    branch_id: Optional[str] = None
    service_key: str = Field(default="demo_local", max_length=80)
    instruction: str = Field(..., min_length=1, max_length=2000)
    selected_block_id: Optional[str] = Field(default=None, max_length=64)
    selected_text: str = Field(..., min_length=1, max_length=4000)
    context_ids: list[str] = Field(default_factory=list)
    demo_scenario: str = Field(default="NORMAL", max_length=40)


class DeliverAIReplyBody(BaseModel):
    attempt_id: str
    proposed_text: Optional[str] = Field(default=None, max_length=8000)
    error_message: Optional[str] = Field(default=None, max_length=1000)
    demo_scenario: Optional[str] = None


class AcceptAIRequestBody(BaseModel):
    attempt_id: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class RejectAIRequestBody(BaseModel):
    reason: str = Field(default="Rejected by reviewer", max_length=500)


class FeedbackBody(BaseModel):
    rating: str = Field(..., pattern="^(up|down)$")
    note: str = Field(default="", max_length=1000)


# ------------------------------------------------------------------------------
# Demo Fixtures Loader (reads supplied sample_data/ai_cases.json directly)
# ------------------------------------------------------------------------------


def _load_ai_demo_config() -> dict[str, Any]:
    path = get_settings().sample_data_path / "ai_cases.json"
    if not path.exists():
        return {"example": {}, "cases": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _compute_demo_proposed_text(selected_text: str, instruction: str) -> str:
    """
    Use the supplied ai_cases.json example when the selected text matches it;
    otherwise produce a deterministic clearer rewrite for demo mode (no model needed).
    """
    cfg = _load_ai_demo_config()
    ex = cfg.get("example", {})
    ex_sel = str(ex.get("selection") or "").strip()
    ex_prop = str(ex.get("proposed_text") or "").strip()
    if ex_sel and ex_prop and (
        selected_text.strip() == ex_sel
        or selected_text.strip().replace("'", "’") == ex_sel.replace("'", "’")
    ):
        return ex_prop

    # Deterministic plain-language cleanup for arbitrary selections in demo mode.
    cleaned = " ".join(selected_text.strip().split())
    replacements = [
        ("shall not exceed", "is limited to"),
        ("aggregate liability", "total liability"),
        ("shall protect", "must protect"),
        ("is permitted only", "is allowed only"),
        ("must be given", "is required"),
    ]
    rewritten = cleaned
    for src, dst in replacements:
        if src in rewritten:
            rewritten = rewritten.replace(src, dst)
    if rewritten == cleaned:
        rewritten = f"{cleaned} (Clarified per instruction: {instruction.strip()[:60]})"
    return rewritten


def _context_snapshot_hash(snapshot: list[dict[str, Any]]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _check_staleness(
    db: Session,
    req: AIRequest,
) -> tuple[bool, list[str]]:
    """
    Re-evaluate whether an AI request's document version, selection text, or
    case-context snapshot has drifted since the request started.
    """
    reasons: list[str] = []
    branch = db.get(DocumentBranch, req.branch_id)
    if branch is None:
        return True, ["Branch no longer exists."]

    if branch.head_revision_id != req.input_revision_id:
        reasons.append("Document branch has a newer revision than when this AI request started.")

    head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
    if head_rev is None:
        reasons.append("Current draft revision is unavailable.")
    else:
        blocks = head_rev.content_json.get("blocks", [])
        if req.selected_block_id:
            blk = next((b for b in blocks if b.get("block_id") == req.selected_block_id), None)
            if blk is None:
                reasons.append("Selected clause/block was deleted.")
            elif req.selected_text not in str(blk.get("text", "")):
                reasons.append("Selected sentence was modified since this AI request started.")
        elif req.selected_text not in (head_rev.plain_text or ""):
            reasons.append("Selected text is no longer present in the draft.")

    # Verify private case-context snapshot integrity.
    snapshot = req.context_snapshot_json or []
    for snap in snapshot:
        ctx_id = snap.get("id")
        if not ctx_id:
            continue
        live_ctx = db.get(CaseContext, ctx_id)
        if live_ctx is None or live_ctx.is_deleted:
            reasons.append(f"Case context '{snap.get('title', 'instruction')}' was deleted.")
        elif live_ctx.version != snap.get("version"):
            reasons.append(
                f"Case context '{snap.get('title', 'instruction')}' was edited "
                f"(snapshot v{snap.get('version')} vs current v{live_ctx.version})."
            )

    return len(reasons) > 0, reasons


def _serialize_context(db: Session, ctx: CaseContext) -> dict[str, Any]:
    src_label = None
    if ctx.source_file_revision_id:
        src = db.get(SourceFileRevision, ctx.source_file_revision_id)
        if src:
            src_label = f"{src.original_filename} (v{src.revision_number})"
    creator = db.get(User, ctx.created_by_id) if ctx.created_by_id else None
    return {
        "id": ctx.id,
        "matter_id": ctx.matter_id,
        "source_file_revision_id": ctx.source_file_revision_id,
        "source_label": src_label,
        "title": ctx.title,
        "content": ctx.content,
        "version": ctx.version,
        "is_deleted": ctx.is_deleted,
        "created_by_name": creator.name if creator else "System",
        "updated_at": ctx.updated_at.isoformat(),
    }


def _serialize_attempt(a: AIAttempt) -> dict[str, Any]:
    return {
        "id": a.id,
        "attempt_number": a.attempt_number,
        "status": a.status,
        "demo_scenario": a.demo_scenario,
        "proposed_text": a.proposed_text,
        "error_message": a.error_message,
        "delivered_at": a.delivered_at.isoformat() if a.delivered_at else None,
        "rejected_reason": a.rejected_reason,
        "is_duplicate": a.is_duplicate,
        "created_at": a.created_at.isoformat(),
    }


def _serialize_ai_request(db: Session, req: AIRequest) -> dict[str, Any]:
    attempts = list(
        db.scalars(
            select(AIAttempt)
            .where(AIAttempt.ai_request_id == req.id)
            .order_by(AIAttempt.attempt_number.asc())
        ).all()
    )
    is_stale, stale_reasons = _check_staleness(db, req)
    active_attempt = next((a for a in attempts if a.id == req.active_attempt_id), None)
    requester = db.get(User, req.requested_by_id)
    input_rev = db.get(DocumentRevision, req.input_revision_id)

    return {
        "id": req.id,
        "matter_id": req.matter_id,
        "document_id": req.document_id,
        "branch_id": req.branch_id,
        "input_revision_id": req.input_revision_id,
        "input_version_number": input_rev.version_number if input_rev else None,
        "requested_by_name": requester.name if requester else "Unknown",
        "service_key": req.service_key,
        "action_type": req.action_type,
        "instruction": req.instruction,
        "selected_block_id": req.selected_block_id,
        "selected_text": req.selected_text,
        "context_snapshot": req.context_snapshot_json,
        "context_snapshot_hash": req.context_snapshot_hash,
        "status": req.status,
        "progress_pct": req.progress_pct,
        "active_attempt_id": req.active_attempt_id,
        "active_attempt": _serialize_attempt(active_attempt) if active_attempt else None,
        "attempts": [_serialize_attempt(a) for a in attempts],
        "is_stale": is_stale if req.status not in ("completed", "cancelled") else False,
        "stale_reasons": stale_reasons if req.status not in ("completed", "cancelled") else [],
        "accepted_revision_id": req.accepted_revision_id,
        "undo_revision_id": req.undo_revision_id,
        "feedback_rating": req.feedback_rating,
        "feedback_note": req.feedback_note,
        "created_at": req.created_at.isoformat(),
        "updated_at": req.updated_at.isoformat(),
    }


def _ensure_demo_policies(db: Session, matter_id: str) -> list[AIServicePolicy]:
    policies = list(
        db.scalars(
            select(AIServicePolicy).where(AIServicePolicy.matter_id == matter_id)
        ).all()
    )
    keys = {p.service_key for p in policies}
    changed = False
    if "demo_local" not in keys:
        p = AIServicePolicy(
            matter_id=matter_id,
            service_key="demo_local",
            is_allowed=True,
            allow_case_context=True,
        )
        db.add(p)
        policies.append(p)
        changed = True
    if "external_llm" not in keys:
        p = AIServicePolicy(
            matter_id=matter_id,
            service_key="external_llm",
            is_allowed=False,
            allow_case_context=False,
        )
        db.add(p)
        policies.append(p)
        changed = True
    if changed:
        db.flush()
    return policies


# ------------------------------------------------------------------------------
# Demo Scenarios Catalog
# ------------------------------------------------------------------------------


@router.get("/ai/demo-cases")
def get_demo_cases(
    response: Response,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return supplied ai_cases.json scenario metadata for the UI demo mode selector."""
    response.headers["Cache-Control"] = "no-store, private"
    cfg = _load_ai_demo_config()
    return {
        "ai_demo_mode": get_settings().ai_demo_mode,
        "example": cfg.get("example", {}),
        "cases": cfg.get("cases", []),
    }


# ------------------------------------------------------------------------------
# Private Case Context CRUD (strictly isolated per case & firm)
# ------------------------------------------------------------------------------


@router.get("/matters/{matter_id}/contexts")
def list_case_contexts(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, private"
    matter, _ = get_authorized_matter(db, user, matter_id, "can_view")
    rows = list(
        db.scalars(
            select(CaseContext)
            .where(CaseContext.matter_id == matter.id, CaseContext.is_deleted.is_(False))
            .order_by(CaseContext.updated_at.desc())
        ).all()
    )
    return {
        "matter_id": matter.id,
        "contexts": [_serialize_context(db, c) for c in rows],
    }


@router.post("/matters/{matter_id}/contexts", status_code=status.HTTP_201_CREATED)
def create_case_context(
    matter_id: str,
    payload: ContextCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    matter, _ = get_authorized_matter(db, user, matter_id, "can_edit")

    src_id: Optional[str] = None
    if payload.source_file_revision_id:
        src = db.scalar(
            select(SourceFileRevision).where(
                SourceFileRevision.id == payload.source_file_revision_id,
                SourceFileRevision.matter_id == matter.id,
            )
        )
        if src is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Referenced source revision does not belong to this case.",
            )
        src_id = src.id

    with atomic_write_transaction(db):
        ctx = CaseContext(
            matter_id=matter.id,
            source_file_revision_id=src_id,
            title=payload.title.strip(),
            content=payload.content.strip(),
            version=1,
            is_deleted=False,
            created_by_id=user.id,
            updated_by_id=user.id,
        )
        db.add(ctx)
        db.flush()
        record_audit(
            db,
            action="context.created",
            entity_type="case_context",
            entity_id=ctx.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"version": 1},
        )
    return _serialize_context(db, ctx)


@router.patch("/matters/{matter_id}/contexts/{context_id}")
def update_case_context(
    matter_id: str,
    context_id: str,
    payload: ContextUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Edit private case context and bump its version so pending AI snapshots go stale."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_edit")
    ctx = db.scalar(
        select(CaseContext).where(
            CaseContext.id == context_id,
            CaseContext.matter_id == matter.id,
            CaseContext.is_deleted.is_(False),
        )
    )
    if ctx is None:
        raise not_found_or_denied()

    if payload.source_file_revision_id is not None:
        if payload.source_file_revision_id == "":
            ctx.source_file_revision_id = None
        else:
            src = db.scalar(
                select(SourceFileRevision).where(
                    SourceFileRevision.id == payload.source_file_revision_id,
                    SourceFileRevision.matter_id == matter.id,
                )
            )
            if src is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Referenced source revision does not belong to this case.",
                )
            ctx.source_file_revision_id = src.id

    with atomic_write_transaction(db):
        if payload.title is not None:
            ctx.title = payload.title.strip()
        if payload.content is not None:
            ctx.content = payload.content.strip()
        ctx.version += 1
        ctx.updated_by_id = user.id
        db.add(ctx)
        record_audit(
            db,
            action="context.updated",
            entity_type="case_context",
            entity_id=ctx.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"version": ctx.version},
        )
    return _serialize_context(db, ctx)


@router.delete("/matters/{matter_id}/contexts/{context_id}")
def delete_case_context(
    matter_id: str,
    context_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Soft-delete private case context and bump version so waiting AI replies are flagged stale."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_edit")
    ctx = db.scalar(
        select(CaseContext).where(
            CaseContext.id == context_id,
            CaseContext.matter_id == matter.id,
            CaseContext.is_deleted.is_(False),
        )
    )
    if ctx is None:
        raise not_found_or_denied()

    with atomic_write_transaction(db):
        ctx.is_deleted = True
        ctx.version += 1
        ctx.updated_by_id = user.id
        db.add(ctx)
        record_audit(
            db,
            action="context.deleted",
            entity_type="case_context",
            entity_id=ctx.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"version": ctx.version},
        )
    return {"status": "deleted", "id": ctx.id, "version": ctx.version}


# ------------------------------------------------------------------------------
# AI Service Egress Policy (external_llm blocked by default!)
# ------------------------------------------------------------------------------


@router.get("/matters/{matter_id}/ai-policies")
def list_ai_policies(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, private"
    matter, _ = get_authorized_matter(db, user, matter_id, "can_view")
    policies = _ensure_demo_policies(db, matter.id)
    db.commit()
    return {
        "matter_id": matter.id,
        "policies": [
            {
                "service_key": p.service_key,
                "is_allowed": p.is_allowed,
                "allow_case_context": p.allow_case_context,
                "updated_at": p.updated_at.isoformat(),
            }
            for p in sorted(policies, key=lambda x: x.service_key)
        ],
    }


@router.patch("/matters/{matter_id}/ai-policies/{service_key}")
def update_ai_policy(
    matter_id: str,
    service_key: str,
    payload: PolicyUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only: control which AI services may receive this matter's text/context."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_manage_members")
    key = service_key.strip().lower()
    if key not in ("demo_local", "external_llm"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown AI service key.",
        )

    with atomic_write_transaction(db):
        policy = db.scalar(
            select(AIServicePolicy).where(
                AIServicePolicy.matter_id == matter.id,
                AIServicePolicy.service_key == key,
            )
        )
        if policy is None:
            policy = AIServicePolicy(
                matter_id=matter.id,
                service_key=key,
                is_allowed=payload.is_allowed,
                allow_case_context=payload.allow_case_context,
                updated_by_id=user.id,
            )
            db.add(policy)
        else:
            policy.is_allowed = payload.is_allowed
            policy.allow_case_context = payload.allow_case_context
            policy.updated_by_id = user.id
            db.add(policy)
        db.flush()
        record_audit(
            db,
            action="ai_policy.updated",
            entity_type="ai_service_policy",
            entity_id=policy.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={
                "service_key": key,
                "is_allowed": payload.is_allowed,
                "allow_case_context": payload.allow_case_context,
            },
        )
    return {
        "service_key": policy.service_key,
        "is_allowed": policy.is_allowed,
        "allow_case_context": policy.allow_case_context,
    }


# ------------------------------------------------------------------------------
# AI Rewrite Requests, Attempts, Lifecycle & Guards
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/ai-requests")
def list_ai_requests(
    document_id: str,
    response: Response,
    branch_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, private"
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    stmt = select(AIRequest).where(AIRequest.document_id == doc.id)
    if branch_id:
        stmt = stmt.where(AIRequest.branch_id == branch_id)
    rows = list(db.scalars(stmt.order_by(AIRequest.created_at.desc())).all())
    return {"ai_requests": [_serialize_ai_request(db, r) for r in rows]}


@router.post("/documents/{document_id}/ai-requests", status_code=status.HTTP_201_CREATED)
def create_ai_request(
    document_id: str,
    payload: CreateAIRequestBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Queue a selected-text AI rewrite request with egress policy check & context snapshot."""
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_edit")
    branch = _resolve_branch(db, doc, payload.branch_id)
    head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
    if head_rev is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Branch has no saved revision.")

    # Enforce AI service egress policy strictly!
    service_key = payload.service_key.strip().lower()
    _ensure_demo_policies(db, matter.id)
    policy = db.scalar(
        select(AIServicePolicy).where(
            AIServicePolicy.matter_id == matter.id,
            AIServicePolicy.service_key == service_key,
        )
    )
    if policy is None or not policy.is_allowed:
        record_audit(
            db,
            action="ai.egress_blocked",
            entity_type="ai_service_policy",
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            metadata={"service_key": service_key},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"AI service '{service_key}' is blocked by this case's egress policy.",
        )

    # Snapshot selected private case contexts (strictly scoped to THIS matter!).
    snapshot: list[dict[str, Any]] = []
    if payload.context_ids:
        if not policy.allow_case_context:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Sending case context to '{service_key}' is disabled by case policy.",
            )
        ctx_rows = list(
            db.scalars(
                select(CaseContext).where(
                    CaseContext.id.in_(payload.context_ids),
                    CaseContext.matter_id == matter.id,
                    CaseContext.is_deleted.is_(False),
                )
            ).all()
        )
        if len(ctx_rows) != len(set(payload.context_ids)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more selected case contexts do not belong to this case or were deleted.",
            )
        for c in sorted(ctx_rows, key=lambda x: x.id):
            snapshot.append(
                {
                    "id": c.id,
                    "version": c.version,
                    "title": c.title,
                    "source_file_revision_id": c.source_file_revision_id,
                }
            )

    snap_hash = _context_snapshot_hash(snapshot)

    with atomic_write_transaction(db):
        req = AIRequest(
            matter_id=matter.id,
            document_id=doc.id,
            branch_id=branch.id,
            input_revision_id=head_rev.id,
            requested_by_id=user.id,
            service_key=service_key,
            action_type="rewrite_selection",
            instruction=payload.instruction.strip(),
            selected_block_id=payload.selected_block_id,
            selected_text=payload.selected_text.strip(),
            context_snapshot_json=snapshot,
            context_snapshot_hash=snap_hash,
            status="queued",
            progress_pct=10,
        )
        db.add(req)
        db.flush()

        attempt = AIAttempt(
            ai_request_id=req.id,
            attempt_number=1,
            status="queued",
            demo_scenario=payload.demo_scenario.strip().upper(),
        )
        db.add(attempt)
        db.flush()

        req.active_attempt_id = attempt.id
        db.add(req)

        record_audit(
            db,
            action="ai.requested",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=head_rev.id,
            metadata={
                "service_key": service_key,
                "attempt_number": 1,
                "demo_scenario": attempt.demo_scenario,
                "context_count": len(snapshot),
            },
        )

    return _serialize_ai_request(db, req)


@router.post("/ai-requests/{request_id}/advance")
def advance_ai_request_to_running(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    get_authorized_document(db, user, req.document_id, "can_edit")

    if req.status != "queued":
        return _serialize_ai_request(db, req)

    with atomic_write_transaction(db):
        req.status = "running"
        req.progress_pct = 55
        db.add(req)
        if req.active_attempt_id:
            att = db.get(AIAttempt, req.active_attempt_id)
            if att is not None and att.status == "queued":
                att.status = "running"
                db.add(att)
    return _serialize_ai_request(db, req)


@router.post("/ai-requests/{request_id}/deliver")
def deliver_ai_reply(
    request_id: str,
    payload: DeliverAIReplyBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Deliver a demo/model reply for a specific `attempt_id`.

    Strictly enforces:
      - Fresh active case access (blocks ACCESS_REMOVED)
      - Duplicate delivery detection (DUPLICATE_RESULT)
      - Attempt identity matching (blocks RETRY_OLD_REPLY)
      - Cancellation check (blocks CANCELLED)
      - Failure handling (FAILED)
      - Document/selection/context staleness checks (DELAYED_RESULT & CONTEXT_REMOVED)
    """
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    attempt = db.scalar(
        select(AIAttempt).where(
            AIAttempt.id == payload.attempt_id,
            AIAttempt.ai_request_id == req.id,
        )
    )
    if attempt is None:
        raise not_found_or_denied()

    with atomic_write_transaction(db):
        # 1. Duplicate delivery guard (idempotent — no repeated effects!).
        if attempt.delivered_at is not None:
            attempt.is_duplicate = True
            db.add(attempt)
            out = _serialize_ai_request(db, req)
            out["delivery_outcome"] = "duplicate_ignored"
            out["is_duplicate"] = True
            return out

        attempt.delivered_at = datetime.now(timezone.utc)

        # 2. Attempt identity guard (prevents old cancelled/failed attempt overwriting retry attempt 2!).
        if attempt.id != req.active_attempt_id:
            attempt.status = "superseded"
            attempt.rejected_reason = "Stale attempt reply arrived after retry or supersession."
            db.add(attempt)
            record_audit(
                db,
                action="ai.stale_attempt_rejected",
                entity_type="ai_attempt",
                entity_id=attempt.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                actor_user_id=user.id,
                document_id=req.document_id,
                metadata={"attempt_number": attempt.attempt_number},
            )
            out = _serialize_ai_request(db, req)
            out["delivery_outcome"] = "stale_attempt_rejected"
            return out

        # 3. Cancelled request guard.
        if req.status == "cancelled" or attempt.status == "cancelled":
            attempt.status = "cancelled"
            attempt.rejected_reason = "Request was cancelled before reply arrived."
            db.add(attempt)
            record_audit(
                db,
                action="ai.cancelled_reply_ignored",
                entity_type="ai_attempt",
                entity_id=attempt.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                actor_user_id=user.id,
                document_id=req.document_id,
            )
            out = _serialize_ai_request(db, req)
            out["delivery_outcome"] = "cancelled_ignored"
            return out

        # 4. Simulated / real failure delivery.
        scenario = (payload.demo_scenario or attempt.demo_scenario or "NORMAL").upper()
        if payload.error_message or scenario == "FAILED":
            attempt.status = "failed"
            attempt.error_message = payload.error_message or "Demo AI service returned a simulated error."
            req.status = "failed"
            req.progress_pct = 100
            db.add(attempt)
            db.add(req)
            record_audit(
                db,
                action="ai.failed",
                entity_type="ai_attempt",
                entity_id=attempt.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                actor_user_id=user.id,
                document_id=req.document_id,
            )
            out = _serialize_ai_request(db, req)
            out["delivery_outcome"] = "failed"
            return out

        # 5. Compute/store proposed text (using supplied ai_cases.json example in demo mode).
        proposed = (
            payload.proposed_text.strip()
            if payload.proposed_text and payload.proposed_text.strip()
            else _compute_demo_proposed_text(req.selected_text, req.instruction)
        )
        attempt.proposed_text = proposed

        # 6. Check document version, selection & case-context staleness!
        is_stale, stale_reasons = _check_staleness(db, req)
        if is_stale:
            attempt.status = "rejected"
            attempt.rejected_reason = " ".join(stale_reasons)
            req.status = "waiting_for_review"
            req.progress_pct = 100
            db.add(attempt)
            db.add(req)
            record_audit(
                db,
                action="ai.stale_reply_flagged",
                entity_type="ai_attempt",
                entity_id=attempt.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                actor_user_id=user.id,
                document_id=req.document_id,
                metadata={"reason_count": len(stale_reasons)},
            )
            out = _serialize_ai_request(db, req)
            out["delivery_outcome"] = "stale_flagged"
            return out

        attempt.status = "waiting_for_review"
        req.status = "waiting_for_review"
        req.progress_pct = 100
        db.add(attempt)
        db.add(req)
        record_audit(
            db,
            action="ai.reply_ready",
            entity_type="ai_attempt",
            entity_id=attempt.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=req.document_id,
        )

    out = _serialize_ai_request(db, req)
    out["delivery_outcome"] = "waiting_for_review"
    return out


@router.post("/ai-requests/{request_id}/accept")
async def accept_ai_proposal(
    request_id: str,
    payload: AcceptAIRequestBody,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Accept an AI proposal and create ONE normal immutable DocumentRevision.
    Re-verifies active permission, attempt identity, input version, selection text,
    cancellation state, and private case-context snapshot hash inside one transaction!
    """
    response.headers["Cache-Control"] = "no-store, private"
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    idem_key = (payload.idempotency_key or "").strip() or None
    broadcast_info: Optional[tuple[str, str, dict[str, Any]]] = None

    with atomic_write_transaction(db):
        if idem_key:
            existing_idem = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == "ai_accept",
                    IdempotencyKey.key == idem_key,
                )
            )
            if existing_idem is not None:
                replay = copy.deepcopy(existing_idem.response_json)
                replay["idempotent_replay"] = True
                return replay

        req = db.get(AIRequest, request_id)
        if req is None:
            raise not_found_or_denied()

        # Idempotent replay guard if request already completed.
        if req.status == "completed" and req.accepted_revision_id:
            out = _serialize_ai_request(db, req)
            out["idempotent_replay"] = True
            return out

        if req.status == "cancelled":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot accept a cancelled AI request.")

        target_attempt_id = payload.attempt_id or req.active_attempt_id
        if not target_attempt_id or target_attempt_id != req.active_attempt_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This attempt is superseded and cannot be applied.",
            )

        attempt = db.get(AIAttempt, target_attempt_id)
        if attempt is None or not attempt.proposed_text:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No proposed text is ready for acceptance.",
            )
        if attempt.status != "waiting_for_review":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot accept proposal in state '{attempt.status}': {attempt.rejected_reason or 'request a fresh rewrite.'}",
            )

        is_stale, stale_reasons = _check_staleness(db, req)
        if is_stale:
            attempt.status = "rejected"
            attempt.rejected_reason = " ".join(stale_reasons)
            db.add(attempt)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot apply stale AI proposal: " + " ".join(stale_reasons),
            )

        branch = db.get(DocumentBranch, req.branch_id)
        head_rev = db.get(DocumentRevision, branch.head_revision_id) if (branch and branch.head_revision_id) else None
        if branch is None or head_rev is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Branch revision unavailable.")

        new_content = copy.deepcopy(ensure_block_runs_and_ids(head_rev.content_json))
        replaced = False
        for blk in new_content.get("blocks", []):
            if req.selected_block_id and blk.get("block_id") != req.selected_block_id:
                continue
            txt = str(blk.get("text", ""))
            if req.selected_text in txt:
                updated_txt = txt.replace(req.selected_text, attempt.proposed_text, 1)
                blk["text"] = updated_txt
                blk["runs"] = [{"text": updated_txt, "marks": []}]
                replaced = True
                break

        if not replaced:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Selected text no longer matches the current draft. Request a fresh rewrite.",
            )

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
            change_note=f"Accepted AI rewrite (attempt #{attempt.attempt_number})",
            content_json=new_content,
            plain_text=plain_text,
            content_sha256=content_sha,
            origin="ai_accept",
        )
        db.add(new_rev)
        db.flush()

        branch.head_revision_id = new_rev.id
        db.add(branch)

        reconcile_comment_anchors(
            db,
            document_id=doc.id,
            branch_id=branch.id,
            prev_content_json=head_rev.content_json,
            new_content_json=new_content,
        )

        req.status = "completed"
        req.accepted_revision_id = new_rev.id
        req.progress_pct = 100
        db.add(req)

        record_audit(
            db,
            action="ai.accepted",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=new_rev.id,
            metadata={"attempt_id": attempt.id, "attempt_number": attempt.attempt_number},
        )

        out = _serialize_ai_request(db, req)
        out["idempotent_replay"] = False
        out["accepted_revision"] = {
            "id": new_rev.id,
            "version_number": new_rev.version_number,
            "content_json": new_content,
            "plain_text": plain_text,
        }

        if idem_key:
            db.add(
                IdempotencyKey(
                    scope="ai_accept",
                    key=idem_key,
                    user_id=user.id,
                    matter_id=matter.id,
                    request_hash=content_sha,
                    response_status=200,
                    response_json=out,
                )
            )

        broadcast_info = (
            doc.id,
            branch.id,
            {
                "id": new_rev.id,
                "version_number": new_rev.version_number,
                "content_json": new_content,
                "author_id": user.id,
                "author_name": user.name,
            },
        )

    if broadcast_info is not None:
        b_doc, b_br, b_rev = broadcast_info
        await collab_manager.broadcast(
            (b_doc, b_br),
            {"type": "revision_committed", "document_id": b_doc, "branch_id": b_br, "status": "saved", "revision": b_rev},
        )

    return out


@router.post("/ai-requests/{request_id}/reject")
def reject_ai_proposal(
    request_id: str,
    payload: RejectAIRequestBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    if req.status == "completed":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Already accepted; use Undo instead.")

    with atomic_write_transaction(db):
        req.status = "cancelled"
        db.add(req)
        if req.active_attempt_id:
            att = db.get(AIAttempt, req.active_attempt_id)
            if att is not None:
                att.status = "rejected"
                att.rejected_reason = payload.reason.strip()
                db.add(att)
        record_audit(
            db,
            action="ai.rejected",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=req.document_id,
        )
    return _serialize_ai_request(db, req)


@router.post("/ai-requests/{request_id}/undo")
async def undo_accepted_ai_proposal(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Undo an accepted AI revision by creating a new immutable restore revision."""
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    if not req.accepted_revision_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This AI request has not been accepted.")
    if req.undo_revision_id:
        return _serialize_ai_request(db, req)

    branch = db.get(DocumentBranch, req.branch_id)
    if branch is None:
        raise not_found_or_denied()

    if branch.head_revision_id != req.accepted_revision_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Newer edits exist after the accepted AI revision. Use History → Restore as New instead.",
        )

    pre_ai_rev = db.get(DocumentRevision, req.input_revision_id)
    accepted_rev = db.get(DocumentRevision, req.accepted_revision_id)
    if pre_ai_rev is None or accepted_rev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision lineage unavailable.")

    restored_content = copy.deepcopy(ensure_block_runs_and_ids(pre_ai_rev.content_json))
    plain_text = blocks_to_plain_text(restored_content)
    content_sha = compute_content_sha256(restored_content)

    with atomic_write_transaction(db):
        undo_rev = DocumentRevision(
            document_id=doc.id,
            branch_id=branch.id,
            matter_id=matter.id,
            version_number=accepted_rev.version_number + 1,
            parent_revision_id=accepted_rev.id,
            restored_from_revision_id=pre_ai_rev.id,
            author_id=user.id,
            change_note=f"Undid AI rewrite from v{accepted_rev.version_number}",
            content_json=restored_content,
            plain_text=plain_text,
            content_sha256=content_sha,
            origin="ai_undo",
        )
        db.add(undo_rev)
        db.flush()

        branch.head_revision_id = undo_rev.id
        db.add(branch)

        req.undo_revision_id = undo_rev.id
        req.status = "cancelled"
        db.add(req)

        reconcile_comment_anchors(
            db,
            document_id=doc.id,
            branch_id=branch.id,
            prev_content_json=accepted_rev.content_json,
            new_content_json=restored_content,
        )

        record_audit(
            db,
            action="ai.undone",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=undo_rev.id,
        )

    await collab_manager.broadcast(
        (doc.id, branch.id),
        {
            "type": "revision_committed",
            "document_id": doc.id,
            "branch_id": branch.id,
            "status": "saved",
            "revision": {
                "id": undo_rev.id,
                "version_number": undo_rev.version_number,
                "content_json": restored_content,
                "author_id": user.id,
                "author_name": user.name,
            },
        },
    )

    out = _serialize_ai_request(db, req)
    out["undo_revision"] = {"id": undo_rev.id, "version_number": undo_rev.version_number, "content_json": restored_content}
    return out


@router.post("/ai-requests/{request_id}/cancel")
def cancel_ai_request(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    if req.status == "completed":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Completed request cannot be cancelled.")

    with atomic_write_transaction(db):
        req.status = "cancelled"
        db.add(req)
        if req.active_attempt_id:
            att = db.get(AIAttempt, req.active_attempt_id)
            if att is not None and att.status in ("queued", "running", "waiting_for_review"):
                att.status = "cancelled"
                att.rejected_reason = "Cancelled by user."
                db.add(att)
        record_audit(
            db,
            action="ai.cancelled",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=req.document_id,
        )
    return _serialize_ai_request(db, req)


@router.post("/ai-requests/{request_id}/retry")
def retry_ai_request(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Start a brand-new attempt with a new attempt_id so old replies can never apply."""
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_edit")

    if req.status == "completed":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Completed request cannot be retried.")

    with atomic_write_transaction(db):
        if req.active_attempt_id:
            prev_att = db.get(AIAttempt, req.active_attempt_id)
            if prev_att is not None and prev_att.status not in ("failed", "cancelled", "rejected"):
                prev_att.status = "superseded"
                prev_att.rejected_reason = "Superseded by user retry."
                db.add(prev_att)

        max_num = (
            db.scalar(
                select(func.max(AIAttempt.attempt_number)).where(
                    AIAttempt.ai_request_id == req.id
                )
            )
            or 0
        )
        new_att = AIAttempt(
            ai_request_id=req.id,
            attempt_number=max_num + 1,
            status="queued",
            demo_scenario="NORMAL",
        )
        db.add(new_att)
        db.flush()

        # Re-anchor retry to the current branch head only when previous attempt failed/cancelled?
        # Keep original input_revision_id when unchanged; user sees staleness clearly if head moved.
        req.active_attempt_id = new_att.id
        req.status = "queued"
        req.progress_pct = 10
        db.add(req)

        record_audit(
            db,
            action="ai.retried",
            entity_type="ai_attempt",
            entity_id=new_att.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=req.document_id,
            metadata={"attempt_number": new_att.attempt_number},
        )
    return _serialize_ai_request(db, req)


@router.post("/ai-requests/{request_id}/feedback")
def submit_ai_feedback(
    request_id: str,
    payload: FeedbackBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    req = db.get(AIRequest, request_id)
    if req is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, req.document_id, "can_view")

    with atomic_write_transaction(db):
        req.feedback_rating = payload.rating
        req.feedback_note = payload.note.strip()
        db.add(req)
        record_audit(
            db,
            action="ai.feedback_submitted",
            entity_type="ai_request",
            entity_id=req.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=req.document_id,
            metadata={"rating": payload.rating},
        )
    return _serialize_ai_request(db, req)
