#!/usr/bin/env python3
"""Read-Only Ingestion, Evidence Indexing, Section Segmentation & Boundary-Safe Quote Verification (v3.1)
for methods-stats-auditor (challenge-9e7302fd).

v3.1 hardening:
1. Per-page scanned-PDF detection: flags mixed text+scanned PDFs (`ERR_PDF_SCANNED_PAGES`) as well as
   fully scanned PDFs (`ERR_SCANNED_NO_TEXT`) and zero-byte manuscripts (`ERR_EMPTY_MANUSCRIPT`).
2. Boundary-safe quote verification: preserves `<=`/`>=`/`<`/`>`/`=` distinctly AND enforces complete
   signed numeric-token boundaries so `0.27` CANNOT match `-0.27`, `p = .01` CANNOT match `p = .019`,
   and `HR >= 1.0` CANNOT match `HR <= 1.0`.
3. Consistent GB18030/UTF-8 decoding cascade shared with `replay_stats_audit.py`.
"""

from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile


FIVE_FACETS: List[Tuple[str, str]] = [
    ("study_design", "研究设计审查"),
    ("variable_definitions", "变量定义审查"),
    ("statistical_methods", "统计方法审查"),
    ("sample_size_and_power", "样本量与检验效能审查"),
    ("results_reporting", "结果报告审查"),
]

SIX_DIMENSIONS: List[Tuple[str, str]] = [
    ("factual_verification", "事实核验"),
    ("citation_support", "引用支持"),
    ("method_design", "方法设计"),
    ("statistical_reporting", "统计报告"),
    ("argument_chain", "论证链"),
    ("academic_norms", "学术规范"),
]

VALID_FINDING_TYPES = {
    "confirmed_numeric_or_method_error",
    "unreported_or_missing_evidence",
    "reporting_norm_gap",
    "advisory_suggestion",
    "verified_consistent",
    "needs_human_verification",
}

VALID_SEVERITIES = {"critical", "major", "minor", "advisory", "none"}


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_available_tools() -> Dict[str, Any]:
    mods = {}
    for m in ("fitz", "pypdf", "pdfplumber", "scipy", "numpy", "pandas", "openpyxl"):
        try:
            __import__(m)
            mods[m] = True
        except Exception:
            mods[m] = False
    bins = {b: bool(shutil.which(b)) for b in ("pdftotext", "pdftoppm", "tesseract")}
    return {"python_version": sys.version.split()[0], "python_modules": mods, "cli_binaries": bins}


def decode_bytes_cascade(raw: bytes) -> Tuple[str, str]:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def sniff_file(path: pathlib.Path) -> Dict[str, Any]:
    ext = path.suffix.lower()
    out: Dict[str, Any] = {
        "ext": ext, "detected_type": "unknown", "size_bytes": 0,
        "readable": False, "error_code": None, "error_detail": None,
    }
    try:
        st = path.lstat()
    except OSError as exc:
        out["error_code"] = "ERR_STAT_FAILED"
        out["error_detail"] = str(exc)
        return out
    if path.is_symlink() and not path.exists():
        out["detected_type"] = "broken_symlink"
        out["error_code"] = "ERR_BROKEN_SYMLINK"
        out["error_detail"] = "Broken symlink"
        return out
    out["size_bytes"] = st.st_size
    if st.st_size == 0:
        out["detected_type"] = "empty"
        out["readable"] = True
        out["error_code"] = "ERR_EMPTY_FILE"
        out["error_detail"] = "Zero-byte file"
        return out
    try:
        with path.open("rb") as f:
            head = f.read(4096)
    except PermissionError as exc:
        out["error_code"] = "ERR_PERMISSION_DENIED"
        out["error_detail"] = str(exc)
        return out
    except OSError as exc:
        out["error_code"] = "ERR_READ_FAILED"
        out["error_detail"] = str(exc)
        return out

    out["readable"] = True
    stripped = head.lstrip()
    if head.startswith(b"%PDF-"):
        out["detected_type"] = "pdf"
    elif head.startswith(b"PK\x03\x04"):
        out["detected_type"] = ext.lstrip(".") if ext in (".docx", ".xlsx", ".pptx") else "zip"
    elif stripped.lower().startswith((b"<!doctype html", b"<html")):
        out["detected_type"] = "html"
        if ext == ".pdf":
            out["error_code"] = "ERR_DISGUISED_EXTENSION"
            out["error_detail"] = "HTML disguised as .pdf"
    elif ext == ".json" and stripped.startswith((b"{", b"[")):
        out["detected_type"] = "json"
    elif ext in (".csv", ".tsv"):
        out["detected_type"] = ext.lstrip(".")
    elif b"\x00" in head[:512]:
        out["detected_type"] = "binary"
    else:
        out["detected_type"] = "text"

    if ext in (".docx", ".xlsx", ".pptx") and out["detected_type"] != ext.lstrip(".") and not out["error_code"]:
        out["error_code"] = "ERR_CORRUPT_OR_DISGUISED_OOXML"
        out["error_detail"] = f"Extension {ext} but detected {out['detected_type']}"
    if ext == ".pdf" and out["detected_type"] != "pdf" and not out["error_code"]:
        out["error_code"] = "ERR_CORRUPT_OR_DISGUISED_PDF"
        out["error_detail"] = f"Extension .pdf but detected {out['detected_type']}"
    return out


def _extract_pdf_pages(path: pathlib.Path) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        if getattr(doc, "needs_pass", False):
            doc.close()
            return [], "fitz", "ERR_PDF_ENCRYPTED"
        pages = [{"page": i, "text": p.get_text("text") or ""} for i, p in enumerate(doc, 1)]
        doc.close()
        return pages, "fitz", None
    except Exception:
        pass
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            return [], "pypdf", "ERR_PDF_ENCRYPTED"
        pages = [{"page": i, "text": p.extract_text() or ""} for i, p in enumerate(reader.pages, 1)]
        return pages, "pypdf", None
    except Exception:
        pass
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
            if proc.returncode == 0 and proc.stdout:
                raw_pages = proc.stdout.split("\x0c")
                pages = [{"page": i, "text": t} for i, t in enumerate(raw_pages, 1) if t.strip() or i < len(raw_pages)]
                return pages, "pdftotext", None
        except Exception:
            pass
    try:
        raw = path.read_bytes()
        if b"%%EOF" not in raw[-2048:] and b"endobj" not in raw:
            return [], "pure_python_pdf", "ERR_PDF_TRUNCATED_OR_CORRUPT"
        streams = re.findall(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.DOTALL)
        page_objs = len(re.findall(rb"/Type\s*/Page\b(?!s)", raw))
        if streams and page_objs >= 1:
            pages_out: List[Dict[str, Any]] = []
            for p_idx, st_bytes in enumerate(streams[:max(page_objs, len(streams))], 1):
                matches = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", st_bytes)
                txt = "\n".join(
                    m.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")")
                    for m in matches
                )
                pages_out.append({"page": p_idx, "text": txt})
            while len(pages_out) < page_objs:
                pages_out.append({"page": len(pages_out) + 1, "text": ""})
            return pages_out, "pure_python_pdf", None
        matches = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw)
        txt = "\n".join(m.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")") for m in matches)
        return ([{"page": 1, "text": txt}] if txt.strip() else []), "pure_python_pdf", None
    except Exception as exc:
        return [], "pure_python_pdf", f"ERR_PDF_EXTRACT:{exc}"


def _col_letters_to_idx(col_ref: str) -> int:
    idx = 0
    for ch in col_ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_ooxml(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"text": "", "segments": [], "tables": [], "error": None}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            if kind == "docx" and "word/document.xml" in names:
                root = ET.fromstring(zf.read("word/document.xml"))
                paras = []
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        t = "".join(n.text or "" for n in p.iter() if n.tag.endswith("}t")).strip()
                        if t:
                            paras.append(t)
                            out["segments"].append({"locator": f"paragraph:{len(paras)}", "text": t})
                out["text"] = "\n".join(paras)
            elif kind == "xlsx":
                shared: List[str] = []
                if "xl/sharedStrings.xml" in names:
                    sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sroot.iter():
                        if si.tag.endswith("}si"):
                            shared.append("".join(n.text or "" for n in si.iter() if n.tag.endswith("}t")))
                sheet_names: List[str] = []
                if "xl/workbook.xml" in names:
                    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                    for sh in wb_root.iter():
                        if sh.tag.endswith("}sheet") and sh.attrib.get("name"):
                            sheet_names.append(sh.attrib["name"])
                sheets = sorted(
                    (n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                    key=lambda x: int(re.search(r"sheet(\d+)", x).group(1)) if re.search(r"sheet(\d+)", x) else 0,
                )
                lines = []
                for sidx, sn in enumerate(sheets, 1):
                    sname = sheet_names[sidx - 1] if sidx - 1 < len(sheet_names) else f"sheet{sidx}"
                    sroot = ET.fromstring(zf.read(sn))
                    rows_out: List[List[str]] = []
                    row_nums: List[int] = []
                    raw_lines: List[str] = []
                    fallback_r = 0
                    for row in sroot.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        fallback_r += 1
                        phys_r = int(row.attrib["r"]) if row.attrib.get("r", "").isdigit() else fallback_r
                        cells_map: Dict[int, str] = {}
                        col_cursor = 0
                        for c in list(row):
                            if not c.tag.endswith("}c"):
                                continue
                            cref = c.attrib.get("r", "")
                            m_col = re.match(r"([A-Za-z]+)", cref)
                            cidx = _col_letters_to_idx(m_col.group(1)) if m_col else col_cursor
                            col_cursor = cidx + 1
                            ct = c.attrib.get("t", "")
                            ve = next((ch for ch in list(c) if ch.tag.endswith("}v")), None)
                            ie = next((ch for ch in list(c) if ch.tag.endswith("}is")), None)
                            v = ""
                            if ct == "s" and ve is not None and (ve.text or "").isdigit():
                                ii = int(ve.text)
                                v = shared[ii] if ii < len(shared) else ""
                            elif ct == "inlineStr" and ie is not None:
                                v = "".join(n.text or "" for n in ie.iter() if n.tag.endswith("}t"))
                            elif ve is not None and ve.text is not None:
                                v = ve.text
                            cells_map[cidx] = v
                        if cells_map:
                            max_c = max(cells_map.keys())
                            vals = [cells_map.get(ci, "") for ci in range(max_c + 1)]
                            if any(x.strip() for x in vals):
                                rows_out.append(vals)
                                row_nums.append(phys_r)
                                ln = " | ".join(vals)
                                raw_lines.append(ln)
                                lines.append(ln)
                                out["segments"].append({"locator": f"{sname}:row:{phys_r}", "text": ln})
                    out["tables"].append({
                        "sheet": sname,
                        "rows": rows_out,
                        "row_numbers": row_nums,
                        "raw_lines": raw_lines,
                    })
                out["text"] = "\n".join(lines)
    except Exception as exc:
        out["error"] = f"ERR_OOXML:{exc}"
    return out


def extract_document(path: pathlib.Path, rel_path: str) -> Dict[str, Any]:
    sniff = sniff_file(path)
    doc: Dict[str, Any] = {
        "rel_path": rel_path, "abs_path": str(path), "sha256": None, "sniff": sniff,
        "parse_status": "ok", "method": "none", "text": "", "parsed_json": None,
        "tables": [], "segments": [], "pages": [], "empty_pages": [],
        "error_code": sniff.get("error_code"), "error_detail": sniff.get("error_detail"),
    }
    if not sniff.get("readable"):
        doc["parse_status"] = "unreadable"
        return doc
    try:
        doc["sha256"] = sha256_file(path)
    except Exception as exc:
        doc["parse_status"] = "unreadable"
        doc["error_code"] = "ERR_HASH_FAILED"
        doc["error_detail"] = str(exc)
        return doc

    dtype = sniff["detected_type"]
    if dtype == "empty":
        doc["parse_status"] = "empty"
        doc["error_code"] = "ERR_EMPTY_FILE"
        doc["error_detail"] = "Zero-byte file; source material missing."
        return doc

    if sniff.get("error_code") and str(sniff["error_code"]).startswith("ERR_"):
        doc["parse_status"] = "error"
        return doc

    if dtype == "binary":
        doc["parse_status"] = "binary_unparsed"
        return doc

    if dtype == "pdf":
        pages, method, err = _extract_pdf_pages(path)
        doc["method"] = method
        if err:
            doc["parse_status"] = "error"
            doc["error_code"] = err
            return doc
        page_char_counts = [(p["page"], len(re.sub(r"\s+", "", p["text"]))) for p in pages]
        real_chars = sum(c for _, c in page_char_counts)
        empty_pages = [pg for pg, c in page_char_counts if c < 10]
        if not pages or real_chars < 20:
            doc["parse_status"] = "scanned_or_no_text"
            doc["error_code"] = "ERR_SCANNED_NO_TEXT"
            doc["empty_pages"] = empty_pages
            doc["error_detail"] = f"PDF yielded only {real_chars} non-whitespace characters across {len(pages)} page(s); OCR or human verification needed."
            return doc
        doc["pages"] = pages
        doc["segments"] = [{"locator": f"page:{p['page']}", "text": p["text"]} for p in pages]
        doc["text"] = "\n\n".join(f"--- Page {p['page']} ---\n{p['text']}" for p in pages)
        if empty_pages:
            doc["parse_status"] = "partial_scanned_pages"
            doc["empty_pages"] = empty_pages
            doc["error_code"] = "ERR_PDF_SCANNED_PAGES"
            doc["error_detail"] = f"PDF page(s) {empty_pages} yielded <10 non-whitespace chars (likely scanned/image-only); keep status='partial' and flag needs_human_verification."
        return doc

    if dtype in ("docx", "xlsx"):
        ox = _extract_ooxml(path, dtype)
        doc["method"] = f"stdlib_ooxml_{dtype}"
        if ox["error"]:
            doc["parse_status"] = "error"
            doc["error_code"] = ox["error"]
            return doc
        doc["text"] = ox["text"]
        doc["segments"] = ox["segments"]
        doc["tables"] = ox["tables"]
        return doc

    raw = path.read_bytes()
    text, enc = decode_bytes_cascade(raw)
    doc["method"] = f"text:{enc}"
    doc["text"] = text
    if not text.strip():
        doc["parse_status"] = "empty"
        doc["error_code"] = "ERR_WHITESPACE_ONLY_FILE"
        doc["error_detail"] = "Text file contains only whitespace; source material missing."
        return doc
    raw_lines = text.splitlines()
    doc["segments"] = [{"locator": f"line:{i}", "text": ln} for i, ln in enumerate(raw_lines, 1) if ln.strip()]
    if dtype == "json" or path.suffix.lower() == ".json":
        try:
            doc["parsed_json"] = json.loads(text)
        except Exception as exc:
            doc["parse_status"] = "error"
            doc["error_code"] = "ERR_INVALID_JSON"
            doc["error_detail"] = str(exc)
    elif dtype in ("csv", "tsv"):
        delim = "\t" if dtype == "tsv" else ","
        try:
            rows: List[List[str]] = []
            row_nums: List[int] = []
            kept_raw: List[str] = []
            for lno, raw_ln in enumerate(raw_lines, 1):
                if not raw_ln.strip():
                    continue
                parsed_r = next(csv.reader([raw_ln], delimiter=delim), [])
                if any(c.strip() for c in parsed_r):
                    rows.append(parsed_r)
                    row_nums.append(lno)
                    kept_raw.append(raw_ln)
            doc["tables"] = [{
                "sheet": path.name,
                "rows": rows,
                "row_numbers": row_nums,
                "raw_lines": kept_raw,
            }]
        except Exception as exc:
            doc["error_code"] = f"ERR_CSV:{exc}"
    return doc


def segment_manuscript_sections(text: str) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    heading_re = re.compile(
        r"^(?:#{1,4}\s*|\d+(?:\.\d+)*\.?\s+)?(abstract|introduction|background|methods?|materials?\s+and\s+methods?|statistical\s+analysis|participants?|study\s+design|results?|tables?|figures?|discussion|limitations?|conclusions?|supplementary|references|摘要|引言|方法|研究方法|统计分析|结果|讨论|局限性|结论)\b",
        re.IGNORECASE,
    )
    sections: List[Dict[str, Any]] = []
    cur_name = "preamble"
    cur_start = 1
    buf: List[str] = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if s and len(s) <= 90 and heading_re.match(s):
            if buf:
                sections.append({"section": cur_name, "line_start": cur_start, "line_end": idx - 1, "text": "\n".join(buf)})
            cur_name = s.lstrip("#").strip()
            cur_start = idx
            buf = [ln]
        else:
            buf.append(ln)
    if buf:
        sections.append({"section": cur_name, "line_start": cur_start, "line_end": len(lines), "text": "\n".join(buf)})
    return sections


def build_evidence_index(docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cards: List[Dict[str, Any]] = []
    idx = 0
    for d in docs:
        if d["parse_status"] not in ("ok", "partial_scanned_pages") or d["rel_path"] in ("case.json", "task.md"):
            continue
        rel = d["rel_path"]
        fsha = d["sha256"]
        if d.get("pages"):
            for p in d["pages"]:
                ptxt = p["text"].strip()
                if not ptxt:
                    continue
                paras = [x.strip() for x in re.split(r"\n\s*\n", ptxt) if x.strip()]
                buf, buf_len, part = [], 0, 0
                for para in paras:
                    if buf and buf_len + len(para) > 1200:
                        idx += 1
                        part += 1
                        cards.append({
                            "evidence_id": f"E{idx:04d}",
                            "source_file": rel, "sha256": fsha,
                            "locator": f"page:{p['page']}:chunk:{part}", "page": p["page"],
                            "text": "\n\n".join(buf),
                        })
                        buf, buf_len = [], 0
                    buf.append(para)
                    buf_len += len(para)
                if buf:
                    idx += 1
                    part += 1
                    cards.append({
                        "evidence_id": f"E{idx:04d}",
                        "source_file": rel, "sha256": fsha,
                        "locator": f"page:{p['page']}" if part == 1 else f"page:{p['page']}:chunk:{part}",
                        "page": p["page"],
                        "text": "\n\n".join(buf),
                    })
        else:
            secs = segment_manuscript_sections(d["text"])
            for s in secs:
                if not s["text"].strip():
                    continue
                slines = s["text"].splitlines()
                cur_start = s["line_start"]
                buf_lines: List[str] = []
                buf_chars = 0
                for offset, ln in enumerate(slines):
                    if buf_lines and buf_chars + len(ln) > 1500:
                        idx += 1
                        cards.append({
                            "evidence_id": f"E{idx:04d}",
                            "source_file": rel, "sha256": fsha,
                            "section": s["section"],
                            "locator": f"lines:{cur_start}-{s['line_start'] + offset - 1}",
                            "text": "\n".join(buf_lines),
                        })
                        buf_lines, buf_chars = [], 0
                        cur_start = s["line_start"] + offset
                    buf_lines.append(ln)
                    buf_chars += len(ln) + 1
                if buf_lines:
                    idx += 1
                    cards.append({
                        "evidence_id": f"E{idx:04d}",
                        "source_file": rel, "sha256": fsha,
                        "section": s["section"],
                        "locator": f"lines:{cur_start}-{s['line_end']}",
                        "text": "\n".join(buf_lines),
                    })
    return cards


def _pdf_clean_text(s: str, keep_line_hyphen: bool = False) -> str:
    """Normalize PDF ligatures/operators/whitespace while strictly preserving signs & inequalities!"""
    s = s.replace("\xad", "").replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    for lig, rep in (("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\ufb00", "ff")):
        s = s.replace(lig, rep)
    if not keep_line_hyphen:
        s = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1\2", s)
    else:
        s = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1-\2", s)
    for ch, rep in (
        ("−", "-"), ("–", "-"), ("—", "-"),
        ("≤", "<="), ("≥", ">="), ("≠", "!="),
        ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"),
    ):
        s = s.replace(ch, rep)
    s = re.sub(r"([=<>:(,\s])-\s*\n\s*(\d)", r"\1-\2", s)
    return re.sub(r"\s+", " ", s.lower()).strip()


def _boundary_safe_find(needle: str, haystack: str) -> bool:
    """Ensure numeric quotes cannot match partial numbers, spaced unary minus, or truncated scientific exponents!"""
    if not needle:
        return False
    starts_num = needle[0] in "0123456789."
    ends_num = needle[-1] in "0123456789"
    pos = 0
    while True:
        idx = haystack.find(needle, pos)
        if idx == -1:
            return False
        ok = True
        if starts_num and idx > 0:
            prev = haystack[idx - 1]
            if prev in "0123456789.":
                ok = False
            else:
                # Skip optional spaces between unary minus and digit (e.g. `− 0.27` vs `0.27`)
                j = idx - 1
                while j > 0 and haystack[j] == " ":
                    j -= 1
                if haystack[j] == "-":
                    before_minus = haystack[j - 1] if j >= 1 else " "
                    if before_minus in " =<>:(,;[{\t\n":
                        ok = False
        end_idx = idx + len(needle)
        if ok and ends_num and end_idx < len(haystack):
            nxt = haystack[end_idx]
            if nxt in "0123456789":
                ok = False
            elif nxt == "." and end_idx + 1 < len(haystack) and haystack[end_idx + 1].isdigit():
                ok = False
            elif nxt in "eE" and re.match(r"^[eE][+-]?\d", haystack[end_idx:end_idx + 5]):
                ok = False
            elif re.match(r"^\s*[×xX*·]\s*10", haystack[end_idx:end_idx + 12]):
                ok = False
        if ok:
            return True
        pos = idx + 1


def _operator_safe_tokens(s: str) -> str:
    """Normalize punctuation while keeping comparison operators & scientific `x` distinct!"""
    t = s.replace("<=", " __le__ ").replace(">=", " __ge__ ").replace("!=", " __ne__ ")
    t = t.replace("<", " __lt__ ").replace(">", " __gt__ ").replace("=", " __eq__ ")
    t = t.replace("×", " x ").replace("·", " x ")
    t = re.sub(r"[^a-z0-9\u4e00-\u9fff._%+/-]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def verify_quote_in_text(quote: str, source_text: str) -> Dict[str, Any]:
    """Verify verbatim quote exists in source_text with strict operator & signed-number boundaries."""
    raw_q = str(quote or "").strip()
    if not raw_q:
        return {"matched": False, "reason": "EMPTY_QUOTE"}
    substantive = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", raw_q)
    if len(substantive) < 3:
        return {"matched": False, "reason": "TRIVIAL_OR_NON_SUBSTANTIVE_QUOTE"}

    for keep_h in (False, True):
        q = _pdf_clean_text(raw_q, keep_line_hyphen=keep_h)
        s = _pdf_clean_text(source_text, keep_line_hyphen=keep_h)
        if _boundary_safe_find(q, s):
            return {"matched": True, "match_type": "exact_normalized"}
        qa = _operator_safe_tokens(q)
        sa = _operator_safe_tokens(s)
        if len(qa) >= 6 and _boundary_safe_find(qa, sa):
            return {"matched": True, "match_type": "operator_and_boundary_normalized"}
    return {"matched": False, "reason": "QUOTE_NOT_FOUND"}


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
