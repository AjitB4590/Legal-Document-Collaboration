from __future__ import annotations

import copy
import sys
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal  # noqa: E402
from app.docx_io import parse_docx_to_content_json  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Document, DocumentRevision, Matter, SourceFileRevision  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"


def _login(client: TestClient, email: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": DEMO_PW})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _doc_id_by_source(source_code: str) -> str:
    with SessionLocal() as db:
        doc = db.scalar(select(Document).where(Document.source_code == source_code))
        assert doc is not None
        return doc.id


def _matter_id_by_code(code: str) -> str:
    with SessionLocal() as db:
        m = db.scalar(select(Matter).where(Matter.code == code))
        assert m is not None
        return m.id


def test_bilingual_docx_import_edit_export_roundtrip() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun = _login(client, "arjun@mehtarao.example")

    bilingual_id = _doc_id_by_source("SRC-CLIENT-NOTE")
    state = client.get(f"/api/documents/{bilingual_id}/editor", headers=_auth(arjun))
    assert state.status_code == 200
    payload = state.json()
    content = copy.deepcopy(payload["revision"]["content_json"])
    v1_sha = payload["revision"]["content_sha256"]
    branch_id = payload["branch"]["id"]

    # Verify imported blocks preserve Hindi, bold, italic, bullet & numbered items.
    blocks = content["blocks"]
    types = {b["type"] for b in blocks}
    assert "heading" in types
    assert "bullet_item" in types
    assert "numbered_item" in types

    all_marks = {m for b in blocks for r in b.get("runs", []) for m in r.get("marks", [])}
    assert "bold" in all_marks
    assert "italic" in all_marks
    assert any("सूचना की अवधि अभी तय नहीं हुई है।" in b["text"] for b in blocks)

    # Make a small edit (append one line) and save as immutable v2.
    added_note = "Edited check: कृपया गोपनीयता बनाए रखें।"
    blocks.append(
        {
            "block_id": "edited-check-block-001",
            "type": "paragraph",
            "style": "Normal",
            "text": added_note,
            "runs": [{"text": added_note, "marks": []}],
        }
    )
    saved = client.post(
        f"/api/documents/{bilingual_id}/revisions",
        json={"branch_id": branch_id, "content_json": content, "change_note": "Round-trip check edit"},
        headers=_auth(arjun),
    )
    assert saved.status_code == 201
    assert saved.json()["revision"]["version_number"] == 2

    # Confirm v1 stayed completely immutable in DB.
    with SessionLocal() as db:
        v1 = db.scalar(
            select(DocumentRevision).where(
                DocumentRevision.document_id == bilingual_id,
                DocumentRevision.version_number == 1,
            )
        )
        assert v1 is not None
        assert v1.content_sha256 == v1_sha
        assert added_note not in v1.plain_text

    # Export v2 DOCX and re-parse it to verify formatting & Hindi survived.
    exp = client.get(
        f"/api/documents/{bilingual_id}/export/docx?branch_id={branch_id}",
        headers=_auth(arjun),
    )
    assert exp.status_code == 200
    assert "wordprocessingml.document" in exp.headers.get("content-type", "")
    assert "no-store" in exp.headers.get("cache-control", "")

    reparsed, reparsed_plain = parse_docx_to_content_json(exp.content)
    r_blocks = reparsed["blocks"]
    r_types = {b["type"] for b in r_blocks}
    r_marks = {m for b in r_blocks for r in b.get("runs", []) for m in r.get("marks", [])}

    assert "heading" in r_types
    assert "bullet_item" in r_types
    assert "numbered_item" in r_types
    assert "bold" in r_marks
    assert "italic" in r_marks
    assert "सूचना की अवधि अभी तय नहीं हुई है।" in reparsed_plain
    assert "Confidentiality / गोपनीयता" in reparsed_plain
    assert added_note in reparsed_plain


def test_stable_block_ids_and_comment_move_delete_unresolved() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun = _login(client, "arjun@mehtarao.example")
    kabir = _login(client, "kabir@reviewer.example")

    agr_id = _doc_id_by_source("SRC-AGREEMENT")
    state = client.get(f"/api/documents/{agr_id}/editor", headers=_auth(kabir)).json()
    branch_id = state["branch"]["id"]
    content = copy.deepcopy(state["revision"]["content_json"])

    # Kabir (reviewer) CANNOT edit the agreement (403).
    assert client.post(
        f"/api/documents/{agr_id}/revisions",
        json={"branch_id": branch_id, "content_json": content, "change_note": "blocked"},
        headers=_auth(kabir),
    ).status_code == 403

    # Kabir comments on clause 2 (liability cap) using its stable block_id.
    liab_block = next(b for b in content["blocks"] if "INR 3,000,000" in b["text"])
    c_res = client.post(
        f"/api/documents/{agr_id}/comments",
        json={
            "branch_id": branch_id,
            "anchor_block_id": liab_block["block_id"],
            "anchor_quote": "INR 3,000,000",
            "body": "Commercial terms propose INR 5,000,000. Please confirm.",
        },
        headers=_auth(kabir),
    )
    assert c_res.status_code == 201
    comment_id = c_res.json()["id"]
    assert c_res.json()["anchor_status"] == "anchored"

    # Resolve and reopen works for Kabir.
    assert client.patch(f"/api/comments/{comment_id}", json={"action": "resolve"}, headers=_auth(kabir)).json()["status"] == "resolved"
    assert client.patch(f"/api/comments/{comment_id}", json={"action": "reopen"}, headers=_auth(kabir)).json()["status"] == "open"

    # Move the commented block to the end (keeping exact same block_id).
    moved_blocks = [b for b in content["blocks"] if b["block_id"] != liab_block["block_id"]]
    moved_blocks.append(liab_block)
    moved_content = {"schema_version": 2, "blocks": moved_blocks}
    r_move = client.post(
        f"/api/documents/{agr_id}/revisions",
        json={"branch_id": branch_id, "content_json": moved_content, "change_note": "Moved liability clause"},
        headers=_auth(arjun),
    )
    assert r_move.status_code == 201
    c_after_move = next(c for c in r_move.json()["comments"] if c["id"] == comment_id)
    assert c_after_move["anchor_status"] == "moved"
    assert c_after_move["anchor_block_id"] == liab_block["block_id"]

    # Delete the commented paragraph -> comment MUST remain preserved & marked unresolved!
    deleted_blocks = [b for b in moved_blocks if b["block_id"] != liab_block["block_id"]]
    r_del = client.post(
        f"/api/documents/{agr_id}/revisions",
        json={
            "branch_id": branch_id,
            "content_json": {"schema_version": 2, "blocks": deleted_blocks},
            "change_note": "Deleted liability clause",
        },
        headers=_auth(arjun),
    )
    assert r_del.status_code == 201
    c_after_del = next(c for c in r_del.json()["comments"] if c["id"] == comment_id)
    assert c_after_del["anchor_status"] == "unresolved"
    assert c_after_del["body"] == "Commercial terms propose INR 5,000,000. Please confirm."


def test_review_table_v1_pins_correction_and_v2_source_replacement() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    maya = _login(client, "maya@mehtarao.example")
    arjun = _login(client, "arjun@mehtarao.example")
    leena = _login(client, "leena@iyermenon.example")

    sahyadri_id = _matter_id_by_code("A-ACQ-001")
    agr_id = _doc_id_by_source("SRC-AGREEMENT")

    # Leena (other firm) is blocked from Sahyadri editor, comments, export, and review table.
    assert client.get(f"/api/matters/{sahyadri_id}/review-table", headers=_auth(leena)).status_code == 404
    assert client.get(f"/api/documents/{agr_id}/editor", headers=_auth(leena)).status_code == 404
    assert client.get(f"/api/documents/{agr_id}/export/docx", headers=_auth(leena)).status_code == 404
    assert client.get(f"/api/documents/{agr_id}/comments", headers=_auth(leena)).status_code == 404

    # Check seeded V1 review table values.
    rt = client.get(f"/api/matters/{sahyadri_id}/review-table", headers=_auth(maya))
    assert rt.status_code == 200
    by_key = {f["field_key"]: f for f in rt.json()["findings"]}

    eff = by_key["effective_date"]
    assert eff["review_status"] == "conflict"
    eff_vals = {s["extracted_value"] for s in eff["sources"]}
    assert "15 June 2027" in eff_vals
    assert "1 July 2027 (proposed)" in eff_vals

    liab = by_key["liability_cap"]
    assert liab["review_status"] == "conflict"
    liab_vals = {s["extracted_value"] for s in liab["sources"]}
    assert "INR 3,000,000" in liab_vals
    assert "INR 5,000,000 (proposed)" in liab_vals
    v1_liab_src_id = next(s["source_file_revision_id"] for s in liab["sources"] if s["extracted_value"] == "INR 3,000,000")

    notice = by_key["notice_period"]
    assert notice["review_status"] == "unknown"
    assert all(s["extracted_value"] is None for s in notice["sources"])
    assert all("0 days" not in (s["display_value"] or "").lower() for s in notice["sources"])

    # Lawyer enters correction INR 4,000,000 -> originals stay visible, NOT partner approved!
    corr = client.patch(
        f"/api/matters/{sahyadri_id}/review-table/{liab['id']}/correction",
        json={"corrected_value": "INR 4,000,000", "note": "Proposed compromise per client request"},
        headers=_auth(arjun),
    )
    assert corr.status_code == 200
    assert corr.json()["lawyer_corrected_value"] == "INR 4,000,000"
    assert corr.json()["is_partner_approved"] is False
    assert {s["extracted_value"] for s in corr.json()["sources"]} == {"INR 3,000,000", "INR 5,000,000 (proposed)"}

    # Upload 07_acquisition_agreement_v2.docx ONLY for source-replacement test.
    v2_path = REPO_ROOT / "sample_data" / "sources" / "07_acquisition_agreement_v2.docx"
    v2_bytes = v2_path.read_bytes()
    rep = client.post(
        f"/api/documents/{agr_id}/source-revisions/upload",
        files={
            "file": (
                "07_acquisition_agreement_v2.docx",
                BytesIO(v2_bytes),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"add_to_review_table": "true"},
        headers=_auth(maya),
    )
    assert rep.status_code == 201, rep.text
    assert rep.json()["revision_number"] == 2
    assert rep.json()["replaces_revision_id"] == v1_liab_src_id

    # Verify V1 original bytes are STILL intact & accessible via pinned revision_id!
    v1_prev = client.get(f"/api/documents/{agr_id}/preview?revision_id={v1_liab_src_id}", headers=_auth(maya))
    assert v1_prev.status_code == 200
    assert v1_prev.json()["status_label"] == "Older version"
    assert "INR 3,000,000" in v1_prev.json()["extracted_text"]

    # Verify V1 Review Table pin was NOT redirected to V2, AND V2 is appended separately!
    rt2 = client.get(f"/api/matters/{sahyadri_id}/review-table", headers=_auth(maya)).json()
    liab2 = next(f for f in rt2["findings"] if f["field_key"] == "liability_cap")
    v1_pin = next(s for s in liab2["sources"] if s["source_file_revision_id"] == v1_liab_src_id)
    assert v1_pin["extracted_value"] == "INR 3,000,000"
    assert v1_pin["source_status"] == "older_version"
    assert v1_pin["source_status_label"] == "Older version"
    v2_pin = next(s for s in liab2["sources"] if s["revision_number"] == 2)
    assert v2_pin["extracted_value"] == "INR 4,000,000"
    assert v2_pin["source_status"] == "current"
    assert liab2["lawyer_corrected_value"] == "INR 4,000,000"
    assert liab2["is_partner_approved"] is False

    # Partner marks V1 unavailable -> status becomes "Source unavailable" & preview returns 404.
    tog = client.post(
        f"/api/source-revisions/{v1_liab_src_id}/availability",
        json={"is_unavailable": True},
        headers=_auth(maya),
    )
    assert tog.status_code == 200
    assert tog.json()["status_label"] == "Source unavailable"
    assert client.get(f"/api/documents/{agr_id}/preview?revision_id={v1_liab_src_id}", headers=_auth(maya)).status_code == 404

    rt3 = client.get(f"/api/matters/{sahyadri_id}/review-table", headers=_auth(maya)).json()
    liab3 = next(f for f in rt3["findings"] if f["field_key"] == "liability_cap")
    v1_pin3 = next(s for s in liab3["sources"] if s["source_file_revision_id"] == v1_liab_src_id)
    assert v1_pin3["source_status_label"] == "Source unavailable"
