from __future__ import annotations

import copy
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Approval, Comment, Document, DocumentBranch, DocumentRevision, MergeCommit  # noqa: E402
from app.routers import versioning as versioning_router  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"


def _login(client: TestClient, email: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": DEMO_PW})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _agreement_doc_and_main() -> tuple[str, str, str]:
    with SessionLocal() as db:
        doc = db.scalar(select(Document).where(Document.source_code == "SRC-AGREEMENT"))
        assert doc is not None and doc.default_branch_id is not None
        br = db.get(DocumentBranch, doc.default_branch_id)
        assert br is not None and br.head_revision_id is not None
        return doc.id, br.id, br.head_revision_id


def test_immutable_history_diff_and_restore_as_new_version() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun = _login(client, "arjun@mehtarao.example")

    doc_id, main_id, v1_id = _agreement_doc_and_main()
    state = client.get(f"/api/documents/{doc_id}/editor?branch_id={main_id}", headers=_auth(arjun)).json()
    v1_sha = state["revision"]["content_sha256"]

    # Create v2 changing INR 3,000,000 -> INR 4,000,000
    v2_content = copy.deepcopy(state["revision"]["content_json"])
    liab = next(b for b in v2_content["blocks"] if "INR 3,000,000" in b["text"])
    liab["text"] = liab["text"].replace("INR 3,000,000", "INR 4,000,000")
    liab["runs"] = [{"text": liab["text"], "marks": []}]

    r2 = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": main_id,
            "operation_id": "op-p4-v2",
            "base_revision_id": v1_id,
            "content_json": v2_content,
            "change_note": "Raise liability cap to 4M",
        },
        headers=_auth(arjun),
    )
    assert r2.status_code == 201
    v2_id = r2.json()["revision"]["id"]
    v2_sha = r2.json()["revision"]["content_sha256"]

    # Diff v1 -> v2 shows modified liability block.
    diff = client.get(
        f"/api/documents/{doc_id}/diff?from_revision_id={v1_id}&to_revision_id={v2_id}",
        headers=_auth(arjun),
    )
    assert diff.status_code == 200
    assert diff.json()["counts"]["modified"] == 1

    # Restore v1 as NEW version v3 (v1 and v2 stay immutable!).
    restored = client.post(
        f"/api/documents/{doc_id}/revisions/{v1_id}/restore",
        json={"branch_id": main_id, "change_note": "Restore original v1 wording"},
        headers=_auth(arjun),
    )
    assert restored.status_code == 201
    v3 = restored.json()["revision"]
    assert v3["version_number"] == 3
    assert v3["origin"] == "restore"
    assert v3["restored_from_revision_id"] == v1_id
    assert "INR 3,000,000" in v3["plain_text"]

    with SessionLocal() as db:
        r1_db = db.get(DocumentRevision, v1_id)
        r2_db = db.get(DocumentRevision, v2_id)
        assert r1_db is not None and r1_db.content_sha256 == v1_sha
        assert r2_db is not None and r2_db.content_sha256 == v2_sha


def test_three_way_merge_comments_partner_approval_idempotency_and_repeated_lca() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    maya = _login(client, "maya@mehtarao.example")
    arjun = _login(client, "arjun@mehtarao.example")
    nisha = _login(client, "nisha@mehtarao.example")
    kabir = _login(client, "kabir@reviewer.example")
    leena = _login(client, "leena@iyermenon.example")

    doc_id, _main_id, v1_id = _agreement_doc_and_main()

    # Cross-firm Leena blocked from branches/reviews.
    assert client.get(f"/api/documents/{doc_id}/branches", headers=_auth(leena)).status_code == 404
    assert client.get(f"/api/documents/{doc_id}/review-requests", headers=_auth(leena)).status_code == 404

    # Create two branches from v1: arjun-draft & nisha-draft.
    b_arjun = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "arjun-draft", "from_revision_id": v1_id},
        headers=_auth(arjun),
    )
    b_nisha = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "nisha-draft", "from_revision_id": v1_id},
        headers=_auth(nisha),
    )
    assert b_arjun.status_code == 201 and b_nisha.status_code == 201
    arjun_br_id = b_arjun.json()["id"]
    nisha_br_id = b_nisha.json()["id"]

    # Arjun changes Effective date (non-conflicting) + Liability cap -> 4M (conflict!).
    st_a = client.get(f"/api/documents/{doc_id}/editor?branch_id={arjun_br_id}", headers=_auth(arjun)).json()
    c_a = copy.deepcopy(st_a["revision"]["content_json"])
    eff_a = next(b for b in c_a["blocks"] if "15 June 2027" in b["text"])
    eff_a["text"] = eff_a["text"].replace("15 June 2027", "1 July 2027")
    eff_a["runs"] = [{"text": eff_a["text"], "marks": []}]
    liab_a = next(b for b in c_a["blocks"] if "INR 3,000,000" in b["text"])
    liab_a["text"] = liab_a["text"].replace("INR 3,000,000", "INR 4,000,000")
    liab_a["runs"] = [{"text": liab_a["text"], "marks": []}]

    s_a = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": arjun_br_id,
            "operation_id": "op-p4-arjun-1",
            "base_revision_id": st_a["revision"]["id"],
            "content_json": c_a,
            "change_note": "Arjun updates date and liability 4M",
        },
        headers=_auth(arjun),
    )
    assert s_a.status_code == 201

    # Kabir adds open comment on the conflicted liability block on arjun-draft.
    cm = client.post(
        f"/api/documents/{doc_id}/comments",
        json={
            "branch_id": arjun_br_id,
            "anchor_block_id": liab_a["block_id"],
            "anchor_quote": "INR 4,000,000",
            "body": "Keep this comment visible for partner approval.",
        },
        headers=_auth(kabir),
    )
    assert cm.status_code == 201

    # Nisha adds Notice Period (non-conflicting) + Liability cap -> 5M (conflict!).
    st_n = client.get(f"/api/documents/{doc_id}/editor?branch_id={nisha_br_id}", headers=_auth(nisha)).json()
    c_n = copy.deepcopy(st_n["revision"]["content_json"])
    liab_n = next(b for b in c_n["blocks"] if "INR 3,000,000" in b["text"])
    liab_n["text"] = liab_n["text"].replace("INR 3,000,000", "INR 5,000,000")
    liab_n["runs"] = [{"text": liab_n["text"], "marks": []}]
    c_n["blocks"].append(
        {
            "block_id": "notice-clause-block-30d",
            "type": "paragraph",
            "style": "Normal",
            "text": "Written notice of 30 calendar days is required before termination.",
            "runs": [{"text": "Written notice of 30 calendar days is required before termination.", "marks": []}],
        }
    )
    s_n = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": nisha_br_id,
            "operation_id": "op-p4-nisha-1",
            "base_revision_id": st_n["revision"]["id"],
            "content_json": c_n,
            "change_note": "Nisha adds notice clause and liability 5M",
        },
        headers=_auth(nisha),
    )
    assert s_n.status_code == 201

    # Create review request: arjun-draft -> nisha-draft.
    rr_res = client.post(
        f"/api/documents/{doc_id}/review-requests",
        json={
            "source_branch_id": arjun_br_id,
            "target_branch_id": nisha_br_id,
            "title": "Merge Arjun & Nisha amendments",
        },
        headers=_auth(arjun),
    )
    assert rr_res.status_code == 201
    rr_id = rr_res.json()["id"]
    assert rr_res.json()["state"] == "Draft"
    assert rr_res.json()["base_revision"]["id"] == v1_id

    # Preview without resolution MUST flag 1 unresolved conflict + preserve Kabir's open comment.
    prev1 = client.post(f"/api/review-requests/{rr_id}/preview", json={"resolutions": []}, headers=_auth(arjun))
    assert prev1.status_code == 200
    assert prev1.json()["latest_preview"]["has_unresolved_conflicts"] is True
    conflict = prev1.json()["latest_preview"]["conflicts"][0]
    assert "INR 4,000,000" in conflict["source_text"]
    assert "INR 5,000,000" in conflict["target_text"]
    assert any("partner approval" in c["body"] for c in conflict["open_comments"])

    # Cannot approve while conflict is unresolved.
    assert client.post(f"/api/review-requests/{rr_id}/approve", json={}, headers=_auth(maya)).status_code == 400

    # Resolve conflict with custom text & reason -> regenerate preview.
    prev2 = client.post(
        f"/api/review-requests/{rr_id}/preview",
        json={
            "resolutions": [
                {
                    "block_id": liab_a["block_id"],
                    "choice": "custom",
                    "custom_text": "The Seller’s aggregate liability under this agreement shall not exceed INR 4,500,000.",
                    "reason": "Agreed compromise between INR 4M and INR 5M",
                }
            ]
        },
        headers=_auth(arjun),
    )
    assert prev2.status_code == 200
    p2_data = prev2.json()["latest_preview"]
    assert p2_data["has_unresolved_conflicts"] is False
    assert "1 July 2027" in p2_data["combined_plain_text"]
    assert "30 calendar days" in p2_data["combined_plain_text"]
    assert "INR 4,500,000" in p2_data["combined_plain_text"]

    # Submit -> In Review.
    sub = client.post(f"/api/review-requests/{rr_id}/submit", headers=_auth(arjun))
    assert sub.status_code == 200 and sub.json()["state"] == "In Review"

    # ONLY partners can approve!
    assert client.post(f"/api/review-requests/{rr_id}/approve", json={}, headers=_auth(arjun)).status_code == 403
    assert client.post(f"/api/review-requests/{rr_id}/approve", json={}, headers=_auth(kabir)).status_code == 403

    # Partner Maya approves (twice with same idempotency_key -> only 1 approval row!).
    app_payload = {
        "merge_preview_id": p2_data["id"],
        "expected_combined_sha256": p2_data["combined_sha256"],
        "note": "Approved compromised wording",
        "idempotency_key": "idem-approve-p4-1",
    }
    ap1 = client.post(f"/api/review-requests/{rr_id}/approve", json=app_payload, headers=_auth(maya))
    assert ap1.status_code == 200 and ap1.json()["state"] == "Approved"
    ap2 = client.post(f"/api/review-requests/{rr_id}/approve", json=app_payload, headers=_auth(maya))
    assert ap2.status_code == 200 and ap2.json()["idempotent_replay"] is True

    with SessionLocal() as db:
        assert db.scalar(select(func.count(Approval.id)).where(Approval.review_request_id == rr_id)) == 1

    # Commit atomic merge (twice with same key -> only 1 MergeCommit row!).
    merge_payload = {
        "merge_preview_id": p2_data["id"],
        "expected_combined_sha256": p2_data["combined_sha256"],
        "idempotency_key": "idem-merge-p4-1",
    }
    m1 = client.post(f"/api/review-requests/{rr_id}/merge", json=merge_payload, headers=_auth(arjun))
    assert m1.status_code == 200 and m1.json()["state"] == "Merged"
    merged_rev_id = m1.json()["merge_commit"]["merged_revision_id"]

    m2 = client.post(f"/api/review-requests/{rr_id}/merge", json=merge_payload, headers=_auth(arjun))
    assert m2.status_code == 200 and m2.json()["idempotent_replay"] is True

    with SessionLocal() as db:
        assert db.scalar(select(func.count(MergeCommit.id)).where(MergeCommit.review_request_id == rr_id)) == 1
        m_rev = db.get(DocumentRevision, merged_rev_id)
        assert m_rev is not None
        assert m_rev.parent_revision_id is not None
        assert m_rev.second_parent_revision_id is not None
        assert m_rev.origin == "merge"
        # Confirm Kabir's comment was preserved onto nisha-draft target branch.
        preserved = db.scalars(
            select(Comment).where(
                Comment.branch_id == nisha_br_id,
                Comment.body.contains("partner approval"),
            )
        ).all()
        assert len(preserved) >= 1

    # Export exact approved revision as DOCX works.
    exp = client.get(f"/api/documents/{doc_id}/export/docx?revision_id={merged_rev_id}", headers=_auth(maya))
    assert exp.status_code == 200

    # SECOND MERGE CHECK (LCA must advance to arjun-draft's merged parent, NOT v1!).
    arjun_head_after_1 = s_a.json()["revision"]["id"]
    rr2 = client.post(
        f"/api/documents/{doc_id}/review-requests",
        json={
            "source_branch_id": arjun_br_id,
            "target_branch_id": nisha_br_id,
            "title": "Second follow-up merge",
        },
        headers=_auth(arjun),
    )
    assert rr2.status_code == 201
    # Because nisha-draft now contains arjun's head via second_parent_revision_id,
    # LCA MUST be arjun's rev (newer than v1)!
    assert rr2.json()["base_revision"]["id"] == arjun_head_after_1
    assert rr2.json()["base_revision"]["id"] != v1_id


def test_approval_invalidation_on_wording_change_and_branch_change() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    maya = _login(client, "maya@mehtarao.example")
    arjun = _login(client, "arjun@mehtarao.example")

    doc_id, main_id, v1_id = _agreement_doc_and_main()
    br = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "feat-invalidation", "from_revision_id": v1_id},
        headers=_auth(arjun),
    ).json()
    feat_id = br["id"]

    # Edit same block on both branches to force a conflict resolution.
    st_m = client.get(f"/api/documents/{doc_id}/editor?branch_id={main_id}", headers=_auth(arjun)).json()
    cm = copy.deepcopy(st_m["revision"]["content_json"])
    bm = next(b for b in cm["blocks"] if "INR 3,000,000" in b["text"])
    bm["text"] = bm["text"].replace("INR 3,000,000", "INR 4,000,000")
    bm["runs"] = [{"text": bm["text"], "marks": []}]
    client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": main_id, "operation_id": "inv-m-1", "base_revision_id": v1_id, "content_json": cm},
        headers=_auth(arjun),
    )

    st_f = client.get(f"/api/documents/{doc_id}/editor?branch_id={feat_id}", headers=_auth(arjun)).json()
    cf = copy.deepcopy(st_f["revision"]["content_json"])
    bf = next(b for b in cf["blocks"] if "INR 3,000,000" in b["text"])
    bf["text"] = bf["text"].replace("INR 3,000,000", "INR 5,000,000")
    bf["runs"] = [{"text": bf["text"], "marks": []}]
    s_f = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": feat_id, "operation_id": "inv-f-1", "base_revision_id": st_f["revision"]["id"], "content_json": cf},
        headers=_auth(arjun),
    )
    feat_rev_1 = s_f.json()["revision"]["id"]

    rr_id = client.post(
        f"/api/documents/{doc_id}/review-requests",
        json={"source_branch_id": feat_id, "target_branch_id": main_id, "title": "Invalidation test"},
        headers=_auth(arjun),
    ).json()["id"]

    # Preview 1 (keep_source: 5M) -> Maya approves!
    p1 = client.post(
        f"/api/review-requests/{rr_id}/preview",
        json={"resolutions": [{"block_id": bf["block_id"], "choice": "keep_source", "reason": "Try 5M"}]},
        headers=_auth(arjun),
    ).json()["latest_preview"]
    assert client.post(
        f"/api/review-requests/{rr_id}/approve",
        json={"merge_preview_id": p1["id"], "expected_combined_sha256": p1["combined_sha256"]},
        headers=_auth(maya),
    ).status_code == 200

    # CASE A: Combined wording changes WITHOUT either branch changing -> old approval MUST be superseded!
    p2 = client.post(
        f"/api/review-requests/{rr_id}/preview",
        json={"resolutions": [{"block_id": bf["block_id"], "choice": "keep_target", "reason": "Switch to 4M"}]},
        headers=_auth(arjun),
    )
    assert p2.status_code == 200
    assert p2.json()["state"] == "In Review"
    assert any(a["decision"] == "superseded" for a in p2.json()["approval_history"])
    # Old preview cannot merge!
    assert client.post(
        f"/api/review-requests/{rr_id}/merge",
        json={"merge_preview_id": p1["id"], "expected_combined_sha256": p1["combined_sha256"]},
        headers=_auth(arjun),
    ).status_code == 409

    # Maya approves P2 -> now CASE B: Arjun edits source branch AFTER approval!
    p2_data = p2.json()["latest_preview"]
    assert client.post(
        f"/api/review-requests/{rr_id}/approve",
        json={"merge_preview_id": p2_data["id"], "expected_combined_sha256": p2_data["combined_sha256"]},
        headers=_auth(maya),
    ).status_code == 200

    cf2 = copy.deepcopy(cf)
    cf2["blocks"].append(
        {"block_id": "late-edit-blk", "type": "paragraph", "style": "Normal", "text": "Late edit!", "runs": [{"text": "Late edit!", "marks": []}]}
    )
    client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": feat_id, "operation_id": "inv-f-2", "base_revision_id": feat_rev_1, "content_json": cf2},
        headers=_auth(arjun),
    )

    # Merge with invalidated approval MUST return 409!
    blocked = client.post(
        f"/api/review-requests/{rr_id}/merge",
        json={"merge_preview_id": p2_data["id"], "expected_combined_sha256": p2_data["combined_sha256"]},
        headers=_auth(arjun),
    )
    assert blocked.status_code == 409

    rr_after = client.get(f"/api/review-requests/{rr_id}", headers=_auth(maya)).json()
    assert rr_after["state"] == "In Review"
    assert sum(1 for a in rr_after["approval_history"] if a["decision"] == "superseded") == 2


def test_atomic_merge_rollback_on_mid_merge_crash() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    maya = _login(client, "maya@mehtarao.example")
    arjun = _login(client, "arjun@mehtarao.example")

    doc_id, main_id, v1_id = _agreement_doc_and_main()
    br = client.post(
        f"/api/documents/{doc_id}/branches",
        json={"name": "crash-test-branch", "from_revision_id": v1_id},
        headers=_auth(arjun),
    ).json()
    br_id = br["id"]

    st = client.get(f"/api/documents/{doc_id}/editor?branch_id={br_id}", headers=_auth(arjun)).json()
    content = copy.deepcopy(st["revision"]["content_json"])
    b = next(x for x in content["blocks"] if "three years" in x["text"])
    b["text"] = b["text"].replace("three years", "seven years")
    b["runs"] = [{"text": b["text"], "marks": []}]
    client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={"branch_id": br_id, "operation_id": "op-crash-src", "base_revision_id": st["revision"]["id"], "content_json": content},
        headers=_auth(arjun),
    )

    rr_id = client.post(
        f"/api/documents/{doc_id}/review-requests",
        json={"source_branch_id": br_id, "target_branch_id": main_id, "title": "Crash rollback merge"},
        headers=_auth(arjun),
    ).json()["id"]
    prev = client.post(f"/api/review-requests/{rr_id}/preview", json={}, headers=_auth(arjun)).json()["latest_preview"]
    client.post(
        f"/api/review-requests/{rr_id}/approve",
        json={"merge_preview_id": prev["id"], "expected_combined_sha256": prev["combined_sha256"]},
        headers=_auth(maya),
    )

    # Inject simulated backend crash RIGHT AFTER writing merged DocumentRevision & updating branch head!
    def _boom() -> None:
        raise RuntimeError("Simulated backend crash mid-merge!")

    versioning_router._MERGE_CRASH_HOOK = _boom
    try:
        try:
            client.post(f"/api/review-requests/{rr_id}/merge", json={"idempotency_key": "op-merge-crash"}, headers=_auth(arjun))
            raise AssertionError("Expected crash exception during merge")
        except RuntimeError:
            pass
    finally:
        versioning_router._MERGE_CRASH_HOOK = None

    # Simulate backend restart.
    engine.dispose()

    # Verify ZERO partial commit survived!
    with SessionLocal() as db:
        assert db.scalar(select(func.count(MergeCommit.id)).where(MergeCommit.review_request_id == rr_id)) == 0
        main_br = db.get(DocumentBranch, main_id)
        assert main_br is not None and main_br.head_revision_id == v1_id
        main_revs = db.scalars(select(DocumentRevision).where(DocumentRevision.branch_id == main_id)).all()
        assert len(main_revs) == 1  # NO orphan merged revision!

    rr_mid = client.get(f"/api/review-requests/{rr_id}", headers=_auth(maya)).json()
    assert rr_mid["state"] == "Approved"

    # Merge again later WITHOUT crash -> succeeds cleanly & records LCA!
    ok_merge = client.post(
        f"/api/review-requests/{rr_id}/merge",
        json={"idempotency_key": "op-merge-crash"},
        headers=_auth(arjun),
    )
    assert ok_merge.status_code == 200
    assert ok_merge.json()["state"] == "Merged"
    assert ok_merge.json()["merge_commit"]["base_revision_id"] == v1_id
