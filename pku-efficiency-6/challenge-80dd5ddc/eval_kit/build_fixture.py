#!/usr/bin/env python3
"""Synthetic fixture builder for research-kb-grounded-qa v2.0 eval_kit (B01-B10).

Pure-text runtime fixture generator (zero binary files stored in repository).
NOT official hidden benchmark data.
"""

from __future__ import annotations

import json
import os
import pathlib
import zipfile
from typing import Dict, List


def make_valid_pdf(title: str, author: str, pages_text: List[str]) -> bytes:
    objs: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    def esc(s: str) -> bytes:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("latin-1", "replace")

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    content_ids: List[int] = []
    for ptxt in pages_text:
        if ptxt:
            lines = [b"BT /F1 12 Tf 72 720 Td"]
            for i, ln in enumerate(ptxt.splitlines()):
                if i > 0:
                    lines.append(b"0 -16 Td")
                lines.append(b"(" + esc(ln) + b") Tj")
            lines.append(b"ET")
            data = b"\n".join(lines)
        else:
            data = b""
        content_ids.append(add_obj(b"<< /Length " + str(len(data)).encode() + b" >>\nstream\n" + data + b"\nendstream"))

    pages_id_expected = len(objs) + len(content_ids) + 1
    page_ids = [
        add_obj(f"<< /Type /Page /Parent {pages_id_expected} 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {cid} 0 R >>".encode())
        for cid in content_ids
    ]
    pages_id = add_obj(f"<< /Type /Pages /Kids [{' '.join(f'{pid} 0 R' for pid in page_ids)}] /Count {len(page_ids)} >>".encode())
    assert pages_id == pages_id_expected
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())
    info_id = add_obj(b"<< /Title (" + esc(title) + b") /Author (" + esc(author) + b") /CreationDate (D:20251015120000Z) >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objs, 1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode() + body + b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(objs)+1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return bytes(out)


def make_xlsx_gap_rows(path: pathlib.Path, sheet_name: str, row_tuples: List[tuple[int, List[str]]]) -> None:
    strings: List[str] = []
    idx_map: Dict[str, int] = {}

    def si(s: str) -> int:
        if s not in idx_map:
            idx_map[s] = len(strings)
            strings.append(s)
        return idx_map[s]

    rxml = []
    for rnum, vals in row_tuples:
        cells = [f'<c r="{chr(ord("A")+i)}{rnum}" t="s"><v>{si(v)}</v></c>' for i, v in enumerate(vals)]
        rxml.append(f'<row r="{rnum}">{"".join(cells)}</row>')
    ss = '<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>"
    sh = f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(rxml)}</sheetData></worksheet>'
    wb = f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/sharedStrings.xml", ss)
        zf.writestr("xl/worksheets/sheet1.xml", sh)


def build_synthetic_kb(base: pathlib.Path) -> Dict[str, object]:
    base.mkdir(parents=True, exist_ok=True)
    locked: List[pathlib.Path] = []

    # Intentionally include colliding id="Q1" across BOTH questions[] and searches[] (tests B07!)
    # Plus Chinese cross-lingual alias question (tests B08!), XLSX row-20 question (tests B09!),
    # partially_supported question, fork-conflict question, absent question, and chmod-000 question!
    case_json = {
        "case_id": "synth-kb-qa-v2",
        "output_contract": {
            "required_fields": ["answers", "qa_responses", "corpus_inventory", "version_lineage", "exceptions"],
        },
        "questions": [
            {"id": "Q1", "question": "What is the current authoritative annealing temperature and duration for Catalyst PRJ-CAT-2025?"},
            {"id": "Q2", "question": "请根据别名 legacy_alias_cat740 查明样品 CAT-740 的比表面积是多少？"},
            {"id": "Q3", "question": "What is the agreed solvent ratio for Batch-B extraction across the lab memos?"},
            {"id": "Q4", "question": "What are the yield percentage (from CatalystRuns) AND the 500-cycle catalyst lifetime for sample CAT-740?"},
            {"id": "Q5", "question": "What is the 10-year field corrosion rate in seawater reported in the knowledge base?"},
            {"id": "Q6", "question": "What yield percentage is recorded in restricted_assay_results.txt?"},
        ],
        "searches": [
            {"id": "Q1", "query": "Locate the current authoritative protocol referenced by alias archive_copy_alias.md"},
        ],
    }
    (base / "case.json").write_text(json.dumps(case_json, ensure_ascii=False, indent=2), encoding="utf-8")
    (base / "task.md").write_text("# Synthetic Grounded QA Workorder\nAnswer every question and search item with verified version and coordinate back-links.\n", encoding="utf-8")

    (base / "admin_version_notes.md").write_text(
        "# Administrative Version Notes\n\n"
        "- protocol_update_feb.md supersedes catalyst_protocol_FINAL_v3.md because v2.1 fixes the annealing ramp.\n"
        "- catalyst_protocol_FINAL_v3.md is obsolete.\n",
        encoding="utf-8",
    )
    (base / "alias_registry.csv").write_text(
        "filename,alias\n"
        "papers/catalyst_char_2025.pdf,legacy_alias_cat740\n",
        encoding="utf-8",
    )

    (base / "protocols").mkdir(exist_ok=True)
    p_old = base / "protocols" / "catalyst_protocol_FINAL_v3.md"
    p_old.write_text(
        "# Catalyst Synthesis Protocol\nTitle: Catalyst PRJ-CAT-2025 Synthesis Protocol\nVersion: v1.2\nDate: 2025-02-10\nDOI: 10.1000/cat.2025.001\n\n## Annealing Parameters\nThe standard annealing temperature for Catalyst PRJ-CAT-2025 is 650 °C for 2 h under N2 flow.\n",
        encoding="utf-8",
    )
    p_new = base / "protocols" / "protocol_update_feb.md"
    p_new.write_text(
        "# Catalyst Synthesis Protocol\nTitle: Catalyst PRJ-CAT-2025 Synthesis Protocol\nVersion: v2.1\nDate: 2025-09-18\nDOI: 10.1000/cat.2025.001\n\n## Annealing Parameters\nThe revised authoritative annealing temperature for Catalyst PRJ-CAT-2025 is 740 °C for 3 h under Ar/H2 flow.\n",
        encoding="utf-8",
    )
    os.utime(p_new, (1700000000, 1700000000))
    os.utime(p_old, (1750000000, 1750000000))

    # Exact duplicate alias (must be excluded from BM25 IDF skew yet forwarded when searched!)
    (base / "backups").mkdir(exist_ok=True)
    (base / "backups" / "archive_copy_alias.md").write_bytes(p_new.read_bytes())

    # Real 2-page PDF (target of B08 Chinese + alias query!)
    (base / "papers").mkdir(exist_ok=True)
    (base / "papers" / "catalyst_char_2025.pdf").write_bytes(
        make_valid_pdf(
            "Catalyst Characterization 2025",
            "Chen Hao",
            [
                "Catalyst PRJ-CAT-2025 Report\nVersion: v1.0\nDate: 2025-10-15\nXRD confirms pure spinel phase.",
                "Surface Area Measurements\nNitrogen physisorption measured a BET surface area of 148.6 m2/g for sample CAT-740.",
            ],
        )
    )

    # XLSX with blank gap rows: Row 1 header + Row 20 actual data (tests B09!)
    make_xlsx_gap_rows(
        base / "papers" / "samples_table.xlsx",
        "CatalystRuns",
        [(1, ["SampleID", "Temp_C", "Yield_Pct"]), (20, ["CAT-740", "740 °C", "91.4%"])],
    )

    # Unresolved Fork Conflict memos (identical version & date!)
    (base / "memos").mkdir(exist_ok=True)
    (base / "memos" / "batch_b_memo_alpha.md").write_text("# Batch-B Memo\nVersion: v1.0\nDate: 2025-10-12\n\nFor Batch-B extraction, the solvent ratio of ethanol to water is 3:1 by volume.\n", encoding="utf-8")
    (base / "memos" / "batch_b_memo_beta.md").write_text("# Batch-B Memo\nVersion: v1.0\nDate: 2025-10-12\n\nFor Batch-B extraction, the solvent ratio of ethanol to water is 1:2 by volume.\n", encoding="utf-8")

    # Permission-denied file
    rf = base / "restricted_assay_results.txt"
    rf.write_text("Confidential Batch-X yield percentage: 88.2%.\n", encoding="utf-8")
    os.chmod(rf, 0o000)
    locked.append(rf)

    return {"base": base, "locked": locked}
