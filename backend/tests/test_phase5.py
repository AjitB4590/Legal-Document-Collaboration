from __future__ import annotations

import copy
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AuditLog, Document, DocumentBranch, DocumentRevision, Matter, User  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"
SAMPLE_SELECTION = "The Seller’s aggregate liability under this agreement shall not exceed INR 3,000,000."
SAMPLE_PROPOSED = "The Seller’s total liability under this agreement is limited to INR 3,000,000."


def _login(client: TestClient, email: str) -> tuple[str, dict]:
    res = client.post("/api/auth/login", json={"email": email, "password": DEMO_PW})
    assert res.status_code == 200, res.text
    data = res.json()
    return data["token"], data["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _doc_and_branch() -> tuple[str, str, str]:
    with SessionLocal() as db:
        doc = db.scalar(select(Document).where(Document.source_code == "SRC-AGREEMENT"))
        assert doc is not None and doc.default_branch_id is not None
        br = db.get(DocumentBranch, doc.default_branch_id)
        assert br is not None and br.head_revision_id is not None
        return doc.id, br.id, br.head_revision_id


def _matter_id(code: str) -> str:
    with SessionLocal() as db:
        m = db.scalar(select(Matter).where(Matter.code == code))
        assert m is not None
        return m.id


def _liab_block_id(client: TestClient, token: str, doc_id: str) -> str:
    st = client.get(f"/api/documents/{doc_id}/editor", headers=_auth(token)).json()
    blk = next(b for b in st["revision"]["content_json"]["blocks"] if "INR 3,000,000" in b["text"])
    return blk["block_id"]


def test_private_context_isolation_and_egress_policy_default_blocked() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    arjun, _ = _login(client, "arjun@mehtarao.example")
    nisha, _ = _login(client, "nisha@mehtarao.example")
    kabir, _ = _login(client, "kabir@reviewer.example")
    leena, _ = _login(client, "leena@iyermenon.example")

    sahyadri_id = _matter_id("A-ACQ-001")
    aravali_id = _matter_id("A-RESTRICTED-002")
    doc_id, branch_id, _ = _doc_and_branch()

    # Create private context in Aravali -> Nisha, Kabir, Leena MUST NOT see it!
    a_ctx = client.post(
        f"/api/matters/{aravali_id}/contexts",
        json={"title": "Aravali Settlement Ceiling", "content": "ARAVALI-CTX-PRIVATE"},
        headers=_auth(maya),
    )
    assert a_ctx.status_code == 201
    a_ctx_id = a_ctx.json()["id"]

    assert client.get(f"/api/matters/{aravali_id}/contexts", headers=_auth(nisha)).status_code == 404
    assert client.get(f"/api/matters/{aravali_id}/contexts", headers=_auth(kabir)).status_code == 404
    assert client.get(f"/api/matters/{aravali_id}/contexts", headers=_auth(leena)).status_code == 404
    assert client.get(f"/api/matters/{sahyadri_id}/contexts", headers=_auth(leena)).status_code == 404

    # Cannot attach Aravali context to a Sahyadri AI request!
    cross_ctx = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "service_key": "demo_local",
            "instruction": "Try cross-case context",
            "selected_text": SAMPLE_SELECTION,
            "context_ids": [a_ctx_id],
        },
        headers=_auth(maya),
    )
    assert cross_ctx.status_code == 400

    # Kabir (reviewer) cannot create contexts or start AI rewrites.
    assert client.post(
        f"/api/matters/{sahyadri_id}/contexts",
        json={"title": "Blocked", "content": "No"},
        headers=_auth(kabir),
    ).status_code == 403
    assert client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={"branch_id": branch_id, "instruction": "Blocked", "selected_text": SAMPLE_SELECTION},
        headers=_auth(kabir),
    ).status_code == 403

    # external_llm is BLOCKED by default!
    pols = client.get(f"/api/matters/{sahyadri_id}/ai-policies", headers=_auth(maya)).json()["policies"]
    ext = next(p for p in pols if p["service_key"] == "external_llm")
    assert ext["is_allowed"] is False

    blocked_egress = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "service_key": "external_llm",
            "instruction": "Should be blocked",
            "selected_text": SAMPLE_SELECTION,
        },
        headers=_auth(arjun),
    )
    assert blocked_egress.status_code == 403

    # Editor cannot change AI egress policy (partner only).
    assert client.patch(
        f"/api/matters/{sahyadri_id}/ai-policies/external_llm",
        json={"is_allowed": True, "allow_case_context": False},
        headers=_auth(arjun),
    ).status_code == 403


def test_ai_case_normal_duplicate_accept_undo_reject_and_feedback() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun, _ = _login(client, "arjun@mehtarao.example")
    doc_id, branch_id, _ = _doc_and_branch()
    block_id = _liab_block_id(client, arjun, doc_id)

    # NORMAL: queued -> running -> waiting_for_review -> accept -> undo!
    req = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "service_key": "demo_local",
            "instruction": "Make this clause clearer without changing the liability amount.",
            "selected_block_id": block_id,
            "selected_text": SAMPLE_SELECTION,
            "demo_scenario": "NORMAL",
        },
        headers=_auth(arjun),
    )
    assert req.status_code == 201
    req_id = req.json()["id"]
    att_id = req.json()["active_attempt_id"]
    assert req.json()["status"] == "queued"

    run_res = client.post(f"/api/ai-requests/{req_id}/advance", headers=_auth(arjun))
    assert run_res.status_code == 200 and run_res.json()["status"] == "running"

    deliv1 = client.post(
        f"/api/ai-requests/{req_id}/deliver",
        json={"attempt_id": att_id},
        headers=_auth(arjun),
    )
    assert deliv1.status_code == 200
    assert deliv1.json()["status"] == "waiting_for_review"
    assert deliv1.json()["active_attempt"]["proposed_text"] == SAMPLE_PROPOSED

    # DUPLICATE_RESULT: deliver same reply again -> ignored!
    deliv2 = client.post(
        f"/api/ai-requests/{req_id}/deliver",
        json={"attempt_id": att_id},
        headers=_auth(arjun),
    )
    assert deliv2.status_code == 200
    assert deliv2.json()["delivery_outcome"] == "duplicate_ignored"
    assert deliv2.json()["is_duplicate"] is True

    # Accept twice with same idempotency_key -> creates ONLY 1 new revision!
    acc1 = client.post(
        f"/api/ai-requests/{req_id}/accept",
        json={"attempt_id": att_id, "idempotency_key": "ai-acc-1"},
        headers=_auth(arjun),
    )
    assert acc1.status_code == 200 and acc1.json()["status"] == "completed"
    acc2 = client.post(
        f"/api/ai-requests/{req_id}/accept",
        json={"attempt_id": att_id, "idempotency_key": "ai-acc-1"},
        headers=_auth(arjun),
    )
    assert acc2.status_code == 200 and acc2.json()["idempotent_replay"] is True

    with SessionLocal() as db:
        revs = db.scalars(select(DocumentRevision).where(DocumentRevision.branch_id == branch_id)).all()
        assert len(revs) == 2
        assert any(SAMPLE_PROPOSED in r.plain_text for r in revs)

    # Feedback works!
    fb = client.post(
        f"/api/ai-requests/{req_id}/feedback",
        json={"rating": "up", "note": "Clearer wording preserved amount"},
        headers=_auth(arjun),
    )
    assert fb.status_code == 200 and fb.json()["feedback_rating"] == "up"

    # Undo creates immutable v3 restoring v1 wording!
    undo = client.post(f"/api/ai-requests/{req_id}/undo", headers=_auth(arjun))
    assert undo.status_code == 200
    assert undo.json()["undo_revision"]["version_number"] == 3
    with SessionLocal() as db:
        v3 = db.get(DocumentRevision, undo.json()["undo_revision"]["id"])
        assert v3 is not None and v3.origin == "ai_undo"
        assert SAMPLE_SELECTION in v3.plain_text

    # Separate reject check (draft stays untouched).
    r_rej = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "instruction": "Test reject",
            "selected_block_id": block_id,
            "selected_text": SAMPLE_SELECTION,
        },
        headers=_auth(arjun),
    ).json()
    client.post(f"/api/ai-requests/{r_rej['id']}/deliver", json={"attempt_id": r_rej["active_attempt_id"]}, headers=_auth(arjun))
    rej = client.post(f"/api/ai-requests/{r_rej['id']}/reject", json={"reason": "Not needed"}, headers=_auth(arjun))
    assert rej.status_code == 200 and rej.json()["status"] == "cancelled"


def test_ai_case_delayed_result_and_context_removed() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun, _ = _login(client, "arjun@mehtarao.example")
    sahyadri_id = _matter_id("A-ACQ-001")
    doc_id, branch_id, v1_id = _doc_and_branch()
    block_id = _liab_block_id(client, arjun, doc_id)

    # 1. DELAYED_RESULT: start rewrite, edit sentence & save, deliver earlier reply -> MUST block!
    req_d = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "instruction": "Clarify",
            "selected_block_id": block_id,
            "selected_text": SAMPLE_SELECTION,
            "demo_scenario": "DELAYED_RESULT",
        },
        headers=_auth(arjun),
    ).json()

    st = client.get(f"/api/documents/{doc_id}/editor", headers=_auth(arjun)).json()
    edited = copy.deepcopy(st["revision"]["content_json"])
    blk = next(b for b in edited["blocks"] if b["block_id"] == block_id)
    blk["text"] = blk["text"].replace("INR 3,000,000", "INR 4,000,000")
    blk["runs"] = [{"text": blk["text"], "marks": []}]
    s_res = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": branch_id, "operation_id": "op-ai-delay-1", "base_revision_id": v1_id, "content_json": edited},
        headers=_auth(arjun),
    )
    assert s_res.status_code == 201

    deliv_d = client.post(
        f"/api/ai-requests/{req_d['id']}/deliver",
        json={"attempt_id": req_d["active_attempt_id"]},
        headers=_auth(arjun),
    )
    assert deliv_d.status_code == 200
    assert deliv_d.json()["delivery_outcome"] == "stale_flagged"
    assert deliv_d.json()["is_stale"] is True

    # Accepting stale reply MUST return 409 and NOT overwrite INR 4,000,000!
    assert client.post(
        f"/api/ai-requests/{req_d['id']}/accept",
        json={"attempt_id": req_d["active_attempt_id"]},
        headers=_auth(arjun),
    ).status_code == 409
    latest = client.get(f"/api/documents/{doc_id}/editor", headers=_auth(arjun)).json()
    assert "INR 4,000,000" in latest["revision"]["plain_text"]

    # 2. CONTEXT_REMOVED: start request with context, delete context, deliver reply -> MUST flag stale & block!
    ctx = client.get(f"/api/matters/{sahyadri_id}/contexts", headers=_auth(arjun)).json()["contexts"][0]
    current_text_sel = next(b["text"] for b in latest["revision"]["content_json"]["blocks"] if b["block_id"] == block_id)
    req_c = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "instruction": "Clarify using client context",
            "selected_block_id": block_id,
            "selected_text": current_text_sel,
            "context_ids": [ctx["id"]],
        },
        headers=_auth(arjun),
    ).json()

    assert client.delete(f"/api/matters/{sahyadri_id}/contexts/{ctx['id']}", headers=_auth(arjun)).status_code == 200

    deliv_c = client.post(
        f"/api/ai-requests/{req_c['id']}/deliver",
        json={"attempt_id": req_c["active_attempt_id"]},
        headers=_auth(arjun),
    )
    assert deliv_c.status_code == 200
    assert deliv_c.json()["delivery_outcome"] == "stale_flagged"
    assert any("deleted" in r.lower() for r in deliv_c.json()["stale_reasons"])
    assert client.post(
        f"/api/ai-requests/{req_c['id']}/accept",
        json={"attempt_id": req_c["active_attempt_id"]},
        headers=_auth(arjun),
    ).status_code == 409


def test_ai_case_cancelled_failed_retry_old_reply_and_access_removed() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    nisha, nisha_user = _login(client, "nisha@mehtarao.example")
    sahyadri_id = _matter_id("A-ACQ-001")
    doc_id, branch_id, _ = _doc_and_branch()
    block_id = _liab_block_id(client, nisha, doc_id)

    # 1. CANCELLED: start, cancel, deliver -> reply ignored, draft safe!
    r_can = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={"branch_id": branch_id, "instruction": "Rewrite", "selected_block_id": block_id, "selected_text": SAMPLE_SELECTION},
        headers=_auth(nisha),
    ).json()
    assert client.post(f"/api/ai-requests/{r_can['id']}/cancel", headers=_auth(nisha)).json()["status"] == "cancelled"
    del_can = client.post(
        f"/api/ai-requests/{r_can['id']}/deliver",
        json={"attempt_id": r_can["active_attempt_id"]},
        headers=_auth(nisha),
    )
    assert del_can.json()["delivery_outcome"] == "cancelled_ignored"
    assert client.post(
        f"/api/ai-requests/{r_can['id']}/accept",
        json={"attempt_id": r_can["active_attempt_id"]},
        headers=_auth(nisha),
    ).status_code == 409

    # 2. FAILED + RETRY_OLD_REPLY: attempt 1 fails, retry starts attempt 2, late attempt 1 reply MUST be rejected!
    r_ret = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={
            "branch_id": branch_id,
            "instruction": "Rewrite",
            "selected_block_id": block_id,
            "selected_text": SAMPLE_SELECTION,
            "demo_scenario": "FAILED",
        },
        headers=_auth(nisha),
    ).json()
    att1_id = r_ret["active_attempt_id"]
    f_res = client.post(
        f"/api/ai-requests/{r_ret['id']}/deliver",
        json={"attempt_id": att1_id, "error_message": "Simulated timeout"},
        headers=_auth(nisha),
    )
    assert f_res.json()["status"] == "failed"

    retry = client.post(f"/api/ai-requests/{r_ret['id']}/retry", headers=_auth(nisha)).json()
    att2_id = retry["active_attempt_id"]
    assert att2_id != att1_id
    assert retry["status"] == "queued"

    # Also test a fresh cancelled attempt 1 arriving AFTER retry attempt 2 (selected text unchanged!).
    r_old = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={"branch_id": branch_id, "instruction": "Rewrite", "selected_block_id": block_id, "selected_text": SAMPLE_SELECTION},
        headers=_auth(nisha),
    ).json()
    old_att1 = r_old["active_attempt_id"]
    client.post(f"/api/ai-requests/{r_old['id']}/cancel", headers=_auth(nisha))
    r_old2 = client.post(f"/api/ai-requests/{r_old['id']}/retry", headers=_auth(nisha)).json()
    old_att2 = r_old2["active_attempt_id"]

    late = client.post(
        f"/api/ai-requests/{r_old['id']}/deliver",
        json={"attempt_id": old_att1, "proposed_text": "WRONG OLD ATTEMPT REPLY"},
        headers=_auth(nisha),
    )
    assert late.status_code == 200
    assert late.json()["delivery_outcome"] == "stale_attempt_rejected"
    assert late.json()["active_attempt_id"] == old_att2
    # Cannot accept old_att1!
    assert client.post(
        f"/api/ai-requests/{r_old['id']}/accept",
        json={"attempt_id": old_att1},
        headers=_auth(nisha),
    ).status_code == 409

    # 3. ACCESS_REMOVED: Nisha starts request, Maya revokes Nisha, deliver & accept MUST return 404!
    r_acc = client.post(
        f"/api/documents/{doc_id}/ai-requests",
        json={"branch_id": branch_id, "instruction": "Rewrite", "selected_block_id": block_id, "selected_text": SAMPLE_SELECTION},
        headers=_auth(nisha),
    ).json()
    rev = client.delete(f"/api/matters/{sahyadri_id}/members/{nisha_user['id']}", headers=_auth(maya))
    assert rev.status_code == 200

    assert client.post(
        f"/api/ai-requests/{r_acc['id']}/deliver",
        json={"attempt_id": r_acc["active_attempt_id"]},
        headers=_auth(nisha),
    ).status_code == 404
    assert client.post(
        f"/api/ai-requests/{r_acc['id']}/accept",
        json={"attempt_id": r_acc["active_attempt_id"]},
        headers=_auth(nisha),
    ).status_code == 404

    # Verify audit trail logged important AI actions without secrets.
    with SessionLocal() as db:
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert "ai.requested" in actions
        assert "ai.stale_attempt_rejected" in actions
        assert "ai.cancelled" in actions
        assert "ai.retried" in actions
        assert "ai.failed" in actions
        assert db.scalar(select(func.count(DocumentRevision.id)).where(DocumentRevision.branch_id == branch_id)) == 1
