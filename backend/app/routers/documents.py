from __future__ import annotations

import hashlib
import json
from io import BytesIO
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto import ENCRYPTION_ALG, read_encrypted_blob, sha256_bytes, store_encrypted_blob
from app.database import atomic_write_transaction, get_db
from app.events import event_broker
from app.file_utils import extract_text_for_file, sanitize_filename, validate_upload
from app.models import (
    Document,
    DocumentBranch,
    DocumentRevision,
    Folder,
    Matter,
    SourceFileRevision,
    User,
)
from app.rbac import (
    active_matter_ids_for_user,
    get_authorized_document,
    get_authorized_folder,
    get_authorized_matter,
    get_current_user,
    not_found_or_denied,
    record_audit,
)
from app.schemas import (
    DocumentMoveRequest,
    DocumentRenameRequest,
    FolderCreateRequest,
    FolderMoveRequest,
    FolderRenameRequest,
)

router = APIRouter(prefix="/api", tags=["documents"])


def _no_store_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    }


def _ensure_folder_in_matter(db: Session, matter_id: str, folder_id: Optional[str]) -> Optional[Folder]:
    if not folder_id:
        return None
    folder = db.scalar(
        select(Folder).where(Folder.id == folder_id, Folder.matter_id == matter_id)
    )
    if folder is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target folder does not exist in this case.",
        )
    return folder


def _would_create_folder_cycle(db: Session, folder: Folder, new_parent_id: Optional[str]) -> bool:
    current_id = new_parent_id
    visited: set[str] = {folder.id}
    while current_id is not None:
        if current_id in visited:
            return True
        visited.add(current_id)
        parent = db.get(Folder, current_id)
        if parent is None:
            break
        current_id = parent.parent_folder_id
    return False


def _make_snippet(text: str, query: str, window: int = 75) -> str:
    if not text:
        return ""
    lower_text = text.lower()
    lower_q = query.lower()
    idx = lower_text.find(lower_q)
    if idx == -1:
        return text[: window * 2].strip()
    start = max(0, idx - window)
    end = min(len(text), idx + len(query) + window)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def _serialize_document(doc: Document, src_rev: Optional[SourceFileRevision]) -> dict[str, object]:
    return {
        "id": doc.id,
        "matter_id": doc.matter_id,
        "folder_id": doc.folder_id,
        "source_code": doc.source_code,
        "title": doc.title,
        "doc_kind": doc.doc_kind,
        "mime_type": doc.mime_type,
        "current_source_revision_id": doc.current_source_revision_id,
        "default_branch_id": doc.default_branch_id,
        "revision_number": src_rev.revision_number if src_rev else None,
        "original_filename": src_rev.original_filename if src_rev else None,
        "size_bytes": src_rev.size_bytes if src_rev else None,
        "sha256_hash": src_rev.sha256_hash if src_rev else None,
        "encryption_alg": src_rev.encryption_alg if src_rev else None,
        "is_unavailable": src_rev.is_unavailable if src_rev else False,
        "created_at": doc.created_at.isoformat(),
        "updated_at": doc.updated_at.isoformat(),
    }


def _resolve_source_revision(
    db: Session,
    doc: Document,
    revision_id: Optional[str],
) -> SourceFileRevision:
    if revision_id:
        src_rev = db.scalar(
            select(SourceFileRevision).where(
                SourceFileRevision.id == revision_id,
                SourceFileRevision.document_id == doc.id,
                SourceFileRevision.matter_id == doc.matter_id,
            )
        )
        if src_rev is None:
            raise not_found_or_denied()
        return src_rev

    if not doc.current_source_revision_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Source unavailable.",
        )
    src_rev = db.get(SourceFileRevision, doc.current_source_revision_id)
    if src_rev is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Source unavailable.",
        )
    return src_rev


# ------------------------------------------------------------------------------
# Nested Folders
# ------------------------------------------------------------------------------


@router.post("/matters/{matter_id}/folders", status_code=status.HTTP_201_CREATED)
def create_folder(
    matter_id: str,
    payload: FolderCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    matter, _ = get_authorized_matter(db, user, matter_id, "can_manage_folders")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Folder name is required.")

    parent = _ensure_folder_in_matter(db, matter.id, payload.parent_folder_id)

    duplicate = db.scalar(
        select(Folder).where(
            Folder.matter_id == matter.id,
            Folder.parent_folder_id == (parent.id if parent else None),
            Folder.name == name,
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A folder with that name already exists in this location.",
        )

    with atomic_write_transaction(db):
        folder = Folder(
            matter_id=matter.id,
            parent_folder_id=parent.id if parent else None,
            name=name,
            created_by_id=user.id,
        )
        db.add(folder)
        db.flush()
        record_audit(
            db,
            action="folder.created",
            entity_type="folder",
            entity_id=folder.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"parent_folder_id": folder.parent_folder_id},
        )

    event_broker.publish(matter.id, "folder_updated", {"folder_id": folder.id})
    return {
        "id": folder.id,
        "matter_id": folder.matter_id,
        "parent_folder_id": folder.parent_folder_id,
        "name": folder.name,
        "created_at": folder.created_at.isoformat(),
        "updated_at": folder.updated_at.isoformat(),
    }


@router.patch("/folders/{folder_id}")
def rename_folder(
    folder_id: str,
    payload: FolderRenameRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    folder, matter, _ = get_authorized_folder(db, user, folder_id, "can_manage_folders")
    new_name = payload.name.strip()
    if not new_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Folder name is required.")

    duplicate = db.scalar(
        select(Folder).where(
            Folder.matter_id == matter.id,
            Folder.parent_folder_id == folder.parent_folder_id,
            Folder.name == new_name,
            Folder.id != folder.id,
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A folder with that name already exists in this location.",
        )

    with atomic_write_transaction(db):
        folder.name = new_name
        db.add(folder)
        record_audit(
            db,
            action="folder.renamed",
            entity_type="folder",
            entity_id=folder.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
        )

    event_broker.publish(matter.id, "folder_updated", {"folder_id": folder.id})
    return {
        "id": folder.id,
        "matter_id": folder.matter_id,
        "parent_folder_id": folder.parent_folder_id,
        "name": folder.name,
    }


@router.post("/folders/{folder_id}/move")
def move_folder(
    folder_id: str,
    payload: FolderMoveRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    folder, matter, _ = get_authorized_folder(db, user, folder_id, "can_manage_folders")
    target_parent = _ensure_folder_in_matter(db, matter.id, payload.parent_folder_id)
    new_parent_id = target_parent.id if target_parent else None

    if _would_create_folder_cycle(db, folder, new_parent_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot move a folder into itself or one of its subfolders.",
        )

    with atomic_write_transaction(db):
        folder.parent_folder_id = new_parent_id
        db.add(folder)
        record_audit(
            db,
            action="folder.moved",
            entity_type="folder",
            entity_id=folder.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            metadata={"parent_folder_id": new_parent_id},
        )

    event_broker.publish(matter.id, "folder_updated", {"folder_id": folder.id})
    return {
        "id": folder.id,
        "matter_id": folder.matter_id,
        "parent_folder_id": folder.parent_folder_id,
        "name": folder.name,
    }


# ------------------------------------------------------------------------------
# Document Upload, Metadata, Rename, Move
# ------------------------------------------------------------------------------


@router.post("/matters/{matter_id}/documents/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    matter_id: str,
    file: UploadFile = File(...),
    title: Optional[str] = Form(default=None),
    folder_id: Optional[str] = Form(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Validate, encrypt at rest, and import an uploaded document into one authorised case."""
    matter, _ = get_authorized_matter(db, user, matter_id, "can_upload")
    folder = _ensure_folder_in_matter(db, matter.id, folder_id or None)

    raw_bytes = await file.read()
    safe_filename, canonical_mime = validate_upload(file.filename or "upload", file.content_type, raw_bytes)
    doc_title = (title or Path(safe_filename).stem).strip()[:300] or safe_filename

    storage_relpath, digest, size_bytes = store_encrypted_blob(raw_bytes, matter.code)
    ext = Path(safe_filename).suffix.lower()
    doc_kind = "editable" if ext in (".docx", ".txt", ".md") else "source"
    structured_json, extracted_text = extract_text_for_file(safe_filename, raw_bytes, digest[:16])

    with atomic_write_transaction(db):
        doc = Document(
            firm_id=matter.firm_id,
            matter_id=matter.id,
            folder_id=folder.id if folder else None,
            title=doc_title,
            doc_kind=doc_kind,
            mime_type=canonical_mime,
            created_by_id=user.id,
        )
        db.add(doc)
        db.flush()

        src_rev = SourceFileRevision(
            document_id=doc.id,
            matter_id=matter.id,
            revision_number=1,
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
        db.add(src_rev)
        db.flush()
        doc.current_source_revision_id = src_rev.id

        if doc_kind == "editable" and structured_json is not None:
            branch = DocumentBranch(
                document_id=doc.id,
                matter_id=matter.id,
                name="main",
                is_default=True,
                status="active",
                created_by_id=user.id,
            )
            db.add(branch)
            db.flush()

            canonical = json.dumps(structured_json, sort_keys=True, ensure_ascii=False).encode("utf-8")
            draft_rev = DocumentRevision(
                document_id=doc.id,
                branch_id=branch.id,
                matter_id=matter.id,
                version_number=1,
                source_file_revision_id=src_rev.id,
                author_id=user.id,
                change_note=f"Uploaded initial file {safe_filename}",
                content_json=structured_json,
                plain_text=extracted_text,
                content_sha256=hashlib.sha256(canonical).hexdigest(),
                origin="import",
            )
            db.add(draft_rev)
            db.flush()

            branch.base_revision_id = draft_rev.id
            branch.head_revision_id = draft_rev.id
            doc.default_branch_id = branch.id

        record_audit(
            db,
            action="document.uploaded",
            entity_type="document",
            entity_id=doc.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            metadata={
                "mime_type": canonical_mime,
                "size_bytes": size_bytes,
                "encryption_alg": ENCRYPTION_ALG,
                "folder_id": doc.folder_id,
            },
        )

    event_broker.publish(matter.id, "document_updated", {"document_id": doc.id})
    return _serialize_document(doc, src_rev)


@router.get("/documents/{document_id}")
def get_document_detail(
    document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    doc, _matter, _membership = get_authorized_document(db, user, document_id, "can_view")
    src_rev = (
        db.get(SourceFileRevision, doc.current_source_revision_id)
        if doc.current_source_revision_id
        else None
    )
    all_revs = list(
        db.scalars(
            select(SourceFileRevision)
            .where(SourceFileRevision.document_id == doc.id)
            .order_by(SourceFileRevision.revision_number.desc())
        ).all()
    )
    for k, v in _no_store_headers().items():
        response.headers[k] = v

    return {
        **_serialize_document(doc, src_rev),
        "source_revisions": [
            {
                "id": r.id,
                "revision_number": r.revision_number,
                "original_filename": r.original_filename,
                "mime_type": r.mime_type,
                "size_bytes": r.size_bytes,
                "sha256_hash": r.sha256_hash,
                "is_archived": r.is_archived,
                "is_unavailable": r.is_unavailable,
                "replaces_revision_id": r.replaces_revision_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in all_revs
        ],
    }


@router.patch("/documents/{document_id}")
def rename_document(
    document_id: str,
    payload: DocumentRenameRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_rename_move")
    new_title = payload.title.strip()
    if not new_title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title cannot be empty.")

    with atomic_write_transaction(db):
        doc.title = new_title
        db.add(doc)
        record_audit(
            db,
            action="document.renamed",
            entity_type="document",
            entity_id=doc.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
        )

    src_rev = (
        db.get(SourceFileRevision, doc.current_source_revision_id)
        if doc.current_source_revision_id
        else None
    )
    event_broker.publish(matter.id, "document_updated", {"document_id": doc.id})
    return _serialize_document(doc, src_rev)


@router.post("/documents/{document_id}/move")
def move_document(
    document_id: str,
    payload: DocumentMoveRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_rename_move")
    target_folder = _ensure_folder_in_matter(db, matter.id, payload.folder_id)

    with atomic_write_transaction(db):
        doc.folder_id = target_folder.id if target_folder else None
        db.add(doc)
        record_audit(
            db,
            action="document.moved",
            entity_type="document",
            entity_id=doc.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            metadata={"folder_id": doc.folder_id},
        )

    src_rev = (
        db.get(SourceFileRevision, doc.current_source_revision_id)
        if doc.current_source_revision_id
        else None
    )
    event_broker.publish(matter.id, "document_updated", {"document_id": doc.id})
    return _serialize_document(doc, src_rev)


# ------------------------------------------------------------------------------
# Preview & Authorised Download (always rechecked & never cached)
# ------------------------------------------------------------------------------


@router.get("/documents/{document_id}/preview")
def preview_document(
    document_id: str,
    response: Response,
    revision_id: Optional[str] = Query(default=None),
    raw: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Authorised preview for a document or pinned source revision.
    - When `raw=true` on a PDF, streams decrypted PDF bytes inline with `no-store`.
    - Otherwise returns structured JSON text/blocks for in-app preview.
    """
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_preview")
    src_rev = _resolve_source_revision(db, doc, revision_id)

    if src_rev.is_unavailable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source unavailable.")

    if raw and src_rev.mime_type == "application/pdf":
        try:
            plaintext = read_encrypted_blob(src_rev.storage_relpath)
        except FileNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source unavailable.")
        if sha256_bytes(plaintext) != src_rev.sha256_hash:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="File integrity check failed.")

        ascii_name = sanitize_filename(src_rev.original_filename).encode("ascii", "ignore").decode("ascii") or "document.pdf"
        encoded_name = quote(src_rev.original_filename)
        headers = {
            **_no_store_headers(),
            "Content-Disposition": f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_name}",
        }
        return StreamingResponse(BytesIO(plaintext), media_type="application/pdf", headers=headers)

    blocks: list[dict] = []
    if doc.default_branch_id:
        draft_rev = db.scalar(
            select(DocumentRevision)
            .where(
                DocumentRevision.document_id == doc.id,
                DocumentRevision.branch_id == doc.default_branch_id,
                DocumentRevision.source_file_revision_id == src_rev.id,
            )
            .order_by(DocumentRevision.version_number.asc())
        )
        if draft_rev and isinstance(draft_rev.content_json, dict):
            blocks = draft_rev.content_json.get("blocks", [])

    for k, v in _no_store_headers().items():
        response.headers[k] = v

    record_audit(
        db,
        action="document.previewed",
        entity_type="source_file_revision",
        entity_id=src_rev.id,
        firm_id=matter.firm_id,
        matter_id=matter.id,
        actor_user_id=user.id,
        document_id=doc.id,
        metadata={"revision_number": src_rev.revision_number},
    )
    db.commit()

    return {
        "document_id": doc.id,
        "title": doc.title,
        "source_revision_id": src_rev.id,
        "revision_number": src_rev.revision_number,
        "original_filename": src_rev.original_filename,
        "mime_type": src_rev.mime_type,
        "size_bytes": src_rev.size_bytes,
        "is_archived": src_rev.is_archived,
        "status_label": "Older version" if src_rev.is_archived else "Current version",
        "extracted_text": src_rev.extracted_text or "",
        "blocks": blocks,
    }


@router.get("/documents/{document_id}/download")
def download_document(
    document_id: str,
    revision_id: Optional[str] = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Authorised download: decrypts original bytes at request time and verifies SHA-256."""
    doc, matter, _ = get_authorized_document(db, user, document_id, "can_download")
    src_rev = _resolve_source_revision(db, doc, revision_id)

    if src_rev.is_unavailable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source unavailable.")

    try:
        plaintext = read_encrypted_blob(src_rev.storage_relpath)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source unavailable.")

    if sha256_bytes(plaintext) != src_rev.sha256_hash:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stored file failed integrity verification.",
        )

    record_audit(
        db,
        action="document.downloaded",
        entity_type="source_file_revision",
        entity_id=src_rev.id,
        firm_id=matter.firm_id,
        matter_id=matter.id,
        actor_user_id=user.id,
        document_id=doc.id,
        metadata={"revision_number": src_rev.revision_number},
    )
    db.commit()

    safe_ascii = (
        sanitize_filename(src_rev.original_filename).encode("ascii", "ignore").decode("ascii")
        or "download"
    )
    encoded_name = quote(src_rev.original_filename)
    headers = {
        **_no_store_headers(),
        "Content-Disposition": f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded_name}",
        "Content-Length": str(len(plaintext)),
    }
    return StreamingResponse(BytesIO(plaintext), media_type=src_rev.mime_type, headers=headers)


# ------------------------------------------------------------------------------
# Strictly Scoped Search (never leaks unauthorised matters or private text)
# ------------------------------------------------------------------------------


def _run_scoped_search(
    db: Session,
    user: User,
    query_str: str,
    allowed_matter_ids: list[str],
) -> list[dict[str, object]]:
    q = query_str.strip()
    if not q or not allowed_matter_ids:
        return []

    like_pattern = f"%{q}%"
    rows = db.execute(
        select(Document, SourceFileRevision, Matter)
        .join(Matter, Matter.id == Document.matter_id)
        .outerjoin(
            SourceFileRevision,
            SourceFileRevision.id == Document.current_source_revision_id,
        )
        .where(
            Document.firm_id == user.firm_id,
            Document.matter_id.in_(allowed_matter_ids),
            Document.is_archived.is_(False),
            (
                Document.title.ilike(like_pattern)
                | SourceFileRevision.original_filename.ilike(like_pattern)
                | SourceFileRevision.extracted_text.ilike(like_pattern)
            ),
        )
        .order_by(Document.updated_at.desc())
        .limit(50)
    ).all()

    results: list[dict[str, object]] = []
    for doc, src_rev, matter in rows:
        snippet = _make_snippet((src_rev.extracted_text if src_rev else "") or "", q)
        results.append(
            {
                "document_id": doc.id,
                "matter_id": matter.id,
                "matter_code": matter.code,
                "matter_name": matter.name,
                "title": doc.title,
                "original_filename": src_rev.original_filename if src_rev else None,
                "mime_type": doc.mime_type,
                "snippet": snippet,
            }
        )
    return results


@router.get("/matters/{matter_id}/search")
def search_within_matter(
    matter_id: str,
    response: Response,
    q: str = Query(..., min_length=1, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    matter, _ = get_authorized_matter(db, user, matter_id, "can_search")
    for k, v in _no_store_headers().items():
        response.headers[k] = v
    return {
        "matter_id": matter.id,
        "query": q,
        "results": _run_scoped_search(db, user, q, [matter.id]),
    }


@router.get("/search")
def search_permitted_matters(
    response: Response,
    q: str = Query(..., min_length=1, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    allowed_ids = active_matter_ids_for_user(db, user)
    for k, v in _no_store_headers().items():
        response.headers[k] = v
    return {
        "query": q,
        "results": _run_scoped_search(db, user, q, allowed_ids),
    }
