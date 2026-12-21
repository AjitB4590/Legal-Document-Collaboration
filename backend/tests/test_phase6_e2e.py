from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Approval,
    Comment,
    Document,
    DocumentBranch,
    DocumentRevision,
    Matter,
    MergeCommit,
    SourceFileRevision,
)
from app.routers import versioning as versioning_router  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"
SAMPLE_SELECTION = "The Seller’s aggregate liability under this agreement shall not exceed INR 3,000,000."


def _login(client: TestClient, email: str) -> tuple[str, dict]:
    res = client.post("/api/auth/login", json={"email": email, "password": DEMO_PW})
    assert res.status_code == 200, res.text
    d = res.json()
    return d["token"], d["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_all_protected_endpoints_require_auth() -> None:
    public_allowed = {
        ("GET", "/api/health"),
        ("GET", "/api/meta/status"),
        ("POST", "/api/auth/login"),
        ("GET", "/api/invitations/validate"),
        ("POST", "/api/invitations/accept"),
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/redoc"),
    }
    client = TestClient(app)
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        for method in sorted(methods):
            if method in ("HEAD", "OPTIONS") or (method, path) in public_allowed:
                continue
            sample_path = re.sub(r"\{[^}]+\}", "nonexistent-id", path)
            resp = client.request(method, sample_path, json={} if method in ("POST", "PATCH", "PUT") else None)
            assert resp.status_code == 401, f"{method} {path} returned {resp.status_code} without auth"


def test_connected_end_to_end_workflow_page_12() -> None:
    """
    Exact 5-step Connected Check from page 12 of Workspace_Assignment.pdf:
      1. Repository & live editing (Arjun & Nisha edit; Leena blocked)
      2. Separate drafts & Kabir anchored comment
      3. Resolve conflict, Maya approves, branch changed, old approval rejected, fresh approval & merge
      4. Late AI reply blocked after version change; Nisha offline + revoke + reconnect blocked
      5. Backend restart durability + mid-merge crash rollback intact check
    """
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    arjun, _ = _login(client, "arjun@mehtarao.example")
    nisha, nisha_user = _login(client, "nisha@mehtarao.example")
    kabir, _ = _login(client, "kabir@reviewer.example")
    leena, _ = _login(client, "leena@iyermenon.example")

    with SessionLocal() as db:
        sahyadri = db.scalar(select(Matter).where(Matter.code == "A-ACQ-001"))
        agr_doc = db.scalar(select(Document).where(Document.source_code == "SRC-AGREEMENT"))
        assert sahyadri is not None and agr_doc is not None and agr_doc.default_branch_id is not None
        main_br = db.get(DocumentBranch, agr_doc.default_branch_id)
        assert main_br is not None and main_br.head_revision_id is not None
        sahyadri_id = sahyadri.id
        doc_id = agr_doc.id
        main_id = main_br.id
        v1_id = main_br.head_revision_id

    # Step 1: Leena blocked from Sahyadri; Arjun & Nisha edit same draft live with WS presence.
    assert client.get(f"/api/documents/{doc_id}/preview", headers=_auth(leena)).status_code == 404
    assert client.get("/api/search?q=Sahyadri", headers=_auth(leena)).json()["results"] == []

    st_v1 = client.get(f"/api/documents/{doc_id}/editor?branch_id={main_id}", headers=_auth(arjun)).json()
    with (
        client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={main_id}&token={arjun}") as ws_a,
        client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={main_id}&token={nisha}") as ws_n,
    ):
        _ = ws_a.receive_json()
        _ = ws_a.receive_json()
        pres = ws_n.receive_json()
        assert {u["name"] for u in pres["users"]} == {"Arjun Rao", "Nisha Verma"}

    # Step 2: Create branches from v1, edit same clause differently, Kabir comments.
    b_a = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "e2e-arjun", "from_revision_id": v1_id},
        headers=_auth(arjun),
    ).json()["id"]
    b_n = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "e2e-nisha", "from_revision_id": v1_id},
        headers=_auth(nisha),
    ).json()["id"]

    st_a = client.get(f"/api/documents/{doc_id}/editor?branch_id={b_a}", headers=_auth(arjun)).json()
    c_a = copy.deepcopy(st_a["revision"]["content_json"])
    blk_a = next(b for b in c_a["blocks"] if "INR 3,000,000" in b["text"])
    blk_a["text"] = blk_a["text"].replace("INR 3,000,000", "INR 4,000,000")
    blk_a["runs"] = [{"text": blk_a["text"], "marks": []}]
    r_a = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": b_a, "operation_id": "e2e-a-1", "base_revision_id": st_a["revision"]["id"], "content_json": c_a},
        headers=_auth(arjun),
    )
    assert r_a.status_code == 201
    a_rev_1 = r_a.json()["revision"]["id"]

    cm = client.post(
        f"/api/documents/{doc_id}/comments",
        json={
            "branch_id": b_a,
            "anchor_block_id": blk_a["block_id"],
            "anchor_quote": "INR 4,000,000",
            "body": "E2E reviewer comment for Maya",
        },
        headers=_auth(kabir),
    )
    assert cm.status_code == 201

    st_n = client.get(f"/api/documents/{doc_id}/editor?branch_id={b_n}", headers=_auth(nisha)).json()
    c_n = copy.deepcopy(st_n["revision"]["content_json"])
    blk_n = next(b for b in c_n["blocks"] if "INR 3,000,000" in b["text"])
    blk_n["text"] = blk_n["text"].replace("INR 3,000,000", "INR 5,000,000")
    blk_n["runs"] = [{"text": blk_n["text"], "marks": []}]
    r_n = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": b_n, "operation_id": "e2e-n-1", "base_revision_id": st_n["revision"]["id"], "content_json": c_n},
        headers=_auth(nisha),
    )
    assert r_n.status_code == 201

    # Step 3: Conflict -> resolve -> Maya approves -> change branch -> reject old approval -> fresh preview/approval -> merge.
    rr_id = client.post(
        f"/api/documents/{doc_id}/review-requests",
        json={"source_branch_id": b_a, "target_branch_id": b_n, "title": "E2E Merge"},
        headers=_auth(arjun),
    ).json()["id"]
    p_unres = client.post(f"/api/review-requests/{rr_id}/preview", json={}, headers=_auth(arjun)).json()
    assert p_unres["latest_preview"]["has_unresolved_conflicts"] is True

    p1 = client.post(
        f"/api/review-requests/{rr_id}/preview",
        json={
            "resolutions": [
                {
                    "block_id": blk_a["block_id"],
                    "choice": "custom",
                    "custom_text": "The Seller’s aggregate liability under this agreement shall not exceed INR 4,500,000.",
                    "reason": "E2E compromise",
                }
            ]
        },
        headers=_auth(arjun),
    ).json()["latest_preview"]
    client.post(f"/api/review-requests/{rr_id}/submit", headers=_auth(arjun))
    assert client.post(
        f"/api/review-requests/{rr_id}/approve",
        json={"merge_preview_id": p1["id"], "expected_combined_sha256": p1["combined_sha256"]},
        headers=_auth(maya),
    ).status_code == 200

    # Change source branch after approval -> old approval MUST fail!
    c_a2 = copy.deepcopy(c_a)
    c_a2["blocks"].append(
        {"block_id": "e2e-added-notice", "type": "paragraph", "style": "Normal", "text": "Notice: 30 calendar days.", "runs": [{"text": "Notice: 30 calendar days.", "marks": []}]}
    )
    client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": b_a, "operation_id": "e2e-a-2", "base_revision_id": a_rev_1, "content_json": c_a2},
        headers=_auth(arjun),
    )
    assert client.post(
        f"/api/review-requests/{rr_id}/merge",
        json={"merge_preview_id": p1["id"], "expected_combined_sha256": p1["combined_sha256"]},
        headers=_auth(arjun),
    ).status_code == 409

    # Fresh preview -> fresh approval -> simulate crash mid-merge -> restart -> merge cleanly!
    p2 = client.post(
        f"/api/review-requests/{rr_id}/preview",
        json={
            "resolutions": [
                {
                    "block_id": blk_a["block_id"],
                    "choice": "custom",
                    "custom_text": "The Seller’s aggregate liability under this agreement shall not exceed INR 4,500,000.",
                    "reason": "Updated E2E compromise",
                }
            ]
        },
        headers=_auth(arjun),
    ).json()["latest_preview"]
    client.post(
        f"/api/review-requests/{rr_id}/approve",
        json={"merge_preview_id": p2["id"], "expected_combined_sha256": p2["combined_sha256"]},
        headers=_auth(maya),
    )

    def _crash() -> None:
        raise RuntimeError("E2E crash before commit")

    versioning_router._MERGE_CRASH_HOOK = _crash
    try:
        try:
            client.post(f"/api/review-requests/{rr_id}/merge", json={"idempotency_key": "e2e-merge-final"}, headers=_auth(arjun))
            raise AssertionError("Expected crash")
        except RuntimeError:
            pass
    finally:
        versioning_router._MERGE_CRASH_HOOK = None

    engine.dispose()
    with SessionLocal() as db:
        assert db.scalar(select(func.count(MergeCommit.id)).where(MergeCommit.review_request_id == rr_id)) == 0

    ok_merge = client.post(
        f"/api/review-requests/{rr_id}/merge",
        json={"idempotency_key": "e2e-merge-final"},
        headers=_auth(arjun),
    )
    assert ok_merge.status_code == 200 and ok_merge.json()["state"] == "Merged"

    # Step 4: Start AI proposal on main, change input version, try applying late answer (blocked).
    ai_req = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": main_id,
            "instruction": "Clarify clause",
            "selected_block_id": blk_a["block_id"],
            "selected_text": SAMPLE_SELECTION,
            "demo_scenario": "DELAYED_RESULT",
        },
        headers=_auth(arjun),
    ).json()
    c_m2 = copy.deepcopy(st_v1["revision"]["content_json"])
    bm = next(b for b in c_m2["blocks"] if "INR 3,000,000" in b["text"])
    bm["text"] = bm["text"].replace("INR 3,000,000", "INR 4,000,000")
    bm["runs"] = [{"text": bm["text"], "marks": []}]
    client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": main_id, "operation_id": "e2e-main-2", "base_revision_id": v1_id, "content_json": c_m2},
        headers=_auth(arjun),
    )
    client.post(
        f"/api/ai-requests/{ai_req['id']}/deliver",
        json={"attempt_id": ai_req["active_attempt_id"]},
        headers=_auth(arjun),
    )
    assert client.post(
        f"/api/ai-requests/{ai_req['id']}/accept",
        json={"attempt_id": ai_req["active_attempt_id"]},
        headers=_auth(arjun),
    ).status_code == 409

    # Nisha offline edit -> Maya revokes access -> Nisha reconnect sync blocked!
    client.delete(f"/api/matters/{sahyadri_id}/members/{nisha_user['id']}", headers=_auth(maya))
    assert client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": main_id, "operation_id": "e2e-nisha-revoked", "base_revision_id": v1_id, "content_json": c_n},
        headers=_auth(nisha),
    ).status_code == 404

    # Step 5: Restart & verify intact history, preserved comment, superseded + approved history.
    engine.dispose()
    with SessionLocal() as db:
        assert db.scalar(select(func.count(MergeCommit.id)).where(MergeCommit.review_request_id == rr_id)) == 1
        assert db.scalar(select(func.count(Approval.id)).where(Approval.review_request_id == rr_id, Approval.decision == "superseded")) >= 1
        assert db.scalar(select(func.count(Comment.id)).where(Comment.branch_id == b_n, Comment.body.contains("E2E reviewer comment"))) >= 1
        assert db.scalar(select(func.count(SourceFileRevision.id))) == 8
