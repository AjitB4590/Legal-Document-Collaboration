from __future__ import annotations

import copy
import json
from collections import deque
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.docx_io import ensure_block_runs_and_ids
from app.models import DocumentRevision


class MergeEngineError(ValueError):
    """Raised when the shared starting version (LCA) is missing/ambiguous or content is unsafe."""


def _block_sig(block: Optional[dict[str, Any]]) -> str:
    if block is None:
        return "__DELETED__"
    return json.dumps(
        {
            "type": block.get("type", "paragraph"),
            "level": block.get("level"),
            "text": block.get("text", ""),
            "runs": block.get("runs", []),
        },
        sort_keys=True,
        ensure_ascii=False,
    )


def _index_blocks(content_json: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, int]]:
    norm = ensure_block_runs_and_ids(content_json)
    blocks = norm.get("blocks", [])
    by_id: dict[str, dict[str, Any]] = {}
    pos: dict[str, int] = {}
    for idx, b in enumerate(blocks):
        bid = str(b.get("block_id") or "")
        if bid:
            by_id[bid] = b
            pos[bid] = idx
    return blocks, by_id, pos


def _ancestor_distances(db: Session, start_rev_id: str) -> tuple[dict[str, int], dict[str, set[str]]]:
    """
    BFS over the immutable revision DAG following BOTH parent_revision_id
    and second_parent_revision_id (for merge commits).

    Returns `(distance_map, parents_map)`.
    """
    distances: dict[str, int] = {start_rev_id: 0}
    parents_map: dict[str, set[str]] = {}
    queue: deque[str] = deque([start_rev_id])

    while queue:
        rev_id = queue.popleft()
        dist = distances[rev_id]
        rev = db.get(DocumentRevision, rev_id)
        if rev is None:
            parents_map[rev_id] = set()
            continue
        p_set: set[str] = set()
        if rev.parent_revision_id:
            p_set.add(rev.parent_revision_id)
        if rev.second_parent_revision_id:
            p_set.add(rev.second_parent_revision_id)
        parents_map[rev_id] = p_set

        for pid in p_set:
            if pid not in distances:
                distances[pid] = dist + 1
                queue.append(pid)

    return distances, parents_map


def _all_strict_ancestors(start_id: str, parents_map: dict[str, set[str]]) -> set[str]:
    visited: set[str] = set()
    stack = list(parents_map.get(start_id, set()))
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        stack.extend(parents_map.get(cur, set()))
    return visited


def find_lowest_common_ancestor(
    db: Session,
    rev_a_id: str,
    rev_b_id: str,
) -> DocumentRevision:
    """
    Discover the unique Lowest Common Ancestor (shared starting version) between
    two revisions in the saved DAG — handles repeated merges via second_parent_revision_id.

    Raises MergeEngineError if there is no shared starting version OR if multiple
    ambiguous (criss-cross) LCAs exist.
    """
    if rev_a_id == rev_b_id:
        same = db.get(DocumentRevision, rev_a_id)
        if same is None:
            raise MergeEngineError("Revision does not exist.")
        return same

    dist_a, parents_a = _ancestor_distances(db, rev_a_id)
    dist_b, parents_b = _ancestor_distances(db, rev_b_id)

    common = set(dist_a.keys()) & set(dist_b.keys())
    if not common:
        raise MergeEngineError(
            "No shared starting version found in saved revision history; cannot merge safely."
        )

    merged_parents: dict[str, set[str]] = {}
    for key in set(parents_a.keys()) | set(parents_b.keys()):
        merged_parents[key] = parents_a.get(key, set()) | parents_b.get(key, set())

    # Remove any common ancestor that is strictly behind another common ancestor.
    strict_ancestors_of_common: set[str] = set()
    for cid in common:
        strict_ancestors_of_common |= _all_strict_ancestors(cid, merged_parents)

    lca_candidates = sorted(common - strict_ancestors_of_common)

    if len(lca_candidates) == 0:
        raise MergeEngineError("Could not determine a valid starting version from history.")
    if len(lca_candidates) > 1:
        raise MergeEngineError(
            "Ambiguous shared starting version (multiple candidate ancestors found: "
            + ", ".join(c[:8] for c in lca_candidates)
            + "). Stopping merge for manual review."
        )

    lca = db.get(DocumentRevision, lca_candidates[0])
    if lca is None:
        raise MergeEngineError("Discovered starting version record is missing.")
    return lca


def compute_revision_diff(
    from_content_json: dict[str, Any],
    to_content_json: dict[str, Any],
) -> dict[str, Any]:
    """
    Compute a clause/block-level diff between two revisions using stable block_ids.
    Reports: unchanged, modified, moved, added, removed.
    """
    from_blocks, from_map, from_pos = _index_blocks(from_content_json)
    to_blocks, to_map, to_pos = _index_blocks(to_content_json)

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    counts = {"unchanged": 0, "modified": 0, "moved": 0, "added": 0, "removed": 0}

    # Walk target order first, then list removed blocks.
    for b in to_blocks:
        bid = str(b.get("block_id") or "")
        seen.add(bid)
        old_b = from_map.get(bid)
        if old_b is None:
            status = "added"
        elif _block_sig(old_b) != _block_sig(b):
            status = "modified"
        elif from_pos.get(bid) != to_pos.get(bid):
            status = "moved"
        else:
            status = "unchanged"
        counts[status] += 1
        items.append(
            {
                "block_id": bid,
                "status": status,
                "type": b.get("type", "paragraph"),
                "from_index": from_pos.get(bid),
                "to_index": to_pos.get(bid),
                "from_text": old_b.get("text", "") if old_b else "",
                "to_text": b.get("text", ""),
            }
        )

    for b in from_blocks:
        bid = str(b.get("block_id") or "")
        if bid in seen:
            continue
        counts["removed"] += 1
        items.append(
            {
                "block_id": bid,
                "status": "removed",
                "type": b.get("type", "paragraph"),
                "from_index": from_pos.get(bid),
                "to_index": None,
                "from_text": b.get("text", ""),
                "to_text": "",
            }
        )

    return {"counts": counts, "items": items}


def build_three_way_clause_merge(
    *,
    base_json: dict[str, Any],
    source_json: dict[str, Any],
    target_json: dict[str, Any],
    resolutions: Optional[list[dict[str, Any]]] = None,
    comments_by_block: Optional[dict[str, list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """
    Compare base (LCA), source branch, and target branch clause by clause.

    - Non-conflicting edits across different clauses auto-combine cleanly.
    - Clause moves without conflicting edits preserve the moved position.
    - Conflicting edits (same block changed differently, or edit vs delete) show
      base/source/target wording plus any open comments on that block.
    - Resolutions require a choice ('keep_source' | 'keep_target' | 'custom')
      and a written reason.
    """
    base_blocks, base_map, base_pos = _index_blocks(base_json)
    src_blocks, src_map, src_pos = _index_blocks(source_json)
    tgt_blocks, tgt_map, tgt_pos = _index_blocks(target_json)

    res_map: dict[str, dict[str, Any]] = {}
    for r in resolutions or []:
        bid = str(r.get("block_id") or "")
        if bid:
            res_map[bid] = r

    comments_map = comments_by_block or {}

    # Preserve target order, then append newly added source blocks.
    # If only source moved blocks (same set changed order), prefer source's order cleanly.
    src_only_moved = (
        [b.get("block_id") for b in base_blocks] == [b.get("block_id") for b in tgt_blocks]
        and [b.get("block_id") for b in base_blocks] != [b.get("block_id") for b in src_blocks]
    )
    primary_order_src = (src_blocks, tgt_blocks, base_blocks) if src_only_moved else (tgt_blocks, src_blocks, base_blocks)

    ordered_ids: list[str] = []
    seen: set[str] = set()
    for seq in primary_order_src:
        for b in seq:
            bid = str(b.get("block_id") or "")
            if bid and bid not in seen:
                seen.add(bid)
                ordered_ids.append(bid)

    combined_blocks: list[dict[str, Any]] = []
    clause_report: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    has_unresolved = False

    for bid in ordered_ids:
        b_blk = base_map.get(bid)
        s_blk = src_map.get(bid)
        t_blk = tgt_map.get(bid)

        b_sig = _block_sig(b_blk)
        s_sig = _block_sig(s_blk)
        t_sig = _block_sig(t_blk)

        linked_comments = comments_map.get(bid, [])
        base_text = b_blk.get("text", "") if b_blk else ""
        src_text = s_blk.get("text", "") if s_blk else ("[DELETED]" if b_blk else "")
        tgt_text = t_blk.get("text", "") if t_blk else ("[DELETED]" if b_blk else "")

        moved_in_src = bid in base_pos and bid in src_pos and base_pos[bid] != src_pos[bid]
        moved_in_tgt = bid in base_pos and bid in tgt_pos and base_pos[bid] != tgt_pos[bid]

        # Non-conflicting cases
        if s_sig == t_sig:
            if t_blk is not None:
                combined_blocks.append(copy.deepcopy(t_blk))
            action = "moved" if (moved_in_src or moved_in_tgt) else ("unchanged" if b_sig == s_sig else "both_same_change")
            clause_report.append(
                {
                    "block_id": bid,
                    "outcome": action,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": t_blk.get("text", "") if t_blk else "",
                    "open_comments": linked_comments,
                }
            )
            continue

        if s_sig == b_sig:
            # Only target changed (kept automatically).
            if t_blk is not None:
                combined_blocks.append(copy.deepcopy(t_blk))
            outcome = "keep_target_deleted" if t_blk is None else "keep_target"
            clause_report.append(
                {
                    "block_id": bid,
                    "outcome": outcome,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": t_blk.get("text", "") if t_blk else "[DELETED]",
                    "open_comments": linked_comments,
                }
            )
            continue

        if t_sig == b_sig:
            # Only source changed (kept automatically!).
            if s_blk is not None:
                combined_blocks.append(copy.deepcopy(s_blk))
            outcome = "keep_source_deleted" if s_blk is None else ("keep_source_moved" if moved_in_src else "keep_source")
            clause_report.append(
                {
                    "block_id": bid,
                    "outcome": outcome,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": s_blk.get("text", "") if s_blk else "[DELETED]",
                    "open_comments": linked_comments,
                }
            )
            continue

        # TRUE CONFLICT: both branches modified or one edited and one deleted the same clause!
        res = res_map.get(bid)
        if res is not None:
            choice = str(res.get("choice") or "").strip().lower()
            reason = str(res.get("reason") or "").strip()
            custom_text = str(res.get("custom_text") or "").strip()

            if choice == "keep_source" and reason:
                if s_blk is not None:
                    combined_blocks.append(copy.deepcopy(s_blk))
                chosen_text = s_blk.get("text", "") if s_blk else "[DELETED]"
                conflict_entry = {
                    "block_id": bid,
                    "resolved": True,
                    "choice": choice,
                    "reason": reason,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": chosen_text,
                    "open_comments": linked_comments,
                }
                conflicts.append(conflict_entry)
                clause_report.append({**conflict_entry, "outcome": "conflict_resolved"})
                continue

            if choice == "keep_target" and reason:
                if t_blk is not None:
                    combined_blocks.append(copy.deepcopy(t_blk))
                chosen_text = t_blk.get("text", "") if t_blk else "[DELETED]"
                conflict_entry = {
                    "block_id": bid,
                    "resolved": True,
                    "choice": choice,
                    "reason": reason,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": chosen_text,
                    "open_comments": linked_comments,
                }
                conflicts.append(conflict_entry)
                clause_report.append({**conflict_entry, "outcome": "conflict_resolved"})
                continue

            if choice == "custom" and custom_text and reason:
                template = copy.deepcopy(t_blk or s_blk or b_blk or {"block_id": bid, "type": "paragraph", "style": "Normal"})
                template["block_id"] = bid
                template["text"] = custom_text
                template["runs"] = [{"text": custom_text, "marks": []}]
                combined_blocks.append(template)
                conflict_entry = {
                    "block_id": bid,
                    "resolved": True,
                    "choice": choice,
                    "reason": reason,
                    "base_text": base_text,
                    "source_text": src_text,
                    "target_text": tgt_text,
                    "chosen_text": custom_text,
                    "open_comments": linked_comments,
                }
                conflicts.append(conflict_entry)
                clause_report.append({**conflict_entry, "outcome": "conflict_resolved"})
                continue

        # Unresolved conflict: keep target block temporarily in preview, flag unresolved!
        has_unresolved = True
        if t_blk is not None:
            combined_blocks.append(copy.deepcopy(t_blk))
        conflict_entry = {
            "block_id": bid,
            "resolved": False,
            "choice": None,
            "reason": "",
            "base_text": base_text,
            "source_text": src_text,
            "target_text": tgt_text,
            "chosen_text": None,
            "open_comments": linked_comments,
        }
        conflicts.append(conflict_entry)
        clause_report.append({**conflict_entry, "outcome": "conflict_unresolved"})

    return {
        "combined_content_json": {"schema_version": 2, "blocks": combined_blocks},
        "clauses": clause_report,
        "conflicts": conflicts,
        "has_unresolved_conflicts": has_unresolved,
    }
