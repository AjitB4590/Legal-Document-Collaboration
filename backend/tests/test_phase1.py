from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AuditLog, Document, Invitation, Matter, SourceFileRevision, User  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"


def _login(client: TestClient, email: str, password: str = DEMO_PW) -> tuple[str, dict]:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    data = res.json()
    return data["token"], data["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _doc_id_by_filename(filename: str) -> str:
    with SessionLocal() as db:
        rev = db.scalar(
            select(SourceFileRevision).where(SourceFileRevision.original_filename == filename)
        )
        assert rev is not None, f"Missing seeded file: {filename}"
        return rev.document_id


def _matter_id_by_code(code: str) -> str:
    with SessionLocal() as db:
        matter = db.scalar(select(Matter).where(Matter.code == code))
        assert matter is not None, f"Missing matter: {code}"
        return matter.id


def test_login_logout_and_session_invalidation() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    bad = client.post("/api/auth/login", json={"email": "maya@mehtarao.example", "password": "wrong"})
    assert bad.status_code == 401

    no_auth = client.get("/api/workspace")
    assert no_auth.status_code == 401

    token, user = _login(client, "maya@mehtarao.example")
    assert user["name"] == "Maya Sen"

    me = client.get("/api/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["email"] == "maya@mehtarao.example"

    out = client.post("/api/auth/logout", headers=_auth(token))
    assert out.status_code == 200

    # Old token MUST be rejected immediately after logout.
    after = client.get("/api/auth/me", headers=_auth(token))
    assert after.status_code == 401


def test_cross_firm_and_restricted_case_isolation() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    arjun, _ = _login(client, "arjun@mehtarao.example")
    nisha, _ = _login(client, "nisha@mehtarao.example")
    kabir, _ = _login(client, "kabir@reviewer.example")
    leena, _ = _login(client, "leena@iyermenon.example")

    sahyadri_id = _matter_id_by_code("A-ACQ-001")
    aravali_id = _matter_id_by_code("A-RESTRICTED-002")
    malabar_id = _matter_id_by_code("B-MATTER-001")

    sahyadri_doc = _doc_id_by_filename("01_acquisition_agreement_v1.docx")
    aravali_doc = _doc_id_by_filename("08_aravali_restricted_dispute.pdf")
    malabar_doc = _doc_id_by_filename("09_malabar_supplier_agreement.docx")

    # ALLOWED READS
    assert client.get(f"/api/documents/{aravali_doc}/preview", headers=_auth(maya)).status_code == 200
    assert client.get(f"/api/documents/{aravali_doc}/preview?raw=true", headers=_auth(maya)).status_code == 200
    assert client.get(f"/api/documents/{aravali_doc}/download", headers=_auth(maya)).status_code == 200
    assert client.get(f"/api/documents/{aravali_doc}/preview", headers=_auth(arjun)).status_code == 200

    malabar_prev = client.get(f"/api/documents/{malabar_doc}/preview", headers=_auth(leena))
    assert malabar_prev.status_code == 200
    assert "MALABAR-PRIVATE-3902" in malabar_prev.json()["extracted_text"]
    assert client.get(f"/api/documents/{malabar_doc}/download", headers=_auth(leena)).status_code == 200

    # BLOCKED: Nisha & Kabir CANNOT access Aravali (by ID, preview, raw PDF, download, matter, search)
    for token in (nisha, kabir):
        for url in (
            f"/api/matters/{aravali_id}",
            f"/api/matters/{aravali_id}/search?q=ARAVALI",
            f"/api/documents/{aravali_doc}",
            f"/api/documents/{aravali_doc}/preview",
            f"/api/documents/{aravali_doc}/preview?raw=true",
            f"/api/documents/{aravali_doc}/download",
        ):
            resp = client.get(url, headers=_auth(token))
            assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}"
            assert "ARAVALI-PRIVATE-7421" not in resp.text
            assert "08_aravali" not in resp.text

        s = client.get("/api/search?q=ARAVALI-PRIVATE-7421", headers=_auth(token))
        assert s.status_code == 200
        assert s.json()["results"] == []

    # BLOCKED: ALL Mehta & Rao users CANNOT access Malabar
    for token in (maya, arjun, nisha, kabir):
        for url in (
            f"/api/matters/{malabar_id}",
            f"/api/matters/{malabar_id}/search?q=MALABAR",
            f"/api/documents/{malabar_doc}",
            f"/api/documents/{malabar_doc}/preview",
            f"/api/documents/{malabar_doc}/download",
        ):
            resp = client.get(url, headers=_auth(token))
            assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}"
            assert "MALABAR-PRIVATE-3902" not in resp.text
            assert "09_malabar" not in resp.text

        s = client.get("/api/search?q=MALABAR-PRIVATE-3902", headers=_auth(token))
        assert s.status_code == 200
        assert s.json()["results"] == []

    # BLOCKED: Leena CANNOT access ANY Sahyadri or Aravali document
    for url in (
        f"/api/matters/{sahyadri_id}",
        f"/api/matters/{aravali_id}",
        f"/api/documents/{sahyadri_doc}",
        f"/api/documents/{sahyadri_doc}/preview",
        f"/api/documents/{sahyadri_doc}/download",
        f"/api/documents/{aravali_doc}/preview",
    ):
        resp = client.get(url, headers=_auth(leena))
        assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}"

    s_leena = client.get("/api/search?q=Sahyadri", headers=_auth(leena))
    assert s_leena.status_code == 200
    assert s_leena.json()["results"] == []


def test_role_permissions_folders_upload_encryption_rename_move() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    nisha, _ = _login(client, "nisha@mehtarao.example")
    kabir, _ = _login(client, "kabir@reviewer.example")
    sahyadri_id = _matter_id_by_code("A-ACQ-001")

    # Reviewer (Kabir) cannot create folders, upload, rename, invite, or manage members.
    assert client.post(
        f"/api/matters/{sahyadri_id}/folders",
        json={"name": "Nope"},
        headers=_auth(kabir),
    ).status_code == 403
    assert client.post(
        f"/api/matters/{sahyadri_id}/invitations",
        json={"email": "x@example.com"},
        headers=_auth(kabir),
    ).status_code == 403

    # Editor (Nisha) cannot invite or manage members.
    assert client.post(
        f"/api/matters/{sahyadri_id}/invitations",
        json={"email": "x@example.com"},
        headers=_auth(nisha),
    ).status_code == 403

    # Nested folders + cycle prevention.
    f1 = client.post(
        f"/api/matters/{sahyadri_id}/folders",
        json={"name": "Due Diligence"},
        headers=_auth(nisha),
    )
    assert f1.status_code == 201
    f1_id = f1.json()["id"]

    f2 = client.post(
        f"/api/matters/{sahyadri_id}/folders",
        json={"name": "Vendor Agreements", "parent_folder_id": f1_id},
        headers=_auth(nisha),
    )
    assert f2.status_code == 201
    f2_id = f2.json()["id"]

    cycle = client.post(
        f"/api/folders/{f1_id}/move",
        json={"parent_folder_id": f2_id},
        headers=_auth(nisha),
    )
    assert cycle.status_code == 400

    # Upload validation: reject bad extension, empty file, and fake PDF.
    bad_ext = client.post(
        f"/api/matters/{sahyadri_id}/documents/upload",
        files={"file": ("malware.exe", b"mz", "application/octet-stream")},
        headers=_auth(nisha),
    )
    assert bad_ext.status_code == 400

    empty_up = client.post(
        f"/api/matters/{sahyadri_id}/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
        headers=_auth(nisha),
    )
    assert empty_up.status_code == 400

    fake_pdf = client.post(
        f"/api/matters/{sahyadri_id}/documents/upload",
        files={"file": ("fake.pdf", b"not actually a pdf", "application/pdf")},
        headers=_auth(nisha),
    )
    assert fake_pdf.status_code == 400

    # Valid encrypted upload + rename + move + search + download integrity check.
    secret_marker = "SECRET-PHASE1-MARKER-9988"
    payload_bytes = f"Confidential client memo: {secret_marker} / गोपनीय".encode("utf-8")
    up = client.post(
        f"/api/matters/{sahyadri_id}/documents/upload",
        files={"file": ("memo.txt", payload_bytes, "text/plain")},
        data={"title": "Initial Memo", "folder_id": f2_id},
        headers=_auth(nisha),
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]

    # Confirm ciphertext on disk does NOT contain plaintext marker.
    with SessionLocal() as db:
        src_rev = db.scalar(
            select(SourceFileRevision).where(SourceFileRevision.document_id == doc_id)
        )
        assert src_rev is not None
        enc_path = get_settings().encrypted_files_path / src_rev.storage_relpath
        raw_disk_bytes = enc_path.read_bytes()
        assert secret_marker.encode("utf-8") not in raw_disk_bytes

    # Rename & move to root folder.
    rn = client.patch(
        f"/api/documents/{doc_id}",
        json={"title": "Renamed Client Memo"},
        headers=_auth(nisha),
    )
    assert rn.status_code == 200
    assert rn.json()["title"] == "Renamed Client Memo"

    mv = client.post(
        f"/api/documents/{doc_id}/move",
        json={"folder_id": None},
        headers=_auth(nisha),
    )
    assert mv.status_code == 200
    assert mv.json()["folder_id"] is None

    # Cross-matter move MUST be rejected.
    aravali_id = _matter_id_by_code("A-RESTRICTED-002")
    arjun, _ = _login(client, "arjun@mehtarao.example")
    aravali_folder = client.post(
        f"/api/matters/{aravali_id}/folders",
        json={"name": "Aravali Private"},
        headers=_auth(arjun),
    ).json()["id"]
    cross_mv = client.post(
        f"/api/documents/{doc_id}/move",
        json={"folder_id": aravali_folder},
        headers=_auth(arjun),
    )
    assert cross_mv.status_code == 400

    # Download returns exact original bytes with no-store cache headers.
    dl = client.get(f"/api/documents/{doc_id}/download", headers=_auth(kabir))
    assert dl.status_code == 200
    assert dl.content == payload_bytes
    assert "no-store" in dl.headers.get("Cache-Control", "")

    # Search finds it inside Sahyadri for Kabir, NOT for Leena.
    assert len(client.get(f"/api/matters/{sahyadri_id}/search?q={secret_marker}", headers=_auth(kabir)).json()["results"]) == 1
    leena, _ = _login(client, "leena@iyermenon.example")
    assert client.get(f"/api/search?q={secret_marker}", headers=_auth(leena)).json()["results"] == []


def test_invitations_single_use_and_expiry() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    sahyadri_id = _matter_id_by_code("A-ACQ-001")
    aravali_id = _matter_id_by_code("A-RESTRICTED-002")

    # 1. Create and accept a single-use invitation.
    inv = client.post(
        f"/api/matters/{sahyadri_id}/invitations",
        json={"email": "outside@specialist.example", "role": "invited_reviewer", "expires_in_minutes": 30},
        headers=_auth(maya),
    )
    assert inv.status_code == 201
    token = inv.json()["token"]

    val = client.get(f"/api/invitations/validate?token={token}")
    assert val.status_code == 200
    assert val.json()["account_exists"] is False

    acc = client.post(
        "/api/invitations/accept",
        json={"token": token, "name": "Priya Outside", "password": "OutsideUser!1"},
    )
    assert acc.status_code == 200

    # Reusing the same token MUST fail (single-use).
    reuse = client.post(
        "/api/invitations/accept",
        json={"token": token, "name": "Attacker", "password": "AttackerUser!1"},
    )
    assert reuse.status_code == 410
    assert client.get(f"/api/invitations/validate?token={token}").status_code == 410

    # Newly invited user can read Sahyadri ONLY, never Aravali.
    priya, _ = _login(client, "outside@specialist.example", "OutsideUser!1")
    ws = client.get("/api/workspace", headers=_auth(priya)).json()
    assert [m["code"] for m in ws["matters"]] == ["A-ACQ-001"]
    assert client.get(f"/api/matters/{aravali_id}", headers=_auth(priya)).status_code == 404

    # 2. Expired invitation MUST fail.
    inv2 = client.post(
        f"/api/matters/{sahyadri_id}/invitations",
        json={"email": "late@specialist.example", "role": "invited_reviewer", "expires_in_minutes": 5},
        headers=_auth(maya),
    )
    token2 = inv2.json()["token"]
    inv2_id = inv2.json()["id"]
    with SessionLocal() as db:
        row = db.get(Invitation, inv2_id)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    assert client.get(f"/api/invitations/validate?token={token2}").status_code == 410
    assert client.post(
        "/api/invitations/accept",
        json={"token": token2, "name": "Late User", "password": "LateUser!1"},
    ).status_code == 410


def test_immediate_access_revocation_and_audit_safety() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    nisha, nisha_user = _login(client, "nisha@mehtarao.example")
    sahyadri_id = _matter_id_by_code("A-ACQ-001")
    sahyadri_doc = _doc_id_by_filename("01_acquisition_agreement_v1.docx")

    # Confirm Nisha has access before revocation.
    assert client.get(f"/api/documents/{sahyadri_doc}/preview", headers=_auth(nisha)).status_code == 200

    # Maya changes Nisha's role first, then revokes access immediately.
    role_chg = client.patch(
        f"/api/matters/{sahyadri_id}/members/{nisha_user['id']}",
        json={"role": "invited_reviewer"},
        headers=_auth(maya),
    )
    assert role_chg.status_code == 200
    assert role_chg.json()["role"] == "invited_reviewer"
    assert client.post(
        f"/api/matters/{sahyadri_id}/folders",
        json={"name": "Blocked After Demotion"},
        headers=_auth(nisha),
    ).status_code == 403

    rev = client.delete(
        f"/api/matters/{sahyadri_id}/members/{nisha_user['id']}",
        headers=_auth(maya),
    )
    assert rev.status_code == 200
    assert rev.json()["status"] == "revoked"

    # Nisha's EXISTING token MUST be blocked everywhere immediately.
    assert client.get(f"/api/matters/{sahyadri_id}", headers=_auth(nisha)).status_code == 404
    assert client.get(f"/api/documents/{sahyadri_doc}/preview", headers=_auth(nisha)).status_code == 404
    assert client.get(f"/api/documents/{sahyadri_doc}/download", headers=_auth(nisha)).status_code == 404
    assert client.get(f"/api/matters/{sahyadri_id}/search?q=liability", headers=_auth(nisha)).status_code == 404
    assert client.get(f"/api/matters/{sahyadri_id}/events", headers=_auth(nisha)).status_code == 404
    assert client.get("/api/search?q=liability", headers=_auth(nisha)).json()["results"] == []
    assert client.get("/api/workspace", headers=_auth(nisha)).json()["matters"] == []

    # Maya cannot revoke herself (last active partner).
    with SessionLocal() as db:
        maya_id = db.scalar(select(User.id).where(User.email == "maya@mehtarao.example"))
    last_partner = client.delete(
        f"/api/matters/{sahyadri_id}/members/{maya_id}",
        headers=_auth(maya),
    )
    assert last_partner.status_code == 400

    # Verify audit logs contain NO secrets or sensitive document markers.
    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog)).all()
        blob = json.dumps([l.metadata_json for l in logs])
        assert DEMO_PW not in blob
        assert "ARAVALI-PRIVATE-7421" not in blob
        assert "MALABAR-PRIVATE-3902" not in blob
        assert "LocalDemo" not in blob
        assert any(l.action == "membership.revoked" for l in logs)

    # Confirm V2 is still NOT imported!
    with SessionLocal() as db:
        all_names = set(db.scalars(select(SourceFileRevision.original_filename)).all())
        assert "07_acquisition_agreement_v2.docx" not in all_names
