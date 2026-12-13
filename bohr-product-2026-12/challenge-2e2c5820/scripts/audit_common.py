#!/usr/bin/env python3
"""Shared pure-stdlib utilities for experiment-feasibility-auditor.

Provides:
- Container tool discovery (PDF, OCR, Office, scientific Python)
- Read-only file inventory, SHA-256 hashing, and magic-byte sniffing
- Coordinate-preserving multi-format extraction (JSON, YAML-like, MD/TXT, CSV/TSV, PDF, OOXML)
- Dynamic /input/case.json + task.md contract & candidate-plan discovery
- Exact Decimal physical/monetary unit conversion with dimensional integrity checks
- Verbatim evidence quote verification against source files on disk
"""

from __future__ import annotations

import csv
import datetime as _dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import difflib
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile


SEVEN_DOMAINS: List[Tuple[str, str]] = [
    ("hypotheses_and_variables", "假设与变量"),
    ("controls", "对照组"),
    ("equipment_and_materials", "设备与材料"),
    ("timeline_cost_and_samples", "时间成本与样本"),
    ("parameter_domains", "参数范围"),
    ("risks_and_contingencies", "风险与异常"),
    ("ethics_and_safety", "伦理与安全"),
]

VALID_RESOURCE_STATES = {
    "available",
    "outsourceable",
    "procurement_needed",
    "unavailable",
    "unverified_missing_spec",
}

VALID_CHECK_STATUSES = {
    "pass",
    "conditional",
    "fail",
    "missing_prerequisite",
    "conflict",
    "not_applicable",
}

VALID_VERDICTS = {
    "feasible",
    "conditionally_feasible",
    "infeasible",
    "insufficient_information",
}

VALID_PROVENANCE_TYPES = {
    "scientific_source",
    "prospective_planning_contract",
    "plan_document",
    "sop_or_policy",
    "computed_arithmetic",
    "unconfirmed_expert_item",
}

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def load_rules_json() -> Dict[str, Any]:
    rules_path = SKILL_ROOT / "templates" / "unit_and_compliance_rules.json"
    if rules_path.is_file():
        return json.loads(rules_path.read_text(encoding="utf-8"))
    return {"unit_dimensions": {}, "compliance_triggers": []}


def detect_available_tools() -> Dict[str, Any]:
    py_mods: Dict[str, bool] = {}
    for mod in ("fitz", "pypdf", "pypdf2", "pdfplumber", "openpyxl", "yaml", "pandas", "numpy", "scipy", "matplotlib"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False
    cli_bins: Dict[str, Optional[str]] = {}
    for b in ("pdftotext", "pdftoppm", "pdfinfo", "tesseract", "soffice", "libreoffice"):
        cli_bins[b] = shutil.which(b)
    return {
        "python_version": sys.version.split()[0],
        "python_modules": py_mods,
        "cli_binaries": {k: bool(v) for k, v in cli_bins.items()},
    }


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def to_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, (int, float)):
        try:
            return Decimal(str(val))
        except InvalidOperation:
            return None
    if isinstance(val, str):
        s = val.strip().replace(",", "").replace("_", "")
        s = re.sub(r"^[¥￥$€]\s*", "", s)
        m = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)$", s)
        if m:
            try:
                return Decimal(m.group(1))
            except InvalidOperation:
                return None
    return None


def fmt_decimal(d: Decimal, places: int = 6) -> str:
    q = Decimal("10") ** (-places)
    norm = d.quantize(q, rounding=ROUND_HALF_UP).normalize()
    s = format(norm, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s if s != "-0" else "0"


def _build_unit_lookup() -> Tuple[Dict[str, Tuple[str, Decimal]], Dict[str, str]]:
    rules = load_rules_json()
    dims = rules.get("unit_dimensions", {})
    unit_map: Dict[str, Tuple[str, Decimal]] = {}
    currency_map: Dict[str, str] = {}
    for dim_name, spec in dims.items():
        if dim_name == "currency":
            for sym, code in spec.get("symbols", {}).items():
                currency_map[sym.lower()] = code
            continue
        if spec.get("affine"):
            for alias in spec.get("aliases", []):
                unit_map[alias.lower()] = (dim_name, Decimal("1"))
            continue
        for u, factor in spec.get("factors_to_canonical", {}).items():
            unit_map[u.lower()] = (dim_name, Decimal(str(factor)))
    return unit_map, currency_map


_UNIT_MAP, _CURRENCY_MAP = _build_unit_lookup()


def normalize_unit_token(unit: Optional[str]) -> str:
    if not unit:
        return ""
    u = unit.strip()
    u = u.replace("μ", "µ").replace("℃", "°C")
    return u


def convert_unit(value: Decimal, from_unit: str, to_unit: str) -> Dict[str, Any]:
    """Convert value from from_unit to to_unit using exact Decimal arithmetic."""
    fu = normalize_unit_token(from_unit)
    tu = normalize_unit_token(to_unit)
    if not fu or not tu:
        return {"ok": False, "error": "MISSING_UNIT", "from_unit": fu, "to_unit": tu}
    if fu.lower() == tu.lower():
        return {"ok": True, "value": value, "dimension": "identical", "formula": f"{fmt_decimal(value)} {fu}"}

    # Currency check: never silently convert across currencies without explicit FX rate
    fc = _CURRENCY_MAP.get(fu.lower())
    tc = _CURRENCY_MAP.get(tu.lower())
    if fc or tc:
        if fc and tc and fc == tc:
            return {"ok": True, "value": value, "dimension": "currency", "formula": f"{fmt_decimal(value)} {fc}"}
        return {
            "ok": False,
            "error": "CURRENCY_CONVERSION_REQUIRES_EXPLICIT_FX",
            "from_unit": fu,
            "to_unit": tu,
        }

    # Special case: 'm' vs 'M' (meter vs Molar) or 'nm' vs 'nM' or 'mm' vs 'mM'
    def resolve_dim_factor(raw_u: str) -> Optional[Tuple[str, Decimal]]:
        # Case-sensitive disambiguation for concentration vs length
        molar_exact = {
            "pM": ("concentration_molar", Decimal("1e-9")),
            "nM": ("concentration_molar", Decimal("1e-6")),
            "uM": ("concentration_molar", Decimal("1e-3")),
            "µM": ("concentration_molar", Decimal("1e-3")),
            "mM": ("concentration_molar", Decimal("1")),
            "M": ("concentration_molar", Decimal("1000")),
        }
        length_exact = {
            "nm": ("length", Decimal("1e-6")),
            "um": ("length", Decimal("1e-3")),
            "µm": ("length", Decimal("1e-3")),
            "mm": ("length", Decimal("1")),
            "cm": ("length", Decimal("10")),
            "m": ("length", Decimal("1000")),
        }
        power_exact = {
            "uW": ("power", Decimal("1e-6")),
            "µW": ("power", Decimal("1e-6")),
            "mW": ("power", Decimal("1e-3")),
            "W": ("power", Decimal("1")),
            "kW": ("power", Decimal("1000")),
        }
        for tbl in (molar_exact, length_exact, power_exact):
            if raw_u in tbl:
                return tbl[raw_u]
        return _UNIT_MAP.get(raw_u.lower())

    f_info = resolve_dim_factor(fu)
    t_info = resolve_dim_factor(tu)
    if not f_info or not t_info:
        return {"ok": False, "error": "UNKNOWN_UNIT", "from_unit": fu, "to_unit": tu}
    f_dim, f_fac = f_info
    t_dim, t_fac = t_info
    if f_dim != t_dim:
        return {
            "ok": False,
            "error": "UNIT_DIMENSION_MISMATCH",
            "from_dimension": f_dim,
            "to_dimension": t_dim,
            "from_unit": fu,
            "to_unit": tu,
        }

    if f_dim == "temperature":
        fl = fu.lower()
        tl = tu.lower()
        if fl in ("c", "°c", "celsius"):
            c_val = value
        elif fl in ("k", "kelvin"):
            c_val = value - Decimal("273.15")
        else:
            c_val = (value - Decimal("32")) * Decimal("5") / Decimal("9")
        if tl in ("c", "°c", "celsius"):
            out = c_val
        elif tl in ("k", "kelvin"):
            out = c_val + Decimal("273.15")
        else:
            out = c_val * Decimal("9") / Decimal("5") + Decimal("32")
        return {
            "ok": True,
            "value": out,
            "dimension": "temperature",
            "formula": f"{fmt_decimal(value)} {fu} -> {fmt_decimal(out)} {tu}",
        }

    out = (value * f_fac) / t_fac
    return {
        "ok": True,
        "value": out,
        "dimension": f_dim,
        "formula": f"{fmt_decimal(value)} {fu} * ({f_fac}/{t_fac}) = {fmt_decimal(out)} {tu}",
    }


def decode_bytes_cascade(raw: bytes) -> Tuple[str, str]:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def sniff_file_type(path: pathlib.Path) -> Dict[str, Any]:
    ext = path.suffix.lower()
    info: Dict[str, Any] = {
        "ext": ext,
        "detected_type": "unknown",
        "size_bytes": 0,
        "readable": False,
        "error_code": None,
        "error_detail": None,
    }
    try:
        st = path.lstat()
    except OSError as exc:
        info["error_code"] = "ERR_STAT_FAILED"
        info["error_detail"] = str(exc)
        return info

    if path.is_symlink() and not path.exists():
        info["detected_type"] = "broken_symlink"
        info["error_code"] = "ERR_BROKEN_SYMLINK"
        info["error_detail"] = "Symlink target does not exist"
        return info

    info["size_bytes"] = st.st_size
    if st.st_size == 0:
        info["detected_type"] = "empty"
        info["readable"] = True
        info["error_code"] = "WARN_EMPTY_FILE"
        info["error_detail"] = "Zero-byte file"
        return info

    try:
        with path.open("rb") as f:
            head = f.read(4096)
    except PermissionError as exc:
        info["error_code"] = "ERR_PERMISSION_DENIED"
        info["error_detail"] = str(exc)
        return info
    except OSError as exc:
        info["error_code"] = "ERR_READ_FAILED"
        info["error_detail"] = str(exc)
        return info

    info["readable"] = True
    stripped = head.lstrip()
    if head.startswith(b"%PDF-"):
        info["detected_type"] = "pdf"
    elif head.startswith(b"PK\x03\x04"):
        if ext in (".docx", ".xlsx", ".pptx"):
            info["detected_type"] = ext.lstrip(".")
        else:
            info["detected_type"] = "zip"
    elif stripped.startswith((b"{", b"[")) and ext == ".json":
        info["detected_type"] = "json"
    elif ext in (".yaml", ".yml"):
        info["detected_type"] = "yaml"
    elif ext in (".csv", ".tsv"):
        info["detected_type"] = ext.lstrip(".")
    elif ext in (".md", ".markdown", ".txt", ".tex", ".bib", ".py", ".r", ".log", ".ini", ".cfg"):
        info["detected_type"] = "text"
    elif stripped.lower().startswith((b"<!doctype html", b"<html")):
        info["detected_type"] = "html"
        if ext == ".pdf":
            info["error_code"] = "ERR_DISGUISED_EXTENSION"
            info["error_detail"] = "HTML content disguised with .pdf extension"
    elif b"\x00" in head[:512]:
        info["detected_type"] = "binary"
    else:
        info["detected_type"] = "text"

    if ext == ".pdf" and info["detected_type"] != "pdf" and not info["error_code"]:
        info["error_code"] = "ERR_CORRUPT_OR_DISGUISED_PDF"
        info["error_detail"] = f"Extension is .pdf but magic sniff detected {info['detected_type']}"
    return info


def _extract_pdf_pages(path: pathlib.Path) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    # 1. PyMuPDF (fitz)
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        pages: List[Dict[str, Any]] = []
        for idx, page in enumerate(doc, 1):
            txt = page.get_text("text") or ""
            pages.append({"page": idx, "text": txt, "char_count": len(txt.strip())})
        doc.close()
        return pages, "fitz", None
    except Exception:
        pass

    # 2. pypdf
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            return [], "pypdf", "ERR_PDF_ENCRYPTED"
        pages = []
        for idx, page in enumerate(reader.pages, 1):
            txt = page.extract_text() or ""
            pages.append({"page": idx, "text": txt, "char_count": len(txt.strip())})
        return pages, "pypdf", None
    except Exception:
        pass

    # 3. pdftotext CLI
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(
                ["pdftotext", "-layout", str(path), "-"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode == 0 and proc.stdout:
                raw_pages = proc.stdout.split("\x0c")
                pages = []
                for idx, ptxt in enumerate(raw_pages, 1):
                    if idx == len(raw_pages) and not ptxt.strip():
                        continue
                    pages.append({"page": idx, "text": ptxt, "char_count": len(ptxt.strip())})
                return pages, "pdftotext", None
        except Exception:
            pass

    # 4. Pure-python PDF string heuristic fallback
    try:
        raw = path.read_bytes()
        if b"%%EOF" not in raw[-2048:] and b"endobj" not in raw:
            return [], "pure_python_pdf", "ERR_PDF_TRUNCATED_OR_CORRUPT"
        matches = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw)
        extracted = "\n".join(
            m.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")")
            for m in matches
        )
        return ([{"page": 1, "text": extracted, "char_count": len(extracted.strip())}] if extracted.strip() else []), "pure_python_pdf", None
    except Exception as exc:
        return [], "pure_python_pdf", f"ERR_PDF_EXTRACT_FAILED:{exc}"


def _extract_ooxml(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"text": "", "segments": [], "tables": [], "error": None}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            if kind == "docx" and "word/document.xml" in names:
                root = ET.fromstring(zf.read("word/document.xml"))
                paras: List[str] = []
                for idx, p in enumerate(root.iter(), 1):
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
                sheet_names = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                lines: List[str] = []
                for sidx, sname in enumerate(sheet_names, 1):
                    sroot = ET.fromstring(zf.read(sname))
                    rows_out: List[List[str]] = []
                    for r_idx, row in enumerate(sroot.iter(), 1):
                        if not row.tag.endswith("}row"):
                            continue
                        row_vals: List[str] = []
                        for c in list(row):
                            if not c.tag.endswith("}c"):
                                continue
                            ctype = c.attrib.get("t", "")
                            v_el = next((ch for ch in list(c) if ch.tag.endswith("}v")), None)
                            is_el = next((ch for ch in list(c) if ch.tag.endswith("}is")), None)
                            val = ""
                            if ctype == "s" and v_el is not None and (v_el.text or "").isdigit():
                                idx_s = int(v_el.text)
                                val = shared[idx_s] if idx_s < len(shared) else ""
                            elif ctype == "inlineStr" and is_el is not None:
                                val = "".join(n.text or "" for n in is_el.iter() if n.tag.endswith("}t"))
                            elif v_el is not None and v_el.text is not None:
                                val = v_el.text
                            row_vals.append(val)
                        if any(x.strip() for x in row_vals):
                            rows_out.append(row_vals)
                            line = " | ".join(row_vals)
                            lines.append(f"[Sheet{sidx} R{len(rows_out)}] {line}")
                            out["segments"].append({"locator": f"sheet{sidx}:row{len(rows_out)}", "text": line})
                    out["tables"].append({"sheet": f"sheet{sidx}", "rows": rows_out})
                out["text"] = "\n".join(lines)
            elif kind == "pptx":
                slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
                lines = []
                for sidx, sname in enumerate(slides, 1):
                    sroot = ET.fromstring(zf.read(sname))
                    stxt = " ".join(n.text.strip() for n in sroot.iter() if n.tag.endswith("}t") and n.text and n.text.strip())
                    if stxt:
                        lines.append(f"[Slide {sidx}] {stxt}")
                        out["segments"].append({"locator": f"slide:{sidx}", "text": stxt})
                out["text"] = "\n".join(lines)
    except Exception as exc:
        out["error"] = f"ERR_OOXML_PARSE:{exc}"
    return out


def extract_document(path: pathlib.Path, rel_path: str) -> Dict[str, Any]:
    sniff = sniff_file_type(path)
    doc: Dict[str, Any] = {
        "rel_path": rel_path,
        "abs_path": str(path),
        "sha256": None,
        "sniff": sniff,
        "parse_status": "ok",
        "method": "none",
        "text": "",
        "parsed_json": None,
        "tables": [],
        "segments": [],
        "error_code": sniff.get("error_code"),
        "error_detail": sniff.get("error_detail"),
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
    if sniff.get("error_code") and str(sniff["error_code"]).startswith("ERR_"):
        doc["parse_status"] = "error"
        return doc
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
        total_chars = sum(p["char_count"] for p in pages)
        if not pages or total_chars < 20:
            doc["parse_status"] = "scanned_or_no_text"
            doc["error_code"] = "ERR_SCANNED_NO_TEXT"
            doc["error_detail"] = "PDF yielded <20 characters of text; OCR or manual review required."
            return doc
        doc["segments"] = [{"locator": f"page:{p['page']}", "text": p["text"]} for p in pages]
        doc["text"] = "\n\n".join(f"--- Page {p['page']} ---\n{p['text']}" for p in pages)
        return doc

    if dtype in ("docx", "xlsx", "pptx"):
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

    # Text / JSON / CSV / TSV / YAML / HTML
    try:
        raw = path.read_bytes()
        text, enc = decode_bytes_cascade(raw)
        doc["method"] = f"text:{enc}"
        doc["text"] = text
        lines = text.splitlines()
        doc["segments"] = [{"locator": f"line:{i}", "text": ln} for i, ln in enumerate(lines, 1) if ln.strip()]
        if dtype == "json" or path.suffix.lower() == ".json":
            try:
                doc["parsed_json"] = json.loads(text)
            except Exception as exc:
                doc["parse_status"] = "json_parse_error"
                doc["error_code"] = "ERR_INVALID_JSON"
                doc["error_detail"] = str(exc)
        elif dtype == "yaml" or path.suffix.lower() in (".yaml", ".yml"):
            doc["parsed_json"] = parse_yaml_safely(text)
        elif dtype in ("csv", "tsv"):
            delim = "\t" if dtype == "tsv" else ","
            try:
                reader = csv.reader(io.StringIO(text), delimiter=delim)
                rows = [r for r in reader if any(c.strip() for c in r)]
                doc["tables"] = [{"sheet": path.name, "rows": rows}]
            except Exception as exc:
                doc["error_code"] = f"ERR_CSV_PARSE:{exc}"
        else:
            md_tbls = extract_markdown_tables(text)
            if md_tbls:
                doc["tables"] = md_tbls
    except Exception as exc:
        doc["parse_status"] = "error"
        doc["error_code"] = "ERR_TEXT_READ"
        doc["error_detail"] = str(exc)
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
        try:
            task_text = task_md_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            task_text = ""

    case_id = (
        case_data.get("case_id")
        or case_data.get("id")
        or case_data.get("task_id")
        or case_data.get("name")
    )
    if not case_id and task_text:
        m = re.search(r"case_id[\"'`:\s=]+([A-Za-z0-9._-]+)", task_text)
        if m:
            case_id = m.group(1)
    if not case_id:
        case_id = input_dir.name or "unknown_case"

    required_fields: List[str] = []
    contract_raw = (
        case_data.get("output_contract")
        or case_data.get("output_schema")
        or case_data.get("deliverables")
    )
    if isinstance(contract_raw, dict):
        for list_key in ("required_fields", "required"):
            if isinstance(contract_raw.get(list_key), list):
                required_fields.extend(str(x) for x in contract_raw[list_key])
        for dict_key in ("fields", "properties"):
            if isinstance(contract_raw.get(dict_key), dict):
                required_fields.extend(str(k) for k in contract_raw[dict_key].keys())
            elif isinstance(contract_raw.get(dict_key), list):
                for item in contract_raw[dict_key]:
                    if isinstance(item, str):
                        required_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        required_fields.append(str(item["name"]))
        meta_keys = {
            "required_fields", "required", "fields", "properties",
            "format", "type", "description", "files", "artifacts", "required_files", "expected_files",
        }
        for k in contract_raw.keys():
            if k not in meta_keys:
                required_fields.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            if isinstance(item, str):
                required_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                required_fields.append(str(item["name"]))

    # Also detect required_fields mentioned in task.md backticks under output_contract
    seen = set()
    clean_fields: List[str] = []
    for f in required_fields:
        if f not in seen:
            seen.add(f)
            clean_fields.append(f)

    required_files: List[str] = []
    if isinstance(contract_raw, dict):
        for fk in ("files", "artifacts", "required_files", "expected_files"):
            v = contract_raw.get(fk)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        required_files.append(item)
                    elif isinstance(item, dict) and item.get("path"):
                        required_files.append(str(item["path"]))

    return {
        "case_id": str(case_id),
        "case_json_present": case_json_path.is_file(),
        "task_md_present": task_md_path.is_file(),
        "case_json": case_data,
        "task_md_text": task_text,
        "output_contract_raw": contract_raw,
        "output_contract_fields": clean_fields,
        "required_output_files": required_files,
    }


def normalize_for_quote_match(text: str) -> str:
    s = text.lower()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_markdown_tables(text: str) -> List[Dict[str, Any]]:
    """Extract Markdown pipe tables into structured {sheet, rows} blocks."""
    lines = text.splitlines()
    tables: List[Dict[str, Any]] = []
    i = 0
    idx = 0
    while i < len(lines):
        if "|" in lines[i] and i + 2 < len(lines) and re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]):
            idx += 1
            block = [lines[i]]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                block.append(lines[j])
                j += 1
            rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in block]
            if len(rows) >= 2:
                tables.append({"sheet": f"md_table_{idx}@line:{i+1}", "rows": rows})
            i = j
        else:
            i += 1
    return tables


def parse_yaml_safely(text: str) -> Optional[Any]:
    """Parse YAML via PyYAML if installed, else lightweight pure-Python subset parser."""
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text)
    except Exception:
        pass
    # Lightweight fallback for flat/one-level YAML maps (key: value)
    out: Dict[str, Any] = {}
    cur_key: Optional[str] = None
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if raw.startswith("  ") and cur_key is not None:
            if s.startswith("- "):
                if not isinstance(out.get(cur_key), list):
                    out[cur_key] = []
                out[cur_key].append(s[2:].strip().strip("\"'"))
            elif ":" in s:
                sk, sv = s.split(":", 1)
                if not isinstance(out.get(cur_key), dict):
                    out[cur_key] = {}
                out[cur_key][sk.strip()] = sv.strip().strip("\"'")
        elif ":" in s:
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip().strip("\"'")
            cur_key = k
            out[k] = v if v else {}
    return out if out else None


def _pdf_clean_text(s: str, keep_line_hyphen: bool = False) -> str:
    s = s.replace("\xad", "").replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    for lig, rep in (("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\ufb00", "ff")):
        s = s.replace(lig, rep)
    s = re.sub(r"-\s*\n\s*", "-" if keep_line_hyphen else "", s)
    for ch, rep in (("−", "-"), ("–", "-"), ("—", "-"), ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'")):
        s = s.replace(ch, rep)
    return re.sub(r"\s+", " ", s.lower()).strip()


def verify_quote_in_text(quote: str, source_text: str) -> Dict[str, Any]:
    """Programmatically verify that a verbatim_quote exists in source_text (PDF-ligature/hyphen resilient)."""
    for keep_h in (False, True):
        q_norm = _pdf_clean_text(quote, keep_line_hyphen=keep_h)
        s_norm = _pdf_clean_text(source_text, keep_line_hyphen=keep_h)
        if not q_norm:
            return {"matched": False, "reason": "EMPTY_QUOTE"}
        if q_norm in s_norm:
            return {"matched": True, "match_type": "exact_normalized"}
        q_alnum = re.sub(r"[^a-z0-9\u4e00-\u9fff.%+=<>/-]+", " ", q_norm).strip()
        s_alnum = re.sub(r"[^a-z0-9\u4e00-\u9fff.%+=<>/-]+", " ", s_norm).strip()
        if len(q_alnum) >= 8 and q_alnum in s_alnum:
            return {"matched": True, "match_type": "punctuation_normalized"}
    return {"matched": False, "reason": "QUOTE_NOT_FOUND"}


def compute_text_diff_summary(old_text: str, new_text: str, max_hunks: int = 8) -> Dict[str, Any]:
    l1 = [ln.strip() for ln in old_text.splitlines() if ln.strip()]
    l2 = [ln.strip() for ln in new_text.splitlines() if ln.strip()]
    sm = difflib.SequenceMatcher(None, l1[:1500], l2[:1500])
    added: List[str] = []
    removed: List[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            for ln in l2[j1:j2]:
                if len(added) < max_hunks:
                    added.append(ln[:180])
        if tag in ("delete", "replace"):
            for ln in l1[i1:i2]:
                if len(removed) < max_hunks:
                    removed.append(ln[:180])
    return {
        "similarity": round(sm.ratio(), 4),
        "added_lines": added,
        "removed_lines": removed,
    }


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
