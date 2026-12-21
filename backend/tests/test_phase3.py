from __future__ import annotations

import copy
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Document, DocumentBranch, DocumentRevision, EditConflict, IdempotencyKey, Matter, User  # noqa: E402
from scripts.seed_reset import reset_and_seed  # noqa: E402

DEMO_PW = "LocalDemo!2026"


def _login(client: TestClient, email: str) -> tuple[str, dict]:
    res = client.post("/api/auth/login", json={"email": email, "password": DEMO_PW})
    assert res.status_code == 200, res.text
    data = res.json()
    return data["token"], data["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _doc_and_branch(source_code: str) -> tuple[str, str, str]:
    with SessionLocal() as db:
        doc = db.scalar(select(Document).where(Document.source_code == source_code))
        assert doc is not None and doc.default_branch_id is not None
        branch = db.get(DocumentBranch, doc.default_branch_id)
        assert branch is not None and branch.head_revision_id is not None
        return doc.id, branch.id, branch.head_revision_id


def _matter_id(code: str) -> str:
    with SessionLocal() as db:
        m = db.scalar(select(Matter).where(Matter.code == code))
        assert m is not None
        return m.id


def test_ws_live_updates_presence_branch_isolation_and_latency() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    arjun, _ = _login(client, "arjun@mehtarao.example")
    nisha, _ = _login(client, "nisha@mehtarao.example")
    leena, _ = _login(client, "leena@iyermenon.example")
    doc_id, branch_id, head_rev_id = _doc_and_branch("SRC-AGREEMENT")

    # Unauthorised WS connect MUST be rejected.
    try:
        with client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={branch_id}&token=bad-token") as ws:
            ws.receive_json()
        raise AssertionError("Expected WS rejection for invalid token")
    except WebSocketDisconnect as exc:
        assert exc.code == 4401

    try:
        with client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={branch_id}&token={leena}") as ws:
            ws.receive_json()
        raise AssertionError("Expected WS rejection for cross-firm user Leena")
    except WebSocketDisconnect as exc:
        assert exc.code == 4403

    # Create a separate branch to verify room isolation.
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        assert doc is not None
        other_branch = DocumentBranch(
            document_id=doc.id,
            matter_id=doc.matter_id,
            name="separate-draft",
            is_default=False,
            base_revision_id=head_rev_id,
            head_revision_id=head_rev_id,
            status="active",
        )
        db.add(other_branch)
        db.commit()
        other_branch_id = other_branch.id

    editor_state = client.get(f"/api/documents/{doc_id}/editor", headers=_auth(arjun)).json()
    content = copy.deepcopy(editor_state["revision"]["content_json"])
    liab_block = next(b for b in content["blocks"] if "INR 3,000,000" in b["text"])
    liab_block["text"] = liab_block["text"].replace("INR 3,000,000", "INR 3,500,000")
    liab_block["runs"] = [{"text": liab_block["text"], "marks": []}]

    with (
        client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={branch_id}&token={arjun}") as ws_arjun,
        client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={branch_id}&token={nisha}") as ws_nisha,
        client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={other_branch_id}&token={arjun}") as ws_other,
    ):
        # Drain initial presence messages.
        _ = ws_arjun.receive_json()
        _ = ws_arjun.receive_json()
        p_nisha = ws_nisha.receive_json()
        assert p_nisha["type"] == "presence_update"
        assert {u["name"] for u in p_nisha["users"]} == {"Arjun Rao", "Nisha Verma"}

        p_other = ws_other.receive_json()
        assert p_other["type"] == "presence_update"
        assert len(p_other["users"]) == 1  # Isolated room!

        # Arjun sends a live edit and we measure propagation to Nisha.
        t0 = time.perf_counter()
        ws_arjun.send_json(
            {
                "type": "save_op",
                "operation_id": "op-ws-live-001",
                "base_revision_id": head_rev_id,
                "content_json": content,
                "change_note": "Live liability edit",
                "client_sent_at_ms": int(time.time() * 1000),
            }
        )
        msg_nisha = ws_nisha.receive_json()
        latency_ms = (time.perf_counter() - t0) * 1000.0
        assert msg_nisha["type"] == "revision_committed"
        assert msg_nisha["revision"]["version_number"] == 2
        assert "INR 3,500,000" in msg_nisha["revision"]["plain_text"]

        msg_arjun = ws_arjun.receive_json()
        assert msg_arjun["type"] == "revision_committed"

        # Verify separate branch did NOT receive main's edit (check ping/pong comes back directly).
        ws_other.send_json({"type": "ping"})
        other_reply = ws_other.receive_json()
        assert other_reply["type"] == "pong"

        print(f"MEASURED_WS_PROPAGATION_LATENCY_MS={latency_ms:.2f}")


def test_disjoint_auto_merge_and_same_block_conflict_resolution() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    arjun, _ = _login(client, "arjun@mehtarao.example")
    nisha, _ = _login(client, "nisha@mehtarao.example")
    maya, _ = _login(client, "maya@mehtarao.example")
    doc_id, branch_id, v1_id = _doc_and_branch("SRC-AGREEMENT")

    v1_content = client.get(f"/api/documents/{doc_id}/editor", headers=_auth(arjun)).json()["revision"]["content_json"]

    # 1. DISJOINT offline edits: Maya changes Effective Date, Arjun changes Confidentiality.
    maya_content = copy.deepcopy(v1_content)
    eff_b = next(b for b in maya_content["blocks"] if "15 June 2027" in b["text"])
    eff_b["text"] = eff_b["text"].replace("15 June 2027", "1 July 2027")
    eff_b["runs"] = [{"text": eff_b["text"], "marks": []}]

    r_maya = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": branch_id,
            "operation_id": "op-maya-date-1",
            "base_revision_id": v1_id,
            "content_json": maya_content,
            "change_note": "Maya updates date",
        },
        headers=_auth(maya),
    )
    assert r_maya.status_code == 201

    arjun_content = copy.deepcopy(v1_content)
    conf_b = next(b for b in arjun_content["blocks"] if "three years" in b["text"])
    conf_b["text"] = conf_b["text"].replace("three years", "five years")
    conf_b["runs"] = [{"text": conf_b["text"], "marks": []}]

    r_arjun = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": branch_id,
            "operation_id": "op-arjun-conf-1",
            "base_revision_id": v1_id,  # stale base!
            "content_json": arjun_content,
            "change_note": "Arjun updates confidentiality",
        },
        headers=_auth(arjun),
    )
    assert r_arjun.status_code == 201
    assert r_arjun.json()["auto_merged"] is True
    merged_text = r_arjun.json()["revision"]["plain_text"]
    assert "1 July 2027" in merged_text
    assert "five years" in merged_text
    v3_id = r_arjun.json()["revision"]["id"]

    # 2. SAME-BLOCK offline edits: Arjun & Nisha both edit Liability Cap from v3.
    v3_content = r_arjun.json()["revision"]["content_json"]

    arjun_liab = copy.deepcopy(v3_content)
    lb_a = next(b for b in arjun_liab["blocks"] if "INR 3,000,000" in b["text"])
    lb_a["text"] = lb_a["text"].replace("INR 3,000,000", "INR 4,000,000")
    lb_a["runs"] = [{"text": lb_a["text"], "marks": []}]

    nisha_liab = copy.deepcopy(v3_content)
    lb_n = next(b for b in nisha_liab["blocks"] if "INR 3,000,000" in b["text"])
    lb_n["text"] = lb_n["text"].replace("INR 3,000,000", "INR 5,000,000")
    lb_n["runs"] = [{"text": lb_n["text"], "marks": []}]

    res_a = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": branch_id,
            "operation_id": "op-arjun-liab-4m",
            "base_revision_id": v3_id,
            "content_json": arjun_liab,
            "change_note": "Arjun sets 4M",
        },
        headers=_auth(arjun),
    )
    assert res_a.status_code == 201

    res_n = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": branch_id,
            "operation_id": "op-nisha-liab-5m",
            "base_revision_id": v3_id,  # stale!
            "content_json": nisha_liab,
            "change_note": "Nisha sets 5M",
        },
        headers=_auth(nisha),
    )
    assert res_n.status_code == 409
    conflicts = res_n.json()["conflicts"]
    assert len(conflicts) == 1
    c = conflicts[0]
    assert "INR 4,000,000" in c["current_text"]
    assert "INR 5,000,000" in c["incoming_text"]

    # Resolve conflict explicitly with agreed wording.
    resolved = client.post(
        f"/api/conflicts/{c['id']}/resolve",
        json={
            "choice": "custom",
            "custom_text": "The Seller's aggregate liability under this agreement shall not exceed INR 4,500,000.",
            "note": "Split difference pending Maya review",
        },
        headers=_auth(maya),
    )
    assert resolved.status_code == 200
    assert "INR 4,500,000" in resolved.json()["revision"]["plain_text"]

    open_left = client.get(f"/api/documents/{doc_id}/conflicts?branch_id={branch_id}", headers=_auth(maya)).json()["conflicts"]
    assert all(row["status"] == "resolved" for row in open_left)


def test_idempotent_retry_and_backend_restart_durability() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)
    arjun, _ = _login(client, "arjun@mehtarao.example")
    doc_id, branch_id, v1_id = _doc_and_branch("SRC-AGREEMENT")

    content = copy.deepcopy(
        client.get(f"/api/documents/{doc_id}/editor", headers=_auth(arjun)).json()["revision"]["content_json"]
    )
    b = next(x for x in content["blocks"] if "INR 3,000,000" in x["text"])
    b["text"] = b["text"].replace("INR 3,000,000", "INR 4,200,000")
    b["runs"] = [{"text": b["text"], "marks": []}]

    payload = {
        "branch_id": branch_id,
        "operation_id": "op-lost-reply-retry-777",
        "base_revision_id": v1_id,
        "content_json": content,
        "change_note": "Edit whose reply gets lost",
    }

    r1 = client.post(f"/api/documents/{doc_id}/collab/sync", json=payload, headers=_auth(arjun))
    assert r1.status_code == 201
    assert r1.json()["idempotent_replay"] is False
    saved_rev_id = r1.json()["revision"]["id"]

    # Repeat the exact same operation_id BEFORE restart.
    r2 = client.post(f"/api/documents/{doc_id}/collab/sync", json=payload, headers=_auth(arjun))
    assert r2.status_code == 201
    assert r2.json()["idempotent_replay"] is True
    assert r2.json()["revision"]["id"] == saved_rev_id

    # Simulate backend restart by disposing engine pool & clearing connections.
    engine.dispose()

    # Repeat the exact same operation_id AFTER restart.
    r3 = client.post(f"/api/documents/{doc_id}/collab/sync", json=payload, headers=_auth(arjun))
    assert r3.status_code == 201
    assert r3.json()["idempotent_replay"] is True
    assert r3.json()["revision"]["id"] == saved_rev_id

    with SessionLocal() as db:
        rev_count = db.scalar(
            select(func.count(DocumentRevision.id)).where(DocumentRevision.branch_id == branch_id)
        )
        assert rev_count == 2  # v1 + single v2 (no duplicate!)
        key_count = db.scalar(
            select(func.count(IdempotencyKey.id)).where(IdempotencyKey.key == "op-lost-reply-retry-777")
        )
        assert key_count == 1


def test_revoked_user_ws_and_pending_offline_sync_blocked() -> None:
    reset_and_seed(include_v2=False)
    client = TestClient(app)

    maya, _ = _login(client, "maya@mehtarao.example")
    nisha, nisha_user = _login(client, "nisha@mehtarao.example")
    sahyadri_id = _matter_id("A-ACQ-001")
    doc_id, branch_id, v1_id = _doc_and_branch("SRC-AGREEMENT")

    # Nisha loads draft & prepares an offline edit.
    nisha_content = copy.deepcopy(
        client.get(f"/api/documents/{doc_id}/editor", headers=_auth(nisha)).json()["revision"]["content_json"]
    )
    b = next(x for x in nisha_content["blocks"] if "INR 3,000,000" in x["text"])
    b["text"] = b["text"].replace("INR 3,000,000", "INR 9,999,999")
    b["runs"] = [{"text": b["text"], "marks": []}]

    # Nisha has an active WS connection when Maya revokes her access.
    with client.websocket_connect(f"/api/ws/documents/{doc_id}?branch_id={branch_id}&token={nisha}") as ws_nisha:
        p = ws_nisha.receive_json()
        assert p["type"] == "presence_update"

        rev = client.delete(
            f"/api/matters/{sahyadri_id}/members/{nisha_user['id']}",
            headers=_auth(maya),
        )
        assert rev.status_code == 200

        # Active WS MUST receive access_revoked and close!
        ev = ws_nisha.receive_json()
        assert ev["type"] == "access_revoked"

    # Nisha reconnects with her buffered offline edit -> MUST be blocked (404)!
    blocked = client.post(
        f"/api/documents/{doc_id}/collab/sync",
        json={
            "branch_id": branch_id,
            "operation_id": "op-nisha-after-revoke",
            "base_revision_id": v1_id,
            "content_json": nisha_content,
            "change_note": "Unsent offline edit after revoke",
        },
        headers=_auth(nisha),
    )
    assert blocked.status_code == 404

    # Verify Nisha's unauthorized edit NEVER landed in the database.
    with SessionLocal() as db:
        revs = db.scalars(select(DocumentRevision).where(DocumentRevision.branch_id == branch_id)).all()
        assert len(revs) == 1
        assert "INR 9,999,999" not in revs[0].plain_text
