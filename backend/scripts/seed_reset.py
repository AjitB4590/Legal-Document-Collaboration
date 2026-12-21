from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import shutil
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.crypto import ENCRYPTION_ALG, sha256_bytes, store_encrypted_blob  # noqa: E402
from app.database import Base, SessionLocal, atomic_write_transaction, engine, init_db  # noqa: E402
from app.docx_io import parse_docx_to_content_json  # noqa: E402
from app.review_extractor import extract_review_findings_for_matter  # noqa: E402
from app.models import (  # noqa: E402
    AIServicePolicy,
    AuditLog,
    CaseContext,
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
from app.security import hash_password  # noqa: E402

# Source document titles & whether each starts as an editable draft with a main branch.
SOURCE_METADATA: dict[str, tuple[str, str]] = {
    "01_acquisition_agreement_v1.docx": ("Sahyadri acquisition agreement", "editable"),
    "02_commercial_terms.pdf": ("Sahyadri commercial terms", "source"),
    "03_bilingual_client_note.docx": ("Sahyadri English/Hindi client note", "editable"),
    "04_due_diligence_note.pdf": ("Sahyadri document review note", "source"),
    "05_requested_amendments.docx": ("Sahyadri requested amendments", "source"),
    "06_closing_checklist.pdf": ("Sahyadri closing checklist", "source"),
    "07_acquisition_agreement_v2.docx": ("Sahyadri acquisition agreement", "editable"),
    "08_aravali_restricted_dispute.pdf": ("Aravali restricted dispute brief", "source"),
    "09_malabar_supplier_agreement.docx": ("Malabar supplier agreement", "editable"),
}

DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def _stable_block_id(source_code: str, index: int, text: str) -> str:
    """Generate a deterministic UUID5 block ID for initial seeded paragraphs."""
    seed = f"{source_code}:{index}:{text[:80]}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


def _extract_docx_blocks(raw_bytes: bytes, source_code: str) -> tuple[dict, str]:
    """Parse DOCX into schema_version=2 blocks preserving bold, italic, lists, Hindi, and block_ids."""
    return parse_docx_to_content_json(raw_bytes, seed_prefix=source_code)


def _extract_pdf_text(raw_bytes: bytes) -> str:
    """Extract searchable plain text from a PDF using pdfplumber (or pypdf fallback)."""
    from io import BytesIO

    try:
        import pdfplumber

        with pdfplumber.open(BytesIO(raw_bytes)) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
        return "\n\n".join(p.strip() for p in pages if p.strip())
    except ImportError:
        pass
    except Exception:
        return ""

    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(raw_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(p.strip() for p in pages if p.strip())
    except Exception:
        return ""


def _guess_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if suffix == ".pdf":
        return "application/pdf"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _clear_encrypted_storage() -> None:
    settings = get_settings()
    enc_dir = settings.encrypted_files_path
    if enc_dir.exists():
        shutil.rmtree(enc_dir)
    enc_dir.mkdir(parents=True, exist_ok=True)


def reset_and_seed(include_v2: bool = False) -> dict[str, int]:
    """Drop all tables, wipe encrypted blobs, recreate schema, and seed from sample_data/."""
    import app.models  # noqa: F401

    engine.dispose()
    Base.metadata.drop_all(bind=engine)
    _clear_encrypted_storage()
    init_db()
    return seed_initial_data(include_v2=include_v2, force=True)


def seed_initial_data(include_v2: bool = False, force: bool = False) -> dict[str, int]:
    """
    Populate starting firms, clients, matters, users, memberships, AI policies,
    and encrypted source documents from sample_data/.

    By default, holds back 07_acquisition_agreement_v2.docx (source_revision=2)
    so it can be imported later during the Task 02 source-replacement check.
    """
    settings = get_settings()
    sample_dir = settings.sample_data_path
    seed_file = sample_dir / "seed_data.json"
    manifest_file = sample_dir / "source_manifest.json"

    if not seed_file.exists() or not manifest_file.exists():
        raise FileNotFoundError(f"Expected seed_data.json and source_manifest.json under {sample_dir}")

    init_db()

    with SessionLocal() as db:
        existing_firm = db.scalar(select(Firm.id).limit(1))
        if existing_firm is not None and not force:
            print("Database already contains data. Use --reset to restore clean starting state.")
            return {"skipped": 1}

        seed_payload = json.loads(seed_file.read_text(encoding="utf-8"))
        manifest_payload = json.loads(manifest_file.read_text(encoding="utf-8"))

        default_password_hash = hash_password(settings.seed_default_password)
        counts: dict[str, int] = {
            "firms": 0,
            "clients": 0,
            "matters": 0,
            "users": 0,
            "memberships": 0,
            "documents": 0,
            "source_file_revisions": 0,
            "branches": 0,
            "revisions": 0,
            "ai_policies": 0,
        }

        with atomic_write_transaction(db):
            firms_by_code: dict[str, Firm] = {}
            for item in seed_payload["firms"]:
                firm = Firm(code=item["id"], name=item["name"])
                db.add(firm)
                firms_by_code[item["id"]] = firm
                counts["firms"] += 1
            db.flush()

            clients_by_code: dict[str, Client] = {}
            for item in seed_payload["clients"]:
                client = Client(
                    code=item["id"],
                    firm_id=firms_by_code[item["firm_id"]].id,
                    name=item["name"],
                )
                db.add(client)
                clients_by_code[item["id"]] = client
                counts["clients"] += 1
            db.flush()

            matters_by_code: dict[str, Matter] = {}
            for item in seed_payload["matters"]:
                matter = Matter(
                    code=item["id"],
                    firm_id=firms_by_code[item["firm_id"]].id,
                    client_id=clients_by_code[item["client_id"]].id,
                    name=item["name"],
                    is_restricted=("RESTRICTED" in item["id"].upper()),
                )
                db.add(matter)
                matters_by_code[item["id"]] = matter
                counts["matters"] += 1
            db.flush()

            users_by_code: dict[str, User] = {}
            for item in seed_payload["users"]:
                user = User(
                    code=item["id"],
                    firm_id=firms_by_code[item["firm_id"]].id,
                    name=item["name"],
                    email=item["email"].lower(),
                    password_hash=default_password_hash,
                    firm_role=item["role"],
                    is_active=True,
                )
                db.add(user)
                users_by_code[item["id"]] = user
                counts["users"] += 1
            db.flush()

            for item in seed_payload["matter_memberships"]:
                membership = MatterMembership(
                    user_id=users_by_code[item["user_id"]].id,
                    matter_id=matters_by_code[item["matter_id"]].id,
                    role=item["role"],
                    status="active",
                    access_version=1,
                )
                db.add(membership)
                counts["memberships"] += 1

            # Default safe AI egress policy per matter: demo_local allowed, external_llm blocked.
            for matter in matters_by_code.values():
                db.add(
                    AIServicePolicy(
                        matter_id=matter.id,
                        service_key="demo_local",
                        is_allowed=True,
                        allow_case_context=True,
                    )
                )
                db.add(
                    AIServicePolicy(
                        matter_id=matter.id,
                        service_key="external_llm",
                        is_allowed=False,
                        allow_case_context=False,
                    )
                )
                counts["ai_policies"] += 2
            db.flush()

            # Import encrypted source files from source_manifest.json.
            docs_by_source_code: dict[str, Document] = {}
            revs_by_source_key: dict[tuple[str, int], SourceFileRevision] = {}

            for entry in manifest_payload["logical_source_revisions"]:
                source_code = entry["source_id"]
                rev_num = int(entry["source_revision"])
                replaces_rev_num = entry.get("replaces_source_revision")
                matter = matters_by_code[entry["matter_id"]]
                firm = firms_by_code[entry["firm_id"]]

                if source_code == "SRC-AGREEMENT" and rev_num >= 2 and not include_v2:
                    # Keep 07_acquisition_agreement_v2.docx unimported for the Task 02 check.
                    continue

                file_entry = entry["files"][0]
                file_path = sample_dir / file_entry["path"]
                expected_hash = file_entry["sha256"]
                raw_bytes = file_path.read_bytes()
                actual_hash = sha256_bytes(raw_bytes)
                if actual_hash != expected_hash:
                    raise ValueError(
                        f"Integrity check failed for {file_entry['path']}: "
                        f"expected {expected_hash}, got {actual_hash}"
                    )

                title, doc_kind = SOURCE_METADATA.get(file_path.name, (file_path.stem, "source"))
                mime_type = _guess_mime_type(file_path)

                storage_relpath, stored_hash, size_bytes = store_encrypted_blob(raw_bytes, matter.code)

                doc = docs_by_source_code.get(source_code)
                if doc is None:
                    doc = Document(
                        firm_id=firm.id,
                        matter_id=matter.id,
                        source_code=source_code,
                        title=title,
                        doc_kind=doc_kind,
                        mime_type=mime_type,
                    )
                    db.add(doc)
                    db.flush()
                    docs_by_source_code[source_code] = doc
                    counts["documents"] += 1

                replaces_id = None
                if replaces_rev_num is not None:
                    prev = revs_by_source_key.get((source_code, int(replaces_rev_num)))
                    if prev is not None:
                        replaces_id = prev.id
                        prev.is_archived = True

                structured_json: dict | None = None
                extracted_text = ""
                if file_path.suffix.lower() == ".docx":
                    structured_json, extracted_text = _extract_docx_blocks(raw_bytes, f"{source_code}-v{rev_num}")
                elif file_path.suffix.lower() == ".pdf":
                    extracted_text = _extract_pdf_text(raw_bytes)

                src_rev = SourceFileRevision(
                    document_id=doc.id,
                    matter_id=matter.id,
                    source_code=source_code,
                    revision_number=rev_num,
                    replaces_revision_id=replaces_id,
                    original_filename=file_path.name,
                    mime_type=mime_type,
                    size_bytes=size_bytes,
                    sha256_hash=stored_hash,
                    storage_relpath=storage_relpath,
                    encryption_alg=ENCRYPTION_ALG,
                    extracted_text=extracted_text,
                    is_archived=False,
                    is_unavailable=False,
                )
                db.add(src_rev)
                db.flush()
                revs_by_source_key[(source_code, rev_num)] = src_rev
                doc.current_source_revision_id = src_rev.id
                counts["source_file_revisions"] += 1

                # Create an initial 'main' branch and immutable v1 revision for editable DOCX docs.
                if doc_kind == "editable" and rev_num == 1 and structured_json is not None:
                    branch = DocumentBranch(
                        document_id=doc.id,
                        matter_id=matter.id,
                        name="main",
                        is_default=True,
                        status="active",
                    )
                    db.add(branch)
                    db.flush()

                    canonical = json.dumps(structured_json, sort_keys=True, ensure_ascii=False).encode("utf-8")
                    content_sha = hashlib.sha256(canonical).hexdigest()

                    draft_rev = DocumentRevision(
                        document_id=doc.id,
                        branch_id=branch.id,
                        matter_id=matter.id,
                        version_number=1,
                        parent_revision_id=None,
                        source_file_revision_id=src_rev.id,
                        change_note=f"Initial draft imported from {file_path.name}",
                        content_json=structured_json,
                        plain_text=extracted_text,
                        content_sha256=content_sha,
                        origin="seed",
                    )
                    db.add(draft_rev)
                    db.flush()

                    branch.base_revision_id = draft_rev.id
                    branch.head_revision_id = draft_rev.id
                    doc.default_branch_id = branch.id
                    counts["branches"] += 1
                    counts["revisions"] += 1

            # Extract initial V1-pinned Review Table findings for Sahyadri (A-ACQ-001).
            sahyadri_matter = matters_by_code.get("A-ACQ-001")
            if sahyadri_matter is not None:
                extract_review_findings_for_matter(
                    db,
                    sahyadri_matter.id,
                    only_initial_revisions=True,
                )
                amendments_rev = revs_by_source_key.get(("SRC-AMENDMENTS", 1))
                maya_user = users_by_code.get("A-PARTNER")
                db.add(
                    CaseContext(
                        matter_id=sahyadri_matter.id,
                        source_file_revision_id=amendments_rev.id if amendments_rev else None,
                        title="Client drafting instruction — preserve confidentiality",
                        content=(
                            "Keep the confidentiality clause intact, avoid changing liability amounts "
                            "without partner approval, and ask before adding a notice period."
                        ),
                        version=1,
                        is_deleted=False,
                        created_by_id=maya_user.id if maya_user else None,
                        updated_by_id=maya_user.id if maya_user else None,
                    )
                )

            # Attributable audit entry (no sensitive document text or secrets).
            db.add(
                AuditLog(
                    action="system.seeded",
                    entity_type="workspace",
                    entity_id="initial",
                    metadata_json={
                        "include_v2": include_v2,
                        "counts": counts,
                    },
                )
            )

        print("Seed completed successfully:", json.dumps(counts, indent=2))
        return counts


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed or reset the local Legal Document Collaboration Platform database."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Drop all tables, clear encrypted blobs, and reseed from sample_data/.",
    )
    parser.add_argument(
        "--include-v2",
        action="store_true",
        help="Also import 07_acquisition_agreement_v2.docx (held back by default for Task 02 checks).",
    )
    args = parser.parse_args()

    if args.reset:
        reset_and_seed(include_v2=args.include_v2)
    else:
        seed_initial_data(include_v2=args.include_v2)


if __name__ == "__main__":
    main()
