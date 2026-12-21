from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import WebSocket
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal, atomic_write_transaction
from app.docx_io import (
    blocks_to_plain_text,
    compute_content_sha256,
    ensure_block_runs_and_ids,
)
from app.models import (
    Comment,
    Document,
    DocumentBranch,
    DocumentRevision,
    EditConflict,
    IdempotencyKey,
    Matter,
    MatterMembership,
    User,
)
from app.rbac import record_audit, role_has_permission


def _block_signature(block: Optional[dict[str, Any]]) -> str:
    if block is None:
        return "__DELETED__"
    canonical = {
        "type": block.get("type", "paragraph"),
        "level": block.get("level"),
        "text": block.get("text", ""),
        "runs": block.get("runs", []),
    }
    return json.dumps(canonical, sort_keys=True, ensure_ascii=False)


def _blocks_by_id(content_json: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for b in content_json.get("blocks", []):
        bid = str(b.get("block_id") or "")
        if bid:
            result[bid] = b
    return result


def merge_blocks_three_way(
    base_json: dict[str, Any],
    current_json: dict[str, Any],
    incoming_json: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """
    Block-level 3-way merge using stable `block_id`s.

    Returns `(merged_content_json, conflicts, auto_merged_disjoint)`.
      - If Maya edits block A and Arjun edits block B -> combines both cleanly!
      - If Arjun and Nisha edit the same block differently (or edit vs delete) ->
        reports a conflict entry with base/current/incoming text and NEVER silently overwrites.
    """
    base_norm = ensure_block_runs_and_ids(base_json)
    curr_norm = ensure_block_runs_and_ids(current_json)
    inc_norm = ensure_block_runs_and_ids(incoming_json)

    base_map = _blocks_by_id(base_norm)
    curr_map = _blocks_by_id(curr_norm)
    inc_map = _blocks_by_id(inc_norm)

    # Preserve current order, then append any newly added incoming blocks.
    ordered_ids: list[str] = []
    seen: set[str] = set()
    for src in (curr_norm.get("blocks", []), inc_norm.get("blocks", []), base_norm.get("blocks", [])):
        for b in src:
            bid = str(b.get("block_id") or "")
            if bid and bid not in seen:
                seen.add(bid)
                ordered_ids.append(bid)

    merged_blocks: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    auto_merged_disjoint = False

    for bid in ordered_ids:
        b_blk = base_map.get(bid)
        c_blk = curr_map.get(bid)
        i_blk = inc_map.get(bid)

        b_sig = _block_signature(b_blk)
        c_sig = _block_signature(c_blk)
        i_sig = _block_signature(i_blk)

        if c_sig == i_sig:
            # Both agree (including both deleted or both unchanged).
            if c_blk is not None:
                merged_blocks.append(copy.deepcopy(c_blk))
        elif i_sig == b_sig:
            # Only current changed -> keep current.
            if c_blk is not None:
                merged_blocks.append(copy.deepcopy(c_blk))
            auto_merged_disjoint = True
        elif c_sig == b_sig:
            # Only incoming changed -> keep incoming!
            if i_blk is not None:
                merged_blocks.append(copy.deepcopy(i_blk))
            auto_merged_disjoint = True
        else:
            # TRUE CONFLICT: both modified (or one modified and one deleted) the same block.
            if c_blk is not None:
                merged_blocks.append(copy.deepcopy(c_blk))
            conflicts.append(
                {
                    "block_id": bid,
                    "base_text": (b_blk or {}).get("text", ""),
                    "current_text": (c_blk or {}).get("text", "") if c_blk is not None else "[DELETED]",
                    "incoming_text": (i_blk or {}).get("text", "") if i_blk is not None else "[DELETED]",
                    "incoming_block": copy.deepcopy(i_blk) if i_blk is not None else None,
                    "current_block": copy.deepcopy(c_blk) if c_blk is not None else None,
                }
            )

    return {"schema_version": 2, "blocks": merged_blocks}, conflicts, auto_merged_disjoint


def _request_hash(branch_id: str, base_revision_id: Optional[str], content_json: dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "branch_id": branch_id,
            "base_revision_id": base_revision_id,
            "content_json": content_json,
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _serialize_conflict(db: Session, conflict: EditConflict) -> dict[str, Any]:
    inc_user = db.get(User, conflict.incoming_user_id)
    resolver = db.get(User, conflict.resolved_by_id) if conflict.resolved_by_id else None
    return {
        "id": conflict.id,
        "document_id": conflict.document_id,
        "branch_id": conflict.branch_id,
        "base_revision_id": conflict.base_revision_id,
        "current_revision_id": conflict.current_revision_id,
        "block_id": conflict.block_id,
        "incoming_user_id": conflict.incoming_user_id,
        "incoming_user_name": inc_user.name if inc_user else "Unknown",
        "incoming_text": conflict.incoming_text,
        "current_text": conflict.current_text,
        "operation_key": conflict.operation_key,
        "status": conflict.status,
        "resolved_by_name": resolver.name if resolver else None,
        "resolution_note": conflict.resolution_note,
        "created_at": conflict.created_at.isoformat(),
        "resolved_at": conflict.resolved_at.isoformat() if conflict.resolved_at else None,
    }


def apply_revision_operation(
    db: Session,
    *,
    doc: Document,
    matter: Matter,
    branch: DocumentBranch,
    user: User,
    content_json: dict[str, Any],
    change_note: str,
    operation_id: Optional[str] = None,
    base_revision_id: Optional[str] = None,
    client_sent_at_ms: Optional[int] = None,
) -> tuple[int, dict[str, Any], bool]:
    """
    Atomically apply an edit operation with:
      1. Idempotency check (`operation_id` stored in `idempotency_keys` in the SAME transaction).
      2. Optimistic block-level 3-way merge when `base_revision_id != branch.head_revision_id`.
      3. Explicit `EditConflict` persistence when competing edits hit the same block (never silent overwrite).
      4. Comment anchor reconciliation.

    Caller MUST verify current user firm + active case membership BEFORE calling this function,
    even when retrying an existing `operation_id`.

    Returns `(http_status_code, response_payload, should_broadcast_revision)`.
    """
    from app.routers.editor import _serialize_comment, reconcile_comment_anchors

    normalized = ensure_block_runs_and_ids(content_json)
    op_key = (operation_id or "").strip() or None
    req_hash = _request_hash(branch.id, base_revision_id, normalized)

    with atomic_write_transaction(db):
        # 1. Idempotency check (after caller already verified current access!)
        if op_key:
            existing = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == "doc_save",
                    IdempotencyKey.key == op_key,
                )
            )
            if existing is not None:
                replay_payload = copy.deepcopy(existing.response_json)
                replay_payload["idempotent_replay"] = True
                return existing.response_status, replay_payload, False

        head_rev = db.get(DocumentRevision, branch.head_revision_id) if branch.head_revision_id else None
        merged_from_stale_base = False
        final_content = normalized

        # 2. Optimistic concurrency check against base_revision_id
        if (
            base_revision_id
            and head_rev is not None
            and base_revision_id != head_rev.id
        ):
            base_rev = db.scalar(
                select(DocumentRevision).where(
                    DocumentRevision.id == base_revision_id,
                    DocumentRevision.document_id == doc.id,
                    DocumentRevision.branch_id == branch.id,
                )
            )
            if base_rev is None:
                # Unknown base revision -> safest action is to reject instead of overwriting.
                err_payload = {
                    "status": "conflict",
                    "detail": "Base revision does not belong to this branch. Refresh and review changes.",
                    "operation_id": op_key,
                }
                return 409, err_payload, False

            merged_json, conflicts, auto_merged = merge_blocks_three_way(
                base_rev.content_json,
                head_rev.content_json,
                normalized,
            )
            if conflicts:
                persisted_conflicts: list[dict[str, Any]] = []
                for c in conflicts:
                    conflict_row = EditConflict(
                        matter_id=matter.id,
                        document_id=doc.id,
                        branch_id=branch.id,
                        base_revision_id=base_rev.id,
                        current_revision_id=head_rev.id,
                        block_id=c["block_id"],
                        incoming_user_id=user.id,
                        incoming_text=c["incoming_text"],
                        current_text=c["current_text"],
                        operation_key=op_key or f"op-{int(time.time() * 1000)}",
                        status="open",
                    )
                    db.add(conflict_row)
                    db.flush()
                    item = _serialize_conflict(db, conflict_row)
                    item["base_text"] = c["base_text"]
                    persisted_conflicts.append(item)

                record_audit(
                    db,
                    action="document.edit_conflict",
                    entity_type="document_branch",
                    entity_id=branch.id,
                    firm_id=matter.firm_id,
                    matter_id=matter.id,
                    actor_user_id=user.id,
                    document_id=doc.id,
                    metadata={"conflict_count": len(persisted_conflicts), "operation_id": op_key},
                )

                conflict_payload = {
                    "status": "conflict",
                    "detail": (
                        f"Detected {len(persisted_conflicts)} conflicting block(s). "
                        "Neither user's edit was silently overwritten."
                    ),
                    "operation_id": op_key,
                    "current_revision_id": head_rev.id,
                    "current_version_number": head_rev.version_number,
                    "current_content_json": ensure_block_runs_and_ids(head_rev.content_json),
                    "conflicts": persisted_conflicts,
                    "idempotent_replay": False,
                }
                if op_key:
                    db.add(
                        IdempotencyKey(
                            scope="doc_save",
                            key=op_key,
                            user_id=user.id,
                            matter_id=matter.id,
                            request_hash=req_hash,
                            response_status=409,
                            response_json=conflict_payload,
                        )
                    )
                return 409, conflict_payload, False

            final_content = merged_json
            merged_from_stale_base = auto_merged

        # 3. Normal save (or safe disjoint auto-merge)
        final_plain = blocks_to_plain_text(final_content)
        final_sha = compute_content_sha256(final_content)
        server_committed_ms = int(time.time() * 1000)

        if head_rev is not None and head_rev.content_sha256 == final_sha:
            comments = list(
                db.scalars(
                    select(Comment)
                    .where(Comment.document_id == doc.id, Comment.branch_id == branch.id)
                    .order_by(Comment.created_at.asc())
                ).all()
            )
            noop_payload = {
                "status": "saved",
                "unchanged": True,
                "auto_merged": False,
                "operation_id": op_key,
                "idempotent_replay": False,
                "client_sent_at_ms": client_sent_at_ms,
                "server_committed_at_ms": server_committed_ms,
                "revision": {
                    "id": head_rev.id,
                    "version_number": head_rev.version_number,
                    "content_json": ensure_block_runs_and_ids(head_rev.content_json),
                    "plain_text": head_rev.plain_text,
                    "content_sha256": head_rev.content_sha256,
                    "change_note": head_rev.change_note,
                    "author_name": user.name,
                    "created_at": head_rev.created_at.isoformat(),
                },
                "anchor_stats": {},
                "comments": [_serialize_comment(db, c) for c in comments],
            }
            if op_key:
                db.add(
                    IdempotencyKey(
                        scope="doc_save",
                        key=op_key,
                        user_id=user.id,
                        matter_id=matter.id,
                        request_hash=req_hash,
                        response_status=200,
                        response_json=noop_payload,
                    )
                )
            return 200, noop_payload, False

        next_version = (head_rev.version_number if head_rev else 0) + 1
        note = change_note.strip() or (
            f"Auto-merged disjoint edit (v{next_version})"
            if merged_from_stale_base
            else f"Saved v{next_version}"
        )
        new_rev = DocumentRevision(
            document_id=doc.id,
            branch_id=branch.id,
            matter_id=matter.id,
            version_number=next_version,
            parent_revision_id=head_rev.id if head_rev else None,
            author_id=user.id,
            change_note=note,
            content_json=final_content,
            plain_text=final_plain,
            content_sha256=final_sha,
            origin="human_edit",
        )
        db.add(new_rev)
        db.flush()

        branch.head_revision_id = new_rev.id
        db.add(branch)

        anchor_stats = reconcile_comment_anchors(
            db,
            document_id=doc.id,
            branch_id=branch.id,
            prev_content_json=head_rev.content_json if head_rev else None,
            new_content_json=final_content,
        )

        record_audit(
            db,
            action="document.revision_saved",
            entity_type="document_revision",
            entity_id=new_rev.id,
            firm_id=matter.firm_id,
            matter_id=matter.id,
            actor_user_id=user.id,
            document_id=doc.id,
            revision_id=new_rev.id,
            metadata={
                "version_number": next_version,
                "operation_id": op_key,
                "auto_merged": merged_from_stale_base,
                "anchor_stats": anchor_stats,
            },
        )

        comments = list(
            db.scalars(
                select(Comment)
                .where(Comment.document_id == doc.id, Comment.branch_id == branch.id)
                .order_by(Comment.created_at.asc())
            ).all()
        )

        saved_payload = {
            "status": "saved",
            "unchanged": False,
            "auto_merged": merged_from_stale_base,
            "operation_id": op_key,
            "idempotent_replay": False,
            "client_sent_at_ms": client_sent_at_ms,
            "server_committed_at_ms": server_committed_ms,
            "revision": {
                "id": new_rev.id,
                "version_number": new_rev.version_number,
                "content_json": final_content,
                "plain_text": final_plain,
                "content_sha256": final_sha,
                "change_note": new_rev.change_note,
                "author_id": user.id,
                "author_name": user.name,
                "created_at": new_rev.created_at.isoformat(),
            },
            "anchor_stats": anchor_stats,
            "comments": [_serialize_comment(db, c) for c in comments],
        }

        if op_key:
            db.add(
                IdempotencyKey(
                    scope="doc_save",
                    key=op_key,
                    user_id=user.id,
                    matter_id=matter.id,
                    request_hash=req_hash,
                    response_status=201,
                    response_json=saved_payload,
                )
            )

        return 201, saved_payload, True


# ==============================================================================
# WebSocket Collaboration Room Manager (scoped strictly to (document_id, branch_id))
# ==============================================================================


@dataclass(eq=False)
class CollabConnection:
    websocket: WebSocket
    user_id: str
    user_name: str
    role: str
    firm_id: str
    matter_id: str
    document_id: str
    branch_id: str
    connected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _user_still_has_access(user_id: str, firm_id: str, matter_id: str, capability: str = "can_view") -> tuple[bool, Optional[str]]:
    """Fresh live DB authorization check for WebSocket connect, message, and broadcast."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not user.is_active or user.firm_id != firm_id:
            return False, None
        matter = db.get(Matter, matter_id)
        if matter is None or matter.firm_id != firm_id:
            return False, None
        membership = db.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == matter_id,
                MatterMembership.user_id == user_id,
                MatterMembership.status == "active",
            )
        )
        if membership is None:
            return False, None
        if not role_has_permission(membership.role, capability):
            return False, membership.role
        return True, membership.role


class CollabRoomManager:
    """In-process WebSocket room registry scoped strictly to `(document_id, branch_id)`."""

    def __init__(self) -> None:
        self._rooms: dict[tuple[str, str], set[CollabConnection]] = {}

    async def connect(self, conn: CollabConnection) -> None:
        await conn.websocket.accept()
        room = (conn.document_id, conn.branch_id)
        self._rooms.setdefault(room, set()).add(conn)
        await self.broadcast_presence(room)

    def disconnect(self, conn: CollabConnection) -> None:
        room = (conn.document_id, conn.branch_id)
        conns = self._rooms.get(room)
        if not conns:
            return
        conns.discard(conn)
        if not conns:
            self._rooms.pop(room, None)

    def active_presence(self, room: tuple[str, str]) -> list[dict[str, str]]:
        conns = self._rooms.get(room, set())
        by_user: dict[str, dict[str, str]] = {}
        for c in conns:
            by_user[c.user_id] = {
                "user_id": c.user_id,
                "name": c.user_name,
                "role": c.role,
            }
        return sorted(by_user.values(), key=lambda u: u["name"])

    async def broadcast_presence(self, room: tuple[str, str]) -> None:
        await self.broadcast(
            room,
            {
                "type": "presence_update",
                "document_id": room[0],
                "branch_id": room[1],
                "users": self.active_presence(room),
            },
        )

    async def broadcast(self, room: tuple[str, str], message: dict[str, Any]) -> None:
        conns = list(self._rooms.get(room, ()))
        if not conns:
            return
        dead: list[CollabConnection] = []
        for conn in conns:
            # Re-verify access before delivering ANY live broadcast!
            ok, latest_role = _user_still_has_access(conn.user_id, conn.firm_id, conn.matter_id, "can_view")
            if not ok:
                try:
                    await conn.websocket.send_json({"type": "access_revoked", "matter_id": conn.matter_id})
                    await conn.websocket.close(code=4403, reason="Access revoked")
                except Exception:
                    pass
                dead.append(conn)
                continue
            if latest_role:
                conn.role = latest_role
            try:
                await conn.websocket.send_json(message)
            except Exception:
                dead.append(conn)
        for conn in dead:
            self.disconnect(conn)

    async def disconnect_user_from_matter(self, matter_id: str, target_user_id: str) -> int:
        """Immediately push `access_revoked` and close all WS sockets for a revoked user."""
        disconnected = 0
        rooms_affected: set[tuple[str, str]] = set()
        for room, conns in list(self._rooms.items()):
            for conn in list(conns):
                if conn.matter_id == matter_id and conn.user_id == target_user_id:
                    try:
                        await conn.websocket.send_json(
                            {
                                "type": "access_revoked",
                                "matter_id": matter_id,
                                "detail": "Your access to this case has been revoked.",
                            }
                        )
                        await conn.websocket.close(code=4403, reason="Access revoked")
                    except Exception:
                        pass
                    self.disconnect(conn)
                    rooms_affected.add(room)
                    disconnected += 1
        for room in rooms_affected:
            await self.broadcast_presence(room)
        return disconnected

    async def notify_role_changed(self, matter_id: str, target_user_id: str, new_role: str) -> None:
        rooms_affected: set[tuple[str, str]] = set()
        for room, conns in list(self._rooms.items()):
            for conn in list(conns):
                if conn.matter_id == matter_id and conn.user_id == target_user_id:
                    conn.role = new_role
                    rooms_affected.add(room)
                    try:
                        await conn.websocket.send_json(
                            {"type": "role_changed", "matter_id": matter_id, "new_role": new_role}
                        )
                    except Exception:
                        pass
        for room in rooms_affected:
            await self.broadcast_presence(room)


collab_manager = CollabRoomManager()
