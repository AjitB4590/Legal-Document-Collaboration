from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.crypto import decrypt_bytes, encrypt_bytes, read_encrypted_blob  # noqa: E402
from app.database import SessionLocal, engine, get_sqlite_pragmas  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    AIServicePolicy,
    Client,
    Document,
    DocumentBranch,
    DocumentRevision,
    Firm,
    Matter,
    MatterMembership,
    SourceFileRevision,
    User,
)
from app.security import hash_password, verify_password  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

EXPECTED_TABLES = {
    "firms",
    "clients",
    "matters",
    "users",
    "matter_memberships",
    "sessions",
    "invitations",
    "folders",
    "documents",
    "source_file_revisions",
    "audit_logs",
    "document_branches",
    "document_revisions",
    "comments",
    "review_findings",
    "review_finding_sources",
    "idempotency_keys",
    "edit_conflicts",
    "review_requests",
    "merge_previews",
    "approvals",
    "merge_commits",
    "case_contexts",
    "ai_service_policies",
    "ai_requests",
    "ai_attempts",
}


def test_schema_contains_all_26_tables() -> None:
    reset_and_seed(include_v2=False)
    inspector = inspect(engine)
    actual_tables = set(inspector.get_table_names())
    assert EXPECTED_TABLES.issubset(actual_tables), (
        f"Missing tables: {sorted(EXPECTED_TABLES - actual_tables)}"
    )


def test_sqlite_durability_pragmas() -> None:
    with SessionLocal() as db:
        pragmas = get_sqlite_pragmas(db)
    assert pragmas["dialect"] == "sqlite"
    assert pragmas["foreign_keys"] == 1
    assert str(pragmas["journal_mode"]).lower() == "wal"
    assert pragmas["synchronous"] == 2  # FULL


def test_seed_reset_counts_and_v2_held_back() -> None:
    counts = reset_and_seed(include_v2=False)
    assert counts["firms"] == 2
    assert counts["clients"] == 3
    assert counts["matters"] == 3
    assert counts["users"] == 5
    assert counts["memberships"] == 7
    assert counts["source_file_revisions"] == 8  # V2 held back for Task 02 check
    assert counts["documents"] == 8
    assert counts["branches"] == 3  # 01_agreement, 03_bilingual, 09_malabar
    assert counts["revisions"] == 3
    assert counts["ai_policies"] == 6  # 2 policies per matter

    with SessionLocal() as db:
        filenames = set(db.scalars(select(SourceFileRevision.original_filename)).all())
        assert "07_acquisition_agreement_v2.docx" not in filenames
        assert "01_acquisition_agreement_v1.docx" in filenames
        assert "08_aravali_restricted_dispute.pdf" in filenames
        assert "09_malabar_supplier_agreement.docx" in filenames

        # Verify encrypted blob decrypts and does NOT store plaintext on disk.
        sahyadri_rev = db.scalar(
            select(SourceFileRevision).where(
                SourceFileRevision.original_filename == "03_bilingual_client_note.docx"
            )
        )
        assert sahyadri_rev is not None
        plaintext = read_encrypted_blob(sahyadri_rev.storage_relpath)
        assert len(plaintext) == sahyadri_rev.size_bytes

        # Confirm bilingual Hindi text survived initial draft extraction.
        bilingual_doc = db.scalar(
            select(Document).where(Document.source_code == "SRC-CLIENT-NOTE")
        )
        assert bilingual_doc is not None
        draft_rev = db.scalar(
            select(DocumentRevision).where(DocumentRevision.document_id == bilingual_doc.id)
        )
        assert draft_rev is not None
        assert "सूचना की अवधि अभी तय नहीं हुई है।" in draft_rev.plain_text

        # Confirm PDF searchable text was extracted cleanly.
        aravali_rev = db.scalar(
            select(SourceFileRevision).where(
                SourceFileRevision.original_filename == "08_aravali_restricted_dispute.pdf"
            )
        )
        assert aravali_rev is not None
        assert "ARAVALI-PRIVATE-7421" in (aravali_rev.extracted_text or "")

        # Confirm default AI egress policy blocks external LLM.
        external_policies = db.scalars(
            select(AIServicePolicy).where(AIServicePolicy.service_key == "external_llm")
        ).all()
        assert len(external_policies) == 3
        assert all(not p.is_allowed for p in external_policies)


def test_seed_reset_is_repeatable() -> None:
    first = reset_and_seed(include_v2=False)
    second = reset_and_seed(include_v2=False)
    assert first == second


def test_crypto_and_password_helpers() -> None:
    sample = "Confidential / गोपनीयता — INR 3,000,000".encode("utf-8")
    token = encrypt_bytes(sample)
    assert b"Confidential" not in token
    assert decrypt_bytes(token) == sample

    pw_hash = hash_password("LocalDemo!2026")
    assert pw_hash != "LocalDemo!2026"
    assert verify_password("LocalDemo!2026", pw_hash)
    assert not verify_password("wrong-password", pw_hash)


def test_health_and_meta_status_endpoints() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    h_data = health.json()
    assert h_data["status"] == "ok"
    assert h_data["ai_demo_mode"] is True
    assert h_data["database"]["foreign_keys"] == 1

    meta = client.get("/api/meta/status")
    assert meta.status_code == 200
    m_text = meta.text
    # Ensure aggregate status endpoint leaks no private identifiers or markers.
    assert "ARAVALI-PRIVATE-7421" not in m_text
    assert "MALABAR-PRIVATE-3902" not in m_text
    assert "Aravali" not in m_text
    assert "Malabar" not in m_text

    counts = meta.json()["counts"]
    assert counts["firms"] == 2
    assert counts["matters"] == 3
    assert counts["users"] == 5
    assert counts["source_file_revisions"] == 8
