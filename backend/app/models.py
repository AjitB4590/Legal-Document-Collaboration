from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid4())


# ==============================================================================
# TASK 01: Firms, Clients, Cases (Matters), Users, Permissions, Sessions,
#          Invitations, Folders, Documents, Encrypted Source Revisions, Audit
# ==============================================================================


class Firm(Base):
    __tablename__ = "firms"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    clients: Mapped[list["Client"]] = relationship(back_populates="firm")
    matters: Mapped[list["Matter"]] = relationship(back_populates="firm")
    users: Mapped[list["User"]] = relationship(back_populates="firm")


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firms.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    firm: Mapped["Firm"] = relationship(back_populates="clients")
    matters: Mapped[list["Matter"]] = relationship(back_populates="client")


class Matter(Base):
    """A client's legal case or project (e.g., A-ACQ-001, A-RESTRICTED-002, B-MATTER-001)."""

    __tablename__ = "matters"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firms.id", ondelete="RESTRICT"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(250), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    is_restricted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    firm: Mapped["Firm"] = relationship(back_populates="matters")
    client: Mapped["Client"] = relationship(back_populates="matters")
    memberships: Mapped[list["MatterMembership"]] = relationship(back_populates="matter")
    folders: Mapped[list["Folder"]] = relationship(back_populates="matter")
    documents: Mapped[list["Document"]] = relationship(back_populates="matter")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firms.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    firm_role: Mapped[str] = mapped_column(String(40), nullable=False)  # partner | editor | invited_reviewer
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    firm: Mapped["Firm"] = relationship(back_populates="users")
    memberships: Mapped[list["MatterMembership"]] = relationship(
        back_populates="user",
        foreign_keys="MatterMembership.user_id",
    )


class MatterMembership(Base):
    """Per-case role assignment. Revoking sets status='revoked' and bumps access_version."""

    __tablename__ = "matter_memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "matter_id", name="uq_matter_membership_user_matter"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(40), nullable=False)  # partner | editor | invited_reviewer
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active | revoked
    access_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    invited_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["User"] = relationship(back_populates="memberships", foreign_keys=[user_id])
    matter: Mapped["Matter"] = relationship(back_populates="memberships")


class UserSession(Base):
    """DB-backed revocable session token (stored as SHA-256 hash only)."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Invitation(Base):
    """Single-use, expiring case invitation link."""

    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)  # editor | invited_reviewer | partner
    invited_by_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Folder(Base):
    """Nested folders inside a matter."""

    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("matter_id", "parent_folder_id", "name", name="uq_folder_matter_parent_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_folder_id: Mapped[Optional[str]] = mapped_column(ForeignKey("folders.id", ondelete="CASCADE"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    matter: Mapped["Matter"] = relationship(back_populates="folders")


class Document(Base):
    """Logical document container within a matter (editable draft or supporting source)."""

    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_matter_folder", "matter_id", "folder_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firms.id", ondelete="RESTRICT"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    folder_id: Mapped[Optional[str]] = mapped_column(ForeignKey("folders.id", ondelete="SET NULL"), nullable=True)
    source_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    doc_kind: Mapped[str] = mapped_column(String(20), default="source", nullable=False)  # editable | source
    mime_type: Mapped[str] = mapped_column(String(150), nullable=False)
    current_source_revision_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    default_branch_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    matter: Mapped["Matter"] = relationship(back_populates="documents")
    source_revisions: Mapped[list["SourceFileRevision"]] = relationship(back_populates="document")
    branches: Mapped[list["DocumentBranch"]] = relationship(back_populates="document")


class SourceFileRevision(Base):
    """Immutable original uploaded file revision, stored encrypted at rest."""

    __tablename__ = "source_file_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "revision_number", name="uq_source_file_rev_doc_num"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    source_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    revision_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    replaces_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("source_file_revisions.id", ondelete="SET NULL"), nullable=True
    )
    original_filename: Mapped[str] = mapped_column(String(300), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(150), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_relpath: Mapped[str] = mapped_column(String(500), nullable=False)
    encryption_alg: Mapped[str] = mapped_column(String(64), nullable=False)
    extracted_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    uploaded_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_unavailable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    document: Mapped["Document"] = relationship(back_populates="source_revisions")


class AuditLog(Base):
    """Attributable operational audit log (never stores sensitive document text or secrets)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_matter_created", "matter_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    firm_id: Mapped[Optional[str]] = mapped_column(ForeignKey("firms.id", ondelete="SET NULL"), nullable=True, index=True)
    matter_id: Mapped[Optional[str]] = mapped_column(ForeignKey("matters.id", ondelete="SET NULL"), nullable=True, index=True)
    actor_user_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    document_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    revision_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


# ==============================================================================
# TASK 02: Branches, Immutable Revisions (Git DAG), Anchored Comments,
#          Evidence-Linked Review Table & Sources
# ==============================================================================


class DocumentBranch(Base):
    """A separate working draft line on a document."""

    __tablename__ = "document_branches"
    __table_args__ = (
        UniqueConstraint("document_id", "name", name="uq_document_branch_doc_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    base_revision_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    head_revision_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active | merged | archived
    created_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    document: Mapped["Document"] = relationship(back_populates="branches")
    revisions: Mapped[list["DocumentRevision"]] = relationship(back_populates="branch")


class DocumentRevision(Base):
    """Immutable saved draft version forming a Git-style parent DAG."""

    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint("branch_id", "version_number", name="uq_doc_rev_branch_version"),
        Index("ix_doc_rev_document_created", "document_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    second_parent_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    restored_from_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    source_file_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("source_file_revisions.id", ondelete="SET NULL"), nullable=True
    )
    author_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    change_note: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    content_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    plain_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    origin: Mapped[str] = mapped_column(
        String(30), default="human_edit", nullable=False
    )  # seed | human_edit | import | restore | merge | ai_accept | ai_undo
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    branch: Mapped["DocumentBranch"] = relationship(back_populates="revisions")


class Comment(Base):
    """Paragraph/passage comment anchored by stable block_id + quote fallback."""

    __tablename__ = "comments"
    __table_args__ = (
        Index("ix_comments_doc_branch", "document_id", "branch_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id: Mapped[Optional[str]] = mapped_column(ForeignKey("document_branches.id", ondelete="SET NULL"), nullable=True)
    revision_id: Mapped[Optional[str]] = mapped_column(ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True)
    source_file_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("source_file_revisions.id", ondelete="SET NULL"), nullable=True
    )
    anchor_block_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    anchor_quote: Mapped[str] = mapped_column(Text, default="", nullable=False)
    anchor_prefix: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    anchor_suffix: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    anchor_status: Mapped[str] = mapped_column(
        String(30), default="anchored", nullable=False
    )  # anchored | moved | unresolved | source_unavailable
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)  # open | resolved
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    resolved_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class ReviewFinding(Base):
    """Task 02 review table row (e.g., effective_date, liability_cap, notice_period)."""

    __tablename__ = "review_findings"
    __table_args__ = (
        UniqueConstraint("matter_id", "field_key", name="uq_review_finding_matter_field"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    field_key: Mapped[str] = mapped_column(String(80), nullable=False)
    label: Mapped[str] = mapped_column(String(150), nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(30), default="needs_review", nullable=False
    )  # matched | conflict | unknown | needs_review
    lawyer_corrected_value: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    lawyer_correction_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    corrected_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    corrected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_partner_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    approved_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    sources: Mapped[list["ReviewFindingSource"]] = relationship(
        back_populates="finding",
        cascade="all, delete-orphan",
    )


class ReviewFindingSource(Base):
    """Exact source version and sentence pinned to a review table row."""

    __tablename__ = "review_finding_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    finding_id: Mapped[str] = mapped_column(ForeignKey("review_findings.id", ondelete="CASCADE"), nullable=False, index=True)
    source_file_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("source_file_revisions.id", ondelete="SET NULL"), nullable=True
    )
    document_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    extracted_value: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)  # NULL for unknown (never '0 days')
    value_kind: Mapped[str] = mapped_column(String(20), default="stated", nullable=False)  # stated | proposed | missing
    source_label: Mapped[str] = mapped_column(String(300), nullable=False)
    clause_ref: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    quote_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    anchor_block_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_status: Mapped[str] = mapped_column(
        String(30), default="current", nullable=False
    )  # current | older_version | unavailable
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    finding: Mapped["ReviewFinding"] = relationship(back_populates="sources")


# ==============================================================================
# TASK 03: Idempotency Keys & Real-Time Edit Conflict Records
# ==============================================================================


class IdempotencyKey(Base):
    """Ensures retried saves, approvals, merges, and AI accepts apply exactly once."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    scope: Mapped[str] = mapped_column(String(60), nullable=False)  # doc_save | review_approve | merge_commit | ai_accept
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[Optional[str]] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class EditConflict(Base):
    """Persisted conflict when concurrent/offline edits touch the same block."""

    __tablename__ = "edit_conflicts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True)
    base_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="CASCADE"), nullable=False)
    current_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="CASCADE"), nullable=False)
    block_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incoming_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    incoming_text: Mapped[str] = mapped_column(Text, nullable=False)
    current_text: Mapped[str] = mapped_column(Text, nullable=False)
    operation_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)  # open | resolved
    resolved_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ==============================================================================
# TASK 04: Review Requests, Merge Previews, Exact-Snapshot Approvals,
#          Atomic Merge Commits
# ==============================================================================


class ReviewRequest(Base):
    """Formal review/merge workflow between two branches."""

    __tablename__ = "review_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    source_branch_id: Mapped[str] = mapped_column(ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False)
    target_branch_id: Mapped[str] = mapped_column(ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False)
    base_revision_id: Mapped[Optional[str]] = mapped_column(ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True)
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    target_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    state: Mapped[str] = mapped_column(
        String(30), default="Draft", nullable=False
    )  # Draft | In Review | Changes Requested | Approved | Merged
    requested_by_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class MergePreview(Base):
    """Snapshot of a 3-way clause merge preview bound to exact source/target revisions & hash."""

    __tablename__ = "merge_previews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    review_request_id: Mapped[str] = mapped_column(ForeignKey("review_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    base_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    target_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    combined_content_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    combined_plain_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    combined_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conflicts_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    has_unresolved_conflicts: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Approval(Base):
    """Immutable partner approval history bound to exact draft revisions + combined text hash."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    review_request_id: Mapped[str] = mapped_column(ForeignKey("review_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    merge_preview_id: Mapped[str] = mapped_column(ForeignKey("merge_previews.id", ondelete="RESTRICT"), nullable=False)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    approver_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    decision: Mapped[str] = mapped_column(
        String(30), nullable=False
    )  # approved | changes_requested | rejected | superseded
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    target_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    combined_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    superseded_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class MergeCommit(Base):
    """Committed merge record written atomically with merged DocumentRevision & branch head update."""

    __tablename__ = "merge_commits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    review_request_id: Mapped[str] = mapped_column(
        ForeignKey("review_requests.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    approval_id: Mapped[str] = mapped_column(ForeignKey("approvals.id", ondelete="RESTRICT"), nullable=False)
    merge_preview_id: Mapped[str] = mapped_column(ForeignKey("merge_previews.id", ondelete="RESTRICT"), nullable=False)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    base_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    target_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    merged_revision_id: Mapped[str] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    merged_by_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


# ==============================================================================
# TASK 05: Case-Specific Context, AI Service Egress Policy, AI Requests & Attempts
# ==============================================================================


class CaseContext(Base):
    """Private case-specific instructions/context with source links and version tracking."""

    __tablename__ = "case_contexts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    source_file_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("source_file_revisions.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class AIServicePolicy(Base):
    """Controls which AI services may receive a matter's data or context."""

    __tablename__ = "ai_service_policies"
    __table_args__ = (
        UniqueConstraint("matter_id", "service_key", name="uq_ai_policy_matter_service"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    service_key: Mapped[str] = mapped_column(String(80), nullable=False)  # demo_local | external_llm
    is_allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allow_case_context: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_by_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class AIRequest(Base):
    """Selected-text rewrite request with snapshot metadata and lifecycle state."""

    __tablename__ = "ai_requests"
    __table_args__ = (
        Index("ix_ai_requests_matter_status", "matter_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    matter_id: Mapped[str] = mapped_column(ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True)
    input_revision_id: Mapped[str] = mapped_column(ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False)
    requested_by_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    service_key: Mapped[str] = mapped_column(String(80), default="demo_local", nullable=False)
    action_type: Mapped[str] = mapped_column(String(50), default="rewrite_selection", nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    selected_block_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    selected_text: Mapped[str] = mapped_column(Text, nullable=False)
    context_snapshot_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    context_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), default="queued", nullable=False
    )  # queued | running | failed | waiting_for_review | completed | cancelled
    active_attempt_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    accepted_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    undo_revision_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="SET NULL"), nullable=True
    )
    feedback_rating: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # up | down
    feedback_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    attempts: Mapped[list["AIAttempt"]] = relationship(
        back_populates="request",
        cascade="all, delete-orphan",
    )


class AIAttempt(Base):
    """Per-try execution identity so stale/cancelled replies never masquerade as retries."""

    __tablename__ = "ai_attempts"
    __table_args__ = (
        UniqueConstraint("ai_request_id", "attempt_number", name="uq_ai_attempt_req_num"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    ai_request_id: Mapped[str] = mapped_column(ForeignKey("ai_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), default="queued", nullable=False
    )  # queued | running | failed | waiting_for_review | rejected | cancelled | superseded
    demo_scenario: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    proposed_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    request: Mapped["AIRequest"] = relationship(back_populates="attempts")
