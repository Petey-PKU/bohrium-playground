#!/usr/bin/env python3
"""Shared read-only ingestion, section segmentation, contract parsing, and quote back-link utilities
for methods-stats-auditor (challenge-9e7302fd)."""

from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import io
import json
import os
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
        out["error_code"] = "WARN_EMPTY_FILE"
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

    if ext == ".pdf" and out["detected_type"] != "pdf" and not out["error_code"]:
        out["error_code"] = "ERR_CORRUPT_OR_DISGUISED_PDF"
        out["error_detail"] = f"Extension .pdf but detected {out['detected_type']}"
    return out


def _extract_pdf_pages(path: pathlib.Path) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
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
        matches = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw)
        txt = "\n".join(m.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")") for m in matches)
        return ([{"page": 1, "text": txt}] if txt.strip() else []), "pure_python_pdf", None
    except Exception as exc:
        return [], "pure_python_pdf", f"ERR_PDF_EXTRACT:{exc}"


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
                sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                lines = []
                for sidx, sn in enumerate(sheets, 1):
                    sroot = ET.fromstring(zf.read(sn))
                    rows_out: List[List[str]] = []
                    for row in sroot.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        vals = []
                        for c in list(row):
                            if not c.tag.endswith("}c"):
                                continue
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
                            vals.append(v)
                        if any(x.strip() for x in vals):
                            rows_out.append(vals)
                            ln = " | ".join(vals)
                            lines.append(ln)
                            out["segments"].append({"locator": f"sheet{sidx}:row{len(rows_out)}", "text": ln})
                    out["tables"].append({"sheet": f"sheet{sidx}", "rows": rows_out})
                out["text"] = "\n".join(lines)
    except Exception as exc:
        out["error"] = f"ERR_OOXML:{exc}"
    return out


def extract_document(path: pathlib.Path, rel_path: str) -> Dict[str, Any]:
    sniff = sniff_file(path)
    doc: Dict[str, Any] = {
        "rel_path": rel_path, "abs_path": str(path), "sha256": None, "sniff": sniff,
        "parse_status": "ok", "method": "none", "text": "", "parsed_json": None,
        "tables": [], "segments": [], "error_code": sniff.get("error_code"), "error_detail": sniff.get("error_detail"),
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

    if sniff.get("error_code") and str(sniff["error_code"]).startswith("ERR_"):
        doc["parse_status"] = "error"
        return doc

    dtype = sniff["detected_type"]
    if dtype == "empty":
        doc["parse_status"] = "empty"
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
        if not pages or sum(len(p["text"].strip()) for p in pages) < 20:
            doc["parse_status"] = "scanned_or_no_text"
            doc["error_code"] = "ERR_SCANNED_NO_TEXT"
            doc["error_detail"] = "PDF yielded <20 characters; OCR or human verification needed."
            return doc
        doc["segments"] = [{"locator": f"page:{p['page']}", "text": p["text"]} for p in pages]
        doc["text"] = "\n\n".join(f"--- Page {p['page']} ---\n{p['text']}" for p in pages)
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
    doc["segments"] = [{"locator": f"line:{i}", "text": ln} for i, ln in enumerate(text.splitlines(), 1) if ln.strip()]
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
            rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
            doc["tables"] = [{"sheet": path.name, "rows": rows}]
        except Exception as exc:
            doc["error_code"] = f"ERR_CSV:{exc}"
    return doc


def parse_case_and_contract(input_dir: pathlib.Path) -> Dict[str, Any]:
    case_json_path = input_dir / "case.json"
    task_md_path = input_dir / "task.md"
    case_data: Dict[str, Any] = {}
    task_text = ""
    if case_json_path.is_file():
        try:
            case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            case_data = {"_parse_error": str(exc)}
    if task_md_path.is_file():
        task_text = task_md_path.read_text(encoding="utf-8", errors="replace")

    case_id = case_data.get("case_id") or case_data.get("id") or case_data.get("task_id") or input_dir.name or "unknown_case"
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    req_fields: List[str] = []
    if isinstance(contract_raw, dict):
        for lk in ("required_fields", "required"):
            if isinstance(contract_raw.get(lk), list):
                req_fields.extend(str(x) for x in contract_raw[lk])
        for dk in ("fields", "properties"):
            v = contract_raw.get(dk)
            if isinstance(v, dict):
                req_fields.extend(str(k) for k in v.keys())
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        req_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        req_fields.append(str(item["name"]))
        meta = {"required_fields", "required", "fields", "properties", "format", "type", "description", "files", "artifacts", "required_files", "expected_files"}
        for k in contract_raw.keys():
            if k not in meta:
                req_fields.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            if isinstance(item, str):
                req_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                req_fields.append(str(item["name"]))

    dedup_fields = list(dict.fromkeys(req_fields))
    return {
        "case_id": str(case_id),
        "case_json": case_data,
        "task_md_text": task_text,
        "output_contract_fields": dedup_fields,
        "output_contract_raw": contract_raw,
    }


def segment_manuscript_sections(text: str) -> List[Dict[str, Any]]:
    """Split manuscript text into labeled sections with line ranges for precise locators."""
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


def _pdf_clean_text(s: str, keep_line_hyphen: bool = False) -> str:
    s = s.replace("\xad", "").replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    for lig, rep in (("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\ufb00", "ff")):
        s = s.replace(lig, rep)
    s = re.sub(r"-\s*\n\s*", "-" if keep_line_hyphen else "", s)
    for ch, rep in (("−", "-"), ("–", "-"), ("—", "-"), ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'")):
        s = s.replace(ch, rep)
    return re.sub(r"\s+", " ", s.lower()).strip()


def verify_quote_in_text(quote: str, source_text: str) -> Dict[str, Any]:
    for keep_h in (False, True):
        q = _pdf_clean_text(quote, keep_line_hyphen=keep_h)
        s = _pdf_clean_text(source_text, keep_line_hyphen=keep_h)
        if not q:
            return {"matched": False, "reason": "EMPTY_QUOTE"}
        if q in s:
            return {"matched": True, "match_type": "exact_normalized"}
        qa = re.sub(r"[^a-z0-9\u4e00-\u9fff.%+=<>/-]+", " ", q).strip()
        sa = re.sub(r"[^a-z0-9\u4e00-\u9fff.%+=<>/-]+", " ", s).strip()
        if len(qa) >= 8 and qa in sa:
            return {"matched": True, "match_type": "punctuation_normalized"}
    return {"matched": False, "reason": "QUOTE_NOT_FOUND"}


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
