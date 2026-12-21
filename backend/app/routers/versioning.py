from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.collab import collab_manager
from app.database import atomic_write_transaction, get_db
from app.docx_io import (
    blocks_to_plain_text,
    compute_content_sha256,
    ensure_block_runs_and_ids,
)
from app.merge_engine import (
    MergeEngineError,
    build_three_way_clause_merge,
    compute_revision_diff,
    find_lowest_common_ancestor,
)
from app.models import (
    Approval,
    Comment,
    Document,
    DocumentBranch,
    DocumentRevision,
    IdempotencyKey,
    MatterMembership,
    MergeCommit,
    MergePreview,
    ReviewRequest,
    User,
)
from app.rbac import (
    get_authorized_document,
    get_authorized_matter,
    get_current_user,
    not_found_or_denied,
    record_audit,
    role_has_permission,
)
from app.routers.editor import _resolve_branch, reconcile_comment_anchors

router = APIRouter(prefix="/api", tags=["versioning"])

# Optional test hook invoked mid-merge transaction (None in normal operation).
_MERGE_CRASH_HOOK: Optional[Callable[[], None]] = None


# ------------------------------------------------------------------------------
# Request Schemas
# ------------------------------------------------------------------------------


class CreateBranchRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    from_revision_id: Optional[str] = None


class RestoreRevisionRequest(BaseModel):
    branch_id: Optional[str] = None
    change_note: str = Field(default="", max_length=500)


class CreateReviewRequestBody(BaseModel):
    source_branch_id: str
    target_branch_id: str
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field(default="", max_length=2000)


class ConflictResolutionInput(BaseModel):
    block_id: str
    choice: str  # keep_source | keep_target | custom
    custom_text: Optional[str] = None
    reason: str = Field(..., min_length=1, max_length=1000)


class GeneratePreviewRequest(BaseModel):
    resolutions: list[ConflictResolutionInput] = Field(default_factory=list)


class ApprovalActionRequest(BaseModel):
    merge_preview_id: Optional[str] = None
    expected_combined_sha256: Optional[str] = None
    note: str = Field(default="", max_length=1000)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class MergeCommitRequest(BaseModel):
    merge_preview_id: Optional[str] = None
    expected_combined_sha256: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


# ------------------------------------------------------------------------------
# Serializers & Helpers
# ------------------------------------------------------------------------------


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"


def _collect_comments_by_block(db: Session, doc_id: str, branch_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    comments = list(
        db.scalars(
            select(Comment).where(
                Comment.document_id == doc_id,
                Comment.branch_id.in_(branch_ids),
                Comment.status == "open",
            )
        ).all()
    )
    by_block: dict[str, list[dict[str, Any]]] = {}
    for c in comments:
        if not c.anchor_block_id:
            continue
        author = db.get(User, c.author_id)
        by_block.setdefault(c.anchor_block_id, []).append(
            {
                "id": c.id,
                "branch_id": c.branch_id,
                "author_name": author.name if author else "Unknown",
                "anchor_quote": c.anchor_quote,
                "body": c.body,
                "anchor_status": c.anchor_status,
                "status": c.status,
            }
        )
    return by_block


def _serialize_branch(db: Session, b: DocumentBranch) -> dict[str, Any]:
    head = db.get(DocumentRevision, b.head_revision_id) if b.head_revision_id else None
    creator = db.get(User, b.created_by_id) if b.created_by_id else None
    rev_count = (
        db.scalar(
            select(func.count(DocumentRevision.id)).where(DocumentRevision.branch_id == b.id)
        )
        or 0
    )
    return {
        "id": b.id,
        "document_id": b.document_id,
        "name": b.name,
        "is_default": b.is_default,
        "status": b.status,
        "base_revision_id": b.base_revision_id,
        "head_revision_id": b.head_revision_id,
        "head_version_number": head.version_number if head else 0,
        "head_sha256": head.content_sha256 if head else None,
        "revision_count": rev_count,
        "created_by_name": creator.name if creator else "System",
        "created_at": b.created_at.isoformat(),
        "updated_at": b.updated_at.isoformat(),
    }


def _latest_preview(db: Session, rr_id: str) -> Optional[MergePreview]:
    return db.scalar(
        select(MergePreview)
        .where(MergePreview.review_request_id == rr_id)
        .order_by(MergePreview.created_at.desc())
        .limit(1)
    )


def _latest_active_approval(db: Session, rr_id: str) -> Optional[Approval]:
    return db.scalar(
        select(Approval)
        .where(
            Approval.review_request_id == rr_id,
            Approval.decision == "approved",
        )
        .order_by(Approval.created_at.desc())
        .limit(1)
    )


def _invalidate_stale_approvals(
    db: Session,
    rr: ReviewRequest,
    reason: str,
) -> int:
    active_approvals = list(
        db.scalars(
            select(Approval).where(
                Approval.review_request_id == rr.id,
                Approval.decision == "approved",
            )
        ).all()
    )
    for app_row in active_approvals:
        app_row.decision = "superseded"
        app_row.superseded_reason = reason
        db.add(app_row)
    if rr.state == "Approved":
        rr.state = "In Review"
        db.add(rr)
    return len(active_approvals)


def _serialize_review_request(db: Session, rr: ReviewRequest) -> dict[str, Any]:
    src_b = db.get(DocumentBranch, rr.source_branch_id)
    tgt_b = db.get(DocumentBranch, rr.target_branch_id)
    requester = db.get(User, rr.requested_by_id)
    base_rev = db.get(DocumentRevision, rr.base_revision_id) if rr.base_revision_id else None
    preview = _latest_preview(db, rr.id)
    approvals = list(
        db.scalars(
            select(Approval)
            .where(Approval.review_request_id == rr.id)
            .order_by(Approval.created_at.desc())
        ).all()
    )
    merge_commit = db.scalar(select(MergeCommit).where(MergeCommit.review_request_id == rr.id))

    is_snapshot_stale = False
    stale_reason: Optional[str] = None
    if rr.state != "Merged" and preview is not None and src_b is not None and tgt_b is not None:
        if preview.is_stale:
            is_snapshot_stale = True
            stale_reason = "Preview was marked stale after a newer change."
        elif src_b.head_revision_id != preview.source_revision_id:
            is_snapshot_stale = True
            stale_reason = "Source branch received a new revision after this preview."
        elif tgt_b.head_revision_id != preview.target_revision_id:
            is_snapshot_stale = True
            stale_reason = "Target branch received a new revision after this preview."

    active_approval = next((a for a in approvals if a.decision == "approved"), None)

    return {
        "id": rr.id,
        "document_id": rr.document_id,
        "matter_id": rr.matter_id,
        "title": rr.title,
        "description": rr.description,
        "state": rr.state,
        "requested_by_name": requester.name if requester else "Unknown",
        "source_branch": {
            "id": src_b.id if src_b else rr.source_branch_id,
            "name": src_b.name if src_b else "",
            "head_revision_id": src_b.head_revision_id if src_b else None,
        },
        "target_branch": {
            "id": tgt_b.id if tgt_b else rr.target_branch_id,
            "name": tgt_b.name if tgt_b else "",
            "head_revision_id": tgt_b.head_revision_id if tgt_b else None,
        },
        "base_revision": (
            {
                "id": base_rev.id,
                "version_number": base_rev.version_number,
                "branch_id": base_rev.branch_id,
                "content_sha256": base_rev.content_sha256,
            }
            if base_rev
            else None
        ),
        "source_revision_id": rr.source_revision_id,
        "target_revision_id": rr.target_revision_id,
        "is_snapshot_stale": is_snapshot_stale,
        "stale_reason": stale_reason,
        "latest_preview": (
            {
                "id": preview.id,
                "base_revision_id": preview.base_revision_id,
                "source_revision_id": preview.source_revision_id,
                "target_revision_id": preview.target_revision_id,
                "combined_sha256": preview.combined_sha256,
                "combined_plain_text": preview.combined_plain_text,
                "conflicts": preview.conflicts_json,
                "has_unresolved_conflicts": preview.has_unresolved_conflicts,
                "is_stale": is_snapshot_stale,
                "created_at": preview.created_at.isoformat(),
            }
            if preview
            else None
        ),
        "active_approval": (
            {
                "id": active_approval.id,
                "approver_name": (db.get(User, active_approval.approver_id).name if db.get(User, active_approval.approver_id) else "Unknown"),
                "source_revision_id": active_approval.source_revision_id,
                "target_revision_id": active_approval.target_revision_id,
                "combined_sha256": active_approval.combined_sha256,
                "note": active_approval.note,
                "created_at": active_approval.created_at.isoformat(),
            }
            if active_approval and not is_snapshot_stale
            else None
        ),
        "approval_history": [
            {
                "id": a.id,
                "decision": a.decision,
                "approver_name": (db.get(User, a.approver_id).name if db.get(User, a.approver_id) else "Unknown"),
                "source_revision_id": a.source_revision_id,
                "target_revision_id": a.target_revision_id,
                "combined_sha256": a.combined_sha256,
                "note": a.note,
                "superseded_reason": a.superseded_reason,
                "created_at": a.created_at.isoformat(),
            }
            for a in approvals
        ],
        "merge_commit": (
            {
                "id": merge_commit.id,
                "base_revision_id": merge_commit.base_revision_id,
                "source_revision_id": merge_commit.source_revision_id,
                "target_revision_id": merge_commit.target_revision_id,
                "merged_revision_id": merge_commit.merged_revision_id,
                "approval_id": merge_commit.approval_id,
                "created_at": merge_commit.created_at.isoformat(),
            }
            if merge_commit
            else None
        ),
        "created_at": rr.created_at.isoformat(),
        "updated_at": rr.updated_at.isoformat(),
    }


def _build_preview_payload(
    db: Session,
    rr: ReviewRequest,
    src_b: DocumentBranch,
    tgt_b: DocumentBranch,
    resolutions: list[dict[str, Any]],
) -> tuple[DocumentRevision, DocumentRevision, DocumentRevision, dict[str, Any], str]:
    src_rev = db.get(DocumentRevision, src_b.head_revision_id) if src_b.head_revision_id else None
    tgt_rev = db.get(DocumentRevision, tgt_b.head_revision_id) if tgt_b.head_revision_id else None
    if src_rev is None or tgt_rev is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Both branches must have saved revisions.")

    try:
        lca_rev = find_lowest_common_ancestor(db, src_rev.id, tgt_rev.id)
    except MergeEngineError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    comments_map = _collect_comments_by_block(db, rr.document_id, [src_b.id, tgt_b.id])
    result = build_three_way_clause_merge(
        base_json=lca_rev.content_json,
        source_json=src_rev.content_json,
        target_json=tgt_rev.content_json,
        resolutions=resolutions,
        comments_by_block=comments_map,
    )
    combined_sha = compute_content_sha256(result["combined_content_json"])
    return lca_rev, src_rev, tgt_rev, result, combined_sha


# ------------------------------------------------------------------------------
# Branches, Restore-as-New-Version, Diff
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/branches")
def list_branches(
    document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    branches = list(
        db.scalars(
            select(DocumentBranch)
            .where(DocumentBranch.document_id == doc.id)
            .order_by(DocumentBranch.is_default.desc(), DocumentBranch.created_at.asc())
        ).all()
    )
    return {
        "document_id": doc.id,
        "branches": [_serialize_branch(db, b) for b in branches],
    }


@router.post("/documents/{document_id}/branches", status_code=status.HTTP_201_CREATED)
def create_branch(
    document_id: str,
    payload: CreateBranchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Create a separate working branch from any saved revision (parent link preserved for LCA)."""
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_create_branch")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Branch name is required.")

    dup = db.scalar(
        select(DocumentBranch).where(
            DocumentBranch.document_id == doc.id,
            DocumentBranch.name == name,
        )
    )
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Branch name already exists.")

    if payload.from_revision_id:
        origin_rev = db.scalar(
            select(DocumentRevision).where(
                DocumentRevision.id == payload.from_revision_id,
                DocumentRevision.document_id == doc.id,
            )
        )
        if origin_rev is None:
            raise not_found_or_denied()
    else:
        default_branch = _resolve_branch(db, doc, None)
        origin_rev = (
            db.get(DocumentRevision, default_branch.head_revision_id)
            if default_branch.head_revision_id
            else None
        )
        if origin_rev is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No starting revision exists.")

    with atomic_write_transaction(db):
        branch = DocumentBranch(
            document_id=doc.id,
            matter_id=matter.id,
            name=name,
            is_default=False,
            base_revision_id=origin_rev.id,
            status="active",
            created_by_id=user.id,
        )
        db.add(branch)
        db.flush()

        # Create branch head revision linked directly to origin_rev via parent_revision_id.
        start_content = copy.deepcopy(ensure_block_runs_and_ids(origin_rev.content_json))
        start_rev = DocumentRevision(
            document_id=doc.id,
            branch_id=branch.id,
            matter_id=matter.id,
            version_number=1,
            parent_revision_id=origin_rev.id,
            source_file_revision_id=origin_rev.source_file_revision_id,
            author_id=user.id,
            change_note=f"Branch '{name}' created from v{origin_rev.version_number}",
            content_json=start_content,
            plain_text=blocks_to_plain_text(start_content),
            content_sha256=compute_content_sha256(start_content),
            origin="branch_start",
        )
        db.add(start_rev)
        db.flush()

        branch.head_revision_id = start_rev.id
        db.add(branch)

        record_audit(
            db,
            action="branch.created",
            entity_type="document_branch",
            entity_id=branch.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=start_rev.id,
            metadata={"branch_name": name, "from_revision_id": origin_rev.id},
        )

    return _serialize_branch(db, branch)


@router.post("/documents/{document_id}/revisions/{revision_id}/restore", status_code=status.HTTP_201_CREATED)
async def restore_revision_as_new(
    document_id: str,
    revision_id: str,
    payload: RestoreRevisionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Restore an older revision's text as a BRAND-NEW immutable version on the branch.
    Never modifies or deletes any earlier revision!
    """
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_edit")
    target_rev = db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.id == revision_id,
            DocumentRevision.document_id == doc.id,
        )
    )
    if target_rev is None:
        raise not_found_or_denied()

    branch = _resolve_branch(db, doc, payload.branch_id or target_rev.branch_id)
    restored_content = copy.deepcopy(ensure_block_runs_and_ids(target_rev.content_json))
    plain_text = blocks_to_plain_text(restored_content)
    content_sha = compute_content_sha256(restored_content)

    with atomic_write_transaction(db):
        head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
        next_version = (head_rev.version_number if head_rev else 0) + 1
        note = payload.change_note.strip() or f"Restored from v{target_rev.version_number}"
        new_rev = DocumentRevision(
            document_id=doc.id,
            branch_id=branch.id,
            matter_id=matter.id,
            version_number=next_version,
            parent_revision_id=head_rev.id if head_rev else None,
            restored_from_revision_id=target_rev.id,
            author_id=user.id,
            change_note=note,
            content_json=restored_content,
            plain_text=plain_text,
            content_sha256=content_sha,
            origin="restore",
        )
        db.add(new_rev)
        db.flush()

        branch.head_revision_id = new_rev.id
        db.add(branch)

        reconcile_comment_anchors(
            db,
            document_id=doc.id,
            branch_id=branch.id,
            prev_content_json=head_rev.content_json if head_rev else None,
            new_content_json=restored_content,
        )

        record_audit(
            db,
            action="document.revision_restored",
            entity_type="document_revision",
            entity_id=new_rev.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=new_rev.id,
            metadata={"restored_from_revision_id": target_rev.id, "version_number": next_version},
        )

    rev_out = {
        "id": new_rev.id,
        "version_number": new_rev.version_number,
        "parent_revision_id": new_rev.parent_revision_id,
        "restored_from_revision_id": new_rev.restored_from_revision_id,
        "origin": new_rev.origin,
        "change_note": new_rev.change_note,
        "content_json": restored_content,
        "plain_text": plain_text,
        "content_sha256": content_sha,
        "author_name": user.name,
        "created_at": new_rev.created_at.isoformat(),
    }
    await collab_manager.broadcast(
        (doc.id, branch.id),
        {
            "type": "revision_committed",
            "document_id": doc.id,
            "branch_id": branch.id,
            "status": "saved",
            "revision": rev_out,
        },
    )
    return {"revision": rev_out}


@router.get("/documents/{document_id}/diff")
def diff_revisions(
    document_id: str,
    response: Response,
    from_revision_id: str = Query(...),
    to_revision_id: str = Query(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    rev_a = db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.id == from_revision_id,
            DocumentRevision.document_id == doc.id,
        )
    )
    rev_b = db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.id == to_revision_id,
            DocumentRevision.document_id == doc.id,
        )
    )
    if rev_a is None or rev_b is None:
        raise not_found_or_denied()

    diff = compute_revision_diff(rev_a.content_json, rev_b.content_json)
    return {
        "document_id": doc.id,
        "from_revision": {"id": rev_a.id, "version_number": rev_a.version_number, "branch_id": rev_a.branch_id},
        "to_revision": {"id": rev_b.id, "version_number": rev_b.version_number, "branch_id": rev_b.branch_id},
        **diff,
    }


# ------------------------------------------------------------------------------
# Review Requests, 3-Way Merge Preview, Partner Approval & Atomic Merge Commits
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/review-requests")
def list_document_review_requests(
    document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    rows = list(
        db.scalars(
            select(ReviewRequest)
            .where(ReviewRequest.document_id == doc.id)
            .order_by(ReviewRequest.updated_at.desc())
        ).all()
    )
    return {"review_requests": [_serialize_review_request(db, r) for r in rows]}


@router.post("/documents/{document_id}/review-requests", status_code=status.HTTP_201_CREATED)
def create_review_request(
    document_id: str,
    payload: CreateReviewRequestBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_request_review")
    if payload.source_branch_id == payload.target_branch_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source and target branches must be different.",
        )

    src_b = db.scalar(
        select(DocumentBranch).where(
            DocumentBranch.id == payload.source_branch_id,
            DocumentBranch.document_id == doc.id,
        )
    )
    tgt_b = db.scalar(
        select(DocumentBranch).where(
            DocumentBranch.id == payload.target_branch_id,
            DocumentBranch.document_id == doc.id,
        )
    )
    if src_b is None or tgt_b is None:
        raise not_found_or_denied()

    if not src_b.head_revision_id or not tgt_b.head_revision_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Both branches need a saved revision.")

    try:
        lca = find_lowest_common_ancestor(db, src_b.head_revision_id, tgt_b.head_revision_id)
    except MergeEngineError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    with atomic_write_transaction(db):
        rr = ReviewRequest(
            matter_id=matter.id,
            document_id=doc.id,
            source_branch_id=src_b.id,
            target_branch_id=tgt_b.id,
            base_revision_id=lca.id,
            source_revision_id=src_b.head_revision_id,
            target_revision_id=tgt_b.head_revision_id,
            title=payload.title.strip(),
            description=payload.description.strip(),
            state="Draft",
            requested_by_id=user.id,
        )
        db.add(rr)
        db.flush()
        record_audit(
            db,
            action="review.created",
            entity_type="review_request",
            entity_id=rr.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            metadata={"base_revision_id": lca.id},
        )

    return _serialize_review_request(db, rr)


@router.get("/review-requests/{review_request_id}")
def get_review_request(
    review_request_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    get_authorized_document(db, user, rr.document_id, "can_view")
    return _serialize_review_request(db, rr)


@router.post("/review-requests/{review_request_id}/preview")
def generate_merge_preview(
    review_request_id: str,
    payload: GeneratePreviewRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Generate a fresh 3-way clause merge preview from the live branch heads and discovered LCA.
    Supersedes any prior approval if branch heads or combined text changed!
    """
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, rr.document_id, "can_request_review")

    if rr.state == "Merged":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Review request is already merged.")

    src_b = db.get(DocumentBranch, rr.source_branch_id)
    tgt_b = db.get(DocumentBranch, rr.target_branch_id)
    if src_b is None or tgt_b is None:
        raise not_found_or_denied()

    res_dicts = [r.model_dump() for r in payload.resolutions]
    lca_rev, src_rev, tgt_rev, merge_res, combined_sha = _build_preview_payload(
        db, rr, src_b, tgt_b, res_dicts
    )

    with atomic_write_transaction(db):
        prev_preview = _latest_preview(db, rr.id)
        changed_from_prev = prev_preview is not None and (
            prev_preview.combined_sha256 != combined_sha
            or prev_preview.source_revision_id != src_rev.id
            or prev_preview.target_revision_id != tgt_rev.id
        )
        if prev_preview is not None and changed_from_prev:
            prev_preview.is_stale = True
            db.add(prev_preview)
            _invalidate_stale_approvals(
                db,
                rr,
                "Preview wording or branch revision changed after prior approval.",
            )

        rr.base_revision_id = lca_rev.id
        rr.source_revision_id = src_rev.id
        rr.target_revision_id = tgt_rev.id
        db.add(rr)

        preview = MergePreview(
            review_request_id=rr.id,
            matter_id=matter.id,
            base_revision_id=lca_rev.id,
            source_revision_id=src_rev.id,
            target_revision_id=tgt_rev.id,
            combined_content_json=merge_res["combined_content_json"],
            combined_plain_text=blocks_to_plain_text(merge_res["combined_content_json"]),
            combined_sha256=combined_sha,
            conflicts_json=merge_res["conflicts"],
            has_unresolved_conflicts=merge_res["has_unresolved_conflicts"],
            is_stale=False,
            created_by_id=user.id,
        )
        db.add(preview)
        db.flush()

        record_audit(
            db,
            action="review.preview_generated",
            entity_type="merge_preview",
            entity_id=preview.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=rr.document_id,
            metadata={
                "combined_sha256": combined_sha[:12],
                "has_unresolved_conflicts": merge_res["has_unresolved_conflicts"],
            },
        )

    out = _serialize_review_request(db, rr)
    out["clauses"] = merge_res["clauses"]
    return out


@router.post("/review-requests/{review_request_id}/submit")
def submit_review_request(
    review_request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, rr.document_id, "can_request_review")
    if rr.state == "Merged":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Already merged.")

    preview = _latest_preview(db, rr.id)
    if preview is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Generate a merge preview before submitting for partner review.",
        )

    with atomic_write_transaction(db):
        rr.state = "In Review"
        db.add(rr)
        record_audit(
            db,
            action="review.submitted",
            entity_type="review_request",
            entity_id=rr.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=rr.document_id,
        )

    return _serialize_review_request(db, rr)


@router.post("/review-requests/{review_request_id}/request-changes")
def request_changes(
    review_request_id: str,
    payload: ApprovalActionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only: mark review request as Changes Requested and record decision in history."""
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, rr.document_id, "can_approve")
    if rr.state == "Merged":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Already merged.")

    preview = _latest_preview(db, rr.id)
    if preview is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No merge preview found.")

    with atomic_write_transaction(db):
        _invalidate_stale_approvals(db, rr, "Partner requested changes.")
        rr.state = "Changes Requested"
        db.add(rr)
        db.add(
            Approval(
                review_request_id=rr.id,
                merge_preview_id=preview.id,
                matter_id=matter.id,
                approver_id=user.id,
                decision="changes_requested",
                source_revision_id=preview.source_revision_id,
                target_revision_id=preview.target_revision_id,
                combined_sha256=preview.combined_sha256,
                note=payload.note.strip() or "Changes requested.",
            )
        )
        record_audit(
            db,
            action="review.changes_requested",
            entity_type="review_request",
            entity_id=rr.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=rr.document_id,
        )

    return _serialize_review_request(db, rr)


@router.post("/review-requests/{review_request_id}/approve")
def approve_review_request(
    review_request_id: str,
    payload: ApprovalActionRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    PARTNER ONLY: approve the EXACT `(source_revision_id, target_revision_id, combined_sha256)`
    snapshot shown in the preview. Idempotent when `idempotency_key` is repeated.
    """
    _no_store(response)
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, rr.document_id, "can_approve")

    idem_key = (payload.idempotency_key or "").strip() or None

    with atomic_write_transaction(db):
        if idem_key:
            existing_idem = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == "review_approve",
                    IdempotencyKey.key == idem_key,
                )
            )
            if existing_idem is not None:
                replay = copy.deepcopy(existing_idem.response_json)
                replay["idempotent_replay"] = True
                response.status_code = existing_idem.response_status
                return replay

        if rr.state == "Merged":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Review request is already merged.")

        preview = (
            db.scalar(
                select(MergePreview).where(
                    MergePreview.id == payload.merge_preview_id,
                    MergePreview.review_request_id == rr.id,
                )
            )
            if payload.merge_preview_id
            else _latest_preview(db, rr.id)
        )
        if preview is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Generate a merge preview first.")
        if preview.is_stale:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This merge preview is stale. Generate a fresh preview before approving.",
            )
        if preview.has_unresolved_conflicts:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Resolve all conflicts (with reasons) before approving.",
            )

        src_b = db.get(DocumentBranch, rr.source_branch_id)
        tgt_b = db.get(DocumentBranch, rr.target_branch_id)
        if (
            src_b is None
            or tgt_b is None
            or src_b.head_revision_id != preview.source_revision_id
            or tgt_b.head_revision_id != preview.target_revision_id
        ):
            preview.is_stale = True
            db.add(preview)
            _invalidate_stale_approvals(db, rr, "Branch changed before approval.")
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="One of the branches changed since the preview was generated. Refresh preview first.",
            )

        if (
            payload.expected_combined_sha256
            and payload.expected_combined_sha256 != preview.combined_sha256
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Combined preview wording changed. Review the updated preview before approving.",
            )

        # Idempotent guard even without explicit key if exact same preview already approved.
        existing_approval = db.scalar(
            select(Approval).where(
                Approval.review_request_id == rr.id,
                Approval.merge_preview_id == preview.id,
                Approval.decision == "approved",
                Approval.combined_sha256 == preview.combined_sha256,
            )
        )
        if existing_approval is not None:
            out = _serialize_review_request(db, rr)
            out["idempotent_replay"] = True
            return out

        _invalidate_stale_approvals(db, rr, "Superseded by newer approval.")
        approval = Approval(
            review_request_id=rr.id,
            merge_preview_id=preview.id,
            matter_id=matter.id,
            approver_id=user.id,
            decision="approved",
            source_revision_id=preview.source_revision_id,
            target_revision_id=preview.target_revision_id,
            combined_sha256=preview.combined_sha256,
            note=payload.note.strip() or "Approved exact preview snapshot.",
        )
        db.add(approval)
        db.flush()

        rr.state = "Approved"
        db.add(rr)

        record_audit(
            db,
            action="review.approved",
            entity_type="approval",
            entity_id=approval.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=rr.document_id,
            metadata={
                "source_revision_id": preview.source_revision_id,
                "target_revision_id": preview.target_revision_id,
                "combined_sha256": preview.combined_sha256[:12],
            },
        )

        out = _serialize_review_request(db, rr)
        out["idempotent_replay"] = False

        if idem_key:
            db.add(
                IdempotencyKey(
                    scope="review_approve",
                    key=idem_key,
                    user_id=user.id,
                    matter_id=matter.id,
                    request_hash=preview.combined_sha256,
                    response_status=200,
                    response_json=out,
                )
            )
        return out


@router.post("/review-requests/{review_request_id}/merge")
async def execute_atomic_merge(
    review_request_id: str,
    payload: MergeCommitRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    ATOMIC (all-or-nothing) merge commit.

    Verifies inside ONE `BEGIN IMMEDIATE` transaction:
      - Valid active partner approval exists
      - Approver still holds active partner access
      - Neither branch advanced since approval
      - Combined text hash matches the approved snapshot exactly
      - No duplicate merge commit occurs on retries (idempotent!)

    Commits merged DocumentRevision (with both parent links!), target branch head update,
    preserved source comments, ReviewRequest.state='Merged', MergeCommit, IdempotencyKey,
    and AuditLog together — or rolls back everything cleanly.
    """
    _no_store(response)
    rr = db.get(ReviewRequest, review_request_id)
    if rr is None:
        raise not_found_or_denied()
    doc, matter, _ = get_authorized_document(db, user, rr.document_id, "can_merge")

    idem_key = (payload.idempotency_key or "").strip() or None
    stale_error_msg: Optional[str] = None
    merged_broadcast_info: Optional[tuple[str, str, dict[str, Any]]] = None

    with atomic_write_transaction(db):
        # 1. Idempotency check (after fresh permission check!)
        if idem_key:
            existing_idem = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == "merge_commit",
                    IdempotencyKey.key == idem_key,
                )
            )
            if existing_idem is not None:
                replay = copy.deepcopy(existing_idem.response_json)
                replay["idempotent_replay"] = True
                response.status_code = existing_idem.response_status
                return replay

        # Re-read inside transaction
        rr = db.get(ReviewRequest, review_request_id)
        if rr is None:
            raise not_found_or_denied()

        if rr.state == "Merged":
            out = _serialize_review_request(db, rr)
            out["idempotent_replay"] = True
            return out

        approval = _latest_active_approval(db, rr.id)
        if rr.state != "Approved" or approval is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Merge requires an active partner approval on the current preview snapshot.",
            )

        # Verify approver still holds active partner permission on this matter.
        approver_mm = db.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == matter.id,
                MatterMembership.user_id == approval.approver_id,
                MatterMembership.status == "active",
            )
        )
        if approver_mm is None or not role_has_permission(approver_mm.role, "can_approve"):
            _invalidate_stale_approvals(db, rr, "Approving partner no longer holds active partner access.")
            stale_error_msg = "Approving partner no longer holds active partner access. Fresh approval required."
        else:
            preview = db.get(MergePreview, approval.merge_preview_id)
            src_b = db.get(DocumentBranch, rr.source_branch_id)
            tgt_b = db.get(DocumentBranch, rr.target_branch_id)

            if preview is None or src_b is None or tgt_b is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Merge snapshot missing.")

            actual_preview_sha = compute_content_sha256(preview.combined_content_json)
            if (
                payload.merge_preview_id
                and payload.merge_preview_id != approval.merge_preview_id
            ):
                stale_error_msg = "Preview ID does not match the approved snapshot. Obtain fresh approval."
            elif (
                payload.expected_combined_sha256
                and payload.expected_combined_sha256 != approval.combined_sha256
            ):
                stale_error_msg = "Combined wording changed after approval. Obtain fresh approval."
            elif actual_preview_sha != approval.combined_sha256:
                preview.is_stale = True
                db.add(preview)
                _invalidate_stale_approvals(db, rr, "Combined text hash mismatch.")
                stale_error_msg = "Approved combined text hash no longer matches preview content. Obtain fresh approval."
            elif src_b.head_revision_id != approval.source_revision_id:
                preview.is_stale = True
                db.add(preview)
                _invalidate_stale_approvals(db, rr, "Source branch advanced after approval.")
                stale_error_msg = "Source branch changed after approval. Generate a fresh preview and get approval again."
            elif tgt_b.head_revision_id != approval.target_revision_id:
                preview.is_stale = True
                db.add(preview)
                _invalidate_stale_approvals(db, rr, "Target branch advanced after approval.")
                stale_error_msg = "Target branch changed after approval. Generate a fresh preview and get approval again."
            elif preview.has_unresolved_conflicts:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot merge while conflicts remain unresolved.",
                )

        if stale_error_msg is None:
            # All snapshot checks passed -> write all merge records atomically!
            tgt_head = db.get(DocumentRevision, tgt_b.head_revision_id)  # type: ignore[union-attr]
            next_version = (tgt_head.version_number if tgt_head else 0) + 1
            merged_content = copy.deepcopy(ensure_block_runs_and_ids(preview.combined_content_json))  # type: ignore[union-attr]
            merged_plain = blocks_to_plain_text(merged_content)
            merged_sha = compute_content_sha256(merged_content)

            merged_rev = DocumentRevision(
                document_id=doc.id,
                branch_id=tgt_b.id,  # type: ignore[union-attr]
                matter_id=matter.id,
                version_number=next_version,
                parent_revision_id=approval.target_revision_id,
                second_parent_revision_id=approval.source_revision_id,
                author_id=user.id,
                change_note=f"Merged '{src_b.name}' into '{tgt_b.name}' (approved)",  # type: ignore[union-attr]
                content_json=merged_content,
                plain_text=merged_plain,
                content_sha256=merged_sha,
                origin="merge",
            )
            db.add(merged_rev)
            db.flush()

            tgt_b.head_revision_id = merged_rev.id  # type: ignore[union-attr]
            db.add(tgt_b)  # type: ignore[arg-type]

            # Preserve open comments from source branch onto target branch (keep quotes & reasons!).
            src_comments = list(
                db.scalars(
                    select(Comment).where(
                        Comment.document_id == doc.id,
                        Comment.branch_id == src_b.id,  # type: ignore[union-attr]
                    )
                ).all()
            )
            for sc in src_comments:
                db.add(
                    Comment(
                        matter_id=matter.id,
                        document_id=doc.id,
                        branch_id=tgt_b.id,  # type: ignore[union-attr]
                        revision_id=merged_rev.id,
                        source_file_revision_id=sc.source_file_revision_id,
                        anchor_block_id=sc.anchor_block_id,
                        anchor_quote=sc.anchor_quote,
                        anchor_prefix=sc.anchor_prefix,
                        anchor_suffix=sc.anchor_suffix,
                        anchor_status=sc.anchor_status,
                        body=sc.body,
                        status=sc.status,
                        author_id=sc.author_id,
                        resolved_by_id=sc.resolved_by_id,
                        resolved_at=sc.resolved_at,
                    )
                )

            reconcile_comment_anchors(
                db,
                document_id=doc.id,
                branch_id=tgt_b.id,  # type: ignore[union-attr]
                prev_content_json=tgt_head.content_json if tgt_head else None,
                new_content_json=merged_content,
            )

            # Optional test-only simulated backend crash mid-merge -> proves full rollback!
            if _MERGE_CRASH_HOOK is not None:
                _MERGE_CRASH_HOOK()

            rr.state = "Merged"
            db.add(rr)

            commit_row = MergeCommit(
                review_request_id=rr.id,
                approval_id=approval.id,
                merge_preview_id=preview.id,  # type: ignore[union-attr]
                matter_id=matter.id,
                document_id=doc.id,
                base_revision_id=preview.base_revision_id,  # type: ignore[union-attr]
                source_revision_id=approval.source_revision_id,
                target_revision_id=approval.target_revision_id,
                merged_revision_id=merged_rev.id,
                merged_by_id=user.id,
            )
            db.add(commit_row)
            db.flush()

            record_audit(
                db,
                action="merge.committed",
                entity_type="merge_commit",
                entity_id=commit_row.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                actor_user_id=user.id,
                document_id=doc.id,
                revision_id=merged_rev.id,
                metadata={
                    "base_revision_id": preview.base_revision_id,  # type: ignore[union-attr]
                    "source_revision_id": approval.source_revision_id,
                    "target_revision_id": approval.target_revision_id,
                    "approval_id": approval.id,
                    "combined_sha256": merged_sha[:12],
                },
            )

            out = _serialize_review_request(db, rr)
            out["idempotent_replay"] = False

            if idem_key:
                db.add(
                    IdempotencyKey(
                        scope="merge_commit",
                        key=idem_key,
                        user_id=user.id,
                        matter_id=matter.id,
                        request_hash=merged_sha,
                        response_status=200,
                        response_json=out,
                    )
                )

            merged_broadcast_info = (
                doc.id,
                tgt_b.id,  # type: ignore[union-attr]
                {
                    "id": merged_rev.id,
                    "version_number": merged_rev.version_number,
                    "content_json": merged_content,
                    "author_id": user.id,
                    "author_name": user.name,
                },
            )

    if stale_error_msg is not None:
        # Invalidation was committed cleanly above -> now return 409 Conflict!
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=stale_error_msg)

    if merged_broadcast_info is not None:
        b_doc_id, b_branch_id, b_rev = merged_broadcast_info
        await collab_manager.broadcast(
            (b_doc_id, b_branch_id),
            {
                "type": "revision_committed",
                "document_id": b_doc_id,
                "branch_id": b_branch_id,
                "status": "saved",
                "revision": b_rev,
            },
        )

    return out
