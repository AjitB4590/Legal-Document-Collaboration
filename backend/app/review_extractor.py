from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.docx_io import parse_docx_to_content_json
from app.crypto import read_encrypted_blob
from app.models import Document, ReviewFinding, ReviewFindingSource, SourceFileRevision

DATE_PATTERN = re.compile(
    r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})\b",
    re.IGNORECASE,
)
INR_AMOUNT_PATTERN = re.compile(r"\b(INR\s?[\d,]+(?:\.\d+)?)\b", re.IGNORECASE)
NOTICE_DAYS_PATTERN = re.compile(
    r"\b(\d+\s+(?:calendar\s+|business\s+)?days?)\b",
    re.IGNORECASE,
)
NO_NOTICE_PATTERN = re.compile(
    r"no\s+notice\s+period|notice\s+period\s+is\s+(?:still\s+)?undecided|not\s+been\s+agreed",
    re.IGNORECASE,
)


def _split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?।])\s+|\n+", text) if s.strip()]


def _extract_docx_clause_entries(src_rev: SourceFileRevision) -> list[dict[str, Any]]:
    """Return structured {clause_ref, heading, text, block_id} items from an encrypted DOCX revision."""
    try:
        raw = read_encrypted_blob(src_rev.storage_relpath)
        parsed, _ = parse_docx_to_content_json(raw, seed_prefix=f"{src_rev.source_code}-v{src_rev.revision_number}")
    except Exception:
        return []

    entries: list[dict[str, Any]] = []
    current_clause = ""
    for block in parsed.get("blocks", []):
        txt = str(block.get("text", "")).strip()
        if not txt:
            continue
        if block.get("type") == "heading":
            current_clause = txt
        entries.append(
            {
                "clause_ref": current_clause or None,
                "text": txt,
                "block_id": block.get("block_id"),
            }
        )
    return entries


def _extract_from_source(
    doc: Document,
    src_rev: SourceFileRevision,
) -> list[dict[str, Any]]:
    """
    Scan one source revision's actual text for effective_date, liability_cap, and notice_period.
    Returns candidate source records; never invents missing values (uses None for unknown).
    """
    if src_rev.is_unavailable:
        return []

    is_agreement = doc.source_code == "SRC-AGREEMENT" or "agreement" in doc.title.lower()
    is_commercial = doc.source_code == "SRC-TERMS" or "commercial" in doc.title.lower()
    if not (is_agreement or is_commercial):
        return []

    value_kind = "proposed" if is_commercial else "stated"
    rev_label = (
        f"First Sahyadri agreement"
        if (doc.source_code == "SRC-AGREEMENT" and src_rev.revision_number == 1)
        else f"{doc.title} (v{src_rev.revision_number})"
    )

    if src_rev.mime_type.endswith("wordprocessingml.document"):
        entries = _extract_docx_clause_entries(src_rev)
    else:
        entries = [
            {"clause_ref": None, "text": s, "block_id": None}
            for s in _split_sentences(src_rev.extracted_text or "")
        ]

    findings: list[dict[str, Any]] = []
    found_keys: set[str] = set()

    for entry in entries:
        text = entry["text"]
        clause_ref = entry["clause_ref"]
        lower_t = text.lower()
        lower_c = (clause_ref or "").lower()

        # 1. Effective date
        if "effective_date" not in found_keys and (
            "effective date" in lower_c or "takes effect" in lower_t or "effective date" in lower_t
        ):
            m = DATE_PATTERN.search(text)
            if m:
                val = m.group(1)
                if value_kind == "proposed":
                    val = f"{val} (proposed)"
                label = f"{rev_label}, {_short_clause(clause_ref)}" if clause_ref else rev_label
                findings.append(
                    {
                        "field_key": "effective_date",
                        "extracted_value": val,
                        "value_kind": value_kind,
                        "source_label": label,
                        "clause_ref": clause_ref or "Proposed effective date",
                        "quote_text": text,
                        "anchor_block_id": entry["block_id"],
                    }
                )
                found_keys.add("effective_date")

        # 2. Liability cap
        if "liability_cap" not in found_keys and (
            "liability" in lower_c or "liability" in lower_t
        ):
            m = INR_AMOUNT_PATTERN.search(text)
            if m:
                val = m.group(1).replace("  ", " ")
                if value_kind == "proposed":
                    val = f"{val} (proposed)"
                label = f"{rev_label}, {_short_clause(clause_ref)}" if clause_ref else rev_label
                findings.append(
                    {
                        "field_key": "liability_cap",
                        "extracted_value": val,
                        "value_kind": value_kind,
                        "source_label": label,
                        "clause_ref": clause_ref or "Proposed liability cap",
                        "quote_text": text,
                        "anchor_block_id": entry["block_id"],
                    }
                )
                found_keys.add("liability_cap")

        # 3. Notice period (never report 0 days when missing!)
        if "notice_period" not in found_keys and ("notice" in lower_c or "notice" in lower_t):
            if NO_NOTICE_PATTERN.search(text):
                findings.append(
                    {
                        "field_key": "notice_period",
                        "extracted_value": None,
                        "value_kind": "missing",
                        "source_label": f"{rev_label}, Notice period",
                        "clause_ref": clause_ref or "Notice period",
                        "quote_text": text,
                        "anchor_block_id": entry["block_id"],
                    }
                )
                found_keys.add("notice_period")
            else:
                m = NOTICE_DAYS_PATTERN.search(text)
                if m:
                    label = f"{rev_label}, {_short_clause(clause_ref)}" if clause_ref else rev_label
                    findings.append(
                        {
                            "field_key": "notice_period",
                            "extracted_value": m.group(1),
                            "value_kind": value_kind,
                            "source_label": label,
                            "clause_ref": clause_ref or "Notice period",
                            "quote_text": text,
                            "anchor_block_id": entry["block_id"],
                        }
                    )
                    found_keys.add("notice_period")

    # If this agreement has NO notice clause at all, record explicit missing source entry.
    if is_agreement and "notice_period" not in found_keys:
        findings.append(
            {
                "field_key": "notice_period",
                "extracted_value": None,
                "value_kind": "missing",
                "source_label": rev_label,
                "clause_ref": None,
                "quote_text": f"{rev_label} has no notice-period clause.",
                "anchor_block_id": None,
            }
        )

    return findings


def _short_clause(clause_ref: Optional[str]) -> str:
    if not clause_ref:
        return ""
    m = re.match(r"^(\d+)\.", clause_ref.strip())
    if m:
        return f"clause {m.group(1)}"
    return clause_ref.strip().lower()


def _normalize_value_for_compare(val: Optional[str]) -> str:
    if not val:
        return ""
    cleaned = re.sub(r"\s*\(proposed\)\s*", "", val, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def recompute_finding_status(sources: list[ReviewFindingSource]) -> str:
    stated_values = {
        _normalize_value_for_compare(s.extracted_value)
        for s in sources
        if s.value_kind in ("stated", "proposed") and s.extracted_value
    }
    if not stated_values:
        return "unknown"
    if len(stated_values) > 1:
        return "conflict"
    return "matched"


FIELD_LABELS: list[tuple[str, str]] = [
    ("effective_date", "Effective date"),
    ("liability_cap", "Liability cap"),
    ("notice_period", "Notice period"),
]


def extract_review_findings_for_matter(
    db: Session,
    matter_id: str,
    *,
    only_initial_revisions: bool = True,
    specific_source_revision_id: Optional[str] = None,
) -> list[ReviewFinding]:
    """
    Populate or update review table rows for a matter from real source documents.

    - Never overwrites an existing lawyer correction or partner approval.
    - When `only_initial_revisions=True` (default), extracts from revision 1 sources
      so existing V1 findings stay pinned to V1 even after V2 is uploaded.
    - When `specific_source_revision_id` is passed (e.g., after V2 is uploaded),
      appends that source revision's extracted entries alongside V1 without redirecting V1!
    """
    # Ensure all three core rows exist.
    findings_by_key: dict[str, ReviewFinding] = {}
    for key, label in FIELD_LABELS:
        existing = db.scalar(
            select(ReviewFinding).where(
                ReviewFinding.matter_id == matter_id,
                ReviewFinding.field_key == key,
            )
        )
        if existing is None:
            existing = ReviewFinding(
                matter_id=matter_id,
                field_key=key,
                label=label,
                review_status="unknown",
            )
            db.add(existing)
            db.flush()
        findings_by_key[key] = existing

    if specific_source_revision_id:
        src_revs = []
        one = db.get(SourceFileRevision, specific_source_revision_id)
        if one is not None and one.matter_id == matter_id:
            src_revs = [one]
    else:
        stmt = select(SourceFileRevision).where(SourceFileRevision.matter_id == matter_id)
        if only_initial_revisions:
            stmt = stmt.where(SourceFileRevision.revision_number == 1)
        src_revs = list(db.scalars(stmt.order_by(SourceFileRevision.created_at.asc())).all())

    for src_rev in src_revs:
        doc = db.get(Document, src_rev.document_id)
        if doc is None:
            continue
        extracted = _extract_from_source(doc, src_rev)
        for item in extracted:
            finding = findings_by_key.get(item["field_key"])
            if finding is None:
                continue
            # Avoid duplicating the exact same (finding, source_file_revision_id).
            dup = db.scalar(
                select(ReviewFindingSource).where(
                    ReviewFindingSource.finding_id == finding.id,
                    ReviewFindingSource.source_file_revision_id == src_rev.id,
                )
            )
            if dup is not None:
                continue
            status_str = (
                "unavailable"
                if src_rev.is_unavailable
                else ("older_version" if src_rev.is_archived else "current")
            )
            db.add(
                ReviewFindingSource(
                    finding_id=finding.id,
                    source_file_revision_id=src_rev.id,
                    extracted_value=item["extracted_value"],
                    value_kind=item["value_kind"],
                    source_label=item["source_label"],
                    clause_ref=item["clause_ref"],
                    quote_text=item["quote_text"],
                    anchor_block_id=item["anchor_block_id"],
                    source_status=status_str,
                )
            )

    db.flush()

    for finding in findings_by_key.values():
        sources = list(
            db.scalars(
                select(ReviewFindingSource).where(ReviewFindingSource.finding_id == finding.id)
            ).all()
        )
        finding.review_status = recompute_finding_status(sources)
        db.add(finding)

    db.flush()
    return list(findings_by_key.values())
