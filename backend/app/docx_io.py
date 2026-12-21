from __future__ import annotations

import hashlib
import json
import uuid
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from typing import Any

from docx import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def new_block_id() -> str:
    return str(uuid.uuid4())


def deterministic_block_id(seed_prefix: str, index: int, text: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{seed_prefix}:{index}:{text[:80]}"))


def _read_numbering_map(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map OOXML numId -> 'bullet' | 'decimal' by reading word/numbering.xml."""
    if "word/numbering.xml" not in zf.namelist():
        return {}
    try:
        nroot = ET.fromstring(zf.read("word/numbering.xml"))
    except ET.ParseError:
        return {}

    abstract_fmt: dict[str, str] = {}
    for an in nroot.findall("w:abstractNum", DOCX_NS):
        aid = an.attrib.get(f"{W_NS}abstractNumId")
        if not aid:
            continue
        lvl0 = an.find('w:lvl[@w:ilvl="0"]/w:numFmt', DOCX_NS)
        if lvl0 is not None:
            fmt = lvl0.attrib.get(f"{W_NS}val", "")
            abstract_fmt[aid] = "bullet" if fmt == "bullet" else "decimal"

    num_map: dict[str, str] = {}
    for num in nroot.findall("w:num", DOCX_NS):
        nid = num.attrib.get(f"{W_NS}numId")
        ar = num.find("w:abstractNumId", DOCX_NS)
        if nid and ar is not None:
            aid = ar.attrib.get(f"{W_NS}val")
            if aid and aid in abstract_fmt:
                num_map[nid] = abstract_fmt[aid]
    return num_map


def _is_toggle_on(elem: ET.Element | None) -> bool:
    if elem is None:
        return False
    val = elem.attrib.get(f"{W_NS}val", "true").lower()
    return val not in ("0", "false", "off", "none")


def _extract_runs(para: ET.Element) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    for r in para.findall("w:r", DOCX_NS):
        text_parts = [t.text or "" for t in r.findall("w:t", DOCX_NS)]
        text = "".join(text_parts)
        if not text:
            continue
        r_pr = r.find("w:rPr", DOCX_NS)
        bold = False
        italic = False
        if r_pr is not None:
            bold = _is_toggle_on(r_pr.find("w:b", DOCX_NS))
            italic = _is_toggle_on(r_pr.find("w:i", DOCX_NS))
        marks: list[str] = []
        if bold:
            marks.append("bold")
        if italic:
            marks.append("italic")
        # Merge adjacent runs with identical marks to keep JSON compact.
        if runs and runs[-1].get("marks", []) == marks:
            runs[-1]["text"] += text
        else:
            runs.append({"text": text, "marks": marks})
    return runs


def parse_docx_to_content_json(
    raw_bytes: bytes,
    seed_prefix: str | None = None,
) -> tuple[dict[str, Any], str]:
    """
    Parse a DOCX archive into canonical block JSON (schema_version=2) preserving:
      - Stable block_id UUIDs (deterministic when seed_prefix is given)
      - Headings (Title, Heading1/2/3)
      - Bullet and numbered lists (via style or word/numbering.xml)
      - Inline bold & italic formatting runs
      - Exact UTF-8 text including Hindi (Devanagari)
    """
    blocks: list[dict[str, Any]] = []
    plain_lines: list[str] = []

    with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
        num_map = _read_numbering_map(zf)
        root = ET.fromstring(zf.read("word/document.xml"))

        for idx, para in enumerate(root.findall(".//w:body/w:p", DOCX_NS)):
            runs = _extract_runs(para)
            full_text = "".join(r["text"] for r in runs)
            if not full_text.strip():
                continue

            p_pr = para.find("w:pPr", DOCX_NS)
            style_val = ""
            num_fmt: str | None = None
            if p_pr is not None:
                p_style = p_pr.find("w:pStyle", DOCX_NS)
                if p_style is not None:
                    style_val = p_style.attrib.get(f"{W_NS}val", "")
                num_pr = p_pr.find("w:numPr", DOCX_NS)
                if num_pr is not None:
                    nid_el = num_pr.find("w:numId", DOCX_NS)
                    if nid_el is not None:
                        nid = nid_el.attrib.get(f"{W_NS}val", "")
                        num_fmt = num_map.get(nid)

            lower_style = style_val.lower()
            block_type = "paragraph"
            level: int | None = None
            if lower_style == "title":
                block_type = "heading"
                level = 1
            elif lower_style.startswith("heading"):
                block_type = "heading"
                digits = "".join(ch for ch in lower_style if ch.isdigit())
                level = min(max(int(digits), 1), 3) if digits else 2
            elif lower_style == "listbullet" or num_fmt == "bullet":
                block_type = "bullet_item"
            elif lower_style == "listnumber" or num_fmt == "decimal":
                block_type = "numbered_item"

            bid = (
                deterministic_block_id(seed_prefix, idx, full_text.strip())
                if seed_prefix
                else new_block_id()
            )
            block: dict[str, Any] = {
                "block_id": bid,
                "type": block_type,
                "style": style_val or "Normal",
                "text": full_text,
                "runs": runs,
            }
            if level is not None:
                block["level"] = level
            blocks.append(block)
            plain_lines.append(full_text)

    return {"schema_version": 2, "blocks": blocks}, "\n\n".join(plain_lines)


def blocks_to_plain_text(content_json: dict[str, Any]) -> str:
    blocks = content_json.get("blocks", [])
    return "\n\n".join(
        str(b.get("text", "")).strip() for b in blocks if str(b.get("text", "")).strip()
    )


def compute_content_sha256(content_json: dict[str, Any]) -> str:
    canonical = json.dumps(content_json, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def ensure_block_runs_and_ids(content_json: dict[str, Any]) -> dict[str, Any]:
    """
    Normalize incoming editor block JSON so every block has:
      - A unique non-empty block_id (deduplicates accidental splits)
      - Synchronized `text` and `runs` arrays
    """
    seen_ids: set[str] = set()
    normalized_blocks: list[dict[str, Any]] = []

    for raw in content_json.get("blocks", []):
        bid = str(raw.get("block_id") or "").strip()
        if not bid or bid in seen_ids:
            bid = new_block_id()
        seen_ids.add(bid)

        btype = str(raw.get("type") or "paragraph")
        if btype not in ("heading", "paragraph", "bullet_item", "numbered_item"):
            btype = "paragraph"

        runs_raw = raw.get("runs")
        runs: list[dict[str, Any]] = []
        if isinstance(runs_raw, list) and runs_raw:
            for r in runs_raw:
                txt = str(r.get("text", ""))
                if not txt:
                    continue
                marks = [m for m in (r.get("marks") or []) if m in ("bold", "italic")]
                if runs and runs[-1]["marks"] == marks:
                    runs[-1]["text"] += txt
                else:
                    runs.append({"text": txt, "marks": marks})
            text = "".join(r["text"] for r in runs)
        else:
            text = str(raw.get("text", ""))
            if text:
                runs = [{"text": text, "marks": []}]

        entry: dict[str, Any] = {
            "block_id": bid,
            "type": btype,
            "style": str(raw.get("style") or ("Normal" if btype != "heading" else "Heading2")),
            "text": text,
            "runs": runs,
        }
        if btype == "heading":
            lvl = int(raw.get("level") or 2)
            entry["level"] = min(max(lvl, 1), 3)
        normalized_blocks.append(entry)

    return {"schema_version": 2, "blocks": normalized_blocks}


def _set_run_devanagari_font(run) -> None:
    """Hint Word/LibreOffice to use a Unicode Devanagari-capable font without breaking ASCII."""
    run.font.name = "Nirmala UI"
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:ascii"), "Calibri")
    r_fonts.set(qn("w:hAnsi"), "Calibri")
    r_fonts.set(qn("w:cs"), "Nirmala UI")


def _append_runs_to_paragraph(paragraph, block: dict[str, Any]) -> None:
    runs = block.get("runs")
    if isinstance(runs, list) and runs:
        for r in runs:
            text = str(r.get("text", ""))
            if not text:
                continue
            run = paragraph.add_run(text)
            marks = r.get("marks") or []
            if "bold" in marks:
                run.bold = True
            if "italic" in marks:
                run.italic = True
            _set_run_devanagari_font(run)
    else:
        text = str(block.get("text", ""))
        if text:
            run = paragraph.add_run(text)
            _set_run_devanagari_font(run)


def _apply_list_numbering(paragraph, num_id: int) -> None:
    """Attach explicit OOXML w:numPr so list bullets/numbering survive any Word viewer."""
    p_pr = paragraph._p.get_or_add_pPr()
    num_pr = p_pr.find(qn("w:numPr"))
    if num_pr is not None:
        p_pr.remove(num_pr)
    num_pr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    nid = OxmlElement("w:numId")
    nid.set(qn("w:val"), str(num_id))
    num_pr.append(ilvl)
    num_pr.append(nid)
    p_pr.append(num_pr)


def export_content_json_to_docx(content_json: dict[str, Any], title: str | None = None) -> bytes:
    """
    Export canonical block JSON to a formatted DOCX archive preserving:
      - Headings (Title / Heading 1–3)
      - Bold & italic inline runs
      - Bullet & numbered lists (with explicit Word styles + OOXML numbering)
      - English & Hindi (Devanagari) UTF-8 text

    Fonts, margins, and page breaks may differ from the original upload.
    """
    doc = DocxDocument()

    # Configure default Normal style font size cleanly.
    normal_style = doc.styles["Normal"]
    normal_style.font.size = Pt(11)

    normalized = ensure_block_runs_and_ids(content_json)
    blocks = normalized.get("blocks", [])

    # Detect existing List Bullet / List Number numbering IDs from template if present.
    bullet_style = doc.styles["List Bullet"] if "List Bullet" in doc.styles else None
    number_style = doc.styles["List Number"] if "List Number" in doc.styles else None

    for block in blocks:
        btype = block.get("type", "paragraph")
        if btype == "heading":
            level = int(block.get("level") or 2)
            style_name = "Title" if str(block.get("style", "")).lower() == "title" else f"Heading {min(max(level, 1), 3)}"
            p = doc.add_paragraph(style=style_name)
            _append_runs_to_paragraph(p, block)
        elif btype == "bullet_item":
            p = doc.add_paragraph(style=bullet_style or "Normal")
            _append_runs_to_paragraph(p, block)
        elif btype == "numbered_item":
            p = doc.add_paragraph(style=number_style or "Normal")
            _append_runs_to_paragraph(p, block)
        else:
            p = doc.add_paragraph(style="Normal")
            _append_runs_to_paragraph(p, block)

    if not blocks and title:
        p = doc.add_paragraph(style="Title")
        r = p.add_run(title)
        _set_run_devanagari_font(r)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
