from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto import ENCRYPTION_ALG, store_encrypted_blob
from app.database import atomic_write_transaction, get_db
from app.docx_io import (
    blocks_to_plain_text,
    compute_content_sha256,
    ensure_block_runs_and_ids,
    export_content_json_to_docx,
    parse_docx_to_content_json,
)
from app.events import event_broker
from app.file_utils import extract_pdf_text, sanitize_filename, validate_upload
from app.models import (
    Comment,
    Document,
    DocumentBranch,
    DocumentRevision,
    ReviewFinding,
    ReviewFindingSource,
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
from app.review_extractor import extract_review_findings_for_matter

router = APIRouter(prefix="/api", tags=["editor"])


# ------------------------------------------------------------------------------
# Request Schemas
# ------------------------------------------------------------------------------


class SaveRevisionRequest(BaseModel):
    branch_id: Optional[str] = None
    content_json: dict[str, Any]
    change_note: str = Field(default="Draft autosave", max_length=500)
    operation_id: Optional[str] = Field(default=None, max_length=128)
    base_revision_id: Optional[str] = None
    client_sent_at_ms: Optional[int] = None


class CreateCommentRequest(BaseModel):
    branch_id: Optional[str] = None
    revision_id: Optional[str] = None
    source_file_revision_id: Optional[str] = None
    anchor_block_id: Optional[str] = Field(default=None, max_length=64)
    anchor_quote: str = Field(default="", max_length=2000)
    anchor_prefix: Optional[str] = Field(default=None, max_length=200)
    anchor_suffix: Optional[str] = Field(default=None, max_length=200)
    body: str = Field(..., min_length=1, max_length=4000)


class UpdateCommentRequest(BaseModel):
    action: str  # resolve | reopen


class ReviewCorrectionRequest(BaseModel):
    corrected_value: str = Field(..., min_length=1, max_length=300)
    note: str = Field(default="", max_length=1000)


class AvailabilityToggleRequest(BaseModel):
    is_unavailable: bool


# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"


def _resolve_branch(db: Session, doc: Document, branch_id: Optional[str]) -> DocumentBranch:
    if branch_id:
        branch = db.scalar(
            select(DocumentBranch).where(
                DocumentBranch.id == branch_id,
                DocumentBranch.document_id == doc.id,
            )
        )
        if branch is None:
            raise not_found_or_denied()
        return branch

    if doc.default_branch_id:
        branch = db.get(DocumentBranch, doc.default_branch_id)
        if branch is not None:
            return branch

    branch = db.scalar(
        select(DocumentBranch)
        .where(DocumentBranch.document_id == doc.id)
        .order_by(DocumentBranch.is_default.desc(), DocumentBranch.created_at.asc())
    )
    if branch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This document does not have an editable draft branch.",
        )
    return branch


def reconcile_comment_anchors(
    db: Session,
    *,
    document_id: str,
    branch_id: str,
    prev_content_json: dict[str, Any] | None,
    new_content_json: dict[str, Any],
) -> dict[str, int]:
    """
    Reconcile all editable-draft comments on a branch after saving a new revision.

    Rules (strictly prevents attaching comments to unrelated text):
      - Same block_id present AND quote still matches (if quote given):
          - index changed -> `moved`
          - index unchanged -> `anchored`
      - Same block_id missing (deleted) OR quote no longer exists inside that block:
          - KEEP comment record intact and mark `anchor_status = "unresolved"`!
    """
    prev_blocks = (prev_content_json or {}).get("blocks", [])
    prev_index = {str(b.get("block_id")): i for i, b in enumerate(prev_blocks) if b.get("block_id")}

    new_blocks = new_content_json.get("blocks", [])
    new_index: dict[str, tuple[int, str]] = {}
    for i, b in enumerate(new_blocks):
        bid = str(b.get("block_id") or "")
        if bid:
            new_index[bid] = (i, str(b.get("text", "")))

    comments = list(
        db.scalars(
            select(Comment).where(
                Comment.document_id == document_id,
                Comment.branch_id == branch_id,
                Comment.source_file_revision_id.is_(None),
            )
        ).all()
    )

    stats = {"anchored": 0, "moved": 0, "unresolved": 0}
    for c in comments:
        if not c.anchor_block_id or c.anchor_block_id not in new_index:
            c.anchor_status = "unresolved"
            stats["unresolved"] += 1
        else:
            cur_pos, cur_text = new_index[c.anchor_block_id]
            quote_norm = (c.anchor_quote or "").strip()
            if quote_norm and quote_norm not in cur_text:
                # The anchored text inside that block was deleted/rewritten beyond match.
                c.anchor_status = "unresolved"
                stats["unresolved"] += 1
            elif c.anchor_block_id in prev_index and prev_index[c.anchor_block_id] != cur_pos:
                c.anchor_status = "moved"
                stats["moved"] += 1
            else:
                if c.anchor_status != "moved":
                    c.anchor_status = "anchored"
                stats[c.anchor_status] += 1
        db.add(c)

    db.flush()
    return stats


def _serialize_comment(db: Session, c: Comment) -> dict[str, object]:
    author = db.get(User, c.author_id)
    resolver = db.get(User, c.resolved_by_id) if c.resolved_by_id else None
    src_label = None
    src_status = None
    if c.source_file_revision_id:
        src = db.get(SourceFileRevision, c.source_file_revision_id)
        if src:
            src_label = f"{src.original_filename} (v{src.revision_number})"
            src_status = (
                "unavailable"
                if src.is_unavailable
                else ("older_version" if src.is_archived else "current")
            )
        else:
            src_status = "unavailable"
    return {
        "id": c.id,
        "document_id": c.document_id,
        "branch_id": c.branch_id,
        "revision_id": c.revision_id,
        "source_file_revision_id": c.source_file_revision_id,
        "source_label": src_label,
        "source_status": src_status,
        "anchor_block_id": c.anchor_block_id,
        "anchor_quote": c.anchor_quote,
        "anchor_status": c.anchor_status,
        "body": c.body,
        "status": c.status,
        "author_name": author.name if author else "Unknown",
        "author_role": author.firm_role if author else "",
        "resolved_by_name": resolver.name if resolver else None,
        "resolved_at": c.resolved_at.isoformat() if c.resolved_at else None,
        "created_at": c.created_at.isoformat(),
    }


def _live_source_status(src_rev: Optional[SourceFileRevision]) -> str:
    if src_rev is None or src_rev.is_unavailable:
        return "unavailable"
    if src_rev.is_archived:
        return "older_version"
    return "current"


def _status_badge_label(status_str: str) -> str:
    if status_str == "unavailable":
        return "Source unavailable"
    if status_str == "older_version":
        return "Older version"
    return "Current version"


def _serialize_review_finding(db: Session, f: ReviewFinding) -> dict[str, object]:
    sources = list(
        db.scalars(
            select(ReviewFindingSource)
            .where(ReviewFindingSource.finding_id == f.id)
            .order_by(ReviewFindingSource.created_at.asc())
        ).all()
    )
    corrector = db.get(User, f.corrected_by_id) if f.corrected_by_id else None
    approver = db.get(User, f.approved_by_id) if f.approved_by_id else None

    sources_out = []
    for s in sources:
        src_rev = db.get(SourceFileRevision, s.source_file_revision_id) if s.source_file_revision_id else None
        live_status = _live_source_status(src_rev)
        sources_out.append(
            {
                "id": s.id,
                "source_file_revision_id": s.source_file_revision_id,
                "document_id": src_rev.document_id if src_rev else None,
                "revision_number": src_rev.revision_number if src_rev else None,
                "original_filename": src_rev.original_filename if src_rev else None,
                "extracted_value": s.extracted_value,  # None => Unknown (never 0 days)
                "display_value": (
                    s.extracted_value if s.extracted_value is not None else "Unknown (not specified)"
                ),
                "value_kind": s.value_kind,
                "source_label": s.source_label,
                "clause_ref": s.clause_ref,
                "quote_text": s.quote_text,
                "anchor_block_id": s.anchor_block_id,
                "source_status": live_status,
                "source_status_label": _status_badge_label(live_status),
            }
        )

    review_status_label = {
        "conflict": "Different values — needs review",
        "unknown": "Unknown — do not show 0 days",
        "matched": "Consistent across reviewed sources",
        "needs_review": "Needs review",
    }.get(f.review_status, f.review_status)

    return {
        "id": f.id,
        "field_key": f.field_key,
        "label": f.label,
        "review_status": f.review_status,
        "review_status_label": review_status_label,
        "lawyer_corrected_value": f.lawyer_corrected_value,
        "lawyer_correction_note": f.lawyer_correction_note,
        "corrected_by_name": corrector.name if corrector else None,
        "corrected_at": f.corrected_at.isoformat() if f.corrected_at else None,
        "is_partner_approved": f.is_partner_approved,
        "approved_by_name": approver.name if approver else None,
        "approved_at": f.approved_at.isoformat() if f.approved_at else None,
        "sources": sources_out,
    }


# ------------------------------------------------------------------------------
# Editor Load / Immutable Revision Save / Revisions History
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/editor")
def get_editor_state(
    document_id: str,
    response: Response,
    branch_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, matter, membership = get_authorized_document(db, user, document_id, "can_view")
    branch = _resolve_branch(db, doc, branch_id)
    head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
    if head_rev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No draft revision found.")

    src_revs = list(
        db.scalars(
            select(SourceFileRevision)
            .where(SourceFileRevision.document_id == doc.id)
            .order_by(SourceFileRevision.revision_number.desc())
        ).all()
    )
    matter_sources = list(
        db.execute(
            select(SourceFileRevision, Document.title)
            .join(Document, Document.id == SourceFileRevision.document_id)
            .where(SourceFileRevision.matter_id == matter.id)
            .order_by(Document.title.asc(), SourceFileRevision.revision_number.desc())
        ).all()
    )
    comments = list(
        db.scalars(
            select(Comment)
            .where(Comment.document_id == doc.id, Comment.branch_id == branch.id)
            .order_by(Comment.created_at.asc())
        ).all()
    )

    from app.rbac import permissions_for_role

    return {
        "document": {
            "id": doc.id,
            "matter_id": matter.id,
            "matter_code": matter.code,
            "matter_name": matter.name,
            "title": doc.title,
            "source_code": doc.source_code,
            "doc_kind": doc.doc_kind,
            "mime_type": doc.mime_type,
        },
        "branch": {
            "id": branch.id,
            "name": branch.name,
            "is_default": branch.is_default,
            "status": branch.status,
        },
        "revision": {
            "id": head_rev.id,
            "version_number": head_rev.version_number,
            "content_json": ensure_block_runs_and_ids(head_rev.content_json),
            "plain_text": head_rev.plain_text,
            "content_sha256": head_rev.content_sha256,
            "change_note": head_rev.change_note,
            "origin": head_rev.origin,
            "created_at": head_rev.created_at.isoformat(),
        },
        "permissions": permissions_for_role(membership.role),
        "my_role": membership.role,
        "document_source_revisions": [
            {
                "id": r.id,
                "document_id": r.document_id,
                "revision_number": r.revision_number,
                "original_filename": r.original_filename,
                "mime_type": r.mime_type,
                "is_archived": r.is_archived,
                "is_unavailable": r.is_unavailable,
                "status": _live_source_status(r),
                "status_label": _status_badge_label(_live_source_status(r)),
                "replaces_revision_id": r.replaces_revision_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in src_revs
        ],
        "matter_sources": [
            {
                "id": r.id,
                "document_id": r.document_id,
                "document_title": d_title,
                "revision_number": r.revision_number,
                "original_filename": r.original_filename,
                "mime_type": r.mime_type,
                "status": _live_source_status(r),
                "status_label": _status_badge_label(_live_source_status(r)),
            }
            for r, d_title in matter_sources
        ],
        "comments": [_serialize_comment(db, c) for c in comments],
        "format_limitations": (
            "DOCX import/export preserves text, headings, bullet/numbered lists, bold, italic, "
            "and Hindi (Devanagari). Fonts, margins, and page breaks may differ."
        ),
    }


@router.get("/documents/{document_id}/revisions")
def list_document_revisions(
    document_id: str,
    response: Response,
    branch_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    branch = _resolve_branch(db, doc, branch_id)
    revs = list(
        db.scalars(
            select(DocumentRevision)
            .where(DocumentRevision.document_id == doc.id, DocumentRevision.branch_id == branch.id)
            .order_by(DocumentRevision.version_number.desc())
        ).all()
    )
    items = []
    for r in revs:
        author = db.get(User, r.author_id) if r.author_id else None
        items.append(
            {
                "id": r.id,
                "version_number": r.version_number,
                "parent_revision_id": r.parent_revision_id,
                "second_parent_revision_id": r.second_parent_revision_id,
                "restored_from_revision_id": r.restored_from_revision_id,
                "change_note": r.change_note,
                "origin": r.origin,
                "content_sha256": r.content_sha256,
                "author_name": author.name if author else "System",
                "created_at": r.created_at.isoformat(),
            }
        )
    return {"branch_id": branch.id, "branch_name": branch.name, "revisions": items}


@router.post("/documents/{document_id}/revisions", status_code=status.HTTP_201_CREATED)
async def save_new_revision(
    document_id: str,
    payload: SaveRevisionRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Save an immutable new DocumentRevision on the branch using shared idempotency,
    optimistic block-level conflict detection, and live room broadcast.
    """
    from app.collab import apply_revision_operation, collab_manager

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
    response.status_code = http_status
    return result


# ------------------------------------------------------------------------------
# DOCX Export
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/export/docx")
def export_document_docx(
    document_id: str,
    branch_id: Optional[str] = Query(default=None),
    revision_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Export the exact requested revision as a formatted DOCX (preserving Hindi, lists, bold/italic)."""
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_download")
    branch = _resolve_branch(db, doc, branch_id)

    if revision_id:
        rev = db.scalar(
            select(DocumentRevision).where(
                DocumentRevision.id == revision_id,
                DocumentRevision.document_id == doc.id,
            )
        )
        if rev is None:
            raise not_found_or_denied()
    else:
        rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
        if rev is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No draft revision to export.")

    docx_bytes = export_content_json_to_docx(rev.content_json, title=doc.title)
    record_audit(
        db,
        action="document.exported_docx",
        entity_type="document_revision",
        entity_id=rev.id,
        firm_id=matter.firm_id,
        matter_id=matter.id,
        actor_user_id=user.id,
        document_id=doc.id,
        revision_id=rev.id,
        metadata={"version_number": rev.version_number},
    )
    db.commit()

    base_name = sanitize_filename(f"{doc.title}_v{rev.version_number}.docx")
    ascii_name = base_name.encode("ascii", "ignore").decode("ascii") or f"export_v{rev.version_number}.docx"
    headers = {
        "Cache-Control": "no-store, private",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(base_name)}",
        "Content-Length": str(len(docx_bytes)),
    }
    return StreamingResponse(
        BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )


# ------------------------------------------------------------------------------
# Source Revision Replacement (V1 -> V2 check) & Source Unavailability Toggle
# ------------------------------------------------------------------------------


@router.post("/documents/{document_id}/source-revisions/upload", status_code=status.HTTP_201_CREATED)
async def upload_replacement_source_revision(
    document_id: str,
    file: UploadFile = File(...),
    add_to_review_table: bool = Form(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Upload a replacement source file revision (e.g., 07_acquisition_agreement_v2.docx).

    CRITICAL: Keeps the original encrypted V1 file untouched, marks V1 `is_archived=True`
    (so old citations display "Older version"), and NEVER redirects existing V1 findings
    or comments to the new V2 revision.
    """
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_upload")
    raw_bytes = await file.read()
    safe_filename, canonical_mime = validate_upload(file.filename or "replacement", file.content_type, raw_bytes)
    storage_relpath, digest, size_bytes = store_encrypted_blob(raw_bytes, matter.code)

    ext = Path(safe_filename).suffix.lower()
    if ext == ".docx":
        _, extracted_text = parse_docx_to_content_json(raw_bytes)
    elif ext == ".pdf":
        extracted_text = extract_pdf_text(raw_bytes)
    else:
        extracted_text = raw_bytes.decode("utf-8", errors="replace")

    with atomic_write_transaction(db):
        prev_rev = (
            db.get(SourceFileRevision, doc.current_source_revision_id)
            if doc.current_source_revision_id
            else None
        )
        max_num = (
            db.scalar(
                select(func.max(SourceFileRevision.revision_number)).where(
                    SourceFileRevision.document_id == doc.id
                )
            )
            or 0
        )
        next_num = max_num + 1

        if prev_rev is not None:
            prev_rev.is_archived = True
            db.add(prev_rev)
            # Mark any review_finding_sources pinned to V1 as older_version (DO NOT redirect ID!).
            old_refs = list(
                db.scalars(
                    select(ReviewFindingSource).where(
                        ReviewFindingSource.source_file_revision_id == prev_rev.id
                    )
                ).all()
            )
            for ref in old_refs:
                ref.source_status = "older_version"
                db.add(ref)

        new_src_rev = SourceFileRevision(
            document_id=doc.id,
            matter_id=matter.id,
            source_code=doc.source_code,
            revision_number=next_num,
            replaces_revision_id=prev_rev.id if prev_rev else None,
            original_filename=safe_filename,
            mime_type=canonical_mime,
            size_bytes=size_bytes,
            sha256_hash=digest,
            storage_relpath=storage_relpath,
            encryption_alg=ENCRYPTION_ALG,
            extracted_text=extracted_text,
            uploaded_by_id=user.id,
            is_archived=False,
            is_unavailable=False,
        )
        db.add(new_src_rev)
        db.flush()

        doc.current_source_revision_id = new_src_rev.id
        db.add(doc)

        if add_to_review_table:
            extract_review_findings_for_matter(
                db,
                matter.id,
                only_initial_revisions=False,
                specific_source_revision_id=new_src_rev.id,
            )

        record_audit(
            db,
            action="source.revision_replaced",
            entity_type="source_file_revision",
            entity_id=new_src_rev.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            metadata={
                "revision_number": next_num,
                "replaces_revision_id": prev_rev.id if prev_rev else None,
            },
        )

    event_broker.publish(matter.id, "document_updated", {"document_id": doc.id})
    return {
        "id": new_src_rev.id,
        "document_id": doc.id,
        "revision_number": new_src_rev.revision_number,
        "original_filename": new_src_rev.original_filename,
        "replaces_revision_id": new_src_rev.replaces_revision_id,
        "previous_revision_archived": prev_rev.id if prev_rev else None,
        "sha256_hash": new_src_rev.sha256_hash,
    }


@router.post("/source-revisions/{source_revision_id}/availability")
def set_source_revision_availability(
    source_revision_id: str,
    payload: AvailabilityToggleRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Partner-only toggle simulating a missing/unavailable source without deleting original bytes."""
    src_rev = db.get(SourceFileRevision, source_revision_id)
    if src_rev is None:
        raise not_found_or_denied()
    matter, _ = get_authorized_matter(db, user, src_rev.matter_id, "can_manage_members")

    with atomic_write_transaction(db):
        src_rev.is_unavailable = payload.is_unavailable
        db.add(src_rev)
        refs = list(
            db.scalars(
                select(ReviewFindingSource).where(
                    ReviewFindingSource.source_file_revision_id == src_rev.id
                )
            ).all()
        )
        new_status = _live_source_status(src_rev)
        for ref in refs:
            ref.source_status = new_status
            db.add(ref)
        record_audit(
            db,
            action="source.availability_changed",
            entity_type="source_file_revision",
            entity_id=src_rev.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=src_rev.document_id,
            metadata={"is_unavailable": payload.is_unavailable},
        )

    return {
        "id": src_rev.id,
        "is_unavailable": src_rev.is_unavailable,
        "status": _live_source_status(src_rev),
        "status_label": _status_badge_label(_live_source_status(src_rev)),
    }


# ------------------------------------------------------------------------------
# Anchored Comments (Partner, Editor, AND Invited Reviewer Kabir!)
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/comments")
def list_document_comments(
    document_id: str,
    response: Response,
    branch_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    doc, _matter, _ = get_authorized_document(db, user, document_id, "can_view")
    stmt = select(Comment).where(Comment.document_id == doc.id)
    if branch_id:
        stmt = stmt.where(Comment.branch_id == branch_id)
    rows = list(db.scalars(stmt.order_by(Comment.created_at.asc())).all())
    return {"comments": [_serialize_comment(db, c) for c in rows]}


@router.post("/documents/{document_id}/comments", status_code=status.HTTP_201_CREATED)
def create_comment(
    document_id: str,
    payload: CreateCommentRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_comment")

    branch_id: Optional[str] = None
    revision_id: Optional[str] = None
    if payload.source_file_revision_id:
        src_rev = db.scalar(
            select(SourceFileRevision).where(
                SourceFileRevision.id == payload.source_file_revision_id,
                SourceFileRevision.document_id == doc.id,
            )
        )
        if src_rev is None:
            raise not_found_or_denied()
        source_rev_id = src_rev.id
    else:
        source_rev_id = None
        branch = _resolve_branch(db, doc, payload.branch_id)
        branch_id = branch.id
        revision_id = payload.revision_id or branch.head_revision_id

    anchor_status = "anchored" if (payload.anchor_block_id or payload.anchor_quote.strip()) else "unresolved"

    with atomic_write_transaction(db):
        comment = Comment(
            matter_id=matter.id,
            document_id=doc.id,
            branch_id=branch_id,
            revision_id=revision_id,
            source_file_revision_id=source_rev_id,
            anchor_block_id=payload.anchor_block_id,
            anchor_quote=payload.anchor_quote.strip(),
            anchor_prefix=payload.anchor_prefix,
            anchor_suffix=payload.anchor_suffix,
            anchor_status=anchor_status,
            body=payload.body.strip(),
            status="open",
            author_id=user.id,
        )
        db.add(comment)
        db.flush()
        record_audit(
            db,
            action="comment.created",
            entity_type="comment",
            entity_id=comment.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=revision_id,
        )

    event_broker.publish(matter.id, "document_updated", {"document_id": doc.id})
    return _serialize_comment(db, comment)


@router.patch("/comments/{comment_id}")
def update_comment_status(
    comment_id: str,
    payload: UpdateCommentRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    comment = db.get(Comment, comment_id)
    if comment is None:
        raise not_found_or_denied()
    _doc, matter, _ = get_authorized_document(db, user, comment.document_id, "can_comment")

    action = payload.action.strip().lower()
    if action not in ("resolve", "reopen"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Action must be 'resolve' or 'reopen'.")

    with atomic_write_transaction(db):
        if action == "resolve":
            comment.status = "resolved"
            comment.resolved_by_id = user.id
            comment.resolved_at = datetime.now(timezone.utc)
        else:
            comment.status = "open"
            comment.resolved_by_id = None
            comment.resolved_at = None
        db.add(comment)
        record_audit(
            db,
            action=f"comment.{action}d",
            entity_type="comment",
            entity_id=comment.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=comment.document_id,
        )

    return _serialize_comment(db, comment)


# ------------------------------------------------------------------------------
# Evidence-Linked Review Table (Effective date, Liability cap, Notice period)
# ------------------------------------------------------------------------------


@router.get("/matters/{matter_id}/review-table")
def get_review_table(
    matter_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    _no_store(response)
    matter, _ = get_authorized_matter(db, user, matter_id, "can_view")
    findings = list(
        db.scalars(
            select(ReviewFinding)
            .where(ReviewFinding.matter_id == matter.id)
            .order_by(ReviewFinding.created_at.asc())
        ).all()
    )
    order = {"effective_date": 0, "liability_cap": 1, "notice_period": 2}
    findings.sort(key=lambda f: order.get(f.field_key, 99))
    return {
        "matter_id": matter.id,
        "findings": [_serialize_review_finding(db, f) for f in findings],
        "note": (
            "Original extracted document values remain visible alongside lawyer corrections. "
            "A lawyer correction is NOT partner approval."
        ),
    }


@router.post("/matters/{matter_id}/review-table/extract")
def extract_review_table(
    matter_id: str,
    source_revision_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Scan source documents in the case to populate/update review table findings.
    By default pins initial revision 1 sources without overwriting existing V1 pins.
    Pass `source_revision_id` to append a newer source (e.g., V2) for side-by-side comparison.
    """
    matter, _ = get_authorized_matter(db, user, matter_id, "can_edit")
    with atomic_write_transaction(db):
        findings = extract_review_findings_for_matter(
            db,
            matter.id,
            only_initial_revisions=(source_revision_id is None),
            specific_source_revision_id=source_revision_id,
        )
        record_audit(
            db,
            action="review_table.extracted",
            entity_type="matter",
            entity_id=matter.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"source_revision_id": source_revision_id},
        )

    order = {"effective_date": 0, "liability_cap": 1, "notice_period": 2}
    findings.sort(key=lambda f: order.get(f.field_key, 99))
    return {
        "matter_id": matter.id,
        "findings": [_serialize_review_finding(db, f) for f in findings],
    }


@router.patch("/matters/{matter_id}/review-table/{finding_id}/correction")
def save_review_correction(
    matter_id: str,
    finding_id: str,
    payload: ReviewCorrectionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """
    Record a lawyer's correction on a review table row.
    Preserves all original extracted document values & source links, and explicitly
    marks `is_partner_approved = False` (a correction is NOT partner approval).
    """
    matter, _ = get_authorized_matter(db, user, matter_id, "can_edit")
    finding = db.scalar(
        select(ReviewFinding).where(
            ReviewFinding.id == finding_id,
            ReviewFinding.matter_id == matter.id,
        )
    )
    if finding is None:
        raise not_found_or_denied()

    with atomic_write_transaction(db):
        finding.lawyer_corrected_value = payload.corrected_value.strip()
        finding.lawyer_correction_note = payload.note.strip()
        finding.corrected_by_id = user.id
        finding.corrected_at = datetime.now(timezone.utc)
        finding.is_partner_approved = False
        finding.approved_by_id = None
        finding.approved_at = None
        db.add(finding)
        record_audit(
            db,
            action="review_table.correction_saved",
            entity_type="review_finding",
            entity_id=finding.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"field_key": finding.field_key},
        )

    return _serialize_review_finding(db, finding)
